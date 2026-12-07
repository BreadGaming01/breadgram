"""Delete expired statuses and their uploaded media.

Statuses expire 24 hours after publication. The API already purges lazily when
the status list is requested; this script keeps the files tidy when nobody
opens the Status tab for a few days.

    python tasks/cleanup_expired_statuses.py
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import app as breadgram  # noqa: E402  (importing builds the Flask app object)


def main() -> int:
    result = breadgram.purge_expired_statuses()
    print(json.dumps({"ok": True, **result}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
