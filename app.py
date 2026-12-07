"""
Breadgram — a compact, self-hosted real-time messaging application.

Stack: Flask + Flask-SocketIO + JSON files + vanilla JS.
One process, one entry point. See README.md for deployment notes.

Layout
------
    app.py                 this file: storage, REST API, Socket.IO, WebRTC signalling
    data/*.json            local JSON "database" (created automatically)
    uploads/profiles/      avatars
    uploads/files/         chat attachments
    templates/auth.html    login + registration
    templates/chat.html    the application shell
    static/style.css       design system (light/dark)
    static/app.js          messaging, uploads, presence, UI
    static/calls.js        WebRTC voice/video calling
"""

from __future__ import annotations

import contextlib
import html as html_lib
import ipaddress
import json
import logging
import mimetypes
import os
import sys
import re
import socket
import threading
import time
import uuid
from collections import defaultdict
from functools import wraps
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlparse

from flask import (
    Flask,
    abort,
    g,
    jsonify,
    redirect,
    render_template,
    request,
    send_from_directory,
    session,
    url_for,
)
from flask_socketio import SocketIO, emit, join_room
from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer
from werkzeug.security import check_password_hash, generate_password_hash

from mongo_store import database_name, ensure_indexes, make_store, mongo_enabled, ping as mongo_ping
import push_service

try:  # POSIX only; Windows dev machines simply fall back to the thread lock.
    import fcntl
except ImportError:  # pragma: no cover
    fcntl = None

# --------------------------------------------------------------------------------------
# Configuration
# --------------------------------------------------------------------------------------

BASE_DIR = Path(__file__).resolve().parent
# Overridable so a test run (or a second instance) never touches real data.
DATA_DIR = Path(os.environ.get("BREADGRAM_DATA_DIR") or (BASE_DIR / "data"))
UPLOAD_DIR = Path(os.environ.get("BREADGRAM_UPLOAD_DIR") or (BASE_DIR / "uploads"))
PROFILE_DIR = UPLOAD_DIR / "profiles"
FILES_DIR = UPLOAD_DIR / "files"
GROUP_AVATAR_DIR = UPLOAD_DIR / "group_profiles"
STATUS_DIR = UPLOAD_DIR / "statuses"

for directory in (DATA_DIR, UPLOAD_DIR, PROFILE_DIR, FILES_DIR, GROUP_AVATAR_DIR, STATUS_DIR):
    directory.mkdir(parents=True, exist_ok=True)

MAX_UPLOAD_BYTES = int(os.environ.get("MAX_UPLOAD_MB", "32")) * 1024 * 1024
MAX_AVATAR_BYTES = 4 * 1024 * 1024
MAX_MESSAGE_CHARS = 8000
ONLINE_WINDOW_SECONDS = 45          # heartbeat freshness that still counts as "online"
TOKEN_MAX_AGE = 60 * 60 * 24 * 30   # API / socket tokens live 30 days
PAGE_SIZE = 40
STATUS_TTL_SECONDS = 24 * 60 * 60
CALL_RING_SECONDS = 45
GROUP_MAX_MEMBERS = 64
REACTIONS = ("👍", "❤️", "😂", "😮", "😢", "🙏")
PRIVACY_LEVELS = {"everyone", "contacts", "nobody"}

IMAGE_EXT = {"jpg", "jpeg", "png", "webp", "gif"}
VIDEO_EXT = {"mp4", "webm"}
AUDIO_EXT = {"mp3", "wav", "ogg", "m4a", "webm", "aac"}
DOC_EXT = {
    "pdf", "txt", "md", "csv", "doc", "docx", "xls", "xlsx",
    "ppt", "pptx", "zip", "rar", "7z", "rtf", "odt", "epub",
}
ALLOWED_EXT = IMAGE_EXT | VIDEO_EXT | AUDIO_EXT | DOC_EXT

USERNAME_RE = re.compile(r"^[a-zA-Z0-9._]{3,24}$")
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s.]+\.[^@\s]{2,}$")
URL_RE = re.compile(
    r"(?:(?:https?://)|(?:www\.))[^\s<>\"']+",
    re.IGNORECASE,
)
STORE_NAME_RE = re.compile(r"^[a-f0-9]{32}\.[a-z0-9]{1,8}$")

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("breadgram")


def _load_secret_key() -> str:
    """Use SECRET_KEY from the environment, else keep a generated one on disk."""
    env_key = os.environ.get("SECRET_KEY")
    if env_key:
        return env_key
    key_file = DATA_DIR / ".secret_key"
    if key_file.exists():
        return key_file.read_text(encoding="utf-8").strip()
    key = uuid.uuid4().hex + uuid.uuid4().hex
    key_file.write_text(key, encoding="utf-8")
    with contextlib.suppress(OSError):
        os.chmod(key_file, 0o600)
    log.warning("SECRET_KEY not set; generated one at %s", key_file)
    return key


app = Flask(__name__)
app.config.update(
    SECRET_KEY=_load_secret_key(),
    MAX_CONTENT_LENGTH=MAX_UPLOAD_BYTES,
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_SECURE=os.environ.get("COOKIE_SECURE", "0") == "1",
    PERMANENT_SESSION_LIFETIME=timedelta(days=30),
    SEND_FILE_MAX_AGE_DEFAULT=3600,
    JSON_SORT_KEYS=False,
)

# Socket handshakes authenticate with a signed per-user token, not a cookie, so a
# permissive CORS policy here cannot be abused cross-site. Set ALLOWED_ORIGINS to a
# comma separated list if you prefer to lock it down to your own domains.
_origins = os.environ.get("ALLOWED_ORIGINS", "*").strip()
# "threading" needs no extra dependency and supports WebSocket upgrades through
# simple-websocket. Hosts that run an eventlet/gevent worker (for example
# PythonAnywhere's beta Socket.IO hosting) set SOCKETIO_ASYNC_MODE=eventlet.
socketio = SocketIO(
    app,
    async_mode=os.environ.get("SOCKETIO_ASYNC_MODE", "threading").strip() or "threading",
    cors_allowed_origins="*" if _origins == "*" else [o.strip() for o in _origins.split(",") if o.strip()],
    ping_timeout=40,
    ping_interval=25,
)

serializer = URLSafeTimedSerializer(app.config["SECRET_KEY"], salt="breadgram-auth")

# --------------------------------------------------------------------------------------
# Storage — MongoDB when MONGODB_URI is set, JSON files otherwise
# --------------------------------------------------------------------------------------


users_store = make_store("users", list, DATA_DIR)
conversations_store = make_store("conversations", list, DATA_DIR)
messages_store = make_store("messages", list, DATA_DIR)
calls_store = make_store("calls", list, DATA_DIR)
settings_store = make_store("settings", lambda: {"version": 1, "link_previews": {}}, DATA_DIR)
groups_store = make_store("groups", list, DATA_DIR)
contacts_store = make_store("contacts", lambda: {"contacts": [], "blocks": []}, DATA_DIR)
statuses_store = make_store("statuses", list, DATA_DIR)
notifications_store = make_store("notifications", list, DATA_DIR)

# Social platform stores
blogs_store = make_store("blogs", list, DATA_DIR)
blog_comments_store = make_store("blog_comments", list, DATA_DIR)
public_posts_store = make_store("public_posts", list, DATA_DIR)
post_comments_store = make_store("post_comments", list, DATA_DIR)
reactions_store = make_store("reactions", list, DATA_DIR)
followers_store = make_store("followers", lambda: {"edges": []}, DATA_DIR)
bookmarks_store = make_store("bookmarks", list, DATA_DIR)
polls_store = make_store("polls", list, DATA_DIR)
events_store = make_store("events", list, DATA_DIR)
reports_store = make_store("reports", list, DATA_DIR)
admin_logs_store = make_store("admin_logs", list, DATA_DIR)
platform_announcements_store = make_store("platform_announcements", list, DATA_DIR)

# Serialises operations that touch more than one store (send message + bump conversation).
MULTI_STORE_LOCK = threading.RLock()

# --------------------------------------------------------------------------------------
# Small helpers
# --------------------------------------------------------------------------------------


def now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex}"


