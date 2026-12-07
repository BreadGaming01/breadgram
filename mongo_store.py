"""MongoDB persistence for Breadgram.

`JsonStore` stays the default for local development and for hosts without a
MongoDB connection. When ``MONGODB_URI`` is set, `make_store()` hands back a
`MongoStore` instead, exposing the same ``read()`` / ``transaction()`` surface,
so the application code does not care which backend is active.

Collections mirror the JSON files one-for-one (``users``, ``messages``, ...).
List-shaped stores keep one document per record keyed by the record's ``id``;
dict-shaped stores (settings, contacts, followers, push preferences) keep a
single ``{"_id": "root", "data": {...}}`` document.
"""

from __future__ import annotations

import contextlib
import copy
import logging
import os
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone

from jsonstore import JsonStore

log = logging.getLogger("breadgram.mongo")

ROOT_ID = "root"
LOCK_COLLECTION = "_locks"
DEFAULT_LEASE_SECONDS = 30.0
DEFAULT_LOCK_TIMEOUT = 20.0

_client = None
_client_lock = threading.Lock()


def mongo_uri() -> str:
    return (os.environ.get("MONGODB_URI") or "").strip()


def mongo_enabled() -> bool:
    return bool(mongo_uri())


def database_name() -> str:
    return (os.environ.get("MONGODB_DATABASE") or "breadgram").strip() or "breadgram"


def get_client():
    """Lazily create the pooled client; raises if pymongo is missing."""
    global _client
    if _client is not None:
        return _client
    with _client_lock:
        if _client is None:
            from pymongo import MongoClient

            _client = MongoClient(
                mongo_uri(),
                maxPoolSize=int(os.environ.get("MONGODB_MAX_POOL", "20")),
                serverSelectionTimeoutMS=int(os.environ.get("MONGODB_TIMEOUT_MS", "5000")),
                appname="breadgram",
            )
    return _client


def get_database(db_name: str | None = None):
    return get_client()[db_name or database_name()]


def ping() -> bool:
    try:
        get_client().admin.command("ping")
        return True
    except Exception as exc:  # pragma: no cover - depends on deployment
        log.error("MongoDB ping failed: %s", exc)
        return False


class MongoStore:
    """MongoDB-backed equivalent of :class:`jsonstore.JsonStore`."""

    def __init__(self, name: str, default_factory, db=None):
        self.name = name
        self.db = db if db is not None else get_database()
        self.collection = self.db[name]
        self.locks = self.db[LOCK_COLLECTION]
        default = default_factory()
        self._is_dict = isinstance(default, dict)
        self._default_factory = default_factory
        self._lock = threading.RLock()
        self._local = threading.local()
        self.lease_seconds = float(os.environ.get("MONGODB_LEASE_SECONDS", DEFAULT_LEASE_SECONDS))
        self.lock_timeout = float(os.environ.get("MONGODB_LOCK_TIMEOUT", DEFAULT_LOCK_TIMEOUT))

    # -- reads -----------------------------------------------------------------

    def read(self):
        if self._is_dict:
            doc = self.collection.find_one({"_id": ROOT_ID})
            return copy.deepcopy(doc["data"]) if doc and "data" in doc else self._default_factory()
        return [{k: v for k, v in doc.items() if k != "_id"} for doc in self.collection.find({}).sort("$natural", 1)]

    def find(self, query: dict | None = None, sort: list | None = None, limit: int = 0, skip: int = 0):
        """Query a list-shaped store without loading it whole."""
        cursor = self.collection.find(query or {})
        if sort:
            cursor = cursor.sort(sort)
        if skip:
            cursor = cursor.skip(skip)
        if limit:
            cursor = cursor.limit(limit)
        return [{k: v for k, v in doc.items() if k != "_id"} for doc in cursor]

    def count(self, query: dict | None = None) -> int:
        if self._is_dict:
            return 1 if self.collection.find_one({"_id": ROOT_ID}, {"_id": 1}) else 0
        return self.collection.count_documents(query or {})

    # -- writes ----------------------------------------------------------------

    @contextlib.contextmanager
    def transaction(self):
        depth = getattr(self._local, "depth", 0)
        if depth:
            self._local.depth = depth + 1
            try:
                data = self.read()
                yield data
                self._commit(data, self.read() if not self._is_dict else data)
            finally:
                self._local.depth -= 1
            return

        with self._lock:
            with self._lease():
                self._local.depth = 1
                try:
                    before = self.read()
                    working = copy.deepcopy(before)
                    yield working
                    self._commit(before, working)
                finally:
                    self._local.depth = 0

    def replace_all(self, data):
        """Overwrite a whole store (used by the migration script)."""
        if self._is_dict:
            self.collection.replace_one({"_id": ROOT_ID}, {"_id": ROOT_ID, "data": data}, upsert=True)
            return
        self.collection.delete_many({})
        if data:
            self.collection.insert_many([self._document(record) for record in data])

    def _document(self, record: dict) -> dict:
        doc = {k: v for k, v in record.items() if k != "_id"}
        doc["_id"] = self._key(record)
        return doc

    def _key(self, record: dict) -> str:
        key = record.get("id")
        if not key:
            key = f"doc_{uuid.uuid4().hex}"
            record["id"] = key
        return str(key)

    def _commit(self, before, after) -> None:
        if self._is_dict:
            self.collection.replace_one({"_id": ROOT_ID}, {"_id": ROOT_ID, "data": after}, upsert=True)
            return

        from pymongo import DeleteMany, ReplaceOne

        before_by_id = {self._key(record): record for record in before}
        after_by_id = {self._key(record): record for record in after}
        ops = []
        for key, record in after_by_id.items():
            if before_by_id.get(key) != record:
                ops.append(ReplaceOne({"_id": key}, self._document(record), upsert=True))
        removed = [key for key in before_by_id if key not in after_by_id]
        if removed:
            ops.append(DeleteMany({"_id": {"$in": removed}}))
        if ops:
            self.collection.bulk_write(ops, ordered=True)

    # -- locking ---------------------------------------------------------------

    @contextlib.contextmanager
    def _lease(self):
        """A cross-process write lease so two workers cannot interleave writes."""
        token = uuid.uuid4().hex
        deadline = time.time() + self.lock_timeout
        while True:
            now = datetime.now(timezone.utc)
            holder = self.locks.find_one_and_update(
                {"_id": self.name, "$or": [{"expires": {"$lt": now}}, {"holder": token}]},
                {"$set": {"holder": token, "expires": now + timedelta(seconds=self.lease_seconds)}},
                return_document=True,
            )
            if holder and holder.get("holder") == token:
                break
            try:
                self.locks.insert_one(
                    {"_id": self.name, "holder": token,
                     "expires": now + timedelta(seconds=self.lease_seconds)}
                )
                break
            except Exception:  # duplicate key: someone else holds it
                if time.time() > deadline:
                    raise TimeoutError(f"Could not acquire the MongoDB lease for {self.name}")
                time.sleep(0.02)
        try:
            yield
        finally:
            with contextlib.suppress(Exception):
                self.locks.delete_one({"_id": self.name, "holder": token})


