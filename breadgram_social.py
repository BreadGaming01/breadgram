"""BreadGram social platform: blogs, public posts, profiles, polls, events and moderation.

The chat application lives in app.py. This module adds the publishing and
community surfaces on top of the same JSON storage, the same user accounts and
the same Flask process, so a future mobile client can reuse both.
"""

from __future__ import annotations

import math
import re
from datetime import datetime, timedelta, timezone
from html import escape
from html.parser import HTMLParser
from urllib.parse import urlparse

from flask import Blueprint, abort, g, redirect, render_template, request, url_for
from markupsafe import Markup

# Set by register_social(); the chat application module is injected instead of
# imported so `python app.py` (where this module would be imported twice) works.
core = None

social = Blueprint("social", __name__)


@social.before_request
def _resolve_viewer():
    """Accept the same session cookie or bearer token as the chat API."""
    g.user_id = core.current_user_id() if core else None

# --------------------------------------------------------------------------------------
# Content sanitising
# --------------------------------------------------------------------------------------

ALLOWED_TAGS = {
    "h1", "h2", "h3", "p", "div", "span", "strong", "b", "em", "i", "u",
    "blockquote", "pre", "code", "ul", "ol", "li", "a", "img", "figure",
    "figcaption", "hr", "br",
}
VOID_TAGS = {"hr", "br", "img"}
ALLOWED_ATTRS = {
    "a": {"href", "title", "rel", "target"},
    "img": {"src", "alt", "title", "width", "height"},
    "code": {"class"},
    "pre": {"class"},
}
SAFE_SCHEMES = {"http", "https", "mailto"}


def safe_url(value: str, allow_relative: bool = False) -> str | None:
    value = (value or "").strip()
    if not value:
        return None
    if allow_relative and value.startswith("/uploads/"):
        return value
    parsed = urlparse(value)
    if parsed.scheme.lower() not in SAFE_SCHEMES:
        return None
    if parsed.scheme.lower() in {"http", "https"} and not parsed.netloc:
        return None
    return value


