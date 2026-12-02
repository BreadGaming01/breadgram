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

try:  # POSIX only; Windows dev machines simply fall back to the thread lock.
    import fcntl
except ImportError:  # pragma: no cover
    fcntl = None

# --------------------------------------------------------------------------------------
# Configuration
# --------------------------------------------------------------------------------------

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
UPLOAD_DIR = BASE_DIR / "uploads"
PROFILE_DIR = UPLOAD_DIR / "profiles"
FILES_DIR = UPLOAD_DIR / "files"

for directory in (DATA_DIR, UPLOAD_DIR, PROFILE_DIR, FILES_DIR):
    directory.mkdir(parents=True, exist_ok=True)

MAX_UPLOAD_BYTES = int(os.environ.get("MAX_UPLOAD_MB", "32")) * 1024 * 1024
MAX_AVATAR_BYTES = 4 * 1024 * 1024
MAX_MESSAGE_CHARS = 8000
ONLINE_WINDOW_SECONDS = 45          # heartbeat freshness that still counts as "online"
TOKEN_MAX_AGE = 60 * 60 * 24 * 30   # API / socket tokens live 30 days
PAGE_SIZE = 40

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
socketio = SocketIO(
    app,
    async_mode="threading",
    cors_allowed_origins="*" if _origins == "*" else [o.strip() for o in _origins.split(",") if o.strip()],
    ping_timeout=40,
    ping_interval=25,
)

serializer = URLSafeTimedSerializer(app.config["SECRET_KEY"], salt="breadgram-auth")

# --------------------------------------------------------------------------------------
# JSON storage
# --------------------------------------------------------------------------------------


class JsonStore:
    """A small JSON document store with atomic writes and cross-process locking.

    Every read-modify-write happens inside `transaction()`, which holds both a thread
    lock and an advisory file lock, so concurrent requests (and, on hosts that use
    several worker processes, concurrent workers) cannot clobber each other.
    """

    def __init__(self, path: Path, default_factory):
        self.path = Path(path)
        self.lock_path = self.path.with_name(self.path.name + ".lock")
        self._default_factory = default_factory
        self._lock = threading.RLock()
        if not self.path.exists():
            self._atomic_write(default_factory())

    def _atomic_write(self, data) -> None:
        tmp = self.path.with_name(f".{self.path.name}.{uuid.uuid4().hex}.tmp")
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False, indent=2)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, self.path)

    def _read_unlocked(self):
        try:
            with open(self.path, "r", encoding="utf-8") as fh:
                return json.load(fh)
        except FileNotFoundError:
            return self._default_factory()
        except (json.JSONDecodeError, UnicodeDecodeError, OSError) as exc:
            # Never destroy the damaged file: move it aside for inspection.
            backup = self.path.with_name(f"{self.path.name}.corrupt-{int(time.time())}")
            log.error("Corrupt JSON in %s (%s); moved to %s", self.path, exc, backup)
            with contextlib.suppress(OSError):
                os.replace(self.path, backup)
            data = self._default_factory()
            self._atomic_write(data)
            return data

    @contextlib.contextmanager
    def _guard(self, exclusive: bool):
        with self._lock:
            handle = open(self.lock_path, "a+")
            try:
                if fcntl is not None:
                    fcntl.flock(handle.fileno(), fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH)
                yield
            finally:
                if fcntl is not None:
                    with contextlib.suppress(OSError):
                        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
                handle.close()

    def read(self):
        with self._guard(False):
            return self._read_unlocked()

    @contextlib.contextmanager
    def transaction(self):
        with self._guard(True):
            data = self._read_unlocked()
            yield data
            self._atomic_write(data)


users_store = JsonStore(DATA_DIR / "users.json", list)
conversations_store = JsonStore(DATA_DIR / "conversations.json", list)
messages_store = JsonStore(DATA_DIR / "messages.json", list)
calls_store = JsonStore(DATA_DIR / "calls.json", list)
settings_store = JsonStore(DATA_DIR / "settings.json", lambda: {"version": 1, "link_previews": {}})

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


