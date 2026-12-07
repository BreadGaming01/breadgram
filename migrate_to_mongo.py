"""Copy Breadgram's JSON files into MongoDB.

    python migrate_to_mongo.py --dry-run      # show what would be written
    python migrate_to_mongo.py                # copy everything, then verify
    python migrate_to_mongo.py --verify       # compare counts only

The JSON files are never modified or deleted: they stay as the rollback path
until you are satisfied with the MongoDB copy. Re-running the import is safe —
records are upserted by their existing id, so nothing is duplicated.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
from datetime import datetime, timezone
from pathlib import Path

import mongo_store

BASE_DIR = Path(__file__).resolve().parent
DEFAULT_DATA_DIR = Path(os.environ.get("BREADGRAM_DATA_DIR") or (BASE_DIR / "data"))
BATCH = 500


def load(path: Path):
    with open(path, "r", encoding="utf-8") as fh:
        return json.load(fh)


def backup(data_dir: Path) -> Path:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    target = data_dir / "backup" / stamp
    target.mkdir(parents=True, exist_ok=True)
    for path in sorted(data_dir.glob("*.json")):
        shutil.copy2(path, target / path.name)
    return target


def import_file(collection, payload, dry_run: bool) -> tuple[int, int]:
    """Upsert one JSON file into its collection. Returns (written, skipped)."""
    if isinstance(payload, dict):
        if dry_run:
            return (1, 0) if payload else (0, 0)
        collection.replace_one(
            {"_id": mongo_store.ROOT_ID},
            {"_id": mongo_store.ROOT_ID, "data": payload},
            upsert=True,
        )
        return 1, 0

    written = skipped = 0
    batch = []
    for record in payload:
        if not isinstance(record, dict):
            skipped += 1
            continue
        key = record.get("id")
        if not key:
            skipped += 1
            continue
        doc = {k: v for k, v in record.items() if k != "_id"}
        doc["_id"] = str(key)
        batch.append(doc)
        if len(batch) >= BATCH:
            if not dry_run:
                _flush(collection, batch)
            written += len(batch)
            batch = []
    if batch:
        if not dry_run:
            _flush(collection, batch)
        written += len(batch)
    return written, skipped


def _flush(collection, batch) -> None:
    from pymongo import ReplaceOne

    collection.bulk_write(
        [ReplaceOne({"_id": doc["_id"]}, doc, upsert=True) for doc in batch],
        ordered=False,
    )


def verify(db, data_dir: Path) -> list[str]:
    problems = []
    for path in sorted(data_dir.glob("*.json")):
        payload = load(path)
        collection = db[path.stem]
        if isinstance(payload, dict):
            doc = collection.find_one({"_id": mongo_store.ROOT_ID})
            if not doc or doc.get("data") != payload:
                problems.append(f"{path.name}: root document differs or is missing")
            continue
        expected = {str(r["id"]) for r in payload if isinstance(r, dict) and r.get("id")}
        actual = {doc["_id"] for doc in collection.find({}, {"_id": 1})}
        missing = expected - actual
        extra = actual - expected
        if missing:
            problems.append(f"{path.name}: {len(missing)} record(s) missing, e.g. {sorted(missing)[:3]}")
        if extra:
            problems.append(f"{path.name}: {len(extra)} extra record(s), e.g. {sorted(extra)[:3]}")
    return problems


def main() -> int:
    parser = argparse.ArgumentParser(description="Migrate Breadgram JSON data into MongoDB")
    parser.add_argument("--data-dir", default=str(DEFAULT_DATA_DIR))
    parser.add_argument("--database", default=None, help="override MONGODB_DATABASE")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--verify", action="store_true", help="only compare JSON and MongoDB counts")
    parser.add_argument("--no-backup", action="store_true")
    args = parser.parse_args()

    if not mongo_store.mongo_enabled():
        print("MONGODB_URI is not set. Export it first, for example:")
        print("  export MONGODB_URI='mongodb+srv://user:pass@cluster/breadgram'")
        return 2

    data_dir = Path(args.data_dir)
    db = mongo_store.get_database(args.database)

    if args.verify:
        problems = verify(db, data_dir)
        for line in problems:
            print("MISMATCH", line)
        print("verify:", "ok" if not problems else f"{len(problems)} problem(s)")
        return 0 if not problems else 1

    if not args.dry_run and not args.no_backup:
        target = backup(data_dir)
        print(f"backup written to {target}")

    total = 0
    for path in sorted(data_dir.glob("*.json")):
        payload = load(path)
        written, skipped = import_file(db[path.stem], payload, args.dry_run)
        total += written
        note = f" ({skipped} record(s) skipped: no id)" if skipped else ""
        print(f"{path.name:32} -> {path.stem:24} {written:5} record(s){note}")

    if args.dry_run:
        print(f"dry run: {total} record(s) would be written")
        return 0

    created = mongo_store.ensure_indexes(db)
    print(f"indexes: {len(created)} ensured")

    problems = verify(db, data_dir)
    for line in problems:
        print("MISMATCH", line)
    print(f"migrated {total} record(s); verify:", "ok" if not problems else f"{len(problems)} problem(s)")
    print("JSON files were left untouched.")
    return 0 if not problems else 1


if __name__ == "__main__":
    sys.exit(main())
