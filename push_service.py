"""Web Push delivery for Breadgram.

Subscriptions, preferences and the retry outbox live in JSON files next to the
rest of the application data. The VAPID key pair is stored outside the static
directory so the private key is never served to browsers.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

from jsonstore import JsonStore

log = logging.getLogger("breadgram.push")

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = Path(os.environ.get("BREADGRAM_DATA_DIR") or (BASE_DIR / "data"))
DATA_DIR.mkdir(parents=True, exist_ok=True)

PRIVATE_KEY_PATH = Path(
    os.environ.get("VAPID_PRIVATE_KEY_PATH") or (DATA_DIR / "vapid_private.pem")
)
PUBLIC_KEY_PATH = Path(
    os.environ.get("VAPID_PUBLIC_KEY_PATH") or (DATA_DIR / "vapid_public.txt")
)
PUSH_TIMEOUT = float(os.environ.get("PUSH_TIMEOUT", "8"))
VAPID_SUBJECT = os.environ.get("VAPID_SUBJECT") or "mailto:admin@breadgram.local"

subscriptions_store = JsonStore(DATA_DIR / "push_subscriptions.json", list)
preferences_store = JsonStore(DATA_DIR / "push_preferences.json", dict)
outbox_store = JsonStore(DATA_DIR / "push_outbox.json", list)

# Notification kinds a user can switch off. Anything not listed is always sent.
TOGGLEABLE_KINDS = (
    "message",
    "group_message",
    "call",
    "missed_call",
    "status_reply",
    "follow",
    "blog_comment",
    "blog_like",
    "post_comment",
    "post_like",
    "group_member",
    "official",
)

MAX_ATTEMPTS = 5
RETRY_BASE_SECONDS = 60


def now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


# --------------------------------------------------------------------------------------
# VAPID keys
# --------------------------------------------------------------------------------------


def get_public_key() -> str:
    env_key = (os.environ.get("VAPID_PUBLIC_KEY") or "").strip()
    if env_key:
        return env_key
    if PUBLIC_KEY_PATH.exists():
        return PUBLIC_KEY_PATH.read_text(encoding="utf-8").strip()
    return ""


def get_private_key_pem() -> str:
    env_key = (os.environ.get("VAPID_PRIVATE_KEY") or "").strip()
    if env_key:
        return env_key
    if PRIVATE_KEY_PATH.exists():
        return PRIVATE_KEY_PATH.read_text(encoding="utf-8")
    return ""


def keys_configured() -> bool:
    return bool(get_public_key() and get_private_key_pem())


def generate_keys(force: bool = False) -> dict:
    """Create a VAPID key pair on disk. Existing keys are reused unless forced."""
    if keys_configured() and not force:
        return {"created": False, "public_key": get_public_key()}
    from py_vapid import Vapid02
    from cryptography.hazmat.primitives import serialization

    vapid = Vapid02()
    vapid.generate_keys()
    private_pem = vapid.private_key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    )
    public_raw = vapid.public_key.public_bytes(
        encoding=serialization.Encoding.X962,
        format=serialization.PublicFormat.UncompressedPoint,
    )
    import base64

    public_key = base64.urlsafe_b64encode(public_raw).rstrip(b"=").decode("ascii")
    PRIVATE_KEY_PATH.write_bytes(private_pem)
    with contextlib.suppress(OSError):
        os.chmod(PRIVATE_KEY_PATH, 0o600)
    PUBLIC_KEY_PATH.write_text(public_key + "\n", encoding="utf-8")
    return {"created": True, "public_key": public_key}


# --------------------------------------------------------------------------------------
# Subscriptions
# --------------------------------------------------------------------------------------


def _valid_subscription(subscription: dict) -> bool:
    if not isinstance(subscription, dict):
        return False
    endpoint = subscription.get("endpoint")
    keys = subscription.get("keys") or {}
    if not isinstance(endpoint, str) or not endpoint.startswith("https://"):
        return False
    if len(endpoint) > 2000:
        return False
    return bool(keys.get("p256dh") and keys.get("auth"))


def save_subscription(user_id: str, subscription: dict, user_agent: str = "", label: str = "") -> dict:
    if not _valid_subscription(subscription):
        raise ValueError("Invalid push subscription")
    endpoint = subscription["endpoint"]
    keys = subscription["keys"]
    with subscriptions_store.transaction() as rows:
        for row in rows:
            if row.get("endpoint") == endpoint:
                row.update(
                    {
                        "user_id": user_id,
                        "p256dh": keys["p256dh"],
                        "auth": keys["auth"],
                        "updated_at": now_iso(),
                        "user_agent": user_agent or row.get("user_agent", ""),
                        "label": label or row.get("label", ""),
                        "active": True,
                    }
                )
                return row
        row = {
            "id": "sub_" + uuid.uuid4().hex,
            "user_id": user_id,
            "endpoint": endpoint,
            "p256dh": keys["p256dh"],
            "auth": keys["auth"],
            "user_agent": user_agent[:240],
            "label": label[:60],
            "created_at": now_iso(),
            "updated_at": now_iso(),
            "active": True,
        }
        rows.append(row)
        return row


def get_active_subscriptions(user_id: str) -> list[dict]:
    return [
        row
        for row in subscriptions_store.read()
        if row.get("user_id") == user_id and row.get("active", True)
    ]


def remove_subscription(user_id: str, endpoint: str) -> int:
    removed = 0
    with subscriptions_store.transaction() as rows:
        keep = []
        for row in rows:
            if row.get("user_id") == user_id and row.get("endpoint") == endpoint:
                removed += 1
                continue
            keep.append(row)
        rows[:] = keep
    return removed


def remove_invalid_subscription(endpoint: str) -> bool:
    removed = False
    with subscriptions_store.transaction() as rows:
        keep = []
        for row in rows:
            if row.get("endpoint") == endpoint:
                removed = True
                continue
            keep.append(row)
        rows[:] = keep
    return removed


def deactivate_subscription(endpoint: str) -> None:
    with subscriptions_store.transaction() as rows:
        for row in rows:
            if row.get("endpoint") == endpoint:
                row["active"] = False
                row["updated_at"] = now_iso()


def subscription_count(user_id: str) -> int:
    return len(get_active_subscriptions(user_id))


# --------------------------------------------------------------------------------------
# Preferences
# --------------------------------------------------------------------------------------


def get_preferences(user_id: str) -> dict:
    data = preferences_store.read() or {}
    stored = data.get(user_id) or {}
    kinds = {kind: bool(stored.get("kinds", {}).get(kind, True)) for kind in TOGGLEABLE_KINDS}
    return {
        "enabled": bool(stored.get("enabled", True)),
        "kinds": kinds,
        "message_preview": bool(stored.get("message_preview", False)),
        "updated_at": stored.get("updated_at", ""),
    }


def set_preferences(user_id: str, updates: dict) -> dict:
    with preferences_store.transaction() as data:
        current = data.get(user_id) or {"enabled": True, "kinds": {}, "message_preview": False}
        if "enabled" in updates:
            current["enabled"] = bool(updates["enabled"])
        if "message_preview" in updates:
            current["message_preview"] = bool(updates["message_preview"])
        incoming = updates.get("kinds")
        if isinstance(incoming, dict):
            kinds = dict(current.get("kinds") or {})
            for kind, value in incoming.items():
                if kind in TOGGLEABLE_KINDS:
                    kinds[kind] = bool(value)
            current["kinds"] = kinds
        current["updated_at"] = now_iso()
        data[user_id] = current
        return current


def wants_push(user_id: str, kind: str) -> bool:
    prefs = get_preferences(user_id)
    if not prefs["enabled"]:
        return False
    if kind in TOGGLEABLE_KINDS and not prefs["kinds"].get(kind, True):
        return False
    return True


# --------------------------------------------------------------------------------------
# Sending
# --------------------------------------------------------------------------------------


def _subscription_info(row: dict) -> dict:
    return {
        "endpoint": row["endpoint"],
        "keys": {"p256dh": row["p256dh"], "auth": row["auth"]},
    }


def _vapid_signer():
    """pywebpush treats a string as base64 DER, so hand it a Vapid object."""
    from py_vapid import Vapid

    pem = get_private_key_pem()
    if not pem:
        raise RuntimeError("No VAPID private key configured")
    return Vapid.from_pem(pem.encode("utf-8") if isinstance(pem, str) else pem)


def send_push_to_subscription(subscription: dict, payload: dict) -> dict:
    """Send one push message. Returns the delivery attempt result."""
    from pywebpush import WebPushException, webpush

    info = subscription
    if "p256dh" in subscription:
        info = _subscription_info(subscription)
    try:
        response = webpush(
            subscription_info=info,
            data=json.dumps(payload, separators=(",", ":")),
            vapid_private_key=_vapid_signer(),
            vapid_claims={"sub": VAPID_SUBJECT},
            timeout=PUSH_TIMEOUT,
        )
        return {
            "ok": True,
            "status": getattr(response, "status_code", 201),
            "endpoint": info["endpoint"],
        }
    except WebPushException as exc:
        status = getattr(getattr(exc, "response", None), "status_code", None)
        body = ""
        try:
            body = (exc.response.text or "")[:200] if exc.response is not None else ""
        except Exception:  # pragma: no cover - defensive
            body = ""
        gone = status in (404, 410)
        if gone:
            remove_invalid_subscription(info["endpoint"])
        return {
            "ok": False,
            "status": status,
            "endpoint": info["endpoint"],
            "error": str(exc)[:300],
            "body": body,
            "gone": gone,
        }
    except Exception as exc:  # network errors, bad keys, missing library
        log.warning("push send failed: %s", exc)
        return {"ok": False, "status": None, "endpoint": info["endpoint"], "error": str(exc)[:300], "gone": False}


def send_push_to_user(user_id: str, payload: dict) -> dict:
    if not keys_configured():
        return {"sent": 0, "failed": 0, "results": [], "reason": "no_vapid_keys"}
    rows = get_active_subscriptions(user_id)
    results = [send_push_to_subscription(row, payload) for row in rows]
    sent = sum(1 for r in results if r["ok"])
    return {"sent": sent, "failed": len(results) - sent, "results": results}


def send_push_to_many(user_ids, payload: dict) -> dict:
    total = {"sent": 0, "failed": 0, "users": 0}
    for user_id in dict.fromkeys(user_ids):
        result = send_push_to_user(user_id, payload)
        total["sent"] += result["sent"]
        total["failed"] += result["failed"]
        total["users"] += 1
    return total


# --------------------------------------------------------------------------------------
# Outbox (retry queue for temporary failures)
# --------------------------------------------------------------------------------------


def queue_push(user_ids, payload: dict, kind: str = "system") -> dict:
    job = {
        "id": "job_" + uuid.uuid4().hex,
        "user_ids": list(dict.fromkeys(user_ids)),
        "payload": payload,
        "kind": kind,
        "created_at": now_iso(),
        "attempts": 0,
        "next_attempt": now_iso(),
        "status": "pending",
        "last_error": "",
    }
    with outbox_store.transaction() as jobs:
        jobs.append(job)
    return job


def _due(job: dict) -> bool:
    if job.get("status") != "pending":
        return False
    try:
        moment = datetime.fromisoformat(job["next_attempt"].replace("Z", "+00:00"))
    except (KeyError, ValueError):
        return True
    return moment <= datetime.now(timezone.utc)


def process_outbox(limit: int = 25) -> dict:
    """Send due jobs once each, with bounded exponential backoff."""
    processed = sent = failed = 0
    with outbox_store.transaction() as jobs:
        for job in jobs:
            if processed >= limit:
                break
            if not _due(job):
                continue
            processed += 1
            result = send_push_to_many(job["user_ids"], job["payload"])
            job["attempts"] = int(job.get("attempts", 0)) + 1
            if result["failed"] == 0:
                job["status"] = "sent"
                sent += 1
                continue
            failed += 1
            job["last_error"] = "one or more subscriptions failed"
            if job["attempts"] >= MAX_ATTEMPTS:
                job["status"] = "failed"
            else:
                delay = RETRY_BASE_SECONDS * (2 ** (job["attempts"] - 1))
                job["next_attempt"] = datetime.fromtimestamp(
                    time.time() + delay, tz=timezone.utc
                ).replace(microsecond=0).isoformat().replace("+00:00", "Z")
    return {"processed": processed, "sent": sent, "failed": failed}


_executor: ThreadPoolExecutor | None = None
_executor_lock = threading.Lock()


def _pool() -> ThreadPoolExecutor:
    """Created lazily so forking servers never share another process's threads."""
    global _executor
    with _executor_lock:
        if _executor is None:
            _executor = ThreadPoolExecutor(max_workers=4, thread_name_prefix="push")
        return _executor


def _deliver_or_queue(users, payload: dict, kind: str) -> None:
    try:
        result = send_push_to_many(users, payload)
        if result["failed"]:
            queue_push(users, payload, kind)
    except Exception:
        log.exception("push delivery crashed; queueing for the scheduler")
        try:
            queue_push(users, payload, kind)
        except Exception:
            log.exception("could not queue push job")


def notify_async(user_ids, payload: dict, kind: str = "system") -> dict:
    """Hand delivery to a worker thread so a slow push service never blocks a request.

    Failures land in the outbox, which tasks/process_push_queue.py retries.
    """
    users = [uid for uid in dict.fromkeys(user_ids) if uid and wants_push(uid, kind)]
    if not users:
        return {"sent": 0, "queued": 0, "skipped": True}
    if not keys_configured():
        return {"sent": 0, "queued": 0, "skipped": True, "reason": "no_vapid_keys"}
    try:
        _pool().submit(_deliver_or_queue, users, payload, kind)
    except Exception:
        log.exception("push pool unavailable; queueing immediately")
        queue_push(users, payload, kind)
        return {"sent": 0, "queued": 1, "scheduled": 0}
    return {"scheduled": len(users), "sent": 0, "queued": 0}
