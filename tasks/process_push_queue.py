"""Send queued Web Push jobs whose retry time has arrived.

Run from cron (or a PythonAnywhere scheduled task):

    python tasks/process_push_queue.py

Exit code is 0 even when nothing was due, so a quiet schedule is not an error.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import push_service  # noqa: E402


def main() -> int:
    if not push_service.keys_configured():
        print(json.dumps({"ok": False, "reason": "no_vapid_keys"}))
        return 0
    result = push_service.process_outbox(limit=25)
    print(json.dumps({"ok": True, **result}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