# --------------------------------------------------------------------------------------
# Factory
# --------------------------------------------------------------------------------------


def make_store(name: str, default_factory, data_dir, db=None):
    """Return a MongoStore when MongoDB is configured, otherwise a JsonStore."""
    if mongo_enabled():
        return MongoStore(name, default_factory, db=db)
    return JsonStore(data_dir / f"{name}.json", default_factory)


# --------------------------------------------------------------------------------------
# Indexes
# --------------------------------------------------------------------------------------

# (collection, keys, options). Unique indexes are attempted first and degrade to
# non-unique with a warning, because legacy JSON data may already contain duplicates.
INDEX_SPECS = [
    ("users", [("username", 1)], {"name": "username_unique", "unique": True}),
    ("users", [("email", 1)], {"name": "email_unique", "unique": True}),
    ("users", [("created_at", 1)], {"name": "created_at"}),
    ("messages", [("conversation_id", 1), ("created_at", 1)], {"name": "conversation_timeline"}),
    ("conversations", [("participants", 1)], {"name": "participants"}),
    ("conversations", [("updated_at", -1)], {"name": "recent"}),
    ("notifications", [("user_id", 1), ("created_at", -1)], {"name": "inbox"}),
    ("notifications", [("user_id", 1), ("read", 1)], {"name": "unread"}),
    ("statuses", [("user_id", 1), ("created_at", -1)], {"name": "owner_timeline"}),
    ("statuses", [("expires_at", 1)], {"name": "expiry"}),
    ("followers", [("follower_id", 1), ("followee_id", 1)], {"name": "edge"}),
    ("follow_requests", [("target_id", 1), ("status", 1)], {"name": "pending"}),
    ("blogs", [("author_id", 1), ("created_at", -1)], {"name": "author_timeline"}),
    ("blog_comments", [("blog_id", 1), ("created_at", 1)], {"name": "thread"}),
    ("public_posts", [("created_at", -1)], {"name": "feed"}),
    ("post_comments", [("post_id", 1), ("created_at", 1)], {"name": "thread"}),
    ("reactions", [("target_id", 1), ("user_id", 1)], {"name": "target_user"}),
    ("groups", [("members", 1)], {"name": "members"}),
    ("calls", [("conversation_id", 1), ("created_at", -1)], {"name": "call_history"}),
    ("push_subscriptions", [("user_id", 1)], {"name": "device_owner"}),
    ("push_subscriptions", [("endpoint", 1)], {"name": "endpoint_unique", "unique": True}),
    ("push_outbox", [("next_attempt", 1)], {"name": "retry_queue"}),
    ("sessions", [("user_id", 1)], {"name": "session_owner"}),
]


def ensure_indexes(db=None) -> list[str]:
    """Create the index set; returns the names created or already present."""
    from pymongo.errors import OperationFailure

    database = db if db is not None else get_database()
    created: list[str] = []
    for collection_name, keys, options in INDEX_SPECS:
        try:
            database[collection_name].create_index(keys, **options)
            created.append(f"{collection_name}.{options['name']}")
        except OperationFailure as exc:
            if options.get("unique"):
                log.warning(
                    "Unique index %s on %s failed (%s); creating it without the unique flag",
                    options["name"], collection_name, exc,
                )
                fallback = {k: v for k, v in options.items() if k != "unique"}
                fallback["name"] = options["name"] + "_nonunique"
                with contextlib.suppress(OperationFailure):
                    database[collection_name].create_index(keys, **fallback)
            else:
                log.warning("Index %s on %s failed: %s", options["name"], collection_name, exc)
    return created


def stats(db=None) -> dict:
    """Collection names and document counts, for the migration report and health checks."""
    database = db if db is not None else get_database()
    result = {}
    for name in sorted(database.list_collection_names()):
        if name.startswith("_"):
            continue
        result[name] = database[name].estimated_document_count()
    return result