def public_user(user: dict | None, private: bool = False) -> dict | None:
    if not user:
        return None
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
    }
    if private:
        # Only ever returned to the account owner, never to other users.
        data["email"] = user.get("email", "")
        data["notifications"] = user.get("notifications", {"desktop": True, "sound": True})
        data["theme"] = user.get("theme", "light")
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
    if mtype == "file":
        att = msg.get("attachment") or {}
        return att.get("original_name") or "Document"
    text = (msg.get("content") or "").strip().replace("\n", " ")
    return text[:120] + ("…" if len(text) > 120 else "")


def message_index() -> dict[str, dict]:
    return {m["id"]: m for m in messages_store.read()}


def serialize_message(
    msg: dict,
    viewer_id: str,
    by_id: dict[str, dict] | None = None,
    index: dict[str, dict] | None = None,
) -> dict:
    by_id = by_id or {}
    hidden = viewer_id in (msg.get("deleted_for") or [])
    deleted_for_all = bool(msg.get("deleted_for_all"))
    payload = {
        "id": msg["id"],
        "conversation_id": msg["conversation_id"],
        "sender_id": msg["sender_id"],
        "mine": msg["sender_id"] == viewer_id,
        "type": msg.get("type", "text"),
        "content": "" if deleted_for_all else msg.get("content", ""),
        "attachment": None if deleted_for_all else msg.get("attachment"),
        "status": msg.get("status", "sent"),
        "created_at": msg["created_at"],
        "deleted": deleted_for_all,
        "hidden": hidden,
        "reply_to": None,
        "client_id": msg.get("client_id"),
    }
    reply_id = msg.get("reply_to")
    if reply_id:
        target = (index or {}).get(reply_id) or _find_message(reply_id)
        if target:
            sender = by_id.get(target["sender_id"])
            payload["reply_to"] = {
                "id": target["id"],
                "sender_name": (sender or {}).get("display_name", "Unknown"),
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
        grouped[msg["conversation_id"]].append(msg)
    return grouped


def conversation_summary(
    conv: dict,
    viewer_id: str,
    by_id: dict[str, dict],
    grouped,
    index: dict[str, dict] | None = None,
) -> dict:
    peer_id = next((p for p in conv["participants"] if p != viewer_id), None)
    peer = by_id.get(peer_id) if peer_id else None
    history = grouped.get(conv["id"], [])
    visible = [m for m in history if viewer_id not in (m.get("deleted_for") or [])]
    last = visible[-1] if visible else None
    return {
        "id": conv["id"],
        "type": conv.get("type", "direct"),
        "peer": public_user(peer),
        "last_message": serialize_message(last, viewer_id, by_id, index) if last else None,
        "unread": conv.get("unread", {}).get(viewer_id, 0),
        "updated_at": conv.get("updated_at", conv.get("created_at")),
        "created_at": conv.get("created_at"),
        "muted": viewer_id in conv.get("muted", []),
        "pinned": viewer_id in conv.get("pinned", []),
    }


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

    peer_id = next((p for p in conv["participants"] if p != sender_id), None)
    msg_type = payload.get("type") or "text"
    if msg_type not in {"text", "image", "video", "audio", "file"}:
        return None, None, "Unsupported message type"

    content = clean_text(payload.get("content"), MAX_MESSAGE_CHARS)
    attachment = payload.get("attachment")

    if msg_type == "text" and not content:
        return None, None, "Message is empty"
    if msg_type != "text":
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
            "client_id": client_id,
        }
        with messages_store.transaction() as messages:
            messages.append(message)
        with conversations_store.transaction() as conversations:
            conv = _touch_conversation(conversations, conversation_id)
            if conv is not None and peer_id:
                unread = conv.setdefault("unread", {})
                unread[peer_id] = int(unread.get(peer_id, 0)) + 1
    return message, conv, None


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
    return {
        "filename": filename,
        "url": f"/uploads/files/{filename}",
        "original_name": clean_text(attachment.get("original_name"), 200) or filename,
        "mime": clean_text(mime, 100),
        "size": int(path.stat().st_size),
        "kind": msg_type,
    }


def broadcast_message(message: dict, conv: dict) -> None:
    by_id = users_by_id()
    grouped = group_messages_by_conversation()
    index = {m["id"]: m for m in messages_store.read()}
    for participant in conv["participants"]:
        socketio.emit(
            "message:new",
            {
                "message": serialize_message(message, participant, by_id, index),
                "conversation": conversation_summary(conv, participant, by_id, grouped, index),
            },
            room=f"user:{participant}",
        )