def parse_iso(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (ValueError, AttributeError):
        return None


def ok(data=None, status: int = 200):
    return jsonify({"ok": True, "data": data}), status


def fail(message: str, status: int = 400, code: str | None = None, fields: dict | None = None):
    body = {"ok": False, "error": {"message": message}}
    if code:
        body["error"]["code"] = code
    if fields:
        body["error"]["fields"] = fields
    return jsonify(body), status


def wants_json() -> bool:
    return request.path.startswith("/api/") or request.is_json


def clean_text(value, limit: int) -> str:
    if not isinstance(value, str):
        return ""
    return value.replace("\x00", "").strip()[:limit]


# --------------------------------------------------------------------------------------
# Users
# --------------------------------------------------------------------------------------


def all_users() -> list[dict]:
    return users_store.read()


def users_by_id() -> dict[str, dict]:
    return {u["id"]: u for u in all_users()}


def get_user(user_id: str | None) -> dict | None:
    if not user_id:
        return None
    for user in all_users():
        if user["id"] == user_id:
            return user
    return None


def find_user_by_login(identifier: str) -> dict | None:
    needle = (identifier or "").strip().lower()
    if not needle:
        return None
    for user in all_users():
        if user["username"].lower() == needle or user["email"].lower() == needle:
            return user
    return None


def has_users() -> bool:
    return len(all_users()) > 0


def is_online(user_id: str, user: dict | None = None) -> bool:
    if _connections.get(user_id):
        return True
    user = user or get_user(user_id)
    if not user:
        return False
    last_active = parse_iso(user.get("last_active_at"))
    if not last_active:
        return False
    return (datetime.now(timezone.utc) - last_active).total_seconds() < ONLINE_WINDOW_SECONDS


def _viewer_id() -> str | None:
    """The id of the signed-in user, or None outside a request context."""
    try:
        return getattr(g, "user_id", None)
    except RuntimeError:
        return None


# --------------------------------------------------------------------------------------
# Contacts, blocks and privacy
# --------------------------------------------------------------------------------------

DEFAULT_PRIVACY = {
    "last_seen": "everyone",
    "online": "everyone",
    "avatar": "everyone",
    "bio": "everyone",
    "status": "contacts",
    "account": "public",
    "read_receipts": True,
}


def privacy_settings(user: dict | None) -> dict:
    merged = dict(DEFAULT_PRIVACY)
    if user:
        merged.update(user.get("privacy") or {})
    return merged


def _contact_rows() -> dict:
    return contacts_store.read()


def contact_ids(user_id: str) -> set[str]:
    rows = _contact_rows()
    return {r["user_id"] for r in rows.get("contacts", []) if r["owner_id"] == user_id}


# --------------------------------------------------------------------------------------
# Social graph: follow, requests, close friends
# --------------------------------------------------------------------------------------

follow_requests_store = make_store("follow_requests", list, DATA_DIR)


def account_is_private(user: dict | None) -> bool:
    return bool(user) and (user.get("privacy") or {}).get("account") == "private"


def is_following(follower_id: str | None, followee_id: str | None) -> bool:
    if not follower_id or not followee_id:
        return False
    user = get_user(follower_id) or {}
    return followee_id in (user.get("following") or [])


def close_friend_ids(user_id: str) -> set[str]:
    settings = settings_store.read() or {}
    lists = settings.get("close_friends") or {}
    return set(lists.get(user_id) or [])


def set_close_friends(user_id: str, member_ids: list[str]) -> list[str]:
    valid = {u["id"] for u in all_users()}
    cleaned = [uid for uid in dict.fromkeys(member_ids) if uid in valid and uid != user_id]
    with settings_store.transaction() as settings:
        lists = settings.setdefault("close_friends", {})
        lists[user_id] = cleaned
    return cleaned


def apply_follow_edge(follower_id: str, followee_id: str, add: bool) -> None:
    with followers_store.transaction() as data:
        edges = data.setdefault("edges", [])
        edges[:] = [
            e for e in edges
            if not (e["follower_id"] == follower_id and e["followee_id"] == followee_id)
        ]
        if add:
            edges.append({"follower_id": follower_id, "followee_id": followee_id, "created_at": now_iso()})
    with users_store.transaction() as users:
        for user in users:
            if user["id"] == follower_id:
                following = [u for u in user.get("following") or [] if u != followee_id]
                if add:
                    following.append(followee_id)
                user["following"] = following
            elif user["id"] == followee_id:
                followers = [u for u in user.get("followers") or [] if u != follower_id]
                if add:
                    followers.append(follower_id)
                user["followers"] = followers


def find_follow_request(request_id: str) -> dict | None:
    return next((r for r in follow_requests_store.read() if r["id"] == request_id), None)


def pending_follow_request(from_id: str, to_id: str) -> dict | None:
    return next(
        (
            r
            for r in follow_requests_store.read()
            if r["from_id"] == from_id and r["to_id"] == to_id and r.get("status") == "pending"
        ),
        None,
    )


def follow_user(follower_id: str, followee_id: str) -> dict:
    """Follow, unfollow, or file a request for a private account."""
    if is_following(follower_id, followee_id):
        apply_follow_edge(follower_id, followee_id, False)
        return {"following": False, "requested": False}
    target = get_user(followee_id) or {}
    if account_is_private(target):
        existing = pending_follow_request(follower_id, followee_id)
        if existing:
            return {"following": False, "requested": True}
        with follow_requests_store.transaction() as rows:
            rows.append({
                "id": new_id("freq"),
                "from_id": follower_id,
                "to_id": followee_id,
                "status": "pending",
                "created_at": now_iso(),
            })
        actor = get_user(follower_id) or {}
        notify(
            followee_id,
            "follow",
            f"{actor.get('display_name') or 'Someone'} asked to follow you",
            "Approve or decline the request on your profile.",
            {"kind": "follow_request", "user_id": follower_id},
        )
        return {"following": False, "requested": True}
    apply_follow_edge(follower_id, followee_id, True)
    actor = get_user(follower_id) or {}
    notify(
        followee_id,
        "follow",
        f"{actor.get('display_name') or 'Someone'} started following you",
        "Open their profile to follow back.",
        {"kind": "follow", "user_id": follower_id},
    )
    return {"following": True, "requested": False}


def respond_follow_request(request_id: str, owner_id: str, accept: bool) -> dict | None:
    request = find_follow_request(request_id)
    if not request or request["to_id"] != owner_id or request.get("status") != "pending":
        return None
    with follow_requests_store.transaction() as rows:
        for row in rows:
            if row["id"] == request_id:
                row["status"] = "accepted" if accept else "rejected"
                row["responded_at"] = now_iso()
                request = row
                break
    if accept:
        apply_follow_edge(request["from_id"], owner_id, True)
        owner = get_user(owner_id) or {}
        notify(
            request["from_id"],
            "follow",
            f"{owner.get('display_name') or 'Someone'} accepted your follow request",
            "You can now see their posts and statuses.",
            {"kind": "follow_accepted", "user_id": owner_id},
        )
    return request


def blocked_ids(user_id: str) -> set[str]:
    """People this user has blocked."""
    rows = _contact_rows()
    return {r["user_id"] for r in rows.get("blocks", []) if r["owner_id"] == user_id}


def blocker_ids(user_id: str) -> set[str]:
    """People who have blocked this user."""
    rows = _contact_rows()
    return {r["owner_id"] for r in rows.get("blocks", []) if r["user_id"] == user_id}


def is_blocked_between(a: str, b: str) -> bool:
    rows = _contact_rows()
    for row in rows.get("blocks", []):
        if (row["owner_id"] == a and row["user_id"] == b) or (row["owner_id"] == b and row["user_id"] == a):
            return True
    return False


def add_contact(owner_id: str, user_id: str) -> bool:
    if owner_id == user_id:
        return False
    with contacts_store.transaction() as rows:
        rows.setdefault("contacts", [])
        if any(r["owner_id"] == owner_id and r["user_id"] == user_id for r in rows["contacts"]):
            return False
        rows["contacts"].append({"owner_id": owner_id, "user_id": user_id, "created_at": now_iso()})
    return True


def remove_contact(owner_id: str, user_id: str) -> bool:
    with contacts_store.transaction() as rows:
        before = len(rows.get("contacts", []))
        rows["contacts"] = [
            r for r in rows.get("contacts", []) if not (r["owner_id"] == owner_id and r["user_id"] == user_id)
        ]
        return len(rows["contacts"]) != before


def set_block(owner_id: str, user_id: str, blocked: bool) -> bool:
    if owner_id == user_id:
        return False
    with contacts_store.transaction() as rows:
        rows.setdefault("blocks", [])
        existing = [r for r in rows["blocks"] if r["owner_id"] == owner_id and r["user_id"] == user_id]
        if blocked and not existing:
            rows["blocks"].append({"owner_id": owner_id, "user_id": user_id, "created_at": now_iso()})
        elif not blocked and existing:
            rows["blocks"] = [r for r in rows["blocks"] if not (r["owner_id"] == owner_id and r["user_id"] == user_id)]
        else:
            return False
    return True


def privacy_allows(owner: dict, viewer_id: str | None, field: str) -> bool:
    """Decide whether `viewer_id` may see `field` of `owner`'s profile."""
    if not viewer_id or viewer_id == owner["id"]:
        return True
    level = privacy_settings(owner).get(field, "everyone")
    if level == "everyone":
        return True
    if level == "nobody":
        return False
    return viewer_id in contact_ids(owner["id"])


def public_user(user: dict | None, private: bool = False, viewer_id: str | None = None) -> dict | None:
    if not user:
        return None
    viewer = viewer_id if viewer_id is not None else _viewer_id()
    data = {
        "id": user["id"],
        "username": user["username"],
        "display_name": user.get("display_name") or user["username"],
        "bio": user.get("bio", ""),
        "avatar_url": avatar_url(user),
        "online": is_online(user["id"], user),
        "last_seen": user.get("last_seen"),
        "in_call": user["id"] in _user_calls,
        "created_at": user.get("created_at"),
        "role": user.get("role", "user"),
        "is_platform_admin": user.get("role") in {"admin", "owner"},
        "followers": len(user.get("followers") or []),
        "following": len(user.get("following") or []),
        "contact": False,
        "blocked": False,
    }
    if viewer and viewer != user["id"] and not private:
        data["contact"] = viewer in contact_ids(user["id"])
        data["blocked"] = user["id"] in blocked_ids(viewer)
        if not privacy_allows(user, viewer, "avatar"):
            data["avatar_url"] = None
        if not privacy_allows(user, viewer, "bio"):
            data["bio"] = ""
        if not privacy_allows(user, viewer, "online"):
            data["online"] = False
        if not privacy_allows(user, viewer, "last_seen"):
            data["last_seen"] = None
    if private:
        # Only ever returned to the account owner, never to other users.
        data["email"] = user.get("email", "")
        data["notifications"] = user.get("notifications", {"desktop": True, "sound": True})
        data["theme"] = user.get("theme", "light")
        data["privacy"] = privacy_settings(user)
        data["blocked_ids"] = sorted(blocked_ids(user["id"]))
    return data


def avatar_url(user: dict) -> str | None:
    name = user.get("avatar")
    return f"/uploads/profiles/{name}" if name else None


def touch_activity(user_id: str, force: bool = False) -> None:
    """Record a heartbeat, throttled so we do not rewrite users.json constantly."""
    now = time.time()
    last = _last_touch.get(user_id, 0)
    if not force and now - last < 30:
        return
    _last_touch[user_id] = now
    with users_store.transaction() as users:
        for user in users:
            if user["id"] == user_id:
                user["last_active_at"] = now_iso()
                break


# --------------------------------------------------------------------------------------
# Conversations & messages
# --------------------------------------------------------------------------------------


def find_conversation(conversation_id: str) -> dict | None:
    for conv in conversations_store.read():
        if conv["id"] == conversation_id:
            return conv
    return None


def conversation_for_pair(a: str, b: str) -> dict | None:
    wanted = {a, b}
    for conv in conversations_store.read():
        if conv.get("type", "direct") == "direct" and set(conv["participants"]) == wanted:
            return conv
    return None


def is_participant(conv: dict | None, user_id: str) -> bool:
    return bool(conv) and user_id in conv.get("participants", [])


def message_snippet(msg: dict | None) -> str:
    if not msg:
        return ""
    if msg.get("deleted_for_all"):
        return "This message was deleted"
    mtype = msg.get("type", "text")
    if mtype == "image":
        return "Photo"
    if mtype == "video":
        return "Video"
    if mtype == "audio":
        return "Voice message"
    if mtype == "system":
        return msg.get("content", "")
    if mtype == "file":
        att = msg.get("attachment") or {}
        return att.get("original_name") or "Document"
    text = (msg.get("content") or "").strip().replace("\n", " ")
    return text[:120] + ("…" if len(text) > 120 else "")


def message_index() -> dict[str, dict]:
    return {m["id"]: m for m in messages_store.read()}


def message_expired(msg: dict) -> bool:
    expires = msg.get("expires_at")
    if not expires:
        return False
    moment = parse_iso(expires)
    return bool(moment) and moment <= datetime.now(timezone.utc)


def reaction_summary(msg: dict, viewer_id: str) -> list[dict]:
    reactions = msg.get("reactions") or {}
    out = []
    for emoji, users in reactions.items():
        if not users:
            continue
        out.append({"emoji": emoji, "count": len(users), "mine": viewer_id in users, "users": list(users)})
    out.sort(key=lambda r: (-r["count"], r["emoji"]))
    return out


def serialize_message(
    msg: dict,
    viewer_id: str,
    by_id: dict[str, dict] | None = None,
    index: dict[str, dict] | None = None,
    group: dict | None = None,
) -> dict:
    by_id = by_id or {}
    hidden = viewer_id in (msg.get("deleted_for") or [])
    deleted_for_all = bool(msg.get("deleted_for_all"))
    sender = by_id.get(msg["sender_id"]) or {}
    readers = [uid for uid in (msg.get("read_by") or []) if uid != msg["sender_id"]]
    if group is not None:
        others = [p for p in group.get("participants", []) if p != msg["sender_id"]]
        if readers and len(readers) >= len(others):
            status = "read"
        elif readers or msg.get("delivered_to"):
            status = "delivered"
        else:
            status = "sent"
    else:
        status = msg.get("status", "sent")

    payload = {
        "id": msg["id"],
        "conversation_id": msg["conversation_id"],
        "sender_id": msg["sender_id"],
        "sender": {
            "id": msg["sender_id"],
            "display_name": sender.get("display_name") or sender.get("username") or "Unknown",
            "username": sender.get("username", ""),
            "avatar_url": avatar_url(sender) if sender else None,
        },
        "mine": msg["sender_id"] == viewer_id,
        "type": msg.get("type", "text"),
        "content": "" if deleted_for_all else msg.get("content", ""),
        "attachment": None if deleted_for_all else msg.get("attachment"),
        "status": status,
        "created_at": msg["created_at"],
        "deleted": deleted_for_all,
        "hidden": hidden,
        "reply_to": None,
        "client_id": msg.get("client_id"),
        "reactions": [] if deleted_for_all else reaction_summary(msg, viewer_id),
        "edited_at": msg.get("edited_at"),
        "pinned": bool(msg.get("pinned")),
        "pinned_at": msg.get("pinned_at"),
        "starred": viewer_id in (msg.get("starred_by") or []),
        "forwarded": bool(msg.get("forwarded_from")),
        "read_count": len(readers),
        "expires_at": msg.get("expires_at"),
        "announcement": bool(msg.get("announcement")),
        "poll_id": msg.get("poll_id"),
    }
    reply_id = msg.get("reply_to")
    if reply_id:
        target = (index or {}).get(reply_id) or _find_message(reply_id)
        if target:
            sender_name = (by_id.get(target["sender_id"]) or {}).get("display_name", "Unknown")
            payload["reply_to"] = {
                "id": target["id"],
                "sender_name": sender_name,
                "snippet": message_snippet(target),
                "type": target.get("type", "text"),
                "deleted": bool(target.get("deleted_for_all")),
            }
    return payload


def _find_message(message_id: str) -> dict | None:
    for msg in messages_store.read():
        if msg["id"] == message_id:
            return msg
    return None


def group_messages_by_conversation() -> dict[str, list[dict]]:
    grouped: dict[str, list[dict]] = defaultdict(list)
    for msg in messages_store.read():
        if not message_expired(msg):
            grouped[msg["conversation_id"]].append(msg)
    return grouped


# --------------------------------------------------------------------------------------
# Groups
# --------------------------------------------------------------------------------------


def all_groups() -> list[dict]:
    return [g for g in groups_store.read() if not g.get("deleted")]


def find_group(group_id: str | None) -> dict | None:
    if not group_id:
        return None
    for group in groups_store.read():
        if group["id"] == group_id and not group.get("deleted"):
            return group
    return None


def group_by_conversation(conversation_id: str | None) -> dict | None:
    if not conversation_id:
        return None
    for group in groups_store.read():
        if group.get("conversation_id") == conversation_id and not group.get("deleted"):
            return group
    return None


GROUP_PERMISSION_DEFAULTS = {
    "send_messages": "everyone",
    "send_attachments": "everyone",
    "send_media": "everyone",
    "create_polls": "everyone",
    "start_calls": "everyone",
    "mention_everyone": "admins",
    "add_members": "admins",
    "edit_info": "admins",
    "pin_messages": "admins",
}

GROUP_PERMISSION_CHOICES = {
    "send_messages": ("everyone", "admins"),
    "send_attachments": ("everyone", "admins"),
    "send_media": ("everyone", "admins"),
    "create_polls": ("everyone", "admins"),
    "start_calls": ("everyone", "admins"),
    "mention_everyone": ("everyone", "admins"),
    "add_members": ("everyone", "admins"),
    "edit_info": ("admins", "owner"),
    "pin_messages": ("everyone", "moderators", "admins"),
}

GROUP_ROLES = ("owner", "admin", "moderator", "member")


def group_roles(group: dict) -> dict[str, str]:
    roles = dict(group.get("roles") or {})
    conv = find_conversation(group.get("conversation_id") or "")
    for uid in (conv or {}).get("participants", []):
        roles.setdefault(uid, "member")
    owner = group.get("owner_id") or group.get("creator_id")
    if owner:
        roles[owner] = "owner"
    for uid in group.get("admins") or []:
        if roles.get(uid) != "owner":
            roles[uid] = "admin"
    return roles


def group_role(group: dict | None, user_id: str) -> str | None:
    if not group:
        return None
    return group_roles(group).get(user_id)


def group_admins(group: dict) -> set[str]:
    return {uid for uid, role in group_roles(group).items() if role in {"owner", "admin"}}


def is_group_admin(group: dict | None, user_id: str) -> bool:
    return group_role(group, user_id) in {"owner", "admin"}


def is_group_moderator(group: dict | None, user_id: str) -> bool:
    return group_role(group, user_id) in {"owner", "admin", "moderator"}


def group_permissions(group: dict | None) -> dict:
    merged = dict(GROUP_PERMISSION_DEFAULTS)
    merged.update(group.get("permissions") or {})
    merged["approve_members"] = bool((group or {}).get("require_approval"))
    return merged


def group_can(group: dict | None, user_id: str, action: str) -> bool:
    """Server-side group permission check. Owner is never restricted."""
    role = group_role(group, user_id)
    if role is None:
        return False
    if role == "owner":
        return True
    value = group_permissions(group).get(action, "admins")
    if value == "everyone":
        return True
    if value == "admins":
        return role == "admin"
    if value == "moderators":
        return role in {"admin", "moderator"}
    return False


def group_muted_until(group: dict | None, user_id: str) -> datetime | None:
    if not group:
        return None
    until = parse_iso((group.get("muted") or {}).get(user_id))
    if until and until > datetime.now(timezone.utc):
        return until
    return None


def log_group_activity(group_id: str, actor_id: str, action: str, detail: str = "") -> None:
    with groups_store.transaction() as groups:
        for record in groups:
            if record["id"] != group_id:
                continue
            log_rows = record.setdefault("activity", [])
            log_rows.append(
                {
                    "id": new_id("glog"),
                    "actor_id": actor_id,
                    "action": action,
                    "detail": detail[:200],
                    "created_at": now_iso(),
                }
            )
            record["activity"] = log_rows[-200:]
            break


def migrate_group(group: dict) -> dict:
    """Add the permission fields to groups created by older versions."""
    owner = group.get("owner_id") or group.get("creator_id")
    group["owner_id"] = owner
    roles = group.get("roles") or {}
    roles.setdefault(owner, "owner")
    for uid in group.get("admins") or []:
        roles.setdefault(uid, "admin")
    group["roles"] = roles
    perms = dict(GROUP_PERMISSION_DEFAULTS)
    perms.update(group.get("permissions") or {})
    group["permissions"] = perms
    group.setdefault("slow_mode", 0)
    group.setdefault("read_only", False)
    group.setdefault("announcement_mode", False)
    group.setdefault("require_approval", False)
    group.setdefault("welcome", "")
    group.setdefault("rules", "")
    group.setdefault("muted", {})
    group.setdefault("join_requests", [])
    group.setdefault("activity", [])
    group.setdefault("pinned_ids", [])
    invite = group.get("invite") or {}
    if not invite:
        invite = {"token": group.get("join_token") or uuid.uuid4().hex, "expires_at": None, "revoked": False}
        group["invite"] = invite
    group["join_token"] = invite.get("token")
    return group


def migrate_groups() -> None:
    with groups_store.transaction() as groups:
        for group in groups:
            migrate_group(group)


def migrate_users() -> None:
    with users_store.transaction() as users:
        for user in users:
            user.setdefault("role", "user")
            user.setdefault("suspended", False)
            user.setdefault("suspended_reason", "")
            user.setdefault("followers", [])
            user.setdefault("following", [])


def group_avatar_url(group: dict | None) -> str | None:
    if not group:
        return None
    name = group.get("avatar")
    return f"/uploads/group_profiles/{name}" if name else None


def serialize_group(group: dict, viewer_id: str, by_id: dict[str, dict], conv: dict | None = None) -> dict:
    participants = (conv or find_conversation(group["conversation_id"]) or {}).get("participants", [])
    roles = group_roles(group)
    viewer_role = roles.get(viewer_id)
    is_admin = viewer_role in {"owner", "admin"}
    invite = group.get("invite") or {}
    members = []
    for pid in participants:
        member = public_user(by_id.get(pid), viewer_id=viewer_id)
        if not member:
            continue
        member["role"] = roles.get(pid, "member")
        member["muted_until"] = (group.get("muted") or {}).get(pid)
        members.append(member)
    return {
        "id": group["id"],
        "conversation_id": group["conversation_id"],
        "name": group["name"],
        "description": group.get("description", ""),
        "avatar_url": group_avatar_url(group),
        "creator_id": group.get("owner_id") or group["creator_id"],
        "owner_id": group.get("owner_id") or group["creator_id"],
        "admins": sorted(group_admins(group)),
        "roles": roles,
        "viewer_role": viewer_role,
        "permissions": group_permissions(group),
        "slow_mode": int(group.get("slow_mode") or 0),
        "read_only": bool(group.get("read_only")),
        "announcement_mode": bool(group.get("announcement_mode")),
        "require_approval": bool(group.get("require_approval")),
        "welcome": group.get("welcome", ""),
        "rules": group.get("rules", ""),
        "muted_until": (group.get("muted") or {}).get(viewer_id),
        "created_at": group.get("created_at"),
        "member_count": len(participants),
        "is_admin": is_admin,
        "is_creator": viewer_role == "owner",
        "can": {
            action: group_can(group, viewer_id, action)
            for action in list(GROUP_PERMISSION_DEFAULTS) + ["approve_members"]
        },
        "join_token": invite.get("token") if is_admin else None,
        "invite_expires_at": invite.get("expires_at") if is_admin else None,
        "join_requests": (
            [
                {
                    "id": req["id"],
                    "user": public_user(by_id.get(req["user_id"]), viewer_id=viewer_id),
                    "created_at": req.get("created_at"),
                }
                for req in group.get("join_requests") or []
                if by_id.get(req["user_id"])
            ]
            if is_admin
            else []
        ),
        "members": members,
    }


def conversation_summary(
    conv: dict,
    viewer_id: str,
    by_id: dict[str, dict],
    grouped,
    index: dict[str, dict] | None = None,
) -> dict:
    is_group = conv.get("type") == "group"
    group = group_by_conversation(conv["id"]) if is_group else None
    peer_id = None if is_group else next((p for p in conv["participants"] if p != viewer_id), None)
    peer = by_id.get(peer_id) if peer_id else None

    history = grouped.get(conv["id"], [])
    cleared_at = parse_iso((conv.get("cleared") or {}).get(viewer_id))
    visible = [
        m for m in history
        if viewer_id not in (m.get("deleted_for") or [])
        and (not cleared_at or (parse_iso(m["created_at"]) or cleared_at) > cleared_at)
    ]
    last = visible[-1] if visible else None

    if is_group and group:
        title = group["name"]
        avatar = group_avatar_url(group)
    else:
        title = (peer or {}).get("display_name") or (peer or {}).get("username") or "Unknown"
        avatar = avatar_url(peer) if peer else None

    summary = {
        "id": conv["id"],
        "type": conv.get("type", "direct"),
        "peer": public_user(peer, viewer_id=viewer_id),
        "title": title,
        "avatar_url": avatar,
        "last_message": serialize_message(last, viewer_id, by_id, index, group) if last else None,
        "last_sender_name": ((by_id.get(last["sender_id"]) or {}).get("display_name") if last else None),
        "unread": conv.get("unread", {}).get(viewer_id, 0),
        "updated_at": conv.get("updated_at", conv.get("created_at")),
        "created_at": conv.get("created_at"),
        "muted": viewer_id in conv.get("muted", []),
        "pinned": viewer_id in conv.get("pinned", []),
        "archived": viewer_id in conv.get("archived", []),
        "disappearing": conv.get("disappearing") or 0,
    }
    if is_group and group:
        summary["group"] = serialize_group(group, viewer_id, by_id, conv)
    return summary


def ensure_conversation(user_a: str, user_b: str) -> dict:
    existing = conversation_for_pair(user_a, user_b)
    if existing:
        return existing
    conv = {
        "id": new_id("conv"),
        "type": "direct",
        "participants": [user_a, user_b],
        "created_at": now_iso(),
        "updated_at": now_iso(),
        "unread": {user_a: 0, user_b: 0},
        "read_at": {},
        "muted": [],
        "pinned": [],
        "archived": [],
        "cleared": {},
        "disappearing": 0,
    }
    with conversations_store.transaction() as conversations:
        conversations.append(conv)
    return conv


def _touch_conversation(conversations: list[dict], conversation_id: str, **changes) -> dict | None:
    for conv in conversations:
        if conv["id"] == conversation_id:
            conv.update(changes)
            conv["updated_at"] = changes.get("updated_at", now_iso())
            return conv
    return None


def send_message_core(sender_id: str, payload: dict) -> tuple[dict | None, dict | None, str | None]:
    """Persist a message. Returns (message, conversation, error)."""
    conversation_id = clean_text(payload.get("conversation_id"), 64)
    conv = find_conversation(conversation_id)
    if not is_participant(conv, sender_id):
        return None, None, "Conversation not found"

    is_group = conv.get("type") == "group"
    others = [p for p in conv["participants"] if p != sender_id]
    if not is_group and others and is_blocked_between(sender_id, others[0]):
        return None, None, "This conversation is unavailable."

    group = group_by_conversation(conversation_id) if is_group else None
    if group and not payload.get("_system"):
        role = group_role(group, sender_id)
        if role is None:
            return None, None, "You are not a member of this group"
        muted_until = group_muted_until(group, sender_id)
        if muted_until:
            return None, None, "You are muted in this group"
        if role == "member" and group.get("read_only"):
            return None, None, "This group is read-only right now"
        if role == "member" and group.get("announcement_mode"):
            return None, None, "Only admins can post while announcement mode is on"
        if not group_can(group, sender_id, "send_messages"):
            return None, None, "Only admins can send messages in this group"
        slow = int(group.get("slow_mode") or 0)
        if slow > 0 and role == "member":
            last = max(
                (
                    parse_iso(m.get("created_at"))
                    for m in messages_store.read()
                    if m.get("conversation_id") == conversation_id and m.get("sender_id") == sender_id
                ),
                default=None,
            )
            if last:
                elapsed = (datetime.now(timezone.utc) - last).total_seconds()
                if elapsed < slow:
                    return None, None, f"Slow mode: wait {int(slow - elapsed) + 1}s before sending again"

    msg_type = payload.get("type") or "text"
    if msg_type not in {"text", "image", "video", "audio", "file", "system"}:
        return None, None, "Unsupported message type"
    if msg_type == "system" and not payload.get("_system"):
        return None, None, "Unsupported message type"

    content = clean_text(payload.get("content"), MAX_MESSAGE_CHARS)
    attachment = payload.get("attachment")

    if msg_type == "text" and not content:
        return None, None, "Message is empty"
    if group and "@everyone" in content and not group_can(group, sender_id, "mention_everyone"):
        return None, None, "Only admins can mention everyone"
    if msg_type in {"image", "video", "audio", "file"}:
        if group:
            if not group_can(group, sender_id, "send_attachments"):
                return None, None, "Attachments are limited to admins in this group"
            if msg_type in {"image", "video"} and not group_can(group, sender_id, "send_media"):
                return None, None, "Media is limited to admins in this group"
        if not isinstance(attachment, dict):
            return None, None, "Missing attachment"
        attachment = validate_attachment(attachment, msg_type)
        if not attachment:
            return None, None, "Invalid attachment"
    else:
        attachment = None

    reply_to = payload.get("reply_to")
    if reply_to:
        target = _find_message(clean_text(reply_to, 64))
        if not target or target["conversation_id"] != conversation_id:
            reply_to = None

    client_id = clean_text(payload.get("client_id"), 64) or None
    ttl = int(conv.get("disappearing") or 0)
    expires_at = None
    if ttl > 0 and msg_type != "system":
        expires_at = (datetime.now(timezone.utc) + timedelta(seconds=ttl)).replace(microsecond=0).isoformat().replace("+00:00", "Z")

    with MULTI_STORE_LOCK:
        # Idempotency: a retried send with the same client_id must not duplicate.
        if client_id:
            for existing in messages_store.read():
                if existing.get("client_id") == client_id and existing["sender_id"] == sender_id:
                    return existing, find_conversation(conversation_id), None

        message = {
            "id": new_id("msg"),
            "conversation_id": conversation_id,
            "sender_id": sender_id,
            "content": content,
            "type": msg_type,
            "attachment": attachment,
            "reply_to": reply_to,
            "status": "sent",
            "created_at": now_iso(),
            "deleted_for": [],
            "deleted_for_all": False,
            "reactions": {},
            "read_by": [sender_id],
            "starred_by": [],
            "pinned": bool(payload.get("_pinned")),
            "announcement": bool(payload.get("_announcement")),
            "poll_id": payload.get("_poll_id"),
            "client_id": client_id,
            "expires_at": expires_at,
        }
        with messages_store.transaction() as messages:
            messages.append(message)
        with conversations_store.transaction() as conversations:
            conv = _touch_conversation(conversations, conversation_id)
            if conv is not None:
                unread = conv.setdefault("unread", {})
                for participant in others:
                    unread[participant] = int(unread.get(participant, 0)) + 1
    return message, conv, None


def post_system_message(conversation_id: str, actor_id: str, text: str) -> dict | None:
    message, conv, error = send_message_core(
        actor_id,
        {"conversation_id": conversation_id, "type": "system", "content": text, "_system": True},
    )
    if error or not message:
        return None
    broadcast_message(message, conv)
    return message


def validate_attachment(attachment: dict, msg_type: str) -> dict | None:
    """Accept only files we stored ourselves; never trust client paths."""
    filename = clean_text(attachment.get("filename"), 64)
    if not STORE_NAME_RE.match(filename):
        return None
    path = FILES_DIR / filename
    if not path.is_file():
        return None
    ext = filename.rsplit(".", 1)[-1].lower()
    allowed = {"image": IMAGE_EXT, "video": VIDEO_EXT, "audio": AUDIO_EXT, "file": DOC_EXT}[msg_type]
    if ext not in allowed:
        return None
    mime = attachment.get("mime") or mimetypes.guess_type(filename)[0] or "application/octet-stream"
    meta = {
        "filename": filename,
        "url": f"/uploads/files/{filename}",
        "original_name": clean_text(attachment.get("original_name"), 200) or filename,
        "mime": clean_text(mime, 100),
        "size": int(path.stat().st_size),
        "kind": msg_type,
    }
    if msg_type == "audio":
        with contextlib.suppress(TypeError, ValueError):
            meta["duration"] = max(0.0, float(attachment.get("duration") or 0))
        with contextlib.suppress(TypeError, ValueError):
            meta["waveform"] = [max(0, min(100, int(v))) for v in (attachment.get("waveform") or [])][:64]
    return meta


def message_preview(message: dict) -> str:
    """Short text for notifications: the body, or a label for attachments."""
    kind = message.get("type", "text")
    content = (message.get("content") or "").strip()
    if kind == "text" and content:
        return content[:140]
    labels = {"image": "Photo", "video": "Video", "audio": "Voice message", "file": "File"}
    label = labels.get(kind, "Attachment")
    attachment = message.get("attachment") or {}
    name = attachment.get("original_name") or ""
    return f"{label}: {name}"[:140] if name else label


def notify_new_message(message: dict, conv: dict, group: dict | None) -> None:
    """In-app + push notification for everyone except the sender."""
    if message.get("type") == "system":
        return
    sender = get_user(message["sender_id"]) or {}
    sender_name = sender.get("display_name") or sender.get("username") or "Someone"
    preview = message_preview(message)
    if group:
        title = group.get("name") or "Group"
        body = f"{sender_name}: {preview}"
        kind = "group_message"
    else:
        title = sender_name
        body = preview
        kind = "message"
    data = {"conversation_id": conv["id"], "message_id": message["id"]}
    if group:
        data["group_id"] = group["id"]
    for participant in conv["participants"]:
        if participant == message["sender_id"]:
            continue
        notify(participant, kind, title, body, data)


def broadcast_message(message: dict, conv: dict) -> None:
    by_id = users_by_id()
    grouped = group_messages_by_conversation()
    index = {m["id"]: m for m in messages_store.read()}
    group = group_by_conversation(conv["id"]) if conv.get("type") == "group" else None
    for participant in conv["participants"]:
        socketio.emit(
            "message:new",
            {
                "message": serialize_message(message, participant, by_id, index, group),
                "conversation": conversation_summary(conv, participant, by_id, grouped, index),
            },
            room=f"user:{participant}",
        )
    notify_new_message(message, conv, group)


def mark_delivered(message_ids: list[str], viewer_id: str) -> list[dict]:
    """Called when a recipient's client confirms it received messages."""
    changed = []
    if not message_ids:
        return changed
    with messages_store.transaction() as messages:
        for msg in messages:
            if msg["id"] in message_ids and msg["sender_id"] != viewer_id:
                delivered = msg.setdefault("delivered_to", [])
                if viewer_id not in delivered:
                    delivered.append(viewer_id)
                    changed.append(msg)
                if msg.get("status") == "sent":
                    msg["status"] = "delivered"
    for msg in changed:
        socketio.emit(
            "message:status",
            {"conversation_id": msg["conversation_id"], "message_ids": [msg["id"]], "status": msg.get("status", "delivered")},
            room=f"user:{msg['sender_id']}",
        )
    return changed


# --------------------------------------------------------------------------------------
# Presence
# --------------------------------------------------------------------------------------

_connections: dict[str, set[str]] = defaultdict(set)   # user_id -> socket ids
_sid_user: dict[str, str] = {}                          # socket id -> user_id
_presence_lock = threading.Lock()
_last_touch: dict[str, float] = {}
_user_calls: dict[str, str] = {}                        # user_id -> call id
_active_calls: dict[str, dict] = {}                     # call id -> call record
_calls_lock = threading.RLock()


def broadcast_presence(user_id: str) -> None:
    user = get_user(user_id)
    if not user:
        return
    socketio.emit(
        "presence:update",
        {
            "user_id": user_id,
            "online": is_online(user_id, user),
            "last_seen": user.get("last_seen"),
            "in_call": user_id in _user_calls,
        },
    )


def go_offline(user_id: str) -> None:
    with users_store.transaction() as users:
        for user in users:
            if user["id"] == user_id:
                user["last_seen"] = now_iso()
                # Clearing the heartbeat makes the user read as offline immediately
                # instead of lingering for the whole online window.
                user["last_active_at"] = ""
                break


# --------------------------------------------------------------------------------------
# Auth helpers
# --------------------------------------------------------------------------------------


def make_token(user_id: str) -> str:
    return serializer.dumps({"uid": user_id})


def verify_token(token: str | None) -> str | None:
    if not token:
        return None
    try:
        data = serializer.loads(token, max_age=TOKEN_MAX_AGE)
    except (BadSignature, SignatureExpired):
        return None
    uid = data.get("uid") if isinstance(data, dict) else None
    return uid if uid and get_user(uid) else None


def current_user_id() -> str | None:
    uid = g.get("user_id") if hasattr(g, "get") else None
    if uid:
        return uid
    uid = session.get("user_id")
    if uid and get_user(uid):
        return uid
    header = request.headers.get("Authorization", "")
    if header.lower().startswith("bearer "):
        uid = verify_token(header[7:].strip())
        if uid:
            return uid
    return None


def login_required(view):
    @wraps(view)
    def wrapper(*args, **kwargs):
        uid = current_user_id()
        if not uid:
            if wants_json():
                return fail("Authentication required", 401, "unauthorized")
            return redirect(url_for("login_page", next=request.path))
        g.user_id = uid
        return view(*args, **kwargs)

    return wrapper


class LoginThrottle:
    """Tiny in-memory brute-force guard (per IP + identifier)."""

    WINDOW = 300
    LIMIT = 8

    def __init__(self):
        self._hits: dict[str, list[float]] = defaultdict(list)
        self._lock = threading.Lock()

    def _key(self) -> str:
        return f"{request.remote_addr}|{clean_text(request.form.get('identifier') or (request.get_json(silent=True) or {}).get('identifier'), 80).lower()}"

    def blocked(self) -> bool:
        key = self._key()
        cutoff = time.time() - self.WINDOW
        with self._lock:
            hits = [t for t in self._hits[key] if t > cutoff]
            self._hits[key] = hits
            return len(hits) >= self.LIMIT

    def register_failure(self) -> None:
        key = self._key()
        with self._lock:
            self._hits[key].append(time.time())

    def reset(self) -> None:
        key = self._key()
        with self._lock:
            self._hits.pop(key, None)


throttle = LoginThrottle()

# --------------------------------------------------------------------------------------
# Page routes
# --------------------------------------------------------------------------------------


@app.context_processor
def asset_versions():
    """Append the file mtime to static URLs so updates are never served from cache."""

    def asset(filename: str) -> str:
        path = BASE_DIR / "static" / filename
        try:
            version = int(path.stat().st_mtime)
        except OSError:
            version = 0
        return url_for("static", filename=filename, v=version)

    return {"asset": asset}


@app.after_request
def security_headers(response):
    if request.path.startswith("/api/"):
        response.headers["Cache-Control"] = "no-store"
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
    response.headers.setdefault("Referrer-Policy", "same-origin")
    response.headers.setdefault("Permissions-Policy", "microphone=(self), camera=(self)")
    return response


@app.route("/")
def index():
    if current_user_id():
        return redirect(url_for("chat_page"))
    return redirect(url_for("login_page" if has_users() else "register_page"))


@app.route("/login")
def login_page():
    if current_user_id():
        return redirect(url_for("chat_page"))
    if not has_users():
        return redirect(url_for("register_page"))
    return render_template("auth.html", mode="login")


@app.route("/register")
def register_page():
    if current_user_id():
        return redirect(url_for("chat_page"))
    if has_users() and not request.args.get("force"):
        # A normal visitor on a live install belongs on the login screen.
        return redirect(url_for("login_page"))
    return render_template("auth.html", mode="register")


@app.route("/chat")
@login_required
def chat_page():
    user = get_user(g.user_id)
    ice_servers = [{"urls": os.environ.get("STUN_URL", "stun:stun.l.google.com:19302")}]
    turn_url = os.environ.get("TURN_URL")
    if turn_url:
        ice_servers.append(
            {
                "urls": turn_url,
                "username": os.environ.get("TURN_USERNAME", ""),
                "credential": os.environ.get("TURN_CREDENTIAL", ""),
            }
        )
    contacts = [
        public_user(get_user(uid), viewer_id=user["id"])
        for uid in sorted(contact_ids(user["id"]))
        if get_user(uid)
    ]
    bootstrap = {
        "user": public_user(user, private=True),
        "token": make_token(user["id"]),
        "contacts": [c for c in contacts if c],
        "config": {
            "max_upload_mb": MAX_UPLOAD_BYTES // (1024 * 1024),
            "max_message_chars": MAX_MESSAGE_CHARS,
            "ice_servers": ice_servers,
            "page_size": PAGE_SIZE,
            "reactions": list(REACTIONS),
            "status_ttl_hours": STATUS_TTL_SECONDS // 3600,
            "group_max_members": GROUP_MAX_MEMBERS,
            "invite_token": clean_text(request.args.get("invite"), 64) or None,
        },
    }
    return render_template("chat.html", bootstrap=bootstrap)


@app.route("/join/<token>")
def join_page(token):
    """Invite links land here; the app joins the group once signed in."""
    if not session.get("user_id"):
        return redirect(url_for("login_page", next="/join/" + clean_text(token, 64)))
    return redirect(url_for("chat_page", invite=clean_text(token, 64)))


@app.route("/uploads/<path:filename>")
@login_required
def uploaded_file(filename):
    root = UPLOAD_DIR.resolve()
    target = (UPLOAD_DIR / filename).resolve()
    if not str(target).startswith(str(root)) or not target.is_file():
        abort(404)
    response = send_from_directory(UPLOAD_DIR, filename, conditional=True)
    response.headers["Cache-Control"] = "private, max-age=86400"
    return response


# --------------------------------------------------------------------------------------
# Auth API
# --------------------------------------------------------------------------------------


def validate_registration(data: dict) -> tuple[dict, dict]:
    errors: dict[str, str] = {}
    username = clean_text(data.get("username"), 24)
    display_name = clean_text(data.get("display_name"), 40)
    email = clean_text(data.get("email"), 120).lower()
    password = data.get("password") or ""
    confirm = data.get("confirm_password") or ""

    if not username:
        errors["username"] = "Choose a username."
    elif not USERNAME_RE.match(username):
        errors["username"] = "3–24 characters: letters, numbers, dots or underscores."
    elif any(u["username"].lower() == username.lower() for u in all_users()):
        errors["username"] = "That username is already taken."

    if not display_name:
        errors["display_name"] = "Add the name your contacts will see."
    elif len(display_name) < 2:
        errors["display_name"] = "Display name is too short."

    if not email:
        errors["email"] = "An email address is required."
    elif not EMAIL_RE.match(email):
        errors["email"] = "That email address does not look right."
    elif any(u["email"].lower() == email for u in all_users()):
        errors["email"] = "An account already uses that email."

    if len(password) < 8:
        errors["password"] = "Use at least 8 characters."
    elif password != confirm:
        errors["confirm_password"] = "Passwords do not match."

    return {
        "username": username,
        "display_name": display_name,
        "email": email,
        "password": password,
    }, errors


@app.route("/api/auth/register", methods=["POST"])
def api_register():
    data = request.form.to_dict() if request.form else (request.get_json(silent=True) or {})
    values, errors = validate_registration(data)
    if errors:
        return fail("Please fix the highlighted fields.", 422, "validation_failed", errors)

    avatar_name = None
    upload = request.files.get("avatar")
    if upload and upload.filename:
        avatar_name = store_avatar(upload)
        if not avatar_name:
            return fail("Profile pictures must be JPG, PNG, WEBP or GIF under 4 MB.", 422, "invalid_avatar")

    first_account = not all_users()
    owner_name = (os.environ.get("BREADGRAM_OWNER") or "").strip().lower()
    role = "owner" if first_account or (owner_name and owner_name == values["username"].lower()) else "user"
    user = {
        "id": new_id("usr"),
        "role": role,
        "suspended": False,
        "suspended_reason": "",
        "followers": [],
        "following": [],
        "username": values["username"],
        "display_name": values["display_name"],
        "email": values["email"],
        "password_hash": generate_password_hash(values["password"]),
        "bio": "",
        "avatar": avatar_name,
        "created_at": now_iso(),
        "last_seen": now_iso(),
        "last_active_at": now_iso(),
        "notifications": {"desktop": True, "sound": True},
        "theme": "light",
    }
    with users_store.transaction() as users:
        users.append(user)

    session.clear()
    session.permanent = True
    session["user_id"] = user["id"]
    return ok({"user": public_user(user, private=True), "token": make_token(user["id"])}, 201)


@app.route("/api/auth/login", methods=["POST"])
def api_login():
    if throttle.blocked():
        return fail("Too many attempts. Please wait a few minutes.", 429, "rate_limited")

    data = request.form.to_dict() if request.form else (request.get_json(silent=True) or {})
    identifier = clean_text(data.get("identifier"), 120)
    password = data.get("password") or ""
    remember = bool(data.get("remember"))

    user = find_user_by_login(identifier)
    if not user or not check_password_hash(user["password_hash"], password):
        throttle.register_failure()
        return fail("Incorrect username or password.", 401, "invalid_credentials")

    if user.get("suspended"):
        return fail(
            "This account is suspended." + (f" Reason: {user.get('suspended_reason')}" if user.get("suspended_reason") else ""),
            403,
            "suspended",
        )

    throttle.reset()
    session.clear()
    session.permanent = remember
    session["user_id"] = user["id"]
    with users_store.transaction() as users:
        for record in users:
            if record["id"] == user["id"]:
                record["last_active_at"] = now_iso()
                record["last_seen"] = now_iso()
                break
    touch_activity(user["id"], force=True)
    return ok({"user": public_user(get_user(user["id"]), private=True), "token": make_token(user["id"])})


@app.route("/api/auth/logout", methods=["POST"])
def api_logout():
    uid = current_user_id()
    session.clear()
    if uid:
        with _presence_lock:
            sids = list(_connections.get(uid, set()))
        for sid in sids:
            socketio.emit("session:end", {}, room=sid)
        go_offline(uid)
        broadcast_presence(uid)
    return ok({"logged_out": True})


@app.route("/api/auth/me")
@login_required
def api_me():
    return ok({"user": public_user(get_user(g.user_id), private=True)})


# --------------------------------------------------------------------------------------
# Users API
# --------------------------------------------------------------------------------------


@app.route("/api/users/search")
@login_required
def api_search_users():
    query = clean_text(request.args.get("q"), 60).lower()
    me = g.user_id
    results = []
    for user in all_users():
        if user["id"] == me:
            continue
        haystack = f"{user['username']} {user.get('display_name', '')}".lower()
        if query and query not in haystack:
            continue
        results.append(public_user(user))
    results.sort(key=lambda u: (not u["online"], u["display_name"].lower()))
    return ok({"users": results[:30]})


@app.route("/api/users/<user_id>")
@login_required
def api_user_detail(user_id):
    user = get_user(user_id)
    if not user:
        return fail("User not found", 404, "not_found")
    conv = conversation_for_pair(g.user_id, user_id)
    shared_media, shared_docs = [], []
    if conv:
        by_id = users_by_id()
        for msg in group_messages_by_conversation().get(conv["id"], []):
            if g.user_id in (msg.get("deleted_for") or []) or msg.get("deleted_for_all"):
                continue
            if msg.get("type") in {"image", "video"} and msg.get("attachment"):
                shared_media.append(serialize_message(msg, g.user_id, by_id))
            elif msg.get("type") == "file" and msg.get("attachment"):
                shared_docs.append(serialize_message(msg, g.user_id, by_id))
    shared_groups = []
    for record in conversations_store.read():
        if record.get("type") != "group":
            continue
        if g.user_id in record["participants"] and user_id in record["participants"]:
            group = group_by_conversation(record["id"])
            if group:
                shared_groups.append({
                    "id": group["id"],
                    "conversation_id": record["id"],
                    "name": group["name"],
                    "avatar_url": group_avatar_url(group),
                    "member_count": len(record["participants"]),
                })
    return ok(
        {
            "user": public_user(user, viewer_id=g.user_id),
            "conversation_id": conv["id"] if conv else None,
            "shared_media": list(reversed(shared_media))[:24],
            "shared_documents": list(reversed(shared_docs))[:24],
            "shared_groups": shared_groups,
            "contact": user_id in contact_ids(g.user_id),
            "blocked": user_id in blocked_ids(g.user_id),
            "blocked_by_them": user_id in blocker_ids(g.user_id),
        }
    )


@app.route("/api/users/profile", methods=["PATCH", "POST"])
@login_required
def api_update_profile():
    data = request.get_json(silent=True) or request.form.to_dict()
    errors: dict[str, str] = {}
    updates: dict[str, str] = {}

    if "display_name" in data:
        display_name = clean_text(data.get("display_name"), 40)
        if len(display_name) < 2:
            errors["display_name"] = "Display name is too short."
        else:
            updates["display_name"] = display_name

    if "bio" in data:
        updates["bio"] = clean_text(data.get("bio"), 160)

    if "username" in data:
        username = clean_text(data.get("username"), 24)
        if not USERNAME_RE.match(username):
            errors["username"] = "3–24 characters: letters, numbers, dots or underscores."
        elif any(u["username"].lower() == username.lower() and u["id"] != g.user_id for u in all_users()):
            errors["username"] = "That username is already taken."
        else:
            updates["username"] = username

    if "email" in data:
        email = clean_text(data.get("email"), 120).lower()
        if not EMAIL_RE.match(email):
            errors["email"] = "That email address does not look right."
        elif any(u["email"].lower() == email and u["id"] != g.user_id for u in all_users()):
            errors["email"] = "An account already uses that email."
        else:
            updates["email"] = email

    if "theme" in data:
        updates["theme"] = "dark" if data.get("theme") == "dark" else "light"

    if "notifications" in data and isinstance(data["notifications"], dict):
        updates["notifications"] = {
            "desktop": bool(data["notifications"].get("desktop", True)),
            "sound": bool(data["notifications"].get("sound", True)),
        }

    if errors:
        return fail("Please fix the highlighted fields.", 422, "validation_failed", errors)

    with users_store.transaction() as users:
        for user in users:
            if user["id"] == g.user_id:
                user.update(updates)
                updated = user
                break
        else:
            return fail("User not found", 404, "not_found")

    profile = public_user(updated, private=True)
    socketio.emit("profile:update", {"user": public_user(updated)})
    return ok({"user": profile})


@app.route("/api/users/profile/avatar", methods=["POST"])
@login_required
def api_update_avatar():
    upload = request.files.get("avatar")
    if not upload or not upload.filename:
        return fail("Choose an image first.", 422, "no_file")
    avatar_name = store_avatar(upload)
    if not avatar_name:
        return fail("Profile pictures must be JPG, PNG, WEBP or GIF under 4 MB.", 422, "invalid_avatar")
    old_name = None
    with users_store.transaction() as users:
        for user in users:
            if user["id"] == g.user_id:
                old_name = user.get("avatar")
                user["avatar"] = avatar_name
                updated = user
                break
        else:
            return fail("User not found", 404, "not_found")
    if old_name:
        with contextlib.suppress(OSError):
            (PROFILE_DIR / old_name).unlink()
    profile = public_user(updated, private=True)
    socketio.emit("profile:update", {"user": public_user(updated)})
    return ok({"user": profile})


@app.route("/api/users/password", methods=["POST"])
@login_required
def api_change_password():
    data = request.get_json(silent=True) or {}
    current = data.get("current_password") or ""
    new = data.get("new_password") or ""
    user = get_user(g.user_id)
    if not check_password_hash(user["password_hash"], current):
        return fail("Current password is incorrect.", 422, "invalid_password", {"current_password": "Incorrect password."})
    if len(new) < 8:
        return fail("Choose a password with at least 8 characters.", 422, "weak_password", {"new_password": "Too short."})
    with users_store.transaction() as users:
        for record in users:
            if record["id"] == g.user_id:
                record["password_hash"] = generate_password_hash(new)
                break
    return ok({"updated": True})


@app.route("/api/presence", methods=["POST"])
@login_required
def api_presence_ping():
    touch_activity(g.user_id, force=True)
    broadcast_presence(g.user_id)
    return ok({"ok": True})


# --------------------------------------------------------------------------------------
# Conversations & messages API
# --------------------------------------------------------------------------------------


@app.route("/api/conversations")
@login_required
def api_conversations():
    by_id = users_by_id()
    grouped = group_messages_by_conversation()
    items = [
        conversation_summary(conv, g.user_id, by_id, grouped)
        for conv in conversations_store.read()
        if g.user_id in conv["participants"]
    ]
    items.sort(key=lambda c: c.get("updated_at") or "", reverse=True)
    return ok({"conversations": items})


@app.route("/api/conversations", methods=["POST"])
@login_required
def api_create_conversation():
    data = request.get_json(silent=True) or {}
    peer_id = clean_text(data.get("user_id"), 64)
    if not peer_id or peer_id == g.user_id:
        return fail("Pick someone to chat with.", 422, "invalid_peer")
    if not get_user(peer_id):
        return fail("User not found", 404, "not_found")
    if is_blocked_between(g.user_id, peer_id):
        return fail("This person is not available to message.", 403, "blocked")

    conv = ensure_conversation(g.user_id, peer_id)
    by_id = users_by_id()
    grouped = group_messages_by_conversation()
    for participant in conv["participants"]:
        socketio.emit(
            "conversation:update",
            {"conversation": conversation_summary(conv, participant, by_id, grouped)},
            room=f"user:{participant}",
        )
    return ok({"conversation": conversation_summary(conv, g.user_id, by_id, grouped)})


@app.route("/api/conversations/<conversation_id>/mute", methods=["POST"])
@login_required
def api_mute_conversation(conversation_id):
    conv = find_conversation(conversation_id)
    if not is_participant(conv, g.user_id):
        return fail("Conversation not found", 404, "not_found")
    with conversations_store.transaction() as conversations:
        for record in conversations:
            if record["id"] == conversation_id:
                muted = record.setdefault("muted", [])
                if g.user_id in muted:
                    muted.remove(g.user_id)
                else:
                    muted.append(g.user_id)
                conv = record
                break
    by_id = users_by_id()
    summary = conversation_summary(conv, g.user_id, by_id, group_messages_by_conversation())
    socketio.emit("conversation:update", {"conversation": summary}, room=f"user:{g.user_id}")
    return ok({"conversation": summary})


@app.route("/api/messages")
@login_required
def api_messages():
    conversation_id = clean_text(request.args.get("conversation_id"), 64)
    conv = find_conversation(conversation_id)
    if not is_participant(conv, g.user_id):
        return fail("Conversation not found", 404, "not_found")

    limit = min(int(request.args.get("limit", PAGE_SIZE) or PAGE_SIZE), 100)
    before = parse_iso(request.args.get("before"))
    after = parse_iso(request.args.get("after"))

    by_id = users_by_id()
    history = [
        m
        for m in group_messages_by_conversation().get(conversation_id, [])
        if g.user_id not in (m.get("deleted_for") or [])
    ]
    if after:
        history = [m for m in history if (parse_iso(m["created_at"]) or after) > after]
        history = history[:limit]
    elif before:
        history = [m for m in history if (parse_iso(m["created_at"]) or before) < before][-limit:]
    else:
        history = history[-limit:]

    index = message_index()
    return ok(
        {
            "messages": [serialize_message(m, g.user_id, by_id, index) for m in history],
            "has_more": len(history) == limit and not after,
        }
    )


@app.route("/api/messages/send", methods=["POST"])
@login_required
def api_send_message():
    payload = request.get_json(silent=True) or {}
    message, conv, error = send_message_core(g.user_id, payload)
    if error:
        return fail(error, 422, "invalid_message")
    broadcast_message(message, conv)
    by_id = users_by_id()
    return ok(
        {
            "message": serialize_message(message, g.user_id, by_id),
            "conversation": conversation_summary(conv, g.user_id, by_id, group_messages_by_conversation()),
        },
        201,
    )


@app.route("/api/messages/read", methods=["POST"])
@login_required
def api_mark_read():
    data = request.get_json(silent=True) or {}
    conversation_id = clean_text(data.get("conversation_id"), 64)
    conv = find_conversation(conversation_id)
    if not is_participant(conv, g.user_id):
        return fail("Conversation not found", 404, "not_found")

    peer_id = next((p for p in conv["participants"] if p != g.user_id), None)
    read_ids = []
    with MULTI_STORE_LOCK:
        with conversations_store.transaction() as conversations:
            for record in conversations:
                if record["id"] == conversation_id:
                    record.setdefault("unread", {})[g.user_id] = 0
                    record.setdefault("read_at", {})[g.user_id] = now_iso()
                    break
        with messages_store.transaction() as messages:
            for msg in messages:
                if (
                    msg["conversation_id"] == conversation_id
                    and msg["sender_id"] != g.user_id
                    and msg.get("status") != "read"
                ):
                    msg["status"] = "read"
                    read_ids.append(msg["id"])

    if read_ids and peer_id:
        socketio.emit(
            "message:status",
            {"conversation_id": conversation_id, "message_ids": read_ids, "status": "read"},
            room=f"user:{peer_id}",
        )
    if peer_id:
        socketio.emit(
            "read:receipt",
            {"conversation_id": conversation_id, "user_id": g.user_id, "read_at": now_iso()},
            room=f"user:{peer_id}",
        )
    return ok({"read": read_ids})


@app.route("/api/messages/<message_id>", methods=["DELETE"])
@login_required
def api_delete_message(message_id):
    scope = request.args.get("scope", "me")
    conv_id = None
    with messages_store.transaction() as messages:
        target = next((m for m in messages if m["id"] == message_id), None)
        if not target:
            return fail("Message not found", 404, "not_found")
        conv = find_conversation(target["conversation_id"])
        if not is_participant(conv, g.user_id):
            return fail("Message not found", 404, "not_found")
        conv_id = target["conversation_id"]

        if scope == "all":
            if target["sender_id"] != g.user_id:
                return fail("You can only delete your own messages for everyone.", 403, "forbidden")
            target["deleted_for_all"] = True
            target["content"] = ""
            target["attachment"] = None
        else:
            hidden = target.setdefault("deleted_for", [])
            if g.user_id not in hidden:
                hidden.append(g.user_id)

    if scope == "all" and conv:
        for participant in conv["participants"]:
            socketio.emit(
                "message:deleted",
                {"message_id": message_id, "conversation_id": conv_id, "scope": "all"},
                room=f"user:{participant}",
            )
    # "delete for me" is local: the caller removes it from its own view.
    return ok({"deleted": True, "scope": scope})


@app.route("/api/messages/delete", methods=["POST"])
@login_required
def api_bulk_delete():
    data = request.get_json(silent=True) or {}
    ids = [clean_text(i, 64) for i in (data.get("ids") or [])][:200]
    if not ids:
        return fail("No messages selected", 422, "empty")
    deleted = []
    with messages_store.transaction() as messages:
        for msg in messages:
            if msg["id"] in ids:
                conv = find_conversation(msg["conversation_id"])
                if not is_participant(conv, g.user_id):
                    continue
                hidden = msg.setdefault("deleted_for", [])
                if g.user_id not in hidden:
                    hidden.append(g.user_id)
                    deleted.append(msg["id"])
    return ok({"deleted": deleted})


@app.route("/api/upload", methods=["POST"])
@login_required
def api_upload():
    upload = request.files.get("file")
    if not upload or not upload.filename:
        return fail("No file was selected.", 422, "no_file")
    stored = store_chat_file(upload)
    if not stored:
        return fail(
            "That file type is not supported, or the file is too large.",
            422,
            "invalid_file",
        )
    return ok({"attachment": stored}, 201)


# --------------------------------------------------------------------------------------
# Calls API
# --------------------------------------------------------------------------------------


@app.route("/api/calls", methods=["GET"])
@login_required
def api_calls():
    by_id = users_by_id()
    cleared = parse_iso((settings_store.read().get("calls_cleared") or {}).get(g.user_id))
    history = []
    for record in calls_store.read():
        involved = (
            g.user_id in (record.get("caller_id"), record.get("callee_id"))
            or g.user_id in (record.get("participants") or [])
        )
        if not involved:
            continue
        if cleared and (parse_iso(record.get("started_at")) or cleared) <= cleared:
            continue
        history.append(record)
    history.sort(key=lambda r: r.get("started_at") or "", reverse=True)
    return ok({"calls": [serialize_call(r, g.user_id, by_id) for r in history[:60]]})


@app.route("/api/calls", methods=["POST"])
@login_required
def api_log_call():
    data = request.get_json(silent=True) or {}
    peer_id = clean_text(data.get("peer_id"), 64)
    if not peer_id or not get_user(peer_id):
        return fail("Unknown peer", 422, "invalid_peer")
    record = {
        "id": new_id("call"),
        "caller_id": g.user_id,
        "callee_id": peer_id,
        "kind": "video" if data.get("kind") == "video" else "audio",
        "status": clean_text(data.get("status"), 20) or "ended",
        "duration": max(0, int(data.get("duration") or 0)),
        "started_at": now_iso(),
    }
    with calls_store.transaction() as calls:
        calls.append(record)
    return ok({"call": record}, 201)


# --------------------------------------------------------------------------------------
# Link previews
# --------------------------------------------------------------------------------------

_PREVIEW_TTL = 60 * 60 * 24 * 7


def _is_public_host(host: str) -> bool:
    try:
        infos = socket.getaddrinfo(host, None)
    except (socket.gaierror, UnicodeError, OSError):
        return False
    for info in infos:
        address = info[4][0]
        try:
            ip = ipaddress.ip_address(address)
        except ValueError:
            return False
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast:
            return False
    return True


def fetch_link_preview(url: str) -> dict | None:
    """Best-effort OpenGraph scrape. Returns None on any failure (offline hosts,
    blocked outbound traffic, non-HTML responses) so the UI can fall back to a link."""
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        return None
    if not _is_public_host(parsed.hostname):
        return None
    try:
        import requests
    except ImportError:  # pragma: no cover
        return None
    try:
        response = requests.get(
            url,
            timeout=4,
            allow_redirects=True,
            stream=True,
            headers={"User-Agent": "Mozilla/5.0 (compatible; BreadgramLinkPreview/1.0)"},
        )
        if response.status_code >= 400:
            return None
        content_type = response.headers.get("Content-Type", "")
        if "html" not in content_type.lower():
            return None
        body = response.raw.read(262144, decode_content=True) or b""
        html = body.decode("utf-8", errors="ignore")
    except Exception:  # noqa: BLE001 - previews must never break messaging
        return None

    def meta(prop: str) -> str | None:
        patterns = [
            rf'<meta[^>]+(?:property|name)=["\']{re.escape(prop)}["\'][^>]+content=["\']([^"\']+)["\']',
            rf'<meta[^>]+content=["\']([^"\']+)["\'][^>]+(?:property|name)=["\']{re.escape(prop)}["\']',
        ]
        for pattern in patterns:
            match = re.search(pattern, html, re.IGNORECASE)
            if match:
                return match.group(1).strip()
        return None

    title = meta("og:title") or meta("twitter:title")
    if not title:
        match = re.search(r"<title[^>]*>(.*?)</title>", html, re.IGNORECASE | re.DOTALL)
        title = match.group(1).strip() if match else None
    description = meta("og:description") or meta("description") or meta("twitter:description")
    image = meta("og:image") or meta("twitter:image")
    if image and image.startswith("/"):
        image = f"{parsed.scheme}://{parsed.netloc}{image}"

    if not title and not description:
        return None
    return {
        "url": url,
        "title": html_lib.unescape(title or parsed.hostname)[:200],
        "description": html_lib.unescape(description or "")[:300],
        "image": image if image and image.startswith("http") else None,
        "site": parsed.hostname,
    }


@app.route("/api/link-preview")
@login_required
def api_link_preview():
    url = clean_text(request.args.get("url"), 500)
    if not url:
        return fail("Missing url", 422, "invalid_url")

    settings = settings_store.read()
    cache = settings.setdefault("link_previews", {})
    cached = cache.get(url)
    if cached and time.time() - cached.get("fetched_at", 0) < _PREVIEW_TTL:
        return ok({"preview": cached.get("data")})

    preview = fetch_link_preview(url)
    if preview:
        cache[url] = {"fetched_at": time.time(), "data": preview}
        if len(cache) > 300:  # keep the cache bounded
            for key in sorted(cache, key=lambda k: cache[k].get("fetched_at", 0))[: len(cache) - 300]:
                cache.pop(key, None)
        with settings_store.transaction() as settings:
            settings.setdefault("link_previews", {})[url] = cache[url]
    return ok({"preview": preview})


# --------------------------------------------------------------------------------------
# File handling
# --------------------------------------------------------------------------------------


def _save_upload(upload, target_dir: Path, allowed: set[str], max_bytes: int) -> str | None:
    filename = upload.filename or ""
    if "." not in filename:
        return None
    ext = filename.rsplit(".", 1)[-1].lower()
    if ext not in allowed:
        return None
    data = upload.read()
    if not data or len(data) > max_bytes:
        return None
    stored_name = f"{uuid.uuid4().hex}.{ext}"
    target = target_dir / stored_name
    with open(target, "wb") as fh:
        fh.write(data)
    return stored_name


def store_avatar(upload) -> str | None:
    return _save_upload(upload, PROFILE_DIR, IMAGE_EXT, MAX_AVATAR_BYTES)


def store_chat_file(upload) -> dict | None:
    filename = upload.filename or ""
    if "." not in filename:
        return None
    ext = filename.rsplit(".", 1)[-1].lower()
    if ext not in ALLOWED_EXT:
        return None
    data = upload.read()
    if not data or len(data) > MAX_UPLOAD_BYTES:
        return None
    stored_name = f"{uuid.uuid4().hex}.{ext}"
    with open(FILES_DIR / stored_name, "wb") as fh:
        fh.write(data)

    declared = (upload.mimetype or "").lower()
    if declared.startswith("image/"):
        kind = "image"
    elif declared.startswith("video/"):
        kind = "video"
    elif declared.startswith("audio/"):
        kind = "audio"
    elif ext in IMAGE_EXT:
        kind = "image"
    elif ext in VIDEO_EXT:
        kind = "video"
    elif ext in AUDIO_EXT:
        kind = "audio"
    else:
        kind = "file"
    return {
        "filename": stored_name,
        "url": f"/uploads/files/{stored_name}",
        "original_name": os.path.basename(filename)[:200],
        "mime": mimetypes.guess_type(filename)[0] or "application/octet-stream",
        "size": len(data),
        "kind": kind,
    }


# --------------------------------------------------------------------------------------
# Socket.IO — real-time layer
# --------------------------------------------------------------------------------------


def _socket_user(auth) -> str | None:
    token = None
    if isinstance(auth, dict):
        token = auth.get("token")
    uid = verify_token(token)
    if uid:
        return uid
    uid = session.get("user_id")
    return uid if uid and get_user(uid) else None


@socketio.on("connect")
def on_connect(auth=None):
    user_id = _socket_user(auth)
    if not user_id:
        return False  # reject unauthenticated handshakes

    sid = request.sid
    with _presence_lock:
        _connections[user_id].add(sid)
        _sid_user[sid] = user_id
        first = len(_connections[user_id]) == 1

    from flask_socketio import join_room

    join_room(f"user:{user_id}")
    touch_activity(user_id, force=True)

    by_id = users_by_id()
    grouped = group_messages_by_conversation()
    conversations = [
        conversation_summary(conv, user_id, by_id, grouped)
        for conv in conversations_store.read()
        if user_id in conv["participants"]
    ]
    conversations.sort(key=lambda c: c.get("updated_at") or "", reverse=True)

    emit(
        "ready",
        {
            "user": public_user(get_user(user_id)),
            "conversations": conversations,
            "online_users": [uid for uid in by_id if is_online(uid, by_id[uid])],
        },
    )
    # A call may have been placed while this user had no tab open. Tell the
    # freshly connected client about it so the ring screen can appear.
    with _calls_lock:
        pending_id = _user_calls.get(user_id)
        pending = _active_calls.get(pending_id) if pending_id else None
        if pending and pending["callee_id"] == user_id:
            expires = parse_iso(pending.get("ring_expires_at"))
            if expires and expires <= datetime.now(timezone.utc):
                _active_calls.pop(pending["id"], None)
                _user_calls.pop(pending["caller_id"], None)
                _user_calls.pop(pending["callee_id"], None)
                pending = None
    if pending:
        emit(
            "call:incoming",
            {
                "call_id": pending["id"],
                "from_user": public_user(get_user(pending["caller_id"])),
                "kind": pending["kind"],
                "conversation_id": pending["conversation_id"],
            },
        )
    if first:
        broadcast_presence(user_id)


@socketio.on("disconnect")
def on_disconnect(reason=None):
    sid = request.sid
    user_id = None
    last = False
    with _presence_lock:
        user_id = _sid_user.pop(sid, None)
        if user_id:
            _connections[user_id].discard(sid)
            last = not _connections[user_id]
            if last:
                _connections.pop(user_id, None)
    if not user_id:
        return

    # A dropped connection should not leave the peer staring at a dead call.
    with _calls_lock:
        call_id = _user_calls.get(user_id)
        call = _active_calls.pop(call_id, None) if call_id else None
        if call:
            _user_calls.pop(call["caller_id"], None)
            _user_calls.pop(call["callee_id"], None)
    if call:
        peer = _call_peer(call, user_id)
        socketio.emit("call:ended", {"call_id": call["id"], "reason": "disconnected", "by": user_id}, room=f"user:{peer}")
        broadcast_presence(peer)

    if last:
        with _group_calls_lock:
            gcall_id = _user_group_call.get(user_id)
            gcall = _group_calls.get(gcall_id) if gcall_id else None
            if gcall and user_id in gcall["participants"]:
                gcall["participants"].pop(user_id, None)
                _user_group_call.pop(user_id, None)
                remaining = list(gcall["participants"])
        if gcall:
            for uid in remaining:
                socketio.emit("groupcall:peer-left", {"call_id": gcall_id, "user_id": user_id}, room=f"user:{uid}")
            if remaining:
                _broadcast_group_call(gcall)
            else:
                _close_group_call(gcall_id, "ended")
        go_offline(user_id)
        broadcast_presence(user_id)


@socketio.on("presence:ping")
def on_presence_ping(_data=None):
    user_id = _sid_user.get(request.sid)
    if user_id:
        touch_activity(user_id)
        broadcast_presence(user_id)


@socketio.on("typing:start")
def on_typing_start(data):
    user_id = _sid_user.get(request.sid)
    conv = find_conversation((data or {}).get("conversation_id"))
    if not user_id or not is_participant(conv, user_id):
        return
    user = get_user(user_id) or {}
    payload = {
        "conversation_id": conv["id"],
        "user_id": user_id,
        "display_name": user.get("display_name") or user.get("username"),
        "typing": True,
    }
    for participant in conv["participants"]:
        if participant != user_id:
            socketio.emit("typing", payload, room=f"user:{participant}")


@socketio.on("typing:stop")
def on_typing_stop(data):
    user_id = _sid_user.get(request.sid)
    conv = find_conversation((data or {}).get("conversation_id"))
    if not user_id or not is_participant(conv, user_id):
        return
    user = get_user(user_id) or {}
    payload = {
        "conversation_id": conv["id"],
        "user_id": user_id,
        "display_name": user.get("display_name") or user.get("username"),
        "typing": False,
    }
    for participant in conv["participants"]:
        if participant != user_id:
            socketio.emit("typing", payload, room=f"user:{participant}")


@socketio.on("message:send")
def on_message_send(data):
    user_id = _sid_user.get(request.sid)
    if not user_id:
        return
    message, conv, error = send_message_core(user_id, data or {})
    if error:
        emit("message:error", {"error": error, "client_id": (data or {}).get("client_id")})
        return
    broadcast_message(message, conv)


@socketio.on("message:delivered")
def on_message_delivered(data):
    user_id = _sid_user.get(request.sid)
    if not user_id:
        return
    ids = [clean_text(i, 64) for i in ((data or {}).get("message_ids") or [])][:200]
    mark_delivered(ids, user_id)


@socketio.on("conversation:read")
def on_conversation_read(data):
    user_id = _sid_user.get(request.sid)
    if not user_id:
        return
    conversation_id = clean_text((data or {}).get("conversation_id"), 64)
    conv = find_conversation(conversation_id)
    if not is_participant(conv, user_id):
        return

    reader = get_user(user_id) or {}
    send_receipts = bool(privacy_settings(reader).get("read_receipts", True))
    is_group = conv.get("type") == "group"
    by_sender: dict[str, list[str]] = defaultdict(list)

    with MULTI_STORE_LOCK:
        with conversations_store.transaction() as conversations:
            for record in conversations:
                if record["id"] == conversation_id:
                    record.setdefault("unread", {})[user_id] = 0
                    record.setdefault("read_at", {})[user_id] = now_iso()
                    break
        with messages_store.transaction() as messages:
            for msg in messages:
                if msg["conversation_id"] != conversation_id or msg["sender_id"] == user_id:
                    continue
                if message_expired(msg) or msg.get("deleted_for_all"):
                    continue
                readers = msg.setdefault("read_by", [])
                if user_id in readers:
                    continue
                readers.append(user_id)
                if not is_group:
                    msg["status"] = "read"
                by_sender[msg["sender_id"]].append(msg["id"])

    if send_receipts:
        for sender_id, ids in by_sender.items():
            socketio.emit(
                "read:receipt",
                {
                    "conversation_id": conversation_id,
                    "user_id": user_id,
                    "display_name": reader.get("display_name") or reader.get("username"),
                    "message_ids": ids,
                    "group": is_group,
                    "read_at": now_iso(),
                },
                room=f"user:{sender_id}",
            )
            if not is_group:
                socketio.emit(
                    "message:status",
                    {"conversation_id": conversation_id, "message_ids": ids, "status": "read"},
                    room=f"user:{sender_id}",
                )


# --------------------------------------------------------------------------------------
# Socket.IO — WebRTC signalling (server relays SDP/ICE, never media)
# --------------------------------------------------------------------------------------


def _call_peer(call: dict, user_id: str) -> str:
    return call["callee_id"] if call["caller_id"] == user_id else call["caller_id"]


@socketio.on("call:invite")
def on_call_invite(data):
    user_id = _sid_user.get(request.sid)
    if not user_id:
        return
    data = data or {}
    peer_id = clean_text(data.get("to"), 64)
    kind = "video" if data.get("kind") == "video" else "audio"
    conv = find_conversation(clean_text(data.get("conversation_id"), 64))

    if not peer_id or not get_user(peer_id) or not is_participant(conv, user_id) or peer_id not in conv["participants"]:
        emit("call:failed", {"reason": "invalid"})
        return
    if is_blocked_between(user_id, peer_id):
        emit("call:failed", {"reason": "unavailable"})
        return

    with _calls_lock:
        if user_id in _user_calls or peer_id in _user_calls:
            emit("call:busy", {"reason": "busy"})
            return
        call_id = new_id("call")
        _active_calls[call_id] = {
            "id": call_id,
            "caller_id": user_id,
            "callee_id": peer_id,
            "conversation_id": conv["id"],
            "kind": kind,
            "state": "ringing",
            "started_at": now_iso(),
            "ring_expires_at": (
                datetime.now(timezone.utc) + timedelta(seconds=CALL_RING_SECONDS)
            ).replace(microsecond=0).isoformat().replace("+00:00", "Z"),
        }
        _user_calls[user_id] = call_id
        _user_calls[peer_id] = call_id

    caller = public_user(get_user(user_id)) or {}
    callee_online = bool(_connections.get(peer_id))
    if callee_online:
        socketio.emit(
            "call:incoming",
            {
                "call_id": call_id,
                "from_user": caller,
                "kind": kind,
                "conversation_id": conv["id"],
                "ring_expires_at": _active_calls[call_id]["ring_expires_at"],
                "ring_seconds": CALL_RING_SECONDS,
            },
            room=f"user:{peer_id}",
        )
    else:
        # Nobody has a tab open: ring the device through Web Push instead of
        # failing the call, so the callee can still answer from the notification.
        ring_payload = {
            "title": f"{caller.get('display_name') or 'Someone'} is calling you",
            "body": "Incoming video call" if kind == "video" else "Incoming voice call",
            "url": f"/chat?call={call_id}&c={conv['id']}",
            "icon": "/static/images/breadgram-icon.png",
            "badge": "/static/images/breadgram-badge.png",
            "tag": f"call-{call_id}",
            "kind": "call",
            "call_id": call_id,
            "conversation_id": conv["id"],
            "requireInteraction": True,
            "renotify": True,
            "silent": False,
            "vibrate": [200, 100, 200, 100, 200],
            "actions": [{"action": "open", "title": "Open BreadGram"}],
            "timestamp": int(time.time() * 1000),
        }
        try:
            push_service.notify_async([peer_id], ring_payload, "call")
        except Exception:
            log.exception("incoming call push failed for %s", peer_id)
    emit("call:ringing", {"call_id": call_id, "ring_expires_at": _active_calls[call_id]["ring_expires_at"]})
    broadcast_presence(user_id)
    broadcast_presence(peer_id)


@socketio.on("call:accept")
def on_call_accept(data):
    user_id = _sid_user.get(request.sid)
    call = _active_calls.get(clean_text((data or {}).get("call_id"), 64))
    if not user_id or not call or call["callee_id"] != user_id:
        return
    call["state"] = "connecting"
    socketio.emit("call:accepted", {"call_id": call["id"]}, room=f"user:{call['caller_id']}")


@socketio.on("call:reject")
def on_call_reject(data):
    user_id = _sid_user.get(request.sid)
    call_id = clean_text((data or {}).get("call_id"), 64)
    with _calls_lock:
        call = _active_calls.get(call_id)
        if not user_id or not call or user_id not in (call["caller_id"], call["callee_id"]):
            return
        _active_calls.pop(call_id, None)
        _user_calls.pop(call["caller_id"], None)
        _user_calls.pop(call["callee_id"], None)
    socketio.emit(
        "call:rejected",
        {"call_id": call_id, "reason": "declined", "by": user_id},
        room=f"user:{_call_peer(call, user_id)}",
    )
    broadcast_presence(call["caller_id"])
    broadcast_presence(call["callee_id"])


@socketio.on("call:end")
def on_call_end(data):
    user_id = _sid_user.get(request.sid)
    call_id = clean_text((data or {}).get("call_id"), 64)
    duration = int((data or {}).get("duration") or 0)
    with _calls_lock:
        call = _active_calls.pop(call_id, None)
        if not user_id or not call or user_id not in (call["caller_id"], call["callee_id"]):
            return
        _user_calls.pop(call["caller_id"], None)
        _user_calls.pop(call["callee_id"], None)
    socketio.emit(
        "call:ended",
        {"call_id": call_id, "reason": "ended", "by": user_id},
        room=f"user:{_call_peer(call, user_id)}",
    )
    answered = bool(duration) or call["state"] in {"connecting", "active"}
    if answered:
        with calls_store.transaction() as calls:
            calls.append(
                {
                    "id": call_id,
                    "caller_id": call["caller_id"],
                    "callee_id": call["callee_id"],
                    "kind": call["kind"],
                    "status": "answered" if duration else "missed",
                    "duration": max(0, duration),
                    "started_at": call["started_at"],
                }
            )
    if not answered and user_id == call["caller_id"]:
        caller = get_user(call["caller_id"]) or {}
        notify(
            call["callee_id"],
            "missed_call",
            f"Missed {call['kind']} call",
            f"{caller.get('display_name') or 'Someone'} called you.",
            {"call_id": call_id, "conversation_id": call["conversation_id"], "kind": call["kind"]},
        )
    broadcast_presence(call["caller_id"])
    broadcast_presence(call["callee_id"])


@socketio.on("call:signal")
def on_call_signal(data):
    """Relay SDP offers/answers and ICE candidates to the other participant."""
    user_id = _sid_user.get(request.sid)
    data = data or {}
    call = _active_calls.get(clean_text(data.get("call_id"), 64))
    if not user_id or not call or user_id not in (call["caller_id"], call["callee_id"]):
        return
    if data.get("type") == "answer":
        call["state"] = "active"
    socketio.emit(
        "call:signal",
        {"call_id": call["id"], "from": user_id, "payload": data.get("payload")},
        room=f"user:{_call_peer(call, user_id)}",
    )


@socketio.on_error_default
def on_socket_error(exc):  # pragma: no cover - defensive
    log.exception("Socket handler error: %s", exc)


# --------------------------------------------------------------------------------------
# Notifications
# --------------------------------------------------------------------------------------

NOTIFICATION_KINDS = {
    "message", "group_message", "call", "missed_call", "group_call",
    "status_reply", "status_reaction", "group_member", "group_admin",
    "follow", "system",
}


def push_target_for(kind: str, data: dict) -> str:
    data = data or {}
    if kind in {"message", "group_message"} and data.get("conversation_id"):
        return f"/chat?c={data['conversation_id']}"
    if kind in {"blog_comment", "blog_like"} and data.get("blog_id"):
        return f"/blogs/{data['blog_id']}"
    if kind in {"post_comment", "post_like"} and data.get("post_id"):
        return f"/universe?post={data['post_id']}"
    if kind == "status_reply":
        return "/chat"
    if data.get("group_id"):
        return "/chat"
    if data.get("announcement_id"):
        return "/universe"
    return "/notifications"


def push_payload_for(record: dict) -> dict:
    kind = record.get("kind") or "system"
    data = record.get("data") or {}
    return {
        "title": record.get("title") or "BreadGram",
        "body": record.get("body") or "",
        "url": push_target_for(kind, data),
        "icon": "/static/images/breadgram-icon.png",
        "badge": "/static/images/breadgram-badge.png",
        "tag": f"breadgram-{kind}-{record.get('id', '')}",
        "kind": kind,
        "data": data,
        "timestamp": int(time.time() * 1000),
    }


def notify(user_id: str, kind: str, title: str, body: str = "", data: dict | None = None) -> dict:
    record = {
        "id": new_id("ntf"),
        "user_id": user_id,
        "kind": kind if kind in NOTIFICATION_KINDS else "system",
        "title": title,
        "body": body[:240],
        "data": data or {},
        "created_at": now_iso(),
        "read": False,
    }
    with notifications_store.transaction() as items:
        items.append(record)
        mine = [i for i in items if i["user_id"] == user_id]
        if len(mine) > 200:
            keep = {i["id"] for i in mine[-200:]}
            items[:] = [i for i in items if i["user_id"] != user_id or i["id"] in keep]
    socketio.emit("notification", record, room=f"user:{user_id}")
    try:
        push_service.notify_async([user_id], push_payload_for(record), record["kind"])
    except Exception:  # push must never break the request that produced the event
        log.exception("push dispatch failed for %s", record["id"])
    return record


def serialize_notification(record: dict) -> dict:
    return dict(record)


@app.route("/api/notifications")
@login_required
def api_notifications():
    items = [n for n in notifications_store.read() if n["user_id"] == g.user_id]
    items.sort(key=lambda n: n["created_at"], reverse=True)
    unread = sum(1 for n in items if not n.get("read"))
    return ok({"notifications": [serialize_notification(n) for n in items[:60]], "unread": unread})


@app.route("/api/notifications/read", methods=["POST"])
@login_required
def api_notifications_read():
    ids = {clean_text(i, 64) for i in ((request.get_json(silent=True) or {}).get("ids") or [])}
    with notifications_store.transaction() as items:
        for item in items:
            if item["user_id"] == g.user_id and (not ids or item["id"] in ids):
                item["read"] = True
    return ok({"cleared": True})


# --------------------------------------------------------------------------------------
# Web Push: VAPID key, subscriptions, preferences, test and admin broadcast
# --------------------------------------------------------------------------------------


@app.route("/vapid-public-key")
def vapid_public_key():
    key = push_service.get_public_key()
    if not key:
        return fail("Push notifications are not configured on this server", 503, "push_unavailable")
    return ok({"public_key": key})


@app.route("/sw.js")
def service_worker():
    response = send_from_directory(app.static_folder, "sw.js", mimetype="application/javascript")
    response.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
    response.headers["Service-Worker-Allowed"] = "/"
    return response


@app.route("/api/push/subscribe", methods=["POST"])
@login_required
def api_push_subscribe():
    if not push_service.keys_configured():
        return fail("Push notifications are not configured on this server", 503, "push_unavailable")
    data = request.get_json(silent=True) or {}
    subscription = data.get("subscription") if isinstance(data.get("subscription"), dict) else data
    try:
        row = push_service.save_subscription(
            g.user_id,
            subscription,
            user_agent=request.headers.get("User-Agent", ""),
            label=clean_text(data.get("label"), 60),
        )
    except ValueError as exc:
        return fail(str(exc), 422, "invalid_subscription")
    return ok({"subscribed": True, "subscription_id": row["id"], "devices": push_service.subscription_count(g.user_id)})


@app.route("/api/push/unsubscribe", methods=["POST"])
@login_required
def api_push_unsubscribe():
    endpoint = clean_text((request.get_json(silent=True) or {}).get("endpoint"), 2000)
    if not endpoint:
        return fail("Missing subscription endpoint", 422, "invalid_endpoint")
    removed = push_service.remove_subscription(g.user_id, endpoint)
    return ok({"removed": removed, "devices": push_service.subscription_count(g.user_id)})


@app.route("/api/push/status")
@login_required
def api_push_status():
    prefs = push_service.get_preferences(g.user_id)
    return ok({
        "configured": push_service.keys_configured(),
        "devices": push_service.subscription_count(g.user_id),
        "preferences": prefs,
        "vapid_public_key": push_service.get_public_key(),
    })


@app.route("/api/push/preferences", methods=["GET", "POST"])
@login_required
def api_push_preferences():
    if request.method == "GET":
        return ok({"preferences": push_service.get_preferences(g.user_id)})
    data = request.get_json(silent=True) or {}
    prefs = push_service.set_preferences(g.user_id, data)
    return ok({"preferences": push_service.get_preferences(g.user_id), "saved": True})


@app.route("/api/push/test", methods=["POST"])
@login_required
def api_push_test():
    if not push_service.keys_configured():
        return fail("Push notifications are not configured on this server", 503, "push_unavailable")
    if not push_service.get_active_subscriptions(g.user_id):
        return fail("This account has no push subscription yet", 422, "no_subscription")
    if not push_service.get_preferences(g.user_id)["enabled"]:
        return fail("Push is turned off for this account", 409, "push_disabled")
    payload = {
        "title": "BreadGram test notification",
        "body": "Push is working. Close the tab and you will still receive updates.",
        "url": "/chat",
        "icon": "/static/images/breadgram-icon.png",
        "badge": "/static/images/breadgram-badge.png",
        "tag": "breadgram-test",
        "timestamp": int(time.time() * 1000),
    }
    result = push_service.send_push_to_user(g.user_id, payload)
    return ok({"delivered": result["sent"], "failed": result["failed"], "results": result["results"]})


@app.route("/api/push/send", methods=["POST"])
@login_required
def api_push_send():
    """Administrator-only manual send or broadcast."""
    me = get_user(g.user_id) or {}
    if not me.get("is_platform_admin"):
        return fail("Administrators only", 403, "forbidden")
    data = request.get_json(silent=True) or {}
    title = clean_text(data.get("title"), 120)
    body = clean_text(data.get("body"), 240)
    if not title:
        return fail("A title is required", 422, "invalid_title")
    payload = {
        "title": title,
        "body": body,
        "url": clean_text(data.get("url"), 300) or "/notifications",
        "icon": "/static/images/breadgram-icon.png",
        "badge": "/static/images/breadgram-badge.png",
        "tag": "breadgram-announcement",
        "timestamp": int(time.time() * 1000),
    }
    target = clean_text(data.get("user_id"), 64)
    if target:
        if not get_user(target):
            return fail("Unknown recipient", 404, "not_found")
        recipients = [target]
    elif data.get("broadcast"):
        if not data.get("confirm"):
            return fail("Broadcast needs confirm: true", 422, "confirmation_required")
        recipients = [u["id"] for u in all_users() if not u.get("suspended")]
    else:
        return fail("Choose a recipient or set broadcast", 422, "invalid_target")
    result = push_service.send_push_to_many(recipients, payload)
    with admin_logs_store.transaction() as logs:
        logs.append({
            "id": new_id("log"),
            "actor_id": g.user_id,
            "action": "push_broadcast" if not target else "push_send",
            "target": target or f"{len(recipients)} users",
            "detail": title,
            "created_at": now_iso(),
        })
    return ok({"recipients": len(recipients), "sent": result["sent"], "failed": result["failed"]})


# --------------------------------------------------------------------------------------
# Message actions: react, edit, forward, pin, star, search
# --------------------------------------------------------------------------------------


def _message_for(user_id: str, message_id: str) -> tuple[dict | None, dict | None, str | None]:
    msg = _find_message(clean_text(message_id, 64))
    if not msg:
        return None, None, "Message not found"
    conv = find_conversation(msg["conversation_id"])
    if not is_participant(conv, user_id):
        return None, None, "Message not found"
    if message_expired(msg) or msg.get("deleted_for_all"):
        return None, None, "Message is no longer available"
    return msg, conv, None


def _emit_message_update(conv: dict, message: dict) -> None:
    by_id = users_by_id()
    index = {m["id"]: m for m in messages_store.read()}
    group = group_by_conversation(conv["id"]) if conv.get("type") == "group" else None
    for participant in conv["participants"]:
        socketio.emit(
            "message:update",
            {"message": serialize_message(message, participant, by_id, index, group)},
            room=f"user:{participant}",
        )


@app.route("/api/messages/<message_id>/reaction", methods=["POST"])
@login_required
def api_message_reaction(message_id):
    emoji = (request.get_json(silent=True) or {}).get("emoji")
    if emoji not in REACTIONS:
        return fail("Unsupported reaction", 422, "invalid_reaction")
    msg, conv, error = _message_for(g.user_id, message_id)
    if error:
        return fail(error, 404, "not_found")
    with messages_store.transaction() as messages:
        for record in messages:
            if record["id"] == msg["id"]:
                reactions = record.setdefault("reactions", {})
                users = reactions.setdefault(emoji, [])
                if g.user_id in users:
                    users.remove(g.user_id)
                else:
                    users.append(g.user_id)
                if not users:
                    reactions.pop(emoji, None)
                record["reactions"] = {k: v for k, v in reactions.items() if v}
                msg = record
                break
    _emit_message_update(conv, msg)
    return ok({"message_id": msg["id"], "reactions": reaction_summary(msg, g.user_id)})


@app.route("/api/messages/<message_id>", methods=["PATCH"])
@login_required
def api_message_edit(message_id):
    content = clean_text((request.get_json(silent=True) or {}).get("content"), MAX_MESSAGE_CHARS)
    if not content:
        return fail("Message is empty", 422, "empty")
    msg, conv, error = _message_for(g.user_id, message_id)
    if error:
        return fail(error, 404, "not_found")
    if msg["sender_id"] != g.user_id:
        return fail("You can only edit your own messages", 403, "forbidden")
    if msg.get("type") != "text":
        return fail("Only text messages can be edited", 422, "unsupported")
    with messages_store.transaction() as messages:
        for record in messages:
            if record["id"] == msg["id"]:
                record["content"] = content
                record["edited_at"] = now_iso()
                msg = record
                break
    _emit_message_update(conv, msg)
    return ok({"message": serialize_message(msg, g.user_id, users_by_id())})


@app.route("/api/messages/<message_id>/pin", methods=["POST"])
@login_required
def api_message_pin(message_id):
    pinned = bool((request.get_json(silent=True) or {}).get("pinned", True))
    msg, conv, error = _message_for(g.user_id, message_id)
    if error:
        return fail(error, 404, "not_found")
    group = group_by_conversation(conv["id"])
    if group is not None and not group_can(group, g.user_id, "pin_messages"):
        return fail("You cannot pin messages in this group", 403, "forbidden")
    with messages_store.transaction() as messages:
        for record in messages:
            if record["id"] == msg["id"]:
                record["pinned"] = pinned
                record["pinned_at"] = now_iso() if pinned else None
                record["pinned_by"] = g.user_id if pinned else None
                msg = record
                break
    _emit_message_update(conv, msg)
    return ok({"message_id": msg["id"], "pinned": msg["pinned"]})


@app.route("/api/messages/<message_id>/star", methods=["POST"])
@login_required
def api_message_star(message_id):
    starred = bool((request.get_json(silent=True) or {}).get("starred", True))
    msg, conv, error = _message_for(g.user_id, message_id)
    if error:
        return fail(error, 404, "not_found")
    with messages_store.transaction() as messages:
        for record in messages:
            if record["id"] == msg["id"]:
                holders = record.setdefault("starred_by", [])
                if starred and g.user_id not in holders:
                    holders.append(g.user_id)
                elif not starred and g.user_id in holders:
                    holders.remove(g.user_id)
                msg = record
                break
    return ok({"message_id": msg["id"], "starred": g.user_id in msg.get("starred_by", [])})


@app.route("/api/messages/<message_id>/forward", methods=["POST"])
@login_required
def api_message_forward(message_id):
    targets = [clean_text(t, 64) for t in ((request.get_json(silent=True) or {}).get("conversation_ids") or [])][:20]
    msg, _conv, error = _message_for(g.user_id, message_id)
    if error:
        return fail(error, 404, "not_found")
    if msg.get("type") in {"system"}:
        return fail("System messages cannot be forwarded", 422, "unsupported")
    sent = []
    for target_id in targets:
        target = find_conversation(target_id)
        if not is_participant(target, g.user_id):
            continue
        if target.get("type", "direct") == "direct":
            others = [p for p in target["participants"] if p != g.user_id]
            if others and is_blocked_between(g.user_id, others[0]):
                continue
        payload = {
            "conversation_id": target_id,
            "type": msg.get("type", "text"),
            "content": msg.get("content", ""),
            "attachment": msg.get("attachment"),
            "client_id": uuid.uuid4().hex,
        }
        new_msg, conv, err = send_message_core(g.user_id, payload)
        if err or not new_msg:
            continue
        with messages_store.transaction() as messages:
            for record in messages:
                if record["id"] == new_msg["id"]:
                    record["forwarded_from"] = {
                        "message_id": msg["id"],
                        "user_id": msg["sender_id"],
                        "name": (users_by_id().get(msg["sender_id"]) or {}).get("display_name", "Unknown"),
                    }
                    new_msg = record
                    break
        broadcast_message(new_msg, conv)
        sent.append(target_id)
    if not sent:
        return fail("Nothing was forwarded", 422, "no_targets")
    return ok({"forwarded_to": sent})


@app.route("/api/messages/search")
@login_required
def api_message_search():
    query = clean_text(request.args.get("q"), 120).lower()
    conversation_id = clean_text(request.args.get("conversation_id"), 64)
    sender = clean_text(request.args.get("sender_id"), 64)
    mtype = clean_text(request.args.get("type"), 20)
    limit = min(100, max(1, int(request.args.get("limit", 40) or 40)))

    conversations = {
        c["id"]: c for c in conversations_store.read() if g.user_id in c["participants"]
    }
    by_id = users_by_id()
    results = []
    for msg in messages_store.read():
        conv = conversations.get(msg["conversation_id"])
        if not conv or message_expired(msg) or msg.get("deleted_for_all"):
            continue
        if g.user_id in (msg.get("deleted_for") or []):
            continue
        if conversation_id and msg["conversation_id"] != conversation_id:
            continue
        if sender and msg["sender_id"] != sender:
            continue
        if mtype and msg.get("type") != mtype:
            continue
        if query:
            hay = f"{msg.get('content') or ''} {(msg.get('attachment') or {}).get('original_name', '')}".lower()
            if query not in hay:
                continue
        group = group_by_conversation(conv["id"])
        item = serialize_message(msg, g.user_id, by_id, None, group)
        item["conversation_title"] = (
            group["name"] if group else ((by_id.get(next((p for p in conv["participants"] if p != g.user_id), "")) or {}).get("display_name") or "Chat")
        )
        results.append(item)
    results.sort(key=lambda m: m["created_at"], reverse=True)
    return ok({"results": results[:limit], "total": len(results)})


@app.route("/api/conversations/<conversation_id>/pins")
@login_required
def api_conversation_pins(conversation_id):
    conv = find_conversation(conversation_id)
    if not is_participant(conv, g.user_id):
        return fail("Conversation not found", 404, "not_found")
    by_id = users_by_id()
    group = group_by_conversation(conv["id"])
    pinned = [
        serialize_message(m, g.user_id, by_id, None, group)
        for m in messages_store.read()
        if m["conversation_id"] == conv["id"] and m.get("pinned") and not m.get("deleted_for_all") and not message_expired(m)
    ]
    pinned.sort(key=lambda m: m.get("pinned_at") or "", reverse=True)
    return ok({"pinned": pinned})


# --------------------------------------------------------------------------------------
# Conversation management: pin / archive / mute / clear / delete / disappearing
# --------------------------------------------------------------------------------------


@app.route("/api/conversations/<conversation_id>/flags", methods=["POST"])
@login_required
def api_conversation_flags(conversation_id):
    data = request.get_json(silent=True) or {}
    conv = find_conversation(conversation_id)
    if not is_participant(conv, g.user_id):
        return fail("Conversation not found", 404, "not_found")
    updates = {}
    for flag in ("pinned", "archived", "muted"):
        if flag in data:
            updates[flag] = bool(data[flag])
    with conversations_store.transaction() as conversations:
        for record in conversations:
            if record["id"] == conversation_id:
                for flag, value in updates.items():
                    members = set(record.get(flag) or [])
                    if value:
                        members.add(g.user_id)
                    else:
                        members.discard(g.user_id)
                    record[flag] = sorted(members)
                conv = record
                break
    return ok({"conversation": conversation_summary(
        conv, g.user_id, users_by_id(), group_messages_by_conversation(),
        {m["id"]: m for m in messages_store.read()},
    )})


@app.route("/api/conversations/<conversation_id>", methods=["DELETE"])
@login_required
def api_conversation_delete(conversation_id):
    scope = request.args.get("scope", "me")
    conv = find_conversation(conversation_id)
    if not is_participant(conv, g.user_id):
        return fail("Conversation not found", 404, "not_found")
    if conv.get("type") == "group":
        return fail("Use the group endpoints to leave a group", 422, "use_group_api")
    if scope == "all":
        with conversations_store.transaction() as conversations:
            conversations[:] = [c for c in conversations if c["id"] != conversation_id]
        with messages_store.transaction() as messages:
            messages[:] = [m for m in messages if m["conversation_id"] != conversation_id]
        return ok({"deleted": True})
    with conversations_store.transaction() as conversations:
        for record in conversations:
            if record["id"] == conversation_id:
                record["cleared"] = {g.user_id: now_iso()}
                record["unread"] = {**record.get("unread", {}), g.user_id: 0}
                break
    return ok({"cleared": True})


@app.route("/api/conversations/<conversation_id>/disappearing", methods=["POST"])
@login_required
def api_conversation_disappearing(conversation_id):
    seconds = int((request.get_json(silent=True) or {}).get("seconds") or 0)
    if seconds not in {0, 86400, 604800, 2592000}:
        return fail("Unsupported duration", 422, "invalid")
    conv = find_conversation(conversation_id)
    if not is_participant(conv, g.user_id):
        return fail("Conversation not found", 404, "not_found")
    with conversations_store.transaction() as conversations:
        for record in conversations:
            if record["id"] == conversation_id:
                record["disappearing"] = seconds
                break
    return ok({"disappearing": seconds})


# --------------------------------------------------------------------------------------
# Media gallery
# --------------------------------------------------------------------------------------


@app.route("/api/conversations/<conversation_id>/media")
@login_required
def api_conversation_media(conversation_id):
    conv = find_conversation(conversation_id)
    if not is_participant(conv, g.user_id):
        return fail("Conversation not found", 404, "not_found")
    by_id = users_by_id()
    group = group_by_conversation(conv["id"])
    buckets = {"images": [], "videos": [], "audio": [], "documents": [], "links": []}
    for msg in messages_store.read():
        if msg["conversation_id"] != conv["id"] or msg.get("deleted_for_all") or message_expired(msg):
            continue
        if g.user_id in (msg.get("deleted_for") or []):
            continue
        item = serialize_message(msg, g.user_id, by_id, None, group)
        mtype = msg.get("type")
        if mtype == "image":
            buckets["images"].append(item)
        elif mtype == "video":
            buckets["videos"].append(item)
        elif mtype == "audio":
            buckets["audio"].append(item)
        elif mtype == "file":
            buckets["documents"].append(item)
        elif mtype == "text" and URL_RE.search(msg.get("content") or ""):
            buckets["links"].append(item)
    for key in buckets:
        buckets[key].sort(key=lambda m: m["created_at"], reverse=True)
    counts = {key: len(value) for key, value in buckets.items()}
    return ok({"media": buckets, "counts": counts})


# --------------------------------------------------------------------------------------
# Groups
# --------------------------------------------------------------------------------------


def _group_payload(group_id: str, viewer_id: str) -> dict | None:
    group = find_group(group_id)
    conv = find_conversation(group["conversation_id"]) if group else None
    if not group or not conv or viewer_id not in conv["participants"]:
        return None
    return serialize_group(group, viewer_id, users_by_id(), conv)


def _broadcast_group(conv: dict, group: dict) -> None:
    by_id = users_by_id()
    index = {m["id"]: m for m in messages_store.read()}
    grouped = group_messages_by_conversation()
    for participant in conv["participants"]:
        socketio.emit(
            "group:update",
            {
                "group": serialize_group(group, participant, by_id, conv),
                "conversation": conversation_summary(conv, participant, by_id, grouped, index),
            },
            room=f"user:{participant}",
        )


@app.route("/api/groups", methods=["POST"])
@login_required
def api_create_group():
    me = get_user(g.user_id) or {}
    data = request.get_json(silent=True) or {}
    name = clean_text(data.get("name"), 60)
    description = clean_text(data.get("description"), 300)
    member_ids = [clean_text(m, 64) for m in (data.get("member_ids") or [])]
    if not name:
        return fail("Group name is required", 422, "invalid_name")
    members = [g.user_id]
    for uid in member_ids:
        if uid not in members and get_user(uid) and len(members) < GROUP_MAX_MEMBERS:
            members.append(uid)

    conversation_id = new_id("conv")
    group_id = new_id("grp")
    now = now_iso()
    conv = {
        "id": conversation_id,
        "type": "group",
        "participants": members,
        "created_at": now,
        "updated_at": now,
        "unread": {uid: 0 for uid in members},
        "read_at": {},
        "muted": [],
        "pinned": [],
        "archived": [],
        "cleared": {},
        "disappearing": 0,
    }
    group = {
        "id": group_id,
        "conversation_id": conversation_id,
        "name": name,
        "description": description,
        "avatar": None,
        "creator_id": g.user_id,
        "owner_id": g.user_id,
        "admins": [g.user_id],
        "roles": {g.user_id: "owner", **{uid: "member" for uid in members[1:]}},
        "permissions": dict(GROUP_PERMISSION_DEFAULTS),
        "slow_mode": 0,
        "read_only": False,
        "announcement_mode": False,
        "require_approval": False,
        "welcome": "",
        "rules": "",
        "muted": {},
        "join_requests": [],
        "activity": [],
        "pinned_ids": [],
        "invite": {"token": uuid.uuid4().hex, "expires_at": None, "revoked": False},
        "join_token": None,
        "created_at": now,
        "updated_at": now,
        "deleted": False,
    }
    group["join_token"] = group["invite"]["token"]
    with MULTI_STORE_LOCK:
        with groups_store.transaction() as groups:
            groups.append(group)
        with conversations_store.transaction() as conversations:
            conversations.append(conv)

    post_system_message(conversation_id, g.user_id, f"{me['display_name']} created the group")
    for uid in members[1:]:
        notify(uid, "group_member", f"Added to {name}", f"{me['display_name']} added you to a group.", {"group_id": group_id})

    by_id = users_by_id()
    grouped = group_messages_by_conversation()
    for uid in members:
        socketio.emit(
            "conversation:new",
            {"conversation": conversation_summary(conv, uid, by_id, grouped)},
            room=f"user:{uid}",
        )
    return ok({"group": _group_payload(group_id, g.user_id)}, 201)


@app.route("/api/groups/<group_id>")
@login_required
def api_group_detail(group_id):
    payload = _group_payload(group_id, g.user_id)
    if not payload:
        return fail("Group not found", 404, "not_found")
    return ok({"group": payload})


@app.route("/api/groups/<group_id>", methods=["PATCH"])
@login_required
def api_group_update(group_id):
    me = get_user(g.user_id) or {}
    group = find_group(group_id)
    if not group:
        return fail("Group not found", 404, "not_found")
    if not is_group_admin(group, g.user_id):
        return fail("Only admins can change group settings", 403, "forbidden")
    data = request.get_json(silent=True) or {}
    if any(key in data for key in ("name", "description")) and not group_can(group, g.user_id, "edit_info"):
        return fail("Only admins can edit group information", 403, "forbidden")

    changes = {}
    if "name" in data:
        name = clean_text(data.get("name"), 60)
        if not name:
            return fail("Group name is required", 422, "invalid_name")
        changes["name"] = name
    if "description" in data:
        changes["description"] = clean_text(data.get("description"), 300)
    if "rules" in data:
        changes["rules"] = clean_text(data.get("rules"), 2000)
    if "welcome" in data:
        changes["welcome"] = clean_text(data.get("welcome"), 500)
    if "slow_mode" in data:
        try:
            changes["slow_mode"] = max(0, min(3600, int(data.get("slow_mode") or 0)))
        except (TypeError, ValueError):
            return fail("Slow mode must be a number of seconds", 422, "invalid_slow_mode")
    for flag in ("read_only", "announcement_mode", "require_approval"):
        if flag in data:
            changes[flag] = bool(data.get(flag))
    if "permissions" in data:
        incoming = data.get("permissions") or {}
        if not isinstance(incoming, dict):
            return fail("Invalid permissions", 422, "invalid_permissions")
        perms = dict(group_permissions(group))
        for key, allowed in GROUP_PERMISSION_CHOICES.items():
            value = incoming.get(key)
            if value in allowed:
                perms[key] = value
        changes["permissions"] = perms

    if not changes:
        return fail("Nothing to update", 422, "no_change")

    with groups_store.transaction() as groups:
        for record in groups:
            if record["id"] == group_id:
                record.update(changes)
                record["updated_at"] = now_iso()
                group = record
                break
    conv = find_conversation(group["conversation_id"])
    _broadcast_group(conv, group)
    if "name" in changes:
        post_system_message(conv["id"], g.user_id, f"{me['display_name']} renamed the group to {changes['name']}")
    if any(key in changes for key in ("permissions", "slow_mode", "read_only", "announcement_mode", "require_approval")):
        post_system_message(conv["id"], g.user_id, f"{me['display_name']} updated the group settings")
    log_group_activity(group_id, g.user_id, "settings", ", ".join(sorted(changes)))
    return ok({"group": _group_payload(group_id, g.user_id)})


@app.route("/api/groups/<group_id>/avatar", methods=["POST"])
@login_required
def api_group_avatar(group_id):
    group = find_group(group_id)
    if not group:
        return fail("Group not found", 404, "not_found")
    if not group_can(group, g.user_id, "edit_info"):
        return fail("Only admins can change the group photo", 403, "forbidden")
    upload = request.files.get("avatar")
    if not upload:
        return fail("No image uploaded", 422, "missing_file")
    stored = _save_upload(upload, GROUP_AVATAR_DIR, IMAGE_EXT, MAX_AVATAR_BYTES)
    if not stored:
        return fail("Unsupported image", 422, "invalid_file")
    with groups_store.transaction() as groups:
        for record in groups:
            if record["id"] == group_id:
                record["avatar"] = stored
                group = record
                break
    _broadcast_group(find_conversation(group["conversation_id"]), group)
    return ok({"group": _group_payload(group_id, g.user_id)})


@app.route("/api/groups/<group_id>/members", methods=["POST"])
@login_required
def api_group_add_members(group_id):
    me = get_user(g.user_id) or {}
    group = find_group(group_id)
    if not group:
        return fail("Group not found", 404, "not_found")
    if not group_can(group, g.user_id, "add_members"):
        return fail("Only admins can add members", 403, "forbidden")
    conv = find_conversation(group["conversation_id"])
    wanted = [clean_text(u, 64) for u in ((request.get_json(silent=True) or {}).get("user_ids") or [])]
    added = []
    with conversations_store.transaction() as conversations:
        for record in conversations:
            if record["id"] == conv["id"]:
                for uid in wanted:
                    if not get_user(uid) or uid in record["participants"]:
                        continue
                    if len(record["participants"]) >= GROUP_MAX_MEMBERS:
                        break
                    record["participants"].append(uid)
                    record.setdefault("unread", {})[uid] = 0
                    added.append(uid)
                if added:
                    roles = dict(record.get("roles") or {})
                    for uid in added:
                        roles[uid] = "member"
                    record["roles"] = roles
                conv = record
                break
    if not added:
        return fail("No members were added", 422, "no_change")
    names = ", ".join((get_user(u) or {}).get("display_name", u) for u in added)
    post_system_message(conv["id"], g.user_id, f"{me['display_name']} added {names}")
    log_group_activity(group_id, g.user_id, "member_add", names)
    for uid in added:
        notify(uid, "group_member", f"Added to {group['name']}", f"{me['display_name']} added you.", {"group_id": group_id})
        socketio.emit("conversation:new", {"conversation": conversation_summary(
            conv, uid, users_by_id(), group_messages_by_conversation(),
        )}, room=f"user:{uid}")
    _broadcast_group(conv, group)
    return ok({"group": _group_payload(group_id, g.user_id)})


@app.route("/api/groups/<group_id>/members/<member_id>", methods=["DELETE"])
@login_required
def api_group_remove_member(group_id, member_id):
    me = get_user(g.user_id) or {}
    group = find_group(group_id)
    if not group:
        return fail("Group not found", 404, "not_found")
    conv = find_conversation(group["conversation_id"])
    if not is_participant(conv, g.user_id):
        return fail("Group not found", 404, "not_found")
    if member_id != g.user_id and not is_group_admin(group, g.user_id):
        return fail("Only admins can remove members", 403, "forbidden")
    if member_id == group["creator_id"]:
        return fail("The group creator cannot be removed", 422, "forbidden")
    member = get_user(member_id)
    if not member:
        return fail("Member not found", 404, "not_found")
    with conversations_store.transaction() as conversations:
        for record in conversations:
            if record["id"] == conv["id"]:
                record["participants"] = [p for p in record["participants"] if p != member_id]
                record.get("unread", {}).pop(member_id, None)
                conv = record
                break
    with groups_store.transaction() as groups:
        for record in groups:
            if record["id"] == group_id:
                record["admins"] = [a for a in record.get("admins", []) if a != member_id]
                roles = dict(record.get("roles") or {})
                roles.pop(member_id, None)
                record["roles"] = roles
                group = record
                break
    if member_id == g.user_id:
        post_system_message(conv["id"], g.user_id, f"{member.get('display_name')} left the group")
    else:
        post_system_message(conv["id"], g.user_id, f"{me['display_name']} removed {member.get('display_name')}")
        notify(member_id, "group_member", f"Removed from {group['name']}", f"{me['display_name']} removed you.", {"group_id": group_id})
        socketio.emit("group:removed", {"group_id": group_id, "conversation_id": conv["id"]}, room=f"user:{member_id}")
    _broadcast_group(conv, group)
    return ok({"left": True})


@app.route("/api/groups/<group_id>/admins", methods=["POST"])
@login_required
def api_group_admin_toggle(group_id):
    """Promote/demote members. Admins may toggle moderators, only the owner may mint admins."""
    group = find_group(group_id)
    if not group:
        return fail("Group not found", 404, "not_found")
    role = group_role(group, g.user_id)
    if role not in {"owner", "admin"}:
        return fail("Only admins can manage members' roles", 403, "forbidden")
    data = request.get_json(silent=True) or {}
    user_id = clean_text(data.get("user_id"), 64)
    wanted = clean_text(data.get("role"), 20)
    if wanted not in {"admin", "moderator", "member"}:
        return fail("Unknown role", 422, "invalid_role")
    if wanted == "admin" and role != "owner":
        return fail("Only the group owner can appoint administrators", 403, "forbidden")
    conv = find_conversation(group["conversation_id"])
    if not is_participant(conv, user_id):
        return fail("Member not found", 404, "not_found")
    if user_id == group.get("owner_id") or user_id == group.get("creator_id"):
        return fail("The group owner keeps their role", 422, "forbidden")

    with groups_store.transaction() as groups:
        for record in groups:
            if record["id"] != group_id:
                continue
            roles = group_roles(record)
            roles[user_id] = wanted
            record["roles"] = roles
            record["admins"] = sorted(uid for uid, r in roles.items() if r in {"owner", "admin"})
            group = record
            break
    actor = get_user(g.user_id) or {}
    target = get_user(user_id) or {}
    post_system_message(
        conv["id"],
        g.user_id,
        f"{actor.get('display_name')} made {target.get('display_name')} {wanted if wanted != 'member' else 'a member'}",
    )
    log_group_activity(group_id, g.user_id, "role", f"{target.get('username')} -> {wanted}")
    notify(user_id, "group_member", f"Your role in {group['name']}", f"You are now {wanted}.", {"group_id": group_id})
    _broadcast_group(conv, group)
    return ok({"group": _group_payload(group_id, g.user_id)})


@app.route("/api/groups/<group_id>/leave", methods=["POST"])
@login_required
def api_group_leave(group_id):
    group = find_group(group_id)
    if not group:
        return fail("Group not found", 404, "not_found")
    if group["creator_id"] == g.user_id:
        return fail("Transfer ownership or delete the group instead", 422, "creator_cannot_leave")
    return api_group_remove_member(group_id, g.user_id)


@app.route("/api/groups/<group_id>", methods=["DELETE"])
@login_required
def api_group_delete(group_id):
    group = find_group(group_id)
    if not group:
        return fail("Group not found", 404, "not_found")
    if group["creator_id"] != g.user_id:
        return fail("Only the group creator can delete the group", 403, "forbidden")
    conv = find_conversation(group["conversation_id"])
    with groups_store.transaction() as groups:
        for record in groups:
            if record["id"] == group_id:
                record["deleted"] = True
                break
    with conversations_store.transaction() as conversations:
        conversations[:] = [c for c in conversations if c["id"] != conv["id"]]
    for uid in conv["participants"]:
        socketio.emit("group:deleted", {"group_id": group_id, "conversation_id": conv["id"]}, room=f"user:{uid}")
    return ok({"deleted": True})


@app.route("/api/groups/join/<token>", methods=["POST"])
@login_required
def api_group_join(token):
    me = get_user(g.user_id) or {}
    group = next((x for x in all_groups() if (x.get("invite") or {}).get("token") == token), None)
    if not group:
        return fail("Invite link is not valid", 404, "not_found")
    invite = group.get("invite") or {}
    if invite.get("revoked"):
        return fail("This invite link was revoked", 410, "revoked")
    expires = parse_iso(invite.get("expires_at"))
    if expires and expires < datetime.now(timezone.utc):
        return fail("This invite link has expired", 410, "expired")
    conv = find_conversation(group["conversation_id"])
    if g.user_id in conv["participants"]:
        return ok({"already_member": True, "conversation_id": conv["id"]})
    if len(conv["participants"]) >= GROUP_MAX_MEMBERS:
        return fail("This group is full", 422, "full")
    if group.get("require_approval"):
        with groups_store.transaction() as groups:
            for record in groups:
                if record["id"] != group["id"]:
                    continue
                requests = record.setdefault("join_requests", [])
                if not any(r["user_id"] == g.user_id for r in requests):
                    requests.append({"id": new_id("join"), "user_id": g.user_id, "created_at": now_iso()})
                group = record
                break
        for admin_id in group_admins(group):
            notify(admin_id, "group_member", f"Join request for {group['name']}", f"{me.get('display_name')} wants to join.", {"group_id": group["id"]})
        return ok({"pending": True, "group_id": group["id"]})

    with conversations_store.transaction() as conversations:
        for record in conversations:
            if record["id"] == conv["id"]:
                record["participants"].append(g.user_id)
                record.setdefault("unread", {})[g.user_id] = 0
                conv = record
                break
    with groups_store.transaction() as groups:
        for record in groups:
            if record["id"] == group["id"]:
                roles = group_roles(record)
                roles.setdefault(g.user_id, "member")
                record["roles"] = roles
                group = record
                break
    post_system_message(conv["id"], g.user_id, f"{me['display_name']} joined the group")
    log_group_activity(group["id"], g.user_id, "join")
    _broadcast_group(conv, group)
    return ok({"conversation_id": conv["id"], "group": _group_payload(group["id"], g.user_id)})


# --------------------------------------------------------------------------------------
# Group administration: invites, join requests, mutes, activity, announcements
# --------------------------------------------------------------------------------------


def _invite_payload(group: dict) -> dict:
    invite = group.get("invite") or {}
    return {
        "token": invite.get("token"),
        "url": (
            url_for("join_page", token=invite.get("token"), _external=True)
            if invite.get("token") and not invite.get("revoked")
            else None
        ),
        "expires_at": invite.get("expires_at"),
        "revoked": bool(invite.get("revoked")),
    }


@app.route("/api/groups/<group_id>/invite", methods=["POST", "DELETE"])
@login_required
def api_group_invite(group_id):
    group = find_group(group_id)
    if not group:
        return fail("Group not found", 404, "not_found")
    if not is_group_admin(group, g.user_id):
        return fail("Only admins can manage the invite link", 403, "forbidden")
    data = request.get_json(silent=True) or {}
    with groups_store.transaction() as groups:
        for record in groups:
            if record["id"] != group_id:
                continue
            invite = dict(record.get("invite") or {})
            if request.method == "DELETE":
                invite["revoked"] = True
                detail = "invite revoked"
            else:
                hours = 0
                try:
                    hours = max(0, min(24 * 90, int(data.get("expires_in_hours") or 0)))
                except (TypeError, ValueError):
                    hours = 0
                invite = {
                    "token": uuid.uuid4().hex,
                    "expires_at": (
                        (datetime.now(timezone.utc) + timedelta(hours=hours)).replace(microsecond=0).isoformat().replace("+00:00", "Z")
                        if hours
                        else None
                    ),
                    "revoked": False,
                }
                detail = f"invite created (expires in {hours}h)" if hours else "invite created (no expiry)"
            record["invite"] = invite
            record["join_token"] = invite.get("token")
            group = record
            break
    log_group_activity(group_id, g.user_id, "invite", detail)
    _broadcast_group(find_conversation(group["conversation_id"]), group)
    payload = _invite_payload(group)
    return ok({"invite": payload, "token": payload["token"], "url": payload["url"]})


@app.route("/api/groups/<group_id>/requests")
@login_required
def api_group_requests(group_id):
    payload = _group_payload(group_id, g.user_id)
    if not payload:
        return fail("Group not found", 404, "not_found")
    if not payload["is_admin"]:
        return fail("Only admins can review join requests", 403, "forbidden")
    return ok({"requests": payload["join_requests"]})


@app.route("/api/groups/<group_id>/requests/<request_id>", methods=["POST"])
@login_required
def api_group_request_decide(group_id, request_id):
    group = find_group(group_id)
    if not group:
        return fail("Group not found", 404, "not_found")
    if not is_group_admin(group, g.user_id):
        return fail("Only admins can review join requests", 403, "forbidden")
    action = clean_text((request.get_json(silent=True) or {}).get("action"), 16) or "approve"
    conv = find_conversation(group["conversation_id"])
    request_row = next((r for r in group.get("join_requests") or [] if r["id"] == request_id), None)
    if not request_row:
        return fail("Request not found", 404, "not_found")
    user_id = request_row["user_id"]
    with groups_store.transaction() as groups:
        for record in groups:
            if record["id"] != group_id:
                continue
            record["join_requests"] = [r for r in record.get("join_requests") or [] if r["id"] != request_id]
            if action == "approve":
                roles = group_roles(record)
                roles.setdefault(user_id, "member")
                record["roles"] = roles
            group = record
            break
    if action != "approve":
        notify(user_id, "group_member", f"Request declined for {group['name']}", "An admin declined your request.", {"group_id": group_id})
        log_group_activity(group_id, g.user_id, "request_declined", user_id)
        return ok({"approved": False})

    if len(conv["participants"]) >= GROUP_MAX_MEMBERS:
        return fail("This group is full", 422, "full")
    with conversations_store.transaction() as conversations:
        for record in conversations:
            if record["id"] == conv["id"]:
                if user_id not in record["participants"]:
                    record["participants"].append(user_id)
                record.setdefault("unread", {})[user_id] = 0
                conv = record
                break
    actor = get_user(g.user_id) or {}
    member = get_user(user_id) or {}
    post_system_message(conv["id"], g.user_id, f"{actor.get('display_name')} approved {member.get('display_name')}")
    log_group_activity(group_id, g.user_id, "request_approved", member.get("username", user_id))
    notify(user_id, "group_member", f"Added to {group['name']}", "Your join request was approved.", {"group_id": group_id})
    socketio.emit("conversation:new", {"conversation": conversation_summary(
        conv, user_id, users_by_id(), group_messages_by_conversation(),
    )}, room=f"user:{user_id}")
    _broadcast_group(conv, group)
    return ok({"approved": True})


@app.route("/api/groups/<group_id>/members/<member_id>/mute", methods=["POST"])
@login_required
def api_group_mute(group_id, member_id):
    group = find_group(group_id)
    if not group:
        return fail("Group not found", 404, "not_found")
    actor_role = group_role(group, g.user_id)
    if actor_role not in {"owner", "admin", "moderator"}:
        return fail("Only moderators can mute members", 403, "forbidden")
    target_role = group_role(group, member_id)
    if target_role in {"owner", "admin"} or (target_role == "moderator" and actor_role != "owner"):
        return fail("You cannot mute this member", 403, "forbidden")
    if member_id == g.user_id:
        return fail("You cannot mute yourself", 422, "invalid")
    data = request.get_json(silent=True) or {}
    try:
        minutes = max(0, min(60 * 24 * 7, int(data.get("minutes") or 0)))
    except (TypeError, ValueError):
        minutes = 0
    with groups_store.transaction() as groups:
        for record in groups:
            if record["id"] != group_id:
                continue
            muted = dict(record.get("muted") or {})
            if minutes:
                muted[member_id] = (datetime.now(timezone.utc) + timedelta(minutes=minutes)).replace(microsecond=0).isoformat().replace("+00:00", "Z")
            else:
                muted.pop(member_id, None)
            record["muted"] = muted
            group = record
            break
    conv = find_conversation(group["conversation_id"])
    target = get_user(member_id) or {}
    actor = get_user(g.user_id) or {}
    post_system_message(
        conv["id"],
        g.user_id,
        f"{actor.get('display_name')} {'muted' if minutes else 'unmuted'} {target.get('display_name')}",
    )
    log_group_activity(group_id, g.user_id, "mute" if minutes else "unmute", f"{target.get('username')} {minutes}m")
    _broadcast_group(conv, group)
    return ok({"group": _group_payload(group_id, g.user_id)})


@app.route("/api/groups/<group_id>/activity")
@login_required
def api_group_activity(group_id):
    group = find_group(group_id)
    if not group:
        return fail("Group not found", 404, "not_found")
    if not is_group_admin(group, g.user_id):
        return fail("Only admins can read the activity log", 403, "forbidden")
    by_id = users_by_id()
    rows = []
    for row in reversed(group.get("activity") or []):
        actor = by_id.get(row.get("actor_id")) or {}
        rows.append(
            {
                "id": row["id"],
                "action": row.get("action"),
                "detail": row.get("detail", ""),
                "created_at": row.get("created_at"),
                "actor": {"id": actor.get("id"), "display_name": actor.get("display_name") or actor.get("username") or "Unknown"},
            }
        )
    return ok({"activity": rows[:100]})


@app.route("/api/groups/<group_id>/announcements", methods=["POST"])
@login_required
def api_group_announcement(group_id):
    group = find_group(group_id)
    if not group:
        return fail("Group not found", 404, "not_found")
    if not is_group_admin(group, g.user_id):
        return fail("Only admins can post announcements", 403, "forbidden")
    data = request.get_json(silent=True) or {}
    content = clean_text(data.get("content"), MAX_MESSAGE_CHARS)
    attachment = data.get("attachment")
    msg_type = "text"
    if attachment:
        attachment = validate_attachment(attachment, data.get("type") or "file")
        if not attachment:
            return fail("Invalid attachment", 422, "invalid_attachment")
        msg_type = data.get("type") if data.get("type") in {"image", "video", "audio", "file"} else "file"
    if not content and not attachment:
        return fail("Write something first", 422, "empty")
    message, conv, error = send_message_core(
        g.user_id,
        {
            "conversation_id": group["conversation_id"],
            "type": msg_type,
            "content": content,
            "attachment": attachment,
            "_announcement": True,
            "_pinned": bool(data.get("pinned", True)),
        },
    )
    if error or not message:
        return fail(error or "Could not publish the announcement", 422, "send_failed")
    broadcast_message(message, conv)
    log_group_activity(group_id, g.user_id, "announcement", content[:80])
    return ok({"message": serialize_message(message, g.user_id, users_by_id())}, 201)


@app.route("/api/groups/<group_id>/transfer", methods=["POST"])
@login_required
def api_group_transfer(group_id):
    group = find_group(group_id)
    if not group:
        return fail("Group not found", 404, "not_found")
    if group_role(group, g.user_id) != "owner":
        return fail("Only the group owner can transfer ownership", 403, "forbidden")
    target_id = clean_text((request.get_json(silent=True) or {}).get("user_id"), 64)
    conv = find_conversation(group["conversation_id"])
    if target_id not in conv["participants"] or not get_user(target_id):
        return fail("Choose a member of this group", 422, "invalid_member")
    with groups_store.transaction() as groups:
        for record in groups:
            if record["id"] != group_id:
                continue
            roles = group_roles(record)
            roles[g.user_id] = "admin"
            roles[target_id] = "owner"
            record["roles"] = roles
            record["owner_id"] = target_id
            record["creator_id"] = target_id
            record["admins"] = sorted(uid for uid, r in roles.items() if r in {"owner", "admin"})
            group = record
            break
    actor = get_user(g.user_id) or {}
    target = get_user(target_id) or {}
    post_system_message(conv["id"], g.user_id, f"{actor.get('display_name')} handed ownership to {target.get('display_name')}")
    log_group_activity(group_id, g.user_id, "transfer", target.get("username", target_id))
    notify(target_id, "group_member", f"You now own {group['name']}", "Group ownership was transferred to you.", {"group_id": group_id})
    _broadcast_group(conv, group)
    return ok({"group": _group_payload(group_id, g.user_id)})


# --------------------------------------------------------------------------------------
# Contacts & blocking
# --------------------------------------------------------------------------------------


@app.route("/api/contacts")
@login_required
def api_contacts():
    by_id = users_by_id()
    rows = [r for r in contacts_store.read().get("contacts", []) if r["owner_id"] == g.user_id]
    users = [public_user(by_id.get(r["user_id"]), viewer_id=g.user_id) for r in rows if r["user_id"] in by_id]
    users = [u for u in users if u]
    users.sort(key=lambda u: (not u["online"], u["display_name"].lower()))
    blocked = [
        public_user(by_id.get(uid), viewer_id=g.user_id)
        for uid in sorted(blocked_ids(g.user_id))
        if uid in by_id
    ]
    return ok({"contacts": users, "blocked": [u for u in blocked if u]})


@app.route("/api/contacts", methods=["POST"])
@login_required
def api_contact_add():
    user_id = clean_text((request.get_json(silent=True) or {}).get("user_id"), 64)
    if not get_user(user_id) or user_id == g.user_id:
        return fail("User not found", 404, "not_found")
    changed = add_contact(g.user_id, user_id)
    return ok({"added": changed, "contact": public_user(get_user(user_id), viewer_id=g.user_id)})


@app.route("/api/contacts/<user_id>", methods=["DELETE"])
@login_required
def api_contact_remove(user_id):
    return ok({"removed": remove_contact(g.user_id, user_id)})


@app.route("/api/contacts/block", methods=["POST"])
@login_required
def api_contact_block():
    data = request.get_json(silent=True) or {}
    user_id = clean_text(data.get("user_id"), 64)
    blocked = bool(data.get("blocked", True))
    if user_id == g.user_id:
        return fail("You cannot block yourself", 422, "invalid")
    user = get_user(user_id)
    if not user:
        return fail("User not found", 404, "not_found")
    changed = set_block(g.user_id, user_id, blocked)
    if blocked and changed:
        conv = conversation_for_pair(g.user_id, user_id)
        if conv:
            with conversations_store.transaction() as conversations:
                for record in conversations:
                    if record["id"] == conv["id"]:
                        record.setdefault("read_at", {})[g.user_id] = now_iso()
                        break
    return ok({"blocked": blocked, "changed": changed, "user": public_user(user, viewer_id=g.user_id)})


# --------------------------------------------------------------------------------------
# Privacy settings
# --------------------------------------------------------------------------------------


@app.route("/api/users/privacy", methods=["PATCH", "POST"])
@login_required
def api_update_privacy():
    data = request.get_json(silent=True) or {}
    allowed_fields = {"last_seen", "online", "avatar", "bio", "status"}
    updates = {}
    for field, value in data.items():
        if field in allowed_fields:
            if value not in PRIVACY_LEVELS:
                return fail(f"Invalid value for {field}", 422, "invalid_privacy")
            updates[field] = value
        elif field == "account":
            if value not in {"public", "private"}:
                return fail("Account must be public or private", 422, "invalid_privacy")
            updates["account"] = value
        elif field == "read_receipts":
            updates["read_receipts"] = bool(value)
    with users_store.transaction() as users:
        for user in users:
            if user["id"] == g.user_id:
                current = privacy_settings(user)
                current.update(updates)
                user["privacy"] = current
                break
    return ok({"privacy": privacy_settings(get_user(g.user_id))})


# --------------------------------------------------------------------------------------
# Status updates (WhatsApp-style, 24h)
# --------------------------------------------------------------------------------------


def status_expired(status: dict) -> bool:
    moment = parse_iso(status.get("expires_at"))
    return bool(moment) and moment <= datetime.now(timezone.utc)


def status_visible(status: dict, viewer_id: str | None) -> bool:
    if status_expired(status) or status.get("deleted"):
        return False
    owner = get_user(status["user_id"])
    if not owner:
        return False
    if not viewer_id or viewer_id == owner["id"]:
        return True
    if is_blocked_between(owner["id"], viewer_id):
        return False
    if owner.get("suspended"):
        return False
    privacy = status.get("privacy") or {}
    mode = privacy.get("mode", "contacts")
    selected = set(privacy.get("selected") or [])
    if mode == "except":
        return viewer_id not in selected
    if mode == "selected":
        return viewer_id in selected
    if mode == "followers":
        return is_following(viewer_id, owner["id"])
    if mode == "close_friends":
        return viewer_id in close_friend_ids(owner["id"])
    if mode == "contacts":
        return viewer_id in contact_ids(owner["id"]) or is_following(viewer_id, owner["id"])
    if account_is_private(owner) and not is_following(viewer_id, owner["id"]):
        return False
    return True


def status_media_path(status: dict) -> Path | None:
    media = status.get("media") or {}
    filename = media.get("filename")
    if not filename:
        return None
    candidate = (STATUS_DIR / filename).resolve()
    try:
        candidate.relative_to(STATUS_DIR.resolve())
    except ValueError:
        return None
    return candidate


def purge_expired_statuses() -> dict:
    """Drop expired statuses and their media. Safe to call on every listing."""
    removed, files = [], []
    with statuses_store.transaction() as items:
        keep = []
        for record in items:
            if status_expired(record):
                removed.append(record)
                continue
            keep.append(record)
        if removed:
            items[:] = keep
    for record in removed:
        path = status_media_path(record)
        if path and path.exists():
            with contextlib.suppress(OSError):
                path.unlink()
                files.append(path.name)
    return {"removed": len(removed), "files": files}


def status_reaction_summary(status: dict, viewer_id: str) -> dict:
    reactions = status.get("reactions") or {}
    counts: dict[str, int] = {}
    for emoji in reactions.values():
        counts[emoji] = counts.get(emoji, 0) + 1
    return {
        "counts": counts,
        "total": len(reactions),
        "mine": reactions.get(viewer_id, ""),
        "viewers": [
            {"user_id": uid, "emoji": emoji}
            for uid, emoji in reactions.items()
        ] if status.get("user_id") == viewer_id else [],
    }


def serialize_status(status: dict, viewer_id: str) -> dict:
    owner = get_user(status["user_id"]) or {}
    media = status.get("media") or None
    return {
        "id": status["id"],
        "user_id": status["user_id"],
        "owner": public_user(owner, viewer_id=viewer_id),
        "type": status.get("type", "text"),
        "text": status.get("text", ""),
        "caption": status.get("caption", ""),
        "background": status.get("background", "#0e7c6b"),
        "color": status.get("color", "#ffffff"),
        "media": {"url": f"/uploads/statuses/{media['filename']}", "mime": media.get("mime"), "size": media.get("size")} if media else None,
        "created_at": status["created_at"],
        "expires_at": status["expires_at"],
        "view_count": len(status.get("viewers") or []),
        "viewed": viewer_id in (status.get("viewers") or []),
        "mine": status["user_id"] == viewer_id,
        "viewers": (status.get("viewers") or []) if status["user_id"] == viewer_id else [],
        "reactions": status_reaction_summary(status, viewer_id),
    }


@app.route("/api/statuses")
@login_required
def api_statuses():
    purge_expired_statuses()
    all_statuses = [s for s in statuses_store.read() if not status_expired(s) and not s.get("deleted")]
    mine = [s for s in all_statuses if s["user_id"] == g.user_id]
    by_user: dict[str, list[dict]] = defaultdict(list)
    for status in all_statuses:
        if status["user_id"] == g.user_id:
            continue
        if not status_visible(status, g.user_id):
            continue
        by_user[status["user_id"]].append(status)

    by_id = users_by_id()
    rings = []
    for user_id, items in by_user.items():
        items.sort(key=lambda s: s["created_at"])
        owner = public_user(by_id.get(user_id), viewer_id=g.user_id)
        if not owner:
            continue
        rings.append({
            "user": owner,
            "statuses": [serialize_status(s, g.user_id) for s in items],
            "unviewed": sum(1 for s in items if g.user_id not in (s.get("viewers") or [])),
            "updated_at": items[-1]["created_at"],
        })
    rings.sort(key=lambda r: (r["unviewed"] == 0, r["updated_at"]), reverse=False)
    rings.sort(key=lambda r: r["updated_at"], reverse=True)
    rings.sort(key=lambda r: r["unviewed"] > 0, reverse=True)

    mine_sorted = sorted(mine, key=lambda s: s["created_at"], reverse=True)
    return ok({
        "mine": [serialize_status(s, g.user_id) for s in mine_sorted],
        "rings": rings,
    })


@app.route("/api/statuses", methods=["POST"])
@login_required
def api_status_create():
    if request.files.get("file"):
        upload = request.files["file"]
        ext = (upload.filename or "").rsplit(".", 1)[-1].lower()
        kind = "image" if ext in IMAGE_EXT else "video" if ext in VIDEO_EXT else None
        if not kind:
            return fail("Upload an image or a video", 422, "invalid_file")
        stored = _save_upload(upload, STATUS_DIR, IMAGE_EXT | VIDEO_EXT, MAX_UPLOAD_BYTES)
        if not stored:
            return fail("File could not be stored", 422, "invalid_file")
        payload = request.form
        media = {
            "filename": stored,
            "mime": upload.mimetype or mimetypes.guess_type(stored)[0] or "application/octet-stream",
            "size": (STATUS_DIR / stored).stat().st_size,
        }
        status_type = kind
        text = clean_text(payload.get("caption"), 500)
        caption = text
        background = "#111111"
        color = "#ffffff"
    else:
        data = request.get_json(silent=True) or {}
        text = clean_text(data.get("text"), 700)
        if not text:
            return fail("Write something first", 422, "empty")
        status_type = "text"
        media = None
        caption = ""
        background = clean_text(data.get("background"), 20) or "#0e7c6b"
        color = clean_text(data.get("color"), 20) or "#ffffff"
        payload = data

    mode = payload.get("privacy") or "contacts"
    if mode not in {"everyone", "contacts", "selected", "except"}:
        mode = "contacts"
    raw_selected = payload.get("selected")
    if isinstance(raw_selected, str):
        raw_selected = [s for s in raw_selected.split(",") if s]
    selected = [clean_text(u, 64) for u in (raw_selected or [])][:200]

    if status_type == "text" and not text:
        return fail("Write something first", 422, "empty")
    if status_type in {"image", "video"} and not media:
        return fail("Upload a file", 422, "empty")

    now = datetime.now(timezone.utc)
    status = {
        "id": new_id("sts"),
        "user_id": g.user_id,
        "type": status_type,
        "text": text,
        "caption": caption,
        "background": background,
        "color": color,
        "media": media,
        "privacy": {"mode": mode, "selected": selected},
        "created_at": now_iso(),
        "expires_at": (now + timedelta(seconds=STATUS_TTL_SECONDS)).replace(microsecond=0).isoformat().replace("+00:00", "Z"),
        "viewers": [],
        "deleted": False,
    }
    with statuses_store.transaction() as items:
        items.append(status)
    socketio.emit("status:created", {"status": serialize_status(status, g.user_id)}, room=f"user:{g.user_id}")
    for user in all_users():
        if user["id"] != g.user_id and status_visible(status, user["id"]):
            socketio.emit("status:new", {"user_id": g.user_id}, room=f"user:{user['id']}")
    return ok({"status": serialize_status(status, g.user_id)}, 201)


@app.route("/api/statuses/<status_id>/view", methods=["POST"])
@login_required
def api_status_view(status_id):
    status = next((s for s in statuses_store.read() if s["id"] == status_id), None)
    if not status or not status_visible(status, g.user_id):
        return fail("Status not found", 404, "not_found")
    with statuses_store.transaction() as items:
        for record in items:
            if record["id"] == status_id:
                viewers = record.setdefault("viewers", [])
                if g.user_id not in viewers:
                    viewers.append(g.user_id)
                status = record
                break
    if status["user_id"] != g.user_id:
        socketio.emit("status:viewed", {
            "status_id": status_id,
            "user_id": g.user_id,
            "viewer": public_user(get_user(g.user_id), viewer_id=status["user_id"]),
        }, room=f"user:{status['user_id']}")
    return ok({"viewed": True, "view_count": len(status.get("viewers") or [])})


@app.route("/api/statuses/<status_id>", methods=["DELETE"])
@login_required
def api_status_delete(status_id):
    with statuses_store.transaction() as items:
        for record in items:
            if record["id"] == status_id:
                if record["user_id"] != g.user_id:
                    return fail("Not allowed", 403, "forbidden")
                record["deleted"] = True
                break
    return ok({"deleted": True})


@app.route("/api/statuses/<status_id>/reply", methods=["POST"])
@login_required
def api_status_reply(status_id):
    text = clean_text((request.get_json(silent=True) or {}).get("text"), MAX_MESSAGE_CHARS)
    if not text:
        return fail("Write a reply first", 422, "empty")
    status = next((s for s in statuses_store.read() if s["id"] == status_id), None)
    if not status or not status_visible(status, g.user_id):
        return fail("Status not found", 404, "not_found")
    owner_id = status["user_id"]
    if owner_id == g.user_id:
        return fail("You cannot reply to your own status", 422, "invalid")
    if is_blocked_between(g.user_id, owner_id):
        return fail("This status is unavailable", 403, "blocked")
    conv = ensure_conversation(g.user_id, owner_id)
    payload = {"conversation_id": conv["id"], "type": "text", "content": text, "client_id": uuid.uuid4().hex}
    message, conv, error = send_message_core(g.user_id, payload)
    if error:
        return fail(error, 422, "send_failed")
    with messages_store.transaction() as messages:
        for record in messages:
            if record["id"] == message["id"]:
                record["status_reply"] = {"status_id": status_id, "preview": (status.get("text") or status.get("caption") or "Status")[:120]}
                message = record
                break
    broadcast_message(message, conv)
    notify(owner_id, "status_reply", "New reply to your status", text[:120], {"conversation_id": conv["id"], "status_id": status_id})
    return ok({"message": serialize_message(message, g.user_id, users_by_id())}, 201)


@app.route("/api/statuses/<status_id>/reactions", methods=["POST"])
@login_required
def api_status_reaction(status_id):
    emoji = clean_text((request.get_json(silent=True) or {}).get("emoji"), 8)
    if emoji not in REACTIONS:
        return fail("Unsupported reaction", 422, "invalid_reaction")
    with statuses_store.transaction() as items:
        record = next((s for s in items if s["id"] == status_id), None)
        if not record or not status_visible(record, g.user_id):
            return fail("Status not found", 404, "not_found")
        reactions = record.setdefault("reactions", {})
        if reactions.get(g.user_id) == emoji:
            reactions.pop(g.user_id, None)
            reacted = False
        else:
            reactions[g.user_id] = emoji
            reacted = True
        summary = {}
        for value in reactions.values():
            summary[value] = summary.get(value, 0) + 1
        owner_id = record["user_id"]
        record["reactions"] = reactions
        media = record.get("media") or {}
        preview = record.get("text") or media.get("caption") or "your status"
    if reacted and owner_id != g.user_id:
        actor = get_user(g.user_id) or {}
        notify(
            owner_id,
            "status_reaction",
            f"{actor.get('display_name') or 'Someone'} reacted {emoji}",
            preview[:120],
            {"status_id": status_id, "user_id": g.user_id, "emoji": emoji},
        )
    socketio.emit(
        "status:reaction",
        {"status_id": status_id, "user_id": g.user_id, "emoji": emoji if reacted else "", "reactions": summary},
        room=f"user:{owner_id}",
    )
    return ok({"reacted": reacted, "emoji": emoji if reacted else "", "reactions": summary})


# --------------------------------------------------------------------------------------
# Follow graph: requests, followers, following, close friends
# --------------------------------------------------------------------------------------


def _follow_rows(user_ids: list[str]) -> list[dict]:
    by_id = users_by_id()
    out = []
    for uid in user_ids:
        person = public_user(by_id.get(uid), viewer_id=g.user_id)
        if person:
            out.append(person)
    return out


@app.route("/api/follow/requests")
@login_required
def api_follow_requests():
    rows = [
        r for r in follow_requests_store.read()
        if r["to_id"] == g.user_id and r.get("status") == "pending"
    ]
    rows.sort(key=lambda r: r.get("created_at") or "", reverse=True)
    by_id = users_by_id()
    return ok({
        "requests": [
            {
                "id": r["id"],
                "created_at": r["created_at"],
                "user": public_user(by_id.get(r["from_id"]), viewer_id=g.user_id),
            }
            for r in rows
        ]
    })


@app.route("/api/follow/requests/<request_id>/<action>", methods=["POST"])
@login_required
def api_follow_request_respond(request_id, action):
    if action not in {"accept", "reject"}:
        return fail("Unknown action", 404, "not_found")
    request = respond_follow_request(clean_text(request_id, 64), g.user_id, action == "accept")
    if not request:
        return fail("Request not found", 404, "not_found")
    return ok({"status": request["status"], "request_id": request["id"]})


@app.route("/api/follow/status/<user_id>")
@login_required
def api_follow_status(user_id):
    target = get_user(clean_text(user_id, 64))
    if not target:
        return fail("User not found", 404, "not_found")
    request = pending_follow_request(g.user_id, target["id"])
    return ok({
        "following": is_following(g.user_id, target["id"]),
        "follows_you": is_following(target["id"], g.user_id),
        "requested": bool(request),
        "request_id": request["id"] if request else "",
        "private": account_is_private(target),
        "follower_count": len(target.get("followers") or []),
        "following_count": len(target.get("following") or []),
    })


@app.route("/api/followers/<user_id>")
@login_required
def api_followers(user_id):
    target = get_user(clean_text(user_id, 64))
    if not target:
        return fail("User not found", 404, "not_found")
    if account_is_private(target) and target["id"] != g.user_id and not is_following(g.user_id, target["id"]):
        return fail("This account is private", 403, "private_account")
    return ok({"users": _follow_rows(target.get("followers") or [])})


@app.route("/api/following/<user_id>")
@login_required
def api_following(user_id):
    target = get_user(clean_text(user_id, 64))
    if not target:
        return fail("User not found", 404, "not_found")
    if account_is_private(target) and target["id"] != g.user_id and not is_following(g.user_id, target["id"]):
        return fail("This account is private", 403, "private_account")
    return ok({"users": _follow_rows(target.get("following") or [])})


@app.route("/api/followers/<user_id>", methods=["DELETE"])
@login_required
def api_remove_follower(user_id):
    if clean_text(user_id, 64) == g.user_id:
        return fail("You cannot remove yourself", 422, "invalid")
    if not is_following(clean_text(user_id, 64), g.user_id):
        return fail("That person is not following you", 404, "not_found")
    apply_follow_edge(clean_text(user_id, 64), g.user_id, False)
    return ok({"removed": True})


@app.route("/api/follow/suggestions")
@login_required
def api_follow_suggestions():
    me = get_user(g.user_id) or {}
    following = set(me.get("following") or [])
    blocked = blocked_ids(g.user_id)
    by_id = users_by_id()
    candidates = []
    for uid, user in by_id.items():
        if uid == g.user_id or uid in following or uid in blocked or user.get("suspended"):
            continue
        mutual = len(set(user.get("followers") or []) & following)
        candidates.append((mutual, user.get("display_name") or "", uid))
    candidates.sort(key=lambda row: (-row[0], row[1].lower()))
    return ok({"users": _follow_rows([row[2] for row in candidates[:12]])})


@app.route("/api/follow/close-friends", methods=["GET", "POST"])
@login_required
def api_close_friends():
    if request.method == "GET":
        return ok({"users": _follow_rows(sorted(close_friend_ids(g.user_id)))})
    ids = (request.get_json(silent=True) or {}).get("user_ids")
    if not isinstance(ids, list):
        return fail("user_ids must be a list", 422, "invalid")
    saved = set_close_friends(g.user_id, [clean_text(i, 64) for i in ids])
    return ok({"user_ids": saved, "users": _follow_rows(sorted(saved))})


# --------------------------------------------------------------------------------------
# Socket.IO — group calls (mesh WebRTC, signalled by Flask)
# --------------------------------------------------------------------------------------

_group_calls: dict[str, dict] = {}
_user_group_call: dict[str, str] = {}
_group_calls_lock = threading.RLock()


def _group_call_state(call: dict) -> dict:
    by_id = users_by_id()
    participants = []
    for uid, state in call["participants"].items():
        user = public_user(by_id.get(uid), viewer_id=None)
        if not user:
            continue
        participants.append({
            "user": user,
            "muted": bool(state.get("muted")),
            "camera": bool(state.get("camera")),
            "joined_at": state.get("joined_at"),
        })
    return {
        "call_id": call["id"],
        "conversation_id": call["conversation_id"],
        "kind": call["kind"],
        "host_id": call["host_id"],
        "started_at": call["started_at"],
        "participants": participants,
    }


def _broadcast_group_call(call: dict) -> None:
    state = _group_call_state(call)
    for uid in call["participants"]:
        socketio.emit("groupcall:state", state, room=f"user:{uid}")


def _close_group_call(call_id: str, reason: str = "ended") -> None:
    call = _group_calls.pop(call_id, None)
    if not call:
        return
    duration = int((time.time() - call.get("started_ts", time.time())))
    for uid in list(call["participants"]):
        _user_group_call.pop(uid, None)
    for uid in call["participants"]:
        socketio.emit("groupcall:ended", {"call_id": call_id, "reason": reason}, room=f"user:{uid}")
    group = group_by_conversation(call["conversation_id"])
    participants = list(call["participants"])
    with calls_store.transaction() as calls:
        calls.append({
            "id": call_id,
            "caller_id": call["host_id"],
            "callee_id": None,
            "conversation_id": call["conversation_id"],
            "group_id": (group or {}).get("id"),
            "group_name": (group or {}).get("name"),
            "is_group": True,
            "participants": participants,
            "kind": call["kind"],
            "status": "answered" if participants else "missed",
            "duration": max(0, duration),
            "started_at": call["started_at"],
        })


@socketio.on("groupcall:start")
def on_groupcall_start(data):
    user_id = _sid_user.get(request.sid)
    data = data or {}
    conv = find_conversation(clean_text(data.get("conversation_id"), 64))
    if not user_id or not is_participant(conv, user_id) or conv.get("type") != "group":
        emit("groupcall:error", {"reason": "invalid"})
        return
    group = group_by_conversation(conv["id"])
    if group and not group_can(group, user_id, "start_calls"):
        emit("groupcall:error", {"reason": "Only admins can start calls in this group"})
        return
    kind = "video" if data.get("kind") == "video" else "audio"
    with _group_calls_lock:
        if user_id in _user_group_call:
            emit("groupcall:error", {"reason": "busy"})
            return
        call_id = new_id("gcall")
        call = {
            "id": call_id,
            "conversation_id": conv["id"],
            "kind": kind,
            "host_id": user_id,
            "started_at": now_iso(),
            "started_ts": time.time(),
            "participants": {user_id: {"joined_at": time.time(), "muted": False, "camera": kind == "video"}},
        }
        _group_calls[call_id] = call
        _user_group_call[user_id] = call_id

    for participant in conv["participants"]:
        if participant == user_id:
            continue
        socketio.emit("groupcall:incoming", {
            "call_id": call_id,
            "conversation_id": conv["id"],
            "kind": kind,
            "from_user": public_user(get_user(user_id)),
            "group": {"id": (group_by_conversation(conv["id"]) or {}).get("id"), "name": (group_by_conversation(conv["id"]) or {}).get("name")},
        }, room=f"user:{participant}")
    _broadcast_group_call(call)
    emit("groupcall:started", _group_call_state(call))
    broadcast_presence(user_id)


@socketio.on("groupcall:join")
def on_groupcall_join(data):
    user_id = _sid_user.get(request.sid)
    call_id = clean_text((data or {}).get("call_id"), 64)
    call = _group_calls.get(call_id)
    if not user_id or not call:
        emit("groupcall:error", {"reason": "not_found"})
        return
    conv = find_conversation(call["conversation_id"])
    if not is_participant(conv, user_id):
        emit("groupcall:error", {"reason": "forbidden"})
        return
    with _group_calls_lock:
        other_call = _user_group_call.get(user_id)
        if other_call and other_call != call_id:
            emit("groupcall:error", {"reason": "busy"})
            return
        existing = [uid for uid in call["participants"] if uid != user_id]
        call["participants"].setdefault(user_id, {
            "joined_at": time.time(),
            "muted": False,
            "camera": call["kind"] == "video",
        })
        _user_group_call[user_id] = call_id

    emit("groupcall:joined", {
        "call": _group_call_state(call),
        "peers": [public_user(get_user(uid)) for uid in existing],
    })
    for uid in existing:
        socketio.emit("groupcall:peer-joined", {
            "call_id": call_id,
            "participant": {"user": public_user(get_user(user_id)), "muted": False, "camera": call["kind"] == "video"},
        }, room=f"user:{uid}")
    _broadcast_group_call(call)
    broadcast_presence(user_id)


@socketio.on("groupcall:leave")
def on_groupcall_leave(data):
    user_id = _sid_user.get(request.sid)
    call_id = clean_text((data or {}).get("call_id"), 64)
    call = _group_calls.get(call_id)
    if not user_id or not call or user_id not in call["participants"]:
        return
    with _group_calls_lock:
        call["participants"].pop(user_id, None)
        _user_group_call.pop(user_id, None)
        remaining = list(call["participants"])
    for uid in remaining:
        socketio.emit("groupcall:peer-left", {"call_id": call_id, "user_id": user_id}, room=f"user:{uid}")
    if remaining:
        _broadcast_group_call(call)
    else:
        _close_group_call(call_id, "ended")
    broadcast_presence(user_id)


@socketio.on("groupcall:signal")
def on_groupcall_signal(data):
    user_id = _sid_user.get(request.sid)
    data = data or {}
    call = _group_calls.get(clean_text(data.get("call_id"), 64))
    target = clean_text(data.get("to"), 64)
    if not user_id or not call or user_id not in call["participants"] or target not in call["participants"]:
        return
    socketio.emit("groupcall:signal", {
        "call_id": call["id"],
        "from": user_id,
        "payload": data.get("payload"),
    }, room=f"user:{target}")


@socketio.on("groupcall:media")
def on_groupcall_media(data):
    user_id = _sid_user.get(request.sid)
    data = data or {}
    call = _group_calls.get(clean_text(data.get("call_id"), 64))
    if not user_id or not call or user_id not in call["participants"]:
        return
    state = call["participants"][user_id]
    if "muted" in data:
        state["muted"] = bool(data["muted"])
    if "camera" in data:
        state["camera"] = bool(data["camera"])
    _broadcast_group_call(call)


@app.route("/api/groupcalls/active")
@login_required
def api_groupcall_active():
    conversation_id = clean_text(request.args.get("conversation_id"), 64)
    conv = find_conversation(conversation_id)
    if not is_participant(conv, g.user_id):
        return fail("Conversation not found", 404, "not_found")
    for call in _group_calls.values():
        if call["conversation_id"] == conversation_id:
            return ok({"call": _group_call_state(call), "joined": g.user_id in call["participants"]})
    return ok({"call": None, "joined": False})


# --------------------------------------------------------------------------------------
# Call history
# --------------------------------------------------------------------------------------


def serialize_call(record: dict, viewer_id: str, by_id: dict[str, dict]) -> dict:
    group = find_group(record.get("group_id")) if record.get("group_id") else None
    if record.get("is_group"):
        direction = "group"
        counterpart = {
            "id": record.get("group_id"),
            "display_name": record.get("group_name") or (group or {}).get("name") or "Group call",
            "avatar_url": group_avatar_url(group) if group else None,
            "is_group": True,
        }
    else:
        other_id = record["callee_id"] if record["caller_id"] == viewer_id else record["caller_id"]
        counterpart = public_user(by_id.get(other_id), viewer_id=viewer_id) or {"display_name": "Unknown"}
        if record["caller_id"] == viewer_id:
            direction = "outgoing" if record.get("status") == "answered" else "outgoing_missed"
        else:
            direction = "incoming" if record.get("status") == "answered" else "missed"
    return {
        "id": record["id"],
        "kind": record.get("kind", "audio"),
        "status": record.get("status", "answered"),
        "duration": record.get("duration", 0),
        "started_at": record.get("started_at"),
        "direction": direction,
        "is_group": bool(record.get("is_group")),
        "participant_count": len(record.get("participants") or []) if record.get("is_group") else 2,
        "with": counterpart,
    }


@app.route("/api/calls/clear", methods=["POST"])
@login_required
def api_calls_clear():
    mine = {
        r["id"] for r in calls_store.read()
        if g.user_id in (r.get("caller_id"), r.get("callee_id")) or g.user_id in (r.get("participants") or [])
    }
    with settings_store.transaction() as settings:
        cleared = settings.setdefault("calls_cleared", {})
        cleared[g.user_id] = now_iso()
    return ok({"cleared": len(mine)})


# --------------------------------------------------------------------------------------
# Error handlers & entry point
# --------------------------------------------------------------------------------------


@app.errorhandler(413)
def too_large(_error):
    return fail(f"File is larger than {MAX_UPLOAD_BYTES // (1024 * 1024)} MB.", 413, "too_large")


@app.errorhandler(404)
def not_found(_error):
    if wants_json() or request.path.startswith(("/static/", "/uploads/")):
        return fail("Not found", 404, "not_found")
    return redirect(url_for("index"))


@app.errorhandler(500)
def server_error(_error):  # pragma: no cover - defensive
    log.exception("Unhandled server error")
    if wants_json():
        return fail("Something went wrong on our side.", 500, "server_error")
    return render_template("auth.html", mode="login", fatal="Something went wrong. Please try again."), 500


_indexes_ready = False


@app.before_request
def _ensure_mongo_indexes_once():
    """Create indexes on first use instead of at import (PythonAnywhere blocks import-time I/O)."""
    global _indexes_ready
    if _indexes_ready or not mongo_enabled():
        return None
    _indexes_ready = True
    try:
        ensure_indexes()
    except Exception as exc:  # pragma: no cover - depends on the deployment
        app.logger.warning("Could not ensure MongoDB indexes: %s", exc)
    return None


@app.route("/api/health")
def health():
    payload = {
        "status": "up",
        "users": len(all_users()),
        "time": now_iso(),
        "storage": "mongodb" if mongo_enabled() else "json",
    }
    if mongo_enabled():
        payload["mongodb"] = {"database": database_name(), "reachable": mongo_ping()}
    return ok(payload)


# Social platform (blogs, universe, creator profiles, polls, events, moderation).
import breadgram_social as social_module  # noqa: E402  (imported late: it needs the helpers above)

social_module.register_social(sys.modules[__name__])


@socketio.on("social:watch")
def on_social_watch(data):
    """Join the room for a blog/post so new comments can stream in."""
    if not _sid_user.get(request.sid):
        return
    target = clean_text((data or {}).get("target_type"), 12)
    target_id = clean_text((data or {}).get("target_id"), 64)
    if target in {"blog", "post"} and target_id:
        join_room(f"{target}:{target_id}")


# Bring older JSON documents up to the current schema without losing data.
migrate_users()
migrate_groups()

# A fresh install has no push keys; create them once so Web Push works without
# a manual step. Rotation stays a deliberate action (generate_vapid_keys.py --force).
if not push_service.keys_configured():
    try:
        push_service.generate_keys()
        log.info("Generated VAPID keys at %s", push_service.PRIVATE_KEY_PATH)
    except Exception:  # cryptography missing or read-only data dir
        log.warning("Web Push disabled: could not generate VAPID keys", exc_info=True)

# WSGI entry point (gunicorn, uWSGI, PythonAnywhere, mod_wsgi ...).
application = app


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "5000"))
    socketio.run(
        app,
        host=os.environ.get("HOST", "0.0.0.0"),
        port=port,
        debug=os.environ.get("FLASK_DEBUG", "0") == "1",
        allow_unsafe_werkzeug=True,
    )
