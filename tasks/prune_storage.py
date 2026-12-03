"""Prune old notifications, push jobs and orphaned upload files.

Run weekly:

    python tasks/prune_storage.py --days 60

- notifications older than --days are deleted (each user keeps the newest 200 automatically)
- finished push outbox jobs older than --days are deleted
- files in uploads/files that no message references are deleted

`--dry-run` prints what would be removed.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import app as breadgram  # noqa: E402
import push_service  # noqa: E402


def parse_iso(value: str | None):
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def main() -> int:
    parser = argparse.ArgumentParser(description="Prune Breadgram storage")
    parser.add_argument("--days", type=int, default=60)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    cutoff = datetime.now(timezone.utc) - timedelta(days=max(1, args.days))
    report = {"notifications": 0, "push_jobs": 0, "orphan_files": 0, "bytes_freed": 0}

    if not args.dry_run:
        with breadgram.notifications_store.transaction() as items:
            keep = []
            for item in items:
                moment = parse_iso(item.get("created_at"))
                if moment and moment < cutoff:
                    report["notifications"] += 1
                    continue
                keep.append(item)
            items[:] = keep

        with push_service.outbox_store.transaction() as jobs:
            keep = []
            for job in jobs:
                moment = parse_iso(job.get("created_at"))
                if job.get("status") in {"sent", "failed"} and moment and moment < cutoff:
                    report["push_jobs"] += 1
                    continue
                keep.append(job)
            jobs[:] = keep

    referenced = set()
    for message in breadgram.messages_store.read():
        attachment = message.get("attachment") or {}
        if attachment.get("filename"):
            referenced.add(attachment["filename"])

    for path in breadgram.FILES_DIR.iterdir():
        if not path.is_file() or path.name in referenced:
            continue
        report["orphan_files"] += 1
        report["bytes_freed"] += path.stat().st_size
        if not args.dry_run:
            path.unlink(missing_ok=True)

    report["dry_run"] = args.dry_run
    print(json.dumps(report))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