def mark_delivered(message_ids: list[str], viewer_id: str) -> list[dict]:
    """Called when a recipient's client confirms it received messages."""
    changed = []
    if not message_ids:
        return changed
    with messages_store.transaction() as messages:
        for msg in messages:
            if msg["id"] in message_ids and msg["sender_id"] != viewer_id and msg.get("status") == "sent":
                msg["status"] = "delivered"
                changed.append(msg)
    by_id = users_by_id()
    for msg in changed:
        socketio.emit(
            "message:status",
            {"conversation_id": msg["conversation_id"], "message_ids": [msg["id"]], "status": "delivered"},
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
    bootstrap = {
        "user": public_user(user, private=True),
        "token": make_token(user["id"]),
        "config": {
            "max_upload_mb": MAX_UPLOAD_BYTES // (1024 * 1024),
            "max_message_chars": MAX_MESSAGE_CHARS,
            "ice_servers": ice_servers,
            "page_size": PAGE_SIZE,
        },
    }
    return render_template("chat.html", bootstrap=bootstrap)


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

    user = {
        "id": new_id("usr"),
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
    return ok(
        {
            "user": public_user(user),
            "conversation_id": conv["id"] if conv else None,
            "shared_media": list(reversed(shared_media))[:24],
            "shared_documents": list(reversed(shared_docs))[:24],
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
    history = [
        record
        for record in calls_store.read()
        if g.user_id in (record.get("caller_id"), record.get("callee_id"))
    ]
    history.sort(key=lambda r: r.get("started_at") or "", reverse=True)
    items = []
    for record in history[:40]:
        peer_id = record["callee_id"] if record["caller_id"] == g.user_id else record["caller_id"]
        items.append({**record, "peer": public_user(by_id.get(peer_id))})
    return ok({"calls": items})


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
    peer_id = next((p for p in conv["participants"] if p != user_id), None)
    if peer_id:
        socketio.emit(
            "typing",
            {"conversation_id": conv["id"], "user_id": user_id, "typing": True},
            room=f"user:{peer_id}",
        )


@socketio.on("typing:stop")
def on_typing_stop(data):
    user_id = _sid_user.get(request.sid)
    conv = find_conversation((data or {}).get("conversation_id"))
    if not user_id or not is_participant(conv, user_id):
        return
    peer_id = next((p for p in conv["participants"] if p != user_id), None)
    if peer_id:
        socketio.emit(
            "typing",
            {"conversation_id": conv["id"], "user_id": user_id, "typing": False},
            room=f"user:{peer_id}",
        )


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
    peer_id = next((p for p in conv["participants"] if p != user_id), None)
    read_ids = []
    with MULTI_STORE_LOCK:
        with conversations_store.transaction() as conversations:
            for record in conversations:
                if record["id"] == conversation_id:
                    record.setdefault("unread", {})[user_id] = 0
                    record.setdefault("read_at", {})[user_id] = now_iso()
                    break
        with messages_store.transaction() as messages:
            for msg in messages:
                if msg["conversation_id"] == conversation_id and msg["sender_id"] != user_id and msg.get("status") != "read":
                    msg["status"] = "read"
                    read_ids.append(msg["id"])
    if read_ids and peer_id:
        socketio.emit(
            "message:status",
            {"conversation_id": conversation_id, "message_ids": read_ids, "status": "read"},
            room=f"user:{peer_id}",
        )
        socketio.emit(
            "read:receipt",
            {"conversation_id": conversation_id, "user_id": user_id, "read_at": now_iso()},
            room=f"user:{peer_id}",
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
        }
        _user_calls[user_id] = call_id
        _user_calls[peer_id] = call_id

    if not _connections.get(peer_id):
        with _calls_lock:
            _user_calls.pop(user_id, None)
            _user_calls.pop(peer_id, None)
            _active_calls.pop(call_id, None)
        emit("call:unavailable", {"reason": "offline"})
        return

    socketio.emit(
        "call:incoming",
        {
            "call_id": call_id,
            "from_user": public_user(get_user(user_id)),
            "kind": kind,
            "conversation_id": conv["id"],
        },
        room=f"user:{peer_id}",
    )
    emit("call:ringing", {"call_id": call_id})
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
    if duration or call["state"] in {"connecting", "active"}:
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


@app.route("/api/health")
def health():
    return ok({"status": "up", "users": len(all_users()), "time": now_iso()})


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