class _Sanitizer(HTMLParser):
    """Allowlist sanitiser: drops unknown tags, attributes, scripts and bad URLs."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.stack: list[str] = []
        self.skip_depth = 0

    def handle_starttag(self, tag, attrs):
        tag = tag.lower()
        if tag in {"script", "style", "iframe", "object", "embed", "form", "input", "button", "link", "meta"}:
            self.skip_depth += 1
            return
        if tag not in ALLOWED_TAGS or self.skip_depth:
            return
        rendered = []
        for name, value in attrs:
            name = name.lower()
            if name.startswith("on"):
                continue
            if name not in ALLOWED_ATTRS.get(tag, set()):
                continue
            if name in {"href", "src"}:
                value = safe_url(value or "", allow_relative=(name == "src"))
                if not value:
                    continue
            if name == "class":
                value = " ".join(
                    token for token in (value or "").split() if re.fullmatch(r"language-[a-z0-9+#-]+", token)
                )
                if not value:
                    continue
            rendered.append(f' {name}="{escape(value or "", quote=True)}"')
        if tag == "a" and any(attr.startswith(" href=") for attr in rendered):
            if not any(attr.startswith(" rel=") for attr in rendered):
                rendered.append(' rel="noopener noreferrer nofollow"')
            rendered.append(' target="_blank"')
        if tag in VOID_TAGS:
            self.parts.append(f"<{tag}{''.join(rendered)}>")
            return
        self.parts.append(f"<{tag}{''.join(rendered)}>")
        self.stack.append(tag)

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)

    def handle_endtag(self, tag):
        tag = tag.lower()
        if tag in {"script", "style", "iframe", "object", "embed", "form", "input", "button", "link", "meta"}:
            self.skip_depth = max(0, self.skip_depth - 1)
            return
        if tag in VOID_TAGS or tag not in ALLOWED_TAGS or self.skip_depth:
            return
        if tag in self.stack:
            while self.stack:
                open_tag = self.stack.pop()
                self.parts.append(f"</{open_tag}>")
                if open_tag == tag:
                    break

    def handle_data(self, data):
        if not self.skip_depth:
            self.parts.append(escape(data, quote=False))

    def result(self) -> str:
        while self.stack:
            self.parts.append(f"</{self.stack.pop()}>")
        return "".join(self.parts)


def sanitize_html(raw: str) -> str:
    parser = _Sanitizer()
    parser.feed(raw or "")
    parser.close()
    return parser.result()


def plain_text(raw_html: str, limit: int = 400) -> str:
    text = re.sub(r"<[^>]+>", " ", raw_html or "")
    text = re.sub(r"\s+", " ", text).strip()
    return text[:limit]


def reading_minutes(raw_html: str) -> int:
    words = len(re.findall(r"[A-Za-z0-9']+", plain_text(raw_html, 100000)))
    return max(1, math.ceil(words / 200))


# --------------------------------------------------------------------------------------
# Platform roles and permissions
# --------------------------------------------------------------------------------------

ADMIN_ROLES = {"owner", "admin"}
MOD_ROLES = {"owner", "admin", "moderator"}


def me() -> dict:
    return core.get_user(g.user_id) or {}


def is_admin(user: dict | None = None) -> bool:
    return (user or me()).get("role") in ADMIN_ROLES


def is_moderator(user: dict | None = None) -> bool:
    return (user or me()).get("role") in MOD_ROLES


def can_manage_platform(user: dict | None = None) -> bool:
    return is_admin(user)


def can_moderate_content(user: dict | None = None) -> bool:
    return is_moderator(user)


def can_suspend_user(user: dict | None = None) -> bool:
    return is_admin(user)


def can_publish_official(user: dict | None = None) -> bool:
    return is_admin(user)


def can_edit_blog(blog: dict, user_id: str, user: dict | None = None) -> bool:
    return blog.get("author_id") == user_id or is_moderator(user)


def log_admin(action: str, target: str = "", detail: str = "") -> None:
    with core.admin_logs_store.transaction() as rows:
        rows.append(
            {
                "id": core.new_id("alog"),
                "actor_id": g.user_id,
                "action": action,
                "target": target[:120],
                "detail": detail[:300],
                "created_at": core.now_iso(),
            }
        )
        if len(rows) > 2000:
            del rows[:-2000]


def require_admin():
    if not is_admin():
        abort(403)


def api_ok(data=None, status: int = 200):
    return core.ok(data, status)


def api_fail(message: str, status: int = 400, code: str | None = None):
    return core.fail(message, status, code)


# --------------------------------------------------------------------------------------
# Serialisation
# --------------------------------------------------------------------------------------


def blog_summary(blog: dict, viewer_id: str | None = None) -> dict:
    author = core.get_user(blog.get("author_id")) or {}
    return {
        "id": blog["id"],
        "title": blog.get("title", ""),
        "subtitle": blog.get("subtitle", ""),
        "excerpt": blog.get("excerpt") or plain_text(blog.get("content_html", ""), 180),
        "cover_url": blog.get("cover_url"),
        "author": core.public_user(author, viewer_id=viewer_id),
        "tags": blog.get("tags") or [],
        "category": blog.get("category", ""),
        "status": blog.get("status", "published"),
        "created_at": blog.get("created_at"),
        "published_at": blog.get("published_at"),
        "updated_at": blog.get("updated_at"),
        "views": blog.get("views", 0),
        "likes": len(blog.get("likes") or []),
        "liked": bool(viewer_id and viewer_id in (blog.get("likes") or [])),
        "comments": blog.get("comment_count", 0),
        "reading_minutes": blog.get("reading_minutes", 1),
        "featured": bool(blog.get("featured")),
        "removed": bool(blog.get("removed")),
        "bookmarked": bool(viewer_id and is_bookmarked(viewer_id, "blog", blog["id"])),
    }


def blog_detail(blog: dict, viewer_id: str | None = None) -> dict:
    data = blog_summary(blog, viewer_id)
    data["content_html"] = blog.get("content_html", "")
    data["can_edit"] = bool(viewer_id) and can_edit_blog(blog, viewer_id, core.get_user(viewer_id))
    return data


def post_summary(post: dict, viewer_id: str | None = None) -> dict:
    author = core.get_user(post.get("author_id")) or {}
    return {
        "id": post["id"],
        "title": post.get("title", ""),
        "excerpt": post.get("excerpt") or plain_text(post.get("body_html", ""), 200),
        "body_html": post.get("body_html", ""),
        "media": post.get("media") or [],
        "tags": post.get("tags") or [],
        "category": post.get("category", ""),
        "official": bool(post.get("official")),
        "pinned": bool(post.get("pinned")),
        "level": post.get("level", "normal"),
        "status": post.get("status", "published"),
        "author": core.public_user(author, viewer_id=viewer_id),
        "created_at": post.get("created_at"),
        "published_at": post.get("published_at"),
        "views": post.get("views", 0),
        "likes": len(post.get("likes") or []),
        "liked": bool(viewer_id and viewer_id in (post.get("likes") or [])),
        "reactions": post.get("reactions") or {},
        "comments": post.get("comment_count", 0),
        "bookmarked": bool(viewer_id and is_bookmarked(viewer_id, "post", post["id"])),
        "removed": bool(post.get("removed")),
    }


def comment_payload(row: dict, viewer_id: str | None = None) -> dict:
    author = core.get_user(row.get("user_id")) or {}
    return {
        "id": row["id"],
        "body": row.get("body", ""),
        "created_at": row.get("created_at"),
        "edited_at": row.get("edited_at"),
        "parent_id": row.get("parent_id"),
        "author": core.public_user(author, viewer_id=viewer_id),
        "likes": len(row.get("likes") or []),
        "liked": bool(viewer_id and viewer_id in (row.get("likes") or [])),
        "mine": bool(viewer_id and row.get("user_id") == viewer_id),
        "removed": bool(row.get("removed")),
    }


def poll_payload(poll: dict, viewer_id: str | None = None) -> dict:
    options = []
    my_votes = set()
    for option in poll.get("options") or []:
        voters = option.get("votes") or []
        if viewer_id and viewer_id in voters:
            my_votes.add(option["id"])
        options.append({"id": option["id"], "text": option.get("text", ""), "votes": len(voters)})
    total = sum(option["votes"] for option in options)
    return {
        "id": poll["id"],
        "question": poll.get("question", ""),
        "options": options,
        "multiple": bool(poll.get("multiple")),
        "total_votes": total,
        "my_votes": sorted(my_votes),
        "closed": poll_closed(poll),
        "expires_at": poll.get("expires_at"),
        "creator_id": poll.get("creator_id"),
        "conversation_id": poll.get("conversation_id"),
        "created_at": poll.get("created_at"),
    }


def poll_closed(poll: dict) -> bool:
    if poll.get("closed"):
        return True
    expires = core.parse_iso(poll.get("expires_at"))
    return bool(expires and expires < datetime.now(timezone.utc))


def event_payload(event: dict, viewer_id: str | None = None) -> dict:
    organiser = core.get_user(event.get("creator_id")) or {}
    interested = event.get("interested") or []
    return {
        "id": event["id"],
        "title": event.get("title", ""),
        "description": event.get("description", ""),
        "cover_url": event.get("cover_url"),
        "starts_at": event.get("starts_at"),
        "location": event.get("location", ""),
        "link": event.get("link", ""),
        "organiser": core.public_user(organiser, viewer_id=viewer_id),
        "interested": len(interested),
        "going": bool(viewer_id and viewer_id in interested),
        "created_at": event.get("created_at"),
        "removed": bool(event.get("removed")),
    }


def report_payload(row: dict, viewer_id: str | None = None) -> dict:
    reporter = core.get_user(row.get("reporter_id")) or {}
    return {
        "id": row["id"],
        "target_type": row.get("target_type"),
        "target_id": row.get("target_id"),
        "reason": row.get("reason", ""),
        "details": row.get("details", ""),
        "status": row.get("status", "open"),
        "created_at": row.get("created_at"),
        "resolved_at": row.get("resolved_at"),
        "action": row.get("action", ""),
        "reporter": core.public_user(reporter, viewer_id=viewer_id),
        "target_label": row.get("target_label", ""),
    }


# --------------------------------------------------------------------------------------
# Bookmarks, follows, reactions
# --------------------------------------------------------------------------------------


def is_bookmarked(user_id: str, target_type: str, target_id: str) -> bool:
    return any(
        row["user_id"] == user_id and row["target_type"] == target_type and row["target_id"] == target_id
        for row in core.bookmarks_store.read()
    )


def toggle_bookmark(user_id: str, target_type: str, target_id: str) -> bool:
    with core.bookmarks_store.transaction() as rows:
        for index, row in enumerate(rows):
            if row["user_id"] == user_id and row["target_type"] == target_type and row["target_id"] == target_id:
                del rows[index]
                return False
        rows.append(
            {
                "user_id": user_id,
                "target_type": target_type,
                "target_id": target_id,
                "created_at": core.now_iso(),
            }
        )
        return True


def follow_state(follower_id: str, followee_id: str) -> bool:
    edges = core.followers_store.read().get("edges", [])
    return any(e["follower_id"] == follower_id and e["followee_id"] == followee_id for e in edges)


def toggle_follow(follower_id: str, followee_id: str) -> bool:
    with core.followers_store.transaction() as data:
        edges = data.setdefault("edges", [])
        for index, edge in enumerate(edges):
            if edge["follower_id"] == follower_id and edge["followee_id"] == followee_id:
                del edges[index]
                following = False
                break
        else:
            edges.append(
                {
                    "follower_id": follower_id,
                    "followee_id": followee_id,
                    "created_at": core.now_iso(),
                }
            )
            following = True
    with core.users_store.transaction() as users:
        for user in users:
            if user["id"] == follower_id:
                following_list = [u for u in user.get("following") or [] if u != followee_id]
                if following:
                    following_list.append(followee_id)
                user["following"] = following_list
            elif user["id"] == followee_id:
                follower_list = [u for u in user.get("followers") or [] if u != follower_id]
                if following:
                    follower_list.append(follower_id)
                user["followers"] = follower_list
    if following:
        actor = core.get_user(follower_id) or {}
        core.notify(
            followee_id,
            "system",
            f"{actor.get('display_name')} started following you",
            "Open your profile to see your followers.",
            {"kind": "follow", "user_id": follower_id},
        )
    return following


def toggle_reaction(target_type: str, target_id: str, user_id: str, emoji: str) -> dict:
    with core.reactions_store.transaction() as rows:
        for index, row in enumerate(rows):
            if (
                row["target_type"] == target_type
                and row["target_id"] == target_id
                and row["user_id"] == user_id
                and row["emoji"] == emoji
            ):
                del rows[index]
                break
        else:
            rows.append(
                {
                    "target_type": target_type,
                    "target_id": target_id,
                    "user_id": user_id,
                    "emoji": emoji,
                    "created_at": core.now_iso(),
                }
            )
    summary: dict[str, int] = {}
    for row in core.reactions_store.read():
        if row["target_type"] == target_type and row["target_id"] == target_id:
            summary[row["emoji"]] = summary.get(row["emoji"], 0) + 1
    return summary


def find_blog(blog_id: str) -> dict | None:
    for blog in core.blogs_store.read():
        if blog["id"] == blog_id and not blog.get("removed"):
            return blog
    return None


def find_post(post_id: str) -> dict | None:
    for post in core.public_posts_store.read():
        if post["id"] == post_id and not post.get("removed"):
            return post
    return None


def visible_blog(blog: dict, viewer_id: str | None) -> bool:
    if blog.get("removed"):
        return False
    if blog.get("status") == "published":
        return True
    return bool(viewer_id) and (blog.get("author_id") == viewer_id or is_moderator(core.get_user(viewer_id)))


def touch_blog_counters(blog_id: str, field: str, delta: int) -> None:
    with core.blogs_store.transaction() as rows:
        for row in rows:
            if row["id"] == blog_id:
                row[field] = max(0, int(row.get(field, 0)) + delta)
                break


# --------------------------------------------------------------------------------------
# Blog API
# --------------------------------------------------------------------------------------

MAX_TITLE = 140
MAX_BODY = 120_000


def _blog_payload(data: dict, author_id: str, existing: dict | None = None) -> tuple[dict | None, str | None]:
    title = core.clean_text(data.get("title"), MAX_TITLE)
    body_raw = data.get("content_html") or data.get("content") or ""
    if not isinstance(body_raw, str):
        return None, "Invalid article body"
    body = sanitize_html(body_raw)[:MAX_BODY]
    status = "published" if str(data.get("status") or "draft").lower() == "published" else "draft"
    if status == "published" and not title:
        return None, "Give your article a title before publishing"
    if status == "published" and len(plain_text(body, MAX_BODY)) < 20:
        return None, "Write at least a paragraph before publishing"
    tags = data.get("tags") or []
    if isinstance(tags, str):
        tags = [t.strip() for t in tags.split(",")]
    tags = [core.clean_text(t, 24).lower().lstrip("#") for t in tags if core.clean_text(t, 24)][:8]
    cover = data.get("cover_url") or ""
    if cover and not safe_url(cover, allow_relative=True):
        return None, "Invalid cover image URL"
    now = core.now_iso()
    record = existing or {
        "id": core.new_id("blog"),
        "author_id": author_id,
        "created_at": now,
        "views": 0,
        "likes": [],
        "comment_count": 0,
        "featured": False,
        "removed": False,
    }
    record.update(
        {
            "title": title or "Untitled draft",
            "subtitle": core.clean_text(data.get("subtitle"), 180),
            "content_html": body,
            "excerpt": plain_text(body, 200),
            "cover_url": cover or None,
            "tags": tags,
            "category": core.clean_text(data.get("category"), 40),
            "status": status,
            "updated_at": now,
            "reading_minutes": reading_minutes(body),
        }
    )
    if status == "published" and not record.get("published_at"):
        record["published_at"] = now
    return record, None


@social.route("/api/blogs", methods=["GET", "POST"])
def api_blogs():
    if request.method == "POST":
        if not g.get("user_id"):
            return api_fail("Sign in first", 401, "auth")
        data = request.get_json(silent=True) or {}
        record, error = _blog_payload(data, g.user_id)
        if error:
            return api_fail(error, 422, "invalid_blog")
        with core.blogs_store.transaction() as rows:
            rows.append(record)
        if record["status"] == "published":
            for follower in (core.get_user(record["author_id"]) or {}).get("followers") or []:
                core.notify(follower, "system", "New blog published", record["title"], {"kind": "blog", "blog_id": record["id"]})
        return api_ok({"blog": blog_detail(record, g.user_id)}, 201)

    viewer = g.get("user_id")
    scope = request.args.get("scope", "published")
    query = core.clean_text(request.args.get("q"), 80).lower()
    tag = core.clean_text(request.args.get("tag"), 24).lower()
    category = core.clean_text(request.args.get("category"), 40).lower()
    sort = request.args.get("sort", "latest")
    rows = []
    for blog in core.blogs_store.read():
        if blog.get("removed"):
            continue
        if scope == "mine":
            if blog.get("author_id") != viewer:
                continue
        elif scope == "drafts":
            if blog.get("author_id") != viewer or blog.get("status") != "draft":
                continue
        elif scope == "following":
            if not viewer or not follow_state(viewer, blog.get("author_id")):
                continue
            if blog.get("status") != "published":
                continue
        elif blog.get("status") != "published":
            continue
        if tag and tag not in (blog.get("tags") or []):
            continue
        if category and (blog.get("category") or "").lower() != category:
            continue
        if query and query not in (blog.get("title", "") + " " + blog.get("excerpt", "")).lower():
            continue
        rows.append(blog)
    if sort == "popular":
        rows.sort(key=lambda b: (len(b.get("likes") or []), b.get("views", 0)), reverse=True)
    elif sort == "trending":
        rows.sort(key=lambda b: (len(b.get("likes") or []) * 3 + b.get("comment_count", 0) * 4 + b.get("views", 0)), reverse=True)
    else:
        rows.sort(key=lambda b: b.get("published_at") or b.get("created_at") or "", reverse=True)
    return api_ok({"blogs": [blog_summary(b, viewer) for b in rows[:100]]})


@social.route("/api/blogs/<blog_id>", methods=["GET", "PATCH", "DELETE"])
def api_blog(blog_id):
    blog = find_blog(blog_id)
    if not blog:
        return api_fail("Article not found", 404, "not_found")
    viewer = g.get("user_id")
    if request.method == "GET":
        if not visible_blog(blog, viewer):
            return api_fail("Article not found", 404, "not_found")
        if viewer and viewer != blog.get("author_id"):
            touch_blog_counters(blog_id, "views", 1)
            blog = find_blog(blog_id) or blog
        return api_ok({"blog": blog_detail(blog, viewer)})

    if not viewer or not can_edit_blog(blog, viewer):
        return api_fail("You cannot edit this article", 403, "forbidden")

    if request.method == "DELETE":
        with core.blogs_store.transaction() as rows:
            rows[:] = [b for b in rows if b["id"] != blog_id]
        with core.blog_comments_store.transaction() as rows:
            rows[:] = [c for c in rows if c["blog_id"] != blog_id]
        return api_ok({"deleted": True})

    data = request.get_json(silent=True) or {}
    record, error = _blog_payload(data, blog["author_id"], existing=blog)
    if error:
        return api_fail(error, 422, "invalid_blog")
    with core.blogs_store.transaction() as rows:
        for index, row in enumerate(rows):
            if row["id"] == blog_id:
                rows[index] = record
                break
    return api_ok({"blog": blog_detail(record, viewer)})


@social.route("/api/blogs/<blog_id>/like", methods=["POST"])
def api_blog_like(blog_id):
    if not g.get("user_id"):
        return api_fail("Sign in first", 401, "auth")
    blog = find_blog(blog_id)
    if not blog:
        return api_fail("Article not found", 404, "not_found")
    with core.blogs_store.transaction() as rows:
        for row in rows:
            if row["id"] != blog_id:
                continue
            likes = list(row.get("likes") or [])
            if g.user_id in likes:
                likes.remove(g.user_id)
                liked = False
            else:
                likes.append(g.user_id)
                liked = True
            row["likes"] = likes
            break
    if liked and blog.get("author_id") != g.user_id:
        actor = me()
        core.notify(blog["author_id"], "system", f"{actor.get('display_name')} liked your blog", blog.get("title", ""), {"kind": "blog_like", "blog_id": blog_id})
    return api_ok({"liked": liked, "likes": len(likes)})


@social.route("/api/blogs/<blog_id>/comments", methods=["GET", "POST"])
def api_blog_comments(blog_id):
    blog = find_blog(blog_id)
    if not blog:
        return api_fail("Article not found", 404, "not_found")
    if request.method == "GET":
        rows = [c for c in core.blog_comments_store.read() if c["blog_id"] == blog_id and not c.get("removed")]
        rows.sort(key=lambda c: c.get("created_at") or "")
        return api_ok({"comments": [comment_payload(c, g.get("user_id")) for c in rows]})

    if not g.get("user_id"):
        return api_fail("Sign in first", 401, "auth")
    data = request.get_json(silent=True) or {}
    body = core.clean_text(data.get("body"), 2000)
    if not body:
        return api_fail("Write a comment first", 422, "empty")
    parent_id = core.clean_text(data.get("parent_id"), 64) or None
    if parent_id and not any(c["id"] == parent_id and c["blog_id"] == blog_id for c in core.blog_comments_store.read()):
        parent_id = None
    row = {
        "id": core.new_id("bc"),
        "blog_id": blog_id,
        "user_id": g.user_id,
        "parent_id": parent_id,
        "body": body,
        "likes": [],
        "created_at": core.now_iso(),
        "removed": False,
    }
    with core.blog_comments_store.transaction() as rows:
        rows.append(row)
    touch_blog_counters(blog_id, "comment_count", 1)
    if blog.get("author_id") != g.user_id:
        actor = me()
        core.notify(blog["author_id"], "system", f"{actor.get('display_name')} commented on your blog", body[:120], {"kind": "blog_comment", "blog_id": blog_id})
    if parent_id:
        parent = next((c for c in core.blog_comments_store.read() if c["id"] == parent_id), None)
        if parent and parent["user_id"] not in {g.user_id, blog.get("author_id")}:
            core.notify(parent["user_id"], "system", "New reply to your comment", body[:120], {"kind": "comment_reply", "blog_id": blog_id})
    core.socketio.emit("social:comment", {"target_type": "blog", "target_id": blog_id, "comment": comment_payload(row, None)}, room=f"blog:{blog_id}")
    return api_ok({"comment": comment_payload(row, g.user_id)}, 201)


@social.route("/api/blog-comments/<comment_id>", methods=["PATCH", "DELETE"])
def api_blog_comment(comment_id):
    if not g.get("user_id"):
        return api_fail("Sign in first", 401, "auth")
    row = next((c for c in core.blog_comments_store.read() if c["id"] == comment_id), None)
    if not row:
        return api_fail("Comment not found", 404, "not_found")
    if row["user_id"] != g.user_id and not is_moderator():
        return api_fail("You cannot change this comment", 403, "forbidden")
    if request.method == "DELETE":
        with core.blog_comments_store.transaction() as rows:
            rows[:] = [c for c in rows if c["id"] != comment_id]
        touch_blog_counters(row["blog_id"], "comment_count", -1)
        return api_ok({"deleted": True})
    data = request.get_json(silent=True) or {}
    body = core.clean_text(data.get("body"), 2000)
    if not body:
        return api_fail("Comment cannot be empty", 422, "empty")
    with core.blog_comments_store.transaction() as rows:
        for item in rows:
            if item["id"] == comment_id:
                item["body"] = body
                item["edited_at"] = core.now_iso()
                row = item
                break
    return api_ok({"comment": comment_payload(row, g.user_id)})


@social.route("/api/blog-comments/<comment_id>/like", methods=["POST"])
def api_blog_comment_like(comment_id):
    if not g.get("user_id"):
        return api_fail("Sign in first", 401, "auth")
    with core.blog_comments_store.transaction() as rows:
        for row in rows:
            if row["id"] != comment_id:
                continue
            likes = list(row.get("likes") or [])
            if g.user_id in likes:
                likes.remove(g.user_id)
                liked = False
            else:
                likes.append(g.user_id)
                liked = True
            row["likes"] = likes
            return api_ok({"liked": liked, "likes": len(likes)})
    return api_fail("Comment not found", 404, "not_found")


# --------------------------------------------------------------------------------------
# Universe posts (public announcements)
# --------------------------------------------------------------------------------------


def _post_payload(data: dict, author_id: str, existing: dict | None = None) -> tuple[dict | None, str | None]:
    title = core.clean_text(data.get("title"), MAX_TITLE)
    body = sanitize_html(data.get("body_html") or data.get("body") or "")[:MAX_BODY]
    status = "published" if str(data.get("status") or "published").lower() == "published" else "draft"
    if status == "published" and not title:
        return None, "Add a title before publishing"
    if status == "published" and not plain_text(body, MAX_BODY):
        return None, "Write something before publishing"
    media = []
    for item in data.get("media") or []:
        if not isinstance(item, dict):
            continue
        url = safe_url(item.get("url") or "", allow_relative=True)
        if not url:
            continue
        media.append({"url": url, "kind": item.get("kind") or "image"})
    media = media[:10]
    tags = data.get("tags") or []
    if isinstance(tags, str):
        tags = [t.strip() for t in tags.split(",")]
    tags = [core.clean_text(t, 24).lower().lstrip("#") for t in tags if core.clean_text(t, 24)][:8]
    now = core.now_iso()
    record = existing or {
        "id": core.new_id("post"),
        "author_id": author_id,
        "created_at": now,
        "views": 0,
        "likes": [],
        "comment_count": 0,
        "official": False,
        "pinned": False,
        "level": "normal",
        "removed": False,
    }
    record.update(
        {
            "title": title or "Untitled draft",
            "body_html": body,
            "excerpt": plain_text(body, 200),
            "media": media,
            "tags": tags,
            "category": core.clean_text(data.get("category"), 40),
            "status": status,
            "updated_at": now,
        }
    )
    if status == "published" and not record.get("published_at"):
        record["published_at"] = now
    return record, None


@social.route("/api/posts", methods=["GET", "POST"])
def api_posts():
    if request.method == "POST":
        if not g.get("user_id"):
            return api_fail("Sign in first", 401, "auth")
        record, error = _post_payload(request.get_json(silent=True) or {}, g.user_id)
        if error:
            return api_fail(error, 422, "invalid_post")
        with core.public_posts_store.transaction() as rows:
            rows.append(record)
        return api_ok({"post": post_summary(record, g.user_id)}, 201)

    viewer = g.get("user_id")
    query = core.clean_text(request.args.get("q"), 80).lower()
    tag = core.clean_text(request.args.get("tag"), 24).lower()
    kind = request.args.get("filter", "latest")
    rows = []
    for post in core.public_posts_store.read():
        if post.get("removed") or post.get("status") != "published":
            if not (viewer and post.get("author_id") == viewer):
                continue
        if tag and tag not in (post.get("tags") or []):
            continue
        if query and query not in (post.get("title", "") + " " + post.get("excerpt", "")).lower():
            continue
        if kind == "official" and not post.get("official"):
            continue
        if kind == "images" and not any(m.get("kind") == "image" for m in post.get("media") or []):
            continue
        if kind == "videos" and not any(m.get("kind") == "video" for m in post.get("media") or []):
            continue
        if kind == "following" and (not viewer or not follow_state(viewer, post.get("author_id"))):
            continue
        rows.append(post)
    if kind == "popular":
        rows.sort(key=lambda p: (len(p.get("likes") or []), p.get("views", 0)), reverse=True)
    elif kind == "trending":
        rows.sort(key=lambda p: (len(p.get("likes") or []) * 3 + p.get("comment_count", 0) * 5 + p.get("views", 0)), reverse=True)
    else:
        rows.sort(key=lambda p: p.get("published_at") or p.get("created_at") or "", reverse=True)
    rows.sort(key=lambda p: (bool(p.get("pinned")), ""), reverse=True)
    return api_ok({"posts": [post_summary(p, viewer) for p in rows[:100]]})


@social.route("/api/posts/<post_id>", methods=["GET", "PATCH", "DELETE"])
def api_post(post_id):
    post = find_post(post_id)
    if not post:
        return api_fail("Post not found", 404, "not_found")
    viewer = g.get("user_id")
    if request.method == "GET":
        if post.get("status") != "published" and post.get("author_id") != viewer and not is_moderator():
            return api_fail("Post not found", 404, "not_found")
        if viewer and viewer != post.get("author_id"):
            with core.public_posts_store.transaction() as rows:
                for row in rows:
                    if row["id"] == post_id:
                        row["views"] = int(row.get("views", 0)) + 1
                        post = row
                        break
        return api_ok({"post": post_summary(post, viewer)})

    if not viewer or (post.get("author_id") != viewer and not is_moderator()):
        return api_fail("You cannot change this post", 403, "forbidden")
    if request.method == "DELETE":
        with core.public_posts_store.transaction() as rows:
            rows[:] = [p for p in rows if p["id"] != post_id]
        with core.post_comments_store.transaction() as rows:
            rows[:] = [c for c in rows if c["post_id"] != post_id]
        return api_ok({"deleted": True})
    record, error = _post_payload(request.get_json(silent=True) or {}, post["author_id"], existing=post)
    if error:
        return api_fail(error, 422, "invalid_post")
    with core.public_posts_store.transaction() as rows:
        for index, row in enumerate(rows):
            if row["id"] == post_id:
                rows[index] = record
                break
    return api_ok({"post": post_summary(record, viewer)})


@social.route("/api/posts/<post_id>/like", methods=["POST"])
def api_post_like(post_id):
    if not g.get("user_id"):
        return api_fail("Sign in first", 401, "auth")
    post = find_post(post_id)
    if not post:
        return api_fail("Post not found", 404, "not_found")
    liked = False
    with core.public_posts_store.transaction() as rows:
        for row in rows:
            if row["id"] != post_id:
                continue
            likes = list(row.get("likes") or [])
            if g.user_id in likes:
                likes.remove(g.user_id)
            else:
                likes.append(g.user_id)
                liked = True
            row["likes"] = likes
            break
    if liked and post.get("author_id") != g.user_id:
        actor = me()
        core.notify(post["author_id"], "system", f"{actor.get('display_name')} liked your post", post.get("title", ""), {"kind": "post_like", "post_id": post_id})
    return api_ok({"liked": liked, "likes": len(likes)})


@social.route("/api/posts/<post_id>/react", methods=["POST"])
def api_post_react(post_id):
    if not g.get("user_id"):
        return api_fail("Sign in first", 401, "auth")
    if not find_post(post_id):
        return api_fail("Post not found", 404, "not_found")
    emoji = core.clean_text((request.get_json(silent=True) or {}).get("emoji"), 8)
    if emoji not in {"👍", "❤️", "😂", "🔥", "🎉", "👏"}:
        return api_fail("Unsupported reaction", 422, "invalid_reaction")
    summary = toggle_reaction("post", post_id, g.user_id, emoji)
    return api_ok({"reactions": summary})


@social.route("/api/posts/<post_id>/comments", methods=["GET", "POST"])
def api_post_comments(post_id):
    if not find_post(post_id):
        return api_fail("Post not found", 404, "not_found")
    if request.method == "GET":
        rows = [c for c in core.post_comments_store.read() if c["post_id"] == post_id and not c.get("removed")]
        rows.sort(key=lambda c: c.get("created_at") or "")
        return api_ok({"comments": [comment_payload(c, g.get("user_id")) for c in rows]})

    if not g.get("user_id"):
        return api_fail("Sign in first", 401, "auth")
    data = request.get_json(silent=True) or {}
    body = core.clean_text(data.get("body"), 2000)
    if not body:
        return api_fail("Write a comment first", 422, "empty")
    parent_id = core.clean_text(data.get("parent_id"), 64) or None
    row = {
        "id": core.new_id("pc"),
        "post_id": post_id,
        "user_id": g.user_id,
        "parent_id": parent_id,
        "body": body,
        "likes": [],
        "created_at": core.now_iso(),
        "removed": False,
    }
    with core.post_comments_store.transaction() as rows:
        rows.append(row)
    with core.public_posts_store.transaction() as rows:
        for post in rows:
            if post["id"] == post_id:
                post["comment_count"] = int(post.get("comment_count", 0)) + 1
                break
    post = find_post(post_id) or {}
    if post.get("author_id") != g.user_id:
        actor = me()
        core.notify(post["author_id"], "system", f"{actor.get('display_name')} commented on your post", body[:120], {"kind": "post_comment", "post_id": post_id})
    return api_ok({"comment": comment_payload(row, g.user_id)}, 201)


@social.route("/api/post-comments/<comment_id>", methods=["PATCH", "DELETE"])
def api_post_comment(comment_id):
    if not g.get("user_id"):
        return api_fail("Sign in first", 401, "auth")
    row = next((c for c in core.post_comments_store.read() if c["id"] == comment_id), None)
    if not row:
        return api_fail("Comment not found", 404, "not_found")
    if row["user_id"] != g.user_id and not is_moderator():
        return api_fail("You cannot change this comment", 403, "forbidden")
    if request.method == "DELETE":
        with core.post_comments_store.transaction() as rows:
            rows[:] = [c for c in rows if c["id"] != comment_id]
        with core.public_posts_store.transaction() as rows:
            for post in rows:
                if post["id"] == row["post_id"]:
                    post["comment_count"] = max(0, int(post.get("comment_count", 0)) - 1)
                    break
        return api_ok({"deleted": True})
    body = core.clean_text((request.get_json(silent=True) or {}).get("body"), 2000)
    if not body:
        return api_fail("Comment cannot be empty", 422, "empty")
    with core.post_comments_store.transaction() as rows:
        for item in rows:
            if item["id"] == comment_id:
                item["body"] = body
                item["edited_at"] = core.now_iso()
                row = item
                break
    return api_ok({"comment": comment_payload(row, g.user_id)})


@social.route("/api/post-comments/<comment_id>/like", methods=["POST"])
def api_post_comment_like(comment_id):
    if not g.get("user_id"):
        return api_fail("Sign in first", 401, "auth")
    with core.post_comments_store.transaction() as rows:
        for row in rows:
            if row["id"] != comment_id:
                continue
            likes = list(row.get("likes") or [])
            if g.user_id in likes:
                likes.remove(g.user_id)
                liked = False
            else:
                likes.append(g.user_id)
                liked = True
            row["likes"] = likes
            return api_ok({"liked": liked, "likes": len(likes)})
    return api_fail("Comment not found", 404, "not_found")


# --------------------------------------------------------------------------------------
# Following, bookmarks, search, creator profiles
# --------------------------------------------------------------------------------------


@social.route("/api/follow/<user_id>", methods=["POST"])
def api_follow(user_id):
    if not g.get("user_id"):
        return api_fail("Sign in first", 401, "auth")
    if user_id == g.user_id:
        return api_fail("You cannot follow yourself", 422, "invalid")
    target = core.get_user(user_id)
    if not target or target.get("suspended"):
        return api_fail("User not found", 404, "not_found")
    following = toggle_follow(g.user_id, user_id)
    return api_ok({"following": following, "followers": len((core.get_user(user_id) or {}).get("followers") or [])})


@social.route("/api/bookmarks", methods=["GET", "POST"])
def api_bookmarks():
    if not g.get("user_id"):
        return api_fail("Sign in first", 401, "auth")
    if request.method == "POST":
        data = request.get_json(silent=True) or {}
        target_type = data.get("target_type")
        target_id = core.clean_text(data.get("target_id"), 64)
        if target_type not in {"blog", "post"} or not target_id:
            return api_fail("Invalid bookmark", 422, "invalid")
        if target_type == "blog" and not find_blog(target_id):
            return api_fail("Article not found", 404, "not_found")
        if target_type == "post" and not find_post(target_id):
            return api_fail("Post not found", 404, "not_found")
        saved = toggle_bookmark(g.user_id, target_type, target_id)
        return api_ok({"bookmarked": saved})

    rows = [r for r in core.bookmarks_store.read() if r["user_id"] == g.user_id]
    items = []
    for row in rows:
        if row["target_type"] == "blog":
            blog = find_blog(row["target_id"])
            if blog:
                items.append({"type": "blog", "saved_at": row["created_at"], "item": blog_summary(blog, g.user_id)})
        else:
            post = find_post(row["target_id"])
            if post:
                items.append({"type": "post", "saved_at": row["created_at"], "item": post_summary(post, g.user_id)})
    items.sort(key=lambda item: item["saved_at"], reverse=True)
    return api_ok({"bookmarks": items})


@social.route("/api/search")
def api_search():
    query = core.clean_text(request.args.get("q"), 80).lower()
    if not query:
        return api_ok({"blogs": [], "posts": [], "people": [], "tags": []})
    viewer = g.get("user_id")
    blogs = [
        blog_summary(blog, viewer)
        for blog in core.blogs_store.read()
        if blog.get("status") == "published"
        and not blog.get("removed")
        and query in (blog.get("title", "") + " " + blog.get("excerpt", "") + " " + " ".join(blog.get("tags") or [])).lower()
    ][:20]
    posts = [
        post_summary(post, viewer)
        for post in core.public_posts_store.read()
        if post.get("status") == "published"
        and not post.get("removed")
        and query in (post.get("title", "") + " " + post.get("excerpt", "") + " " + " ".join(post.get("tags") or [])).lower()
    ][:20]
    people = [
        core.public_user(user, viewer_id=viewer)
        for user in core.all_users()
        if not user.get("suspended")
        and query in (user.get("username", "") + " " + (user.get("display_name") or "")).lower()
    ][:20]
    tags = sorted(
        {
            tag
            for blog in core.blogs_store.read()
            if blog.get("status") == "published"
            for tag in blog.get("tags") or []
            if query in tag
        }
    )[:20]
    return api_ok({"blogs": blogs, "posts": posts, "people": people, "tags": tags})


@social.route("/api/creators/<username>")
def api_creator(username):
    user = next((u for u in core.all_users() if u.get("username", "").lower() == username.lower()), None)
    if not user or user.get("suspended"):
        return api_fail("Creator not found", 404, "not_found")
    viewer = g.get("user_id")
    blogs = [
        blog_summary(blog, viewer)
        for blog in core.blogs_store.read()
        if blog.get("author_id") == user["id"] and blog.get("status") == "published" and not blog.get("removed")
    ]
    blogs.sort(key=lambda blog: blog.get("published_at") or "", reverse=True)
    posts = [
        post_summary(post, viewer)
        for post in core.public_posts_store.read()
        if post.get("author_id") == user["id"] and post.get("status") == "published" and not post.get("removed")
    ]
    posts.sort(key=lambda post: post.get("published_at") or "", reverse=True)
    likes = sum(len(blog.get("likes") or []) for blog in core.blogs_store.read() if blog.get("author_id") == user["id"])
    likes += sum(len(post.get("likes") or []) for post in core.public_posts_store.read() if post.get("author_id") == user["id"])
    return api_ok(
        {
            "creator": core.public_user(user, viewer_id=viewer),
            "blogs": blogs,
            "posts": posts,
            "likes_received": likes,
            "following": bool(viewer and follow_state(viewer, user["id"])),
        }
    )


# --------------------------------------------------------------------------------------
# Reports and moderation
# --------------------------------------------------------------------------------------

REPORT_TARGETS = {"blog", "post", "blog_comment", "post_comment", "profile"}


def _content_label(target_type: str, target_id: str) -> str:
    if target_type == "blog":
        return (find_blog(target_id) or {}).get("title", "")
    if target_type == "post":
        return (find_post(target_id) or {}).get("title", "")
    if target_type == "profile":
        return (core.get_user(target_id) or {}).get("username", "")
    return ""


@social.route("/api/reports", methods=["POST"])
def api_report_create():
    if not g.get("user_id"):
        return api_fail("Sign in first", 401, "auth")
    data = request.get_json(silent=True) or {}
    target_type = data.get("target_type")
    target_id = core.clean_text(data.get("target_id"), 64)
    reason = core.clean_text(data.get("reason"), 60) or "other"
    details = core.clean_text(data.get("details"), 500)
    if target_type not in REPORT_TARGETS or not target_id:
        return api_fail("Choose what you are reporting", 422, "invalid_target")
    row = {
        "id": core.new_id("rep"),
        "reporter_id": g.user_id,
        "target_type": target_type,
        "target_id": target_id,
        "target_label": _content_label(target_type, target_id),
        "reason": reason,
        "details": details,
        "status": "open",
        "created_at": core.now_iso(),
        "resolved_at": None,
        "action": "",
    }
    with core.reports_store.transaction() as rows:
        rows.append(row)
    for admin in core.all_users():
        if admin.get("role") in ADMIN_ROLES:
            core.notify(admin["id"], "system", "New content report", f"{target_type}: {reason}", {"kind": "report", "report_id": row["id"]})
    return api_ok({"report": report_payload(row, g.user_id)}, 201)


@social.route("/api/reports")
def api_reports_mine():
    if not g.get("user_id"):
        return api_fail("Sign in first", 401, "auth")
    rows = [row for row in core.reports_store.read() if row["reporter_id"] == g.user_id]
    rows.sort(key=lambda row: row["created_at"], reverse=True)
    return api_ok({"reports": [report_payload(row, g.user_id) for row in rows]})


def remove_content(target_type: str, target_id: str) -> bool:
    if target_type == "blog":
        with core.blogs_store.transaction() as rows:
            for row in rows:
                if row["id"] == target_id:
                    row["removed"] = True
                    return True
    elif target_type == "post":
        with core.public_posts_store.transaction() as rows:
            for row in rows:
                if row["id"] == target_id:
                    row["removed"] = True
                    return True
    elif target_type in {"blog_comment", "post_comment"}:
        store = core.blog_comments_store if target_type == "blog_comment" else core.post_comments_store
        with store.transaction() as rows:
            for row in rows:
                if row["id"] == target_id:
                    row["removed"] = True
                    return True
    return False


# --------------------------------------------------------------------------------------
# Platform administration
# --------------------------------------------------------------------------------------


@social.route("/api/admin/overview")
def api_admin_overview():
    if not is_admin():
        return api_fail("Administrators only", 403, "forbidden")
    users = core.all_users()
    blogs = core.blogs_store.read()
    posts = core.public_posts_store.read()
    reports = core.reports_store.read()
    cutoff = datetime.now(timezone.utc) - timedelta(days=1)
    active = sum(
        1
        for user in users
        if (core.parse_iso(user.get("last_active_at")) or datetime.min.replace(tzinfo=timezone.utc)) > cutoff
    )
    media = sum(1 for _ in core.FILES_DIR.glob("*")) + sum(1 for _ in core.PROFILE_DIR.glob("*"))
    return api_ok(
        {
            "stats": {
                "users": len(users),
                "active_24h": active,
                "suspended": sum(1 for user in users if user.get("suspended")),
                "groups": len(core.all_groups()),
                "blogs": sum(1 for blog in blogs if blog.get("status") == "published"),
                "drafts": sum(1 for blog in blogs if blog.get("status") == "draft"),
                "posts": sum(1 for post in posts if post.get("status") == "published"),
                "official": sum(1 for post in posts if post.get("official")),
                "media": media,
                "open_reports": sum(1 for report in reports if report.get("status") == "open"),
                "messages": len(core.messages_store.read()),
            },
            "recent_users": [
                core.public_user(user, viewer_id=g.user_id)
                for user in sorted(users, key=lambda user: user.get("created_at") or "", reverse=True)[:6]
            ],
            "recent_reports": [
                report_payload(report, g.user_id)
                for report in sorted(reports, key=lambda report: report.get("created_at") or "", reverse=True)[:6]
            ],
        }
    )


@social.route("/api/admin/users")
def api_admin_users():
    if not is_moderator():
        return api_fail("Staff only", 403, "forbidden")
    query = core.clean_text(request.args.get("q"), 80).lower()
    rows = []
    for user in core.all_users():
        haystack = (user.get("username", "") + " " + (user.get("display_name") or "") + " " + user.get("email", "")).lower()
        if query and query not in haystack:
            continue
        data = core.public_user(user, private=True, viewer_id=g.user_id)
        data["suspended"] = bool(user.get("suspended"))
        data["suspended_reason"] = user.get("suspended_reason", "")
        rows.append(data)
    rows.sort(key=lambda user: user.get("created_at") or "", reverse=True)
    return api_ok({"users": rows[:200]})


@social.route("/api/admin/users/<user_id>", methods=["POST"])
def api_admin_user_action(user_id):
    if not is_admin():
        return api_fail("Administrators only", 403, "forbidden")
    target = core.get_user(user_id)
    if not target:
        return api_fail("User not found", 404, "not_found")
    data = request.get_json(silent=True) or {}
    action = data.get("action")
    if target.get("role") == "owner" and target["id"] != g.user_id:
        return api_fail("The platform owner cannot be moderated", 403, "forbidden")

    if action == "suspend":
        if target["id"] == g.user_id:
            return api_fail("You cannot suspend yourself", 422, "invalid")
        reason = core.clean_text(data.get("reason"), 200)
        with core.users_store.transaction() as users:
            for user in users:
                if user["id"] == user_id:
                    user["suspended"] = True
                    user["suspended_reason"] = reason
                    break
        log_admin("suspend", target.get("username", user_id), reason)
        core.notify(user_id, "system", "Your account was suspended", reason or "Contact an administrator.", {"kind": "moderation"})
        return api_ok({"suspended": True})

    if action == "restore":
        with core.users_store.transaction() as users:
            for user in users:
                if user["id"] == user_id:
                    user["suspended"] = False
                    user["suspended_reason"] = ""
                    break
        log_admin("restore", target.get("username", user_id))
        core.notify(user_id, "system", "Your account was restored", "Welcome back.", {"kind": "moderation"})
        return api_ok({"suspended": False})

    if action == "role":
        role = data.get("role")
        if role not in {"user", "moderator", "admin"}:
            return api_fail("Unknown role", 422, "invalid_role")
        if target.get("role") == "owner":
            return api_fail("The owner role cannot be changed here", 403, "forbidden")
        with core.users_store.transaction() as users:
            for user in users:
                if user["id"] == user_id:
                    user["role"] = role
                    break
        log_admin("role", target.get("username", user_id), role)
        core.notify(user_id, "system", "Your platform role changed", f"You are now {role}.", {"kind": "moderation"})
        return api_ok({"role": role})

    if action == "warn":
        reason = core.clean_text(data.get("reason"), 200) or "Please review the community guidelines."
        log_admin("warn", target.get("username", user_id), reason)
        core.notify(user_id, "system", "Warning from BreadGram", reason, {"kind": "moderation"})
        return api_ok({"warned": True})

    return api_fail("Unknown action", 422, "invalid_action")


@social.route("/api/admin/reports")
def api_admin_reports():
    if not is_moderator():
        return api_fail("Staff only", 403, "forbidden")
    status = request.args.get("status", "open")
    rows = [row for row in core.reports_store.read() if status == "all" or row.get("status") == status]
    rows.sort(key=lambda row: row.get("created_at") or "", reverse=True)
    return api_ok({"reports": [report_payload(row, g.user_id) for row in rows[:200]]})


@social.route("/api/admin/reports/<report_id>", methods=["POST"])
def api_admin_report_action(report_id):
    if not is_moderator():
        return api_fail("Staff only", 403, "forbidden")
    data = request.get_json(silent=True) or {}
    action = data.get("action")
    row = next((item for item in core.reports_store.read() if item["id"] == report_id), None)
    if not row:
        return api_fail("Report not found", 404, "not_found")
    if action not in {"dismiss", "remove", "warn", "suspend"}:
        return api_fail("Unknown action", 422, "invalid_action")
    if action == "suspend" and not is_admin():
        return api_fail("Administrators only", 403, "forbidden")

    if action == "remove":
        remove_content(row["target_type"], row["target_id"])
        note = "Content removed"
    elif action == "warn":
        note = "Author warned"
        target_author = None
        if row["target_type"] == "blog":
            target_author = (find_blog(row["target_id"]) or {}).get("author_id")
        elif row["target_type"] == "post":
            target_author = (find_post(row["target_id"]) or {}).get("author_id")
        if target_author:
            core.notify(
                target_author,
                "system",
                "Warning from BreadGram",
                "Your content was reported. Please review the community guidelines.",
                {"kind": "moderation"},
            )
    elif action == "suspend":
        note = "Author suspended"
    else:
        note = "Report dismissed"

    with core.reports_store.transaction() as rows:
        for item in rows:
            if item["id"] == report_id:
                item["status"] = "dismissed" if action == "dismiss" else "resolved"
                item["action"] = action
                item["resolved_at"] = core.now_iso()
                item["resolved_by"] = g.user_id
                row = item
                break
    log_admin(f"report:{action}", report_id, row.get("reason", ""))
    core.notify(row["reporter_id"], "system", "Report reviewed", note, {"kind": "moderation", "report_id": report_id})
    return api_ok({"report": report_payload(row, g.user_id)})


@social.route("/api/admin/logs")
def api_admin_logs():
    if not is_admin():
        return api_fail("Administrators only", 403, "forbidden")
    by_id = core.users_by_id()
    rows = []
    for row in reversed(core.admin_logs_store.read()[-200:]):
        actor = by_id.get(row.get("actor_id")) or {}
        rows.append(
            {
                "id": row["id"],
                "action": row.get("action"),
                "target": row.get("target", ""),
                "detail": row.get("detail", ""),
                "created_at": row.get("created_at"),
                "actor": actor.get("display_name") or actor.get("username") or "system",
            }
        )
    return api_ok({"logs": rows})


# --------------------------------------------------------------------------------------
# Official platform announcements
# --------------------------------------------------------------------------------------

ANNOUNCEMENT_LEVELS = {"normal", "important", "maintenance", "emergency", "feature", "guidelines"}


@social.route("/api/admin/announcements", methods=["GET", "POST"])
def api_admin_announcements():
    if not is_admin():
        return api_fail("Administrators only", 403, "forbidden")
    if request.method == "GET":
        rows = sorted(core.platform_announcements_store.read(), key=lambda item: item.get("created_at") or "", reverse=True)
        return api_ok({"announcements": rows})
    data = request.get_json(silent=True) or {}
    title = core.clean_text(data.get("title"), MAX_TITLE)
    body = sanitize_html(data.get("body_html") or "")[:MAX_BODY]
    if not title or not plain_text(body):
        return api_fail("Title and body are required", 422, "invalid")
    level = data.get("level") if data.get("level") in ANNOUNCEMENT_LEVELS else "normal"
    row = {
        "id": core.new_id("ann"),
        "author_id": g.user_id,
        "title": title,
        "body_html": body,
        "level": level,
        "pinned": bool(data.get("pinned")),
        "created_at": core.now_iso(),
        "updated_at": core.now_iso(),
    }
    with core.platform_announcements_store.transaction() as rows:
        if row["pinned"]:
            for item in rows:
                item["pinned"] = False
        rows.append(row)
    for user in core.all_users():
        core.notify(user["id"], "system", f"BreadGram: {title}", plain_text(body, 120), {"kind": "official", "announcement_id": row["id"]})
    core.socketio.emit("social:announcement", row, room="broadcast")
    log_admin("announcement", row["id"], title)
    return api_ok({"announcement": row}, 201)


@social.route("/api/admin/announcements/<announcement_id>", methods=["PATCH", "DELETE"])
def api_admin_announcement(announcement_id):
    if not is_admin():
        return api_fail("Administrators only", 403, "forbidden")
    row = next((item for item in core.platform_announcements_store.read() if item["id"] == announcement_id), None)
    if not row:
        return api_fail("Announcement not found", 404, "not_found")
    if request.method == "DELETE":
        with core.platform_announcements_store.transaction() as rows:
            rows[:] = [item for item in rows if item["id"] != announcement_id]
        log_admin("announcement_delete", announcement_id)
        return api_ok({"deleted": True})
    data = request.get_json(silent=True) or {}
    with core.platform_announcements_store.transaction() as rows:
        for item in rows:
            if item["id"] != announcement_id:
                continue
            if "title" in data:
                item["title"] = core.clean_text(data.get("title"), MAX_TITLE) or item["title"]
            if "body_html" in data:
                item["body_html"] = sanitize_html(data.get("body_html") or "")[:MAX_BODY]
            if "level" in data and data["level"] in ANNOUNCEMENT_LEVELS:
                item["level"] = data["level"]
            if "pinned" in data:
                pinned = bool(data["pinned"])
                if pinned:
                    for other in rows:
                        other["pinned"] = False
                item["pinned"] = pinned
            item["updated_at"] = core.now_iso()
            row = item
            break
    log_admin("announcement_edit", announcement_id)
    return api_ok({"announcement": row})


@social.route("/api/announcements")
def api_announcements():
    rows = sorted(core.platform_announcements_store.read(), key=lambda item: item.get("created_at") or "", reverse=True)
    return api_ok({"announcements": rows[:20]})


# --------------------------------------------------------------------------------------
# Polls and events
# --------------------------------------------------------------------------------------


@social.route("/api/polls", methods=["GET", "POST"])
def api_polls():
    viewer = g.get("user_id")
    if request.method == "POST":
        if not viewer:
            return api_fail("Sign in first", 401, "auth")
        data = request.get_json(silent=True) or {}
        question = core.clean_text(data.get("question"), 160)
        options = [core.clean_text(o, 80) for o in (data.get("options") or []) if core.clean_text(o, 80)]
        if not question or len(options) < 2:
            return api_fail("A poll needs a question and at least two options", 422, "invalid_poll")
        options = options[:10]
        conversation_id = core.clean_text(data.get("conversation_id"), 64) or None
        if conversation_id:
            conv = core.find_conversation(conversation_id)
            if not conv or viewer not in conv.get("participants", []):
                return api_fail("Conversation not found", 404, "not_found")
            group = core.group_by_conversation(conversation_id)
            if group and not core.group_can(group, viewer, "create_polls"):
                return api_fail("Only admins can create polls in this group", 403, "forbidden")
        hours = 0
        try:
            hours = max(0, min(24 * 30, int(data.get("expires_in_hours") or 0)))
        except (TypeError, ValueError):
            hours = 0
        poll = {
            "id": core.new_id("poll"),
            "creator_id": viewer,
            "conversation_id": conversation_id,
            "question": question,
            "options": [{"id": core.new_id("opt"), "text": text, "votes": []} for text in options],
            "multiple": bool(data.get("multiple")),
            "expires_at": (
                (datetime.now(timezone.utc) + timedelta(hours=hours)).replace(microsecond=0).isoformat().replace("+00:00", "Z")
                if hours
                else None
            ),
            "closed": False,
            "created_at": core.now_iso(),
        }
        with core.polls_store.transaction() as rows:
            rows.append(poll)
        if conversation_id:
            core.send_message_core(
                viewer,
                {
                    "conversation_id": conversation_id,
                    "type": "text",
                    "content": f"Poll: {question}",
                    "_poll_id": poll["id"],
                },
            )
            message = next(
                (m for m in reversed(core.messages_store.read()) if m.get("poll_id") == poll["id"]),
                None,
            )
            if message:
                conv = core.find_conversation(conversation_id)
                core.broadcast_message(message, conv)
        return api_ok({"poll": poll_payload(poll, viewer)}, 201)

    conversation_id = core.clean_text(request.args.get("conversation_id"), 64) or None
    rows = [
        p
        for p in core.polls_store.read()
        if (conversation_id and p.get("conversation_id") == conversation_id)
        or (not conversation_id and not p.get("conversation_id"))
    ]
    rows.sort(key=lambda p: p.get("created_at") or "", reverse=True)
    return api_ok({"polls": [poll_payload(p, viewer) for p in rows]})


@social.route("/api/polls/<poll_id>/vote", methods=["POST"])
def api_poll_vote(poll_id):
    if not g.get("user_id"):
        return api_fail("Sign in first", 401, "auth")
    poll = next((p for p in core.polls_store.read() if p["id"] == poll_id), None)
    if not poll:
        return api_fail("Poll not found", 404, "not_found")
    if poll_closed(poll):
        return api_fail("This poll is closed", 422, "closed")
    if poll.get("conversation_id"):
        conv = core.find_conversation(poll["conversation_id"])
        if not conv or g.user_id not in conv.get("participants", []):
            return api_fail("Poll not found", 404, "not_found")
    data = request.get_json(silent=True) or {}
    wanted = [core.clean_text(v, 64) for v in (data.get("option_ids") or []) if core.clean_text(v, 64)]
    if not wanted:
        return api_fail("Choose an option", 422, "no_option")
    if not poll.get("multiple"):
        wanted = wanted[:1]
    with core.polls_store.transaction() as rows:
        for row in rows:
            if row["id"] != poll_id:
                continue
            for option in row["options"]:
                votes = [v for v in option.get("votes") or [] if v != g.user_id]
                if option["id"] in wanted:
                    votes.append(g.user_id)
                option["votes"] = votes
            poll = row
            break
    return api_ok({"poll": poll_payload(poll, g.user_id)})


@social.route("/api/events", methods=["GET", "POST"])
def api_events():
    viewer = g.get("user_id")
    if request.method == "POST":
        if not viewer:
            return api_fail("Sign in first", 401, "auth")
        data = request.get_json(silent=True) or {}
        title = core.clean_text(data.get("title"), MAX_TITLE)
        starts_at = core.clean_text(data.get("starts_at"), 40)
        if not title or not starts_at:
            return api_fail("Events need a title and a date", 422, "invalid_event")
        cover = safe_url(data.get("cover_url") or "", allow_relative=True) or None
        event = {
            "id": core.new_id("evt"),
            "creator_id": viewer,
            "title": title,
            "description": core.clean_text(data.get("description"), 2000),
            "cover_url": cover,
            "starts_at": starts_at,
            "location": core.clean_text(data.get("location"), 160),
            "link": safe_url(data.get("link") or "") or "",
            "interested": [viewer],
            "created_at": core.now_iso(),
            "removed": False,
        }
        with core.events_store.transaction() as rows:
            rows.append(event)
        return api_ok({"event": event_payload(event, viewer)}, 201)

    rows = [e for e in core.events_store.read() if not e.get("removed")]
    rows.sort(key=lambda e: e.get("starts_at") or "")
    return api_ok({"events": [event_payload(e, viewer) for e in rows]})


@social.route("/api/events/<event_id>/interest", methods=["POST"])
def api_event_interest(event_id):
    if not g.get("user_id"):
        return api_fail("Sign in first", 401, "auth")
    with core.events_store.transaction() as rows:
        for row in rows:
            if row["id"] != event_id:
                continue
            people = list(row.get("interested") or [])
            if g.user_id in people:
                people.remove(g.user_id)
                going = False
            else:
                people.append(g.user_id)
                going = True
            row["interested"] = people
            return api_ok({"going": going, "interested": len(people)})
    return api_fail("Event not found", 404, "not_found")


# --------------------------------------------------------------------------------------
# Pages
# --------------------------------------------------------------------------------------


def social_context(**extra) -> dict:
    user = me() if g.get("user_id") else None
    unread = 0
    if user:
        unread = sum(1 for n in core.notifications_store.read() if n["user_id"] == user["id"] and not n.get("read"))
    pinned = next((a for a in core.platform_announcements_store.read() if a.get("pinned")), None)
    data = {
        "me": core.public_user(user, private=True) if user else None,
        "unread_notifications": unread,
        "pinned_announcement": pinned,
        "nav_active": "",
    }
    data.update(extra)
    return data


def require_login_page():
    if not g.get("user_id"):
        return redirect(url_for("login_page", next=request.path))
    return None


@social.route("/blogs")
def blogs_page():
    redirect_response = require_login_page()
    if redirect_response:
        return redirect_response
    viewer = g.user_id
    published = [b for b in core.blogs_store.read() if b.get("status") == "published" and not b.get("removed")]
    published.sort(key=lambda b: b.get("published_at") or "", reverse=True)
    mine = [b for b in core.blogs_store.read() if b.get("author_id") == viewer]
    drafts = [b for b in mine if b.get("status") == "draft"]
    trending = sorted(published, key=lambda b: len(b.get("likes") or []) * 3 + b.get("views", 0), reverse=True)[:8]
    followed = [b for b in published if follow_state(viewer, b.get("author_id"))][:8]
    categories = sorted({b.get("category") for b in published if b.get("category")})
    return render_template(
        "blogs.html",
        **social_context(
            nav_active="blogs",
            blogs=[blog_summary(b, viewer) for b in published[:24]],
            trending=[blog_summary(b, viewer) for b in trending],
            followed=[blog_summary(b, viewer) for b in followed],
            mine=[blog_summary(b, viewer) for b in mine[:12]],
            drafts=[blog_summary(b, viewer) for b in drafts],
            categories=categories,
        ),
    )


@social.route("/blogs/new")
@social.route("/blogs/<blog_id>/edit")
def blog_editor_page(blog_id: str | None = None):
    redirect_response = require_login_page()
    if redirect_response:
        return redirect_response
    blog = None
    if blog_id:
        blog = find_blog(blog_id)
        if not blog or not can_edit_blog(blog, g.user_id):
            abort(404)
    return render_template("blog_editor.html", **social_context(nav_active="blogs", blog=blog_detail(blog, g.user_id) if blog else None))


@social.route("/blogs/<blog_id>")
def blog_page(blog_id):
    redirect_response = require_login_page()
    if redirect_response:
        return redirect_response
    blog = find_blog(blog_id)
    if not blog or not visible_blog(blog, g.user_id):
        abort(404)
    if blog.get("author_id") != g.user_id:
        touch_blog_counters(blog_id, "views", 1)
        blog = find_blog(blog_id) or blog
    author = core.get_user(blog["author_id"]) or {}
    related = [
        blog_summary(b, g.user_id)
        for b in core.blogs_store.read()
        if b.get("status") == "published"
        and not b.get("removed")
        and b["id"] != blog_id
        and b.get("author_id") == blog.get("author_id")
    ][:4]
    return render_template(
        "blog_view.html",
        **social_context(
            nav_active="blogs",
            blog=blog_detail(blog, g.user_id),
            author=core.public_user(author, viewer_id=g.user_id),
            following=follow_state(g.user_id, blog["author_id"]) if blog.get("author_id") != g.user_id else False,
            related=related,
        ),
    )


@social.route("/universe")
def universe_page():
    redirect_response = require_login_page()
    if redirect_response:
        return redirect_response
    viewer = g.user_id
    posts = [p for p in core.public_posts_store.read() if p.get("status") == "published" and not p.get("removed")]
    posts.sort(key=lambda p: p.get("published_at") or "", reverse=True)
    posts.sort(key=lambda p: bool(p.get("pinned")), reverse=True)
    blogs = [b for b in core.blogs_store.read() if b.get("status") == "published" and not b.get("removed")]
    trending_blogs = sorted(blogs, key=lambda b: len(b.get("likes") or []) * 3 + b.get("views", 0), reverse=True)[:8]
    creators = sorted(
        [u for u in core.all_users() if not u.get("suspended") and (u.get("followers") or [])],
        key=lambda u: len(u.get("followers") or []),
        reverse=True,
    )[:8]
    events = sorted([e for e in core.events_store.read() if not e.get("removed")], key=lambda e: e.get("starts_at") or "")[:6]
    polls = [p for p in core.polls_store.read() if not p.get("conversation_id")]
    polls.sort(key=lambda p: p.get("created_at") or "", reverse=True)
    official = sorted(core.platform_announcements_store.read(), key=lambda a: a.get("created_at") or "", reverse=True)
    return render_template(
        "universe.html",
        **social_context(
            nav_active="universe",
            posts=[post_summary(p, viewer) for p in posts[:20]],
            trending_blogs=[blog_summary(b, viewer) for b in trending_blogs],
            creators=[core.public_user(u, viewer_id=viewer) for u in creators],
            events=[event_payload(e, viewer) for e in events],
            polls=[poll_payload(p, viewer) for p in polls[:4]],
            official=official[:6],
            tags=sorted({t for p in posts for t in p.get("tags") or []})[:20],
        ),
    )


@social.route("/u/<username>")
def creator_page(username):
    redirect_response = require_login_page()
    if redirect_response:
        return redirect_response
    user = next((u for u in core.all_users() if u.get("username", "").lower() == username.lower()), None)
    if not user or user.get("suspended"):
        abort(404)
    viewer = g.user_id
    blogs = [
        blog_summary(b, viewer)
        for b in core.blogs_store.read()
        if b.get("author_id") == user["id"] and b.get("status") == "published" and not b.get("removed")
    ]
    blogs.sort(key=lambda b: b.get("published_at") or "", reverse=True)
    posts = [
        post_summary(p, viewer)
        for p in core.public_posts_store.read()
        if p.get("author_id") == user["id"] and p.get("status") == "published" and not p.get("removed")
    ]
    posts.sort(key=lambda p: p.get("published_at") or "", reverse=True)
    likes = sum(len(b.get("likes") or []) for b in core.blogs_store.read() if b.get("author_id") == user["id"])
    likes += sum(len(p.get("likes") or []) for p in core.public_posts_store.read() if p.get("author_id") == user["id"])
    return render_template(
        "creator.html",
        **social_context(
            nav_active="profile",
            creator=core.public_user(user, viewer_id=viewer),
            blogs=blogs,
            posts=posts,
            likes_received=likes,
            following=follow_state(viewer, user["id"]) if user["id"] != viewer else False,
            is_self=user["id"] == viewer,
        ),
    )


@social.route("/admin")
def admin_page():
    if not g.get("user_id"):
        return redirect(url_for("login_page", next="/admin"))
    if not is_moderator():
        abort(403)
    return render_template("admin.html", **social_context(nav_active="admin", admin=me()))


@social.route("/universe/new")
def post_composer_page():
    redirect_response = require_login_page()
    if redirect_response:
        return redirect_response
    kind = request.args.get("kind")
    kind = kind if kind in ("post", "poll", "event") else "post"
    return render_template(
        "post_editor.html",
        **social_context(nav_active="universe", post=None, composer_kind=kind)
    )


# --------------------------------------------------------------------------------------
# Blueprint registration
# --------------------------------------------------------------------------------------


def register_social(module):
    """Attach the blueprint to the Flask app inside the chat module."""
    global core
    core = module
    flask_app = module.app
    flask_app.register_blueprint(social)

    @flask_app.context_processor
    def inject_social_helpers():
        return {"social_url": url_for}

    flask_app.jinja_env.filters["safe_article"] = lambda value: Markup(sanitize_html(value or ""))
    flask_app.jinja_env.filters["time_ago"] = _time_ago
    flask_app.jinja_env.globals["time_ago"] = _time_ago


def _time_ago(value) -> str:
    moment = core.parse_iso(value)
    if not moment:
        return ""
    delta = datetime.now(timezone.utc) - moment
    seconds = int(delta.total_seconds())
    if seconds < 60:
        return "just now"
    if seconds < 3600:
        return f"{seconds // 60}m ago"
    if seconds < 86400:
        return f"{seconds // 3600}h ago"
    if seconds < 86400 * 7:
        return f"{seconds // 86400}d ago"
    return moment.strftime("%d %b %Y")
