"""Small JSON document store used by Breadgram.

Kept in its own module so the push notification service can share the same
locking and atomic-write behaviour without importing the Flask application.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import threading
import time
import uuid
from pathlib import Path

try:  # POSIX only; Windows dev machines simply fall back to the thread lock.
    import fcntl
except ImportError:  # pragma: no cover
    fcntl = None

log = logging.getLogger("breadgram.store")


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
        self._local = threading.local()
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
        # flock() locks belong to the open file description, so a nested open()+flock()
        # in the same process would block forever. Track nesting per thread and reuse
        # the lock that is already held.
        depth = getattr(self._local, "depth", 0)
        if depth:
            self._local.depth = depth + 1
            try:
                yield
            finally:
                self._local.depth -= 1
            return
        with self._lock:
            handle = open(self.lock_path, "a+")
            try:
                if fcntl is not None:
                    fcntl.flock(handle.fileno(), fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH)
                self._local.depth = 1
                yield
            finally:
                self._local.depth = 0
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
