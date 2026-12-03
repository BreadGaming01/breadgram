# Breadgram — repository notes

Self-hosted messaging + social platform: Flask, Flask-SocketIO, vanilla JS, JSON files on disk, WebRTC for calls.

## Running locally

```bash
pip install -r requirements.txt
PORT=12001 python app.py
```

Environment overrides: `BREADGRAM_DATA_DIR`, `BREADGRAM_UPLOAD_DIR`, `PORT`, `SECRET_KEY`.
Data files are created on first start and are gitignored.

## Layout

- `app.py` — HTTP API, Socket.IO events, JSON storage layer, WebRTC signalling, group admin.
- `breadgram_social.py` — blogs, comments, follows, reactions, polls, events, creator pages, moderation.
- `templates/` — Jinja pages; `static/` — CSS/JS per area (`app.js`, `features.js`, `social.js`).

## Storage rules

`JsonStore` guards every read/write with a thread `RLock` plus an `flock` on `<file>.lock`.
`flock` locks belong to the open file description, so opening the lock file twice in one
process blocks forever — the guard tracks nesting per thread (`self._local.depth`) and reuses
the held lock. Do not call `read()` from inside `transaction()` expecting fresh data; it
returns the pre-transaction snapshot. Prefer reading the yielded list directly.

## Groups

Membership is the conversation `participants` list; permissions come from `group_roles()`,
which defaults every participant to `member`, then applies owner/admin overrides.
Adding or removing a member must update `roles` as well as `participants`, otherwise the
member is rejected with "You are not a member of this group".

## Branch notes

`BreadGaming01/breadgram` default branch is `feature/breadgram-flask-messenger`, kept at the
same commit as `main`. `BreadGaming01/system` mirrors the same tree on `main`.

## Testing

There is no test suite in the repo. Verify with a throwaway instance on a spare port and a
fresh data directory, for example:

```bash
BREADGRAM_DATA_DIR=/tmp/bg-data BREADGRAM_UPLOAD_DIR=/tmp/bg-uploads PORT=12014 python app.py
```

Then exercise `/api/auth/register`, `/api/blogs`, `/api/polls`, `/api/groups` and the page
routes with curl or a small Python client.
