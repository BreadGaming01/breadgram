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

## MongoDB backend

`mongo_store.make_store(name, default, data_dir)` returns a `MongoStore` when
`MONGODB_URI` is set and a `JsonStore` otherwise — both expose `read()` and
`transaction()`, so call sites do not branch on the backend. Collection names are the
JSON file stems; list stores keep one doc per record with `_id` = the record `id`, dict
stores keep `{"_id": "root", "data": {...}}`.

`transaction()` takes a per-store thread lock plus a lease document in `_locks`
(30 s, `MONGODB_LEASE_SECONDS`), then diffs before/after and writes only changed
records with `bulk_write`. Nested transactions reuse the lease via `self._local.depth`.
Indexes are created lazily from `before_request`, never at import (PythonAnywhere kills
slow imports). `migrate_to_mongo.py` is idempotent, backs up JSON first, and never
touches the JSON files — keep it that way.

Still a whole-collection read per `read()`: fine at personal scale, the known gap if
the dataset grows. Test with a local `mongo:7` container; there are no Atlas credentials
in this environment, so Atlas itself is untested.

## Groups

Membership is the conversation `participants` list; permissions come from `group_roles()`,
which defaults every participant to `member`, then applies owner/admin overrides.
Adding or removing a member must update `roles` as well as `participants`, otherwise the
member is rejected with "You are not a member of this group".

## Branch notes

`BreadGaming01/breadgram` default branch is `feature/breadgram-flask-messenger`, kept at the
same commit as `main`. `BreadGaming01/system` mirrors the same tree on `main`.

## Web Push

`push_service.py` owns the VAPID pair (`data/vapid_private.pem`, mode 0600, plus
`data/vapid_public.txt`), subscriptions (`data/push_subscriptions.json`), per-kind preferences
and the retry outbox (`data/push_outbox.json`). `app.py` generates the key pair on first start
if `keys_configured()` is false, so a fresh clone works without manual setup;
`generate_vapid_keys.py --force` rotates it and invalidates every stored subscription.
Delivery happens in a background thread spawned after the response is written — never inline
in the socket handler, or a slow push endpoint stalls the message.

`tasks/process_push_queue.py`, `tasks/cleanup_expired_statuses.py` and
`tasks/prune_storage.py` are cron/scheduled-task entry points documented in `README.md`.

## UI gotcha: message bubbles

`.bubble__meta` (time, ticks, ⋮ menu) is absolutely positioned inside the bottom padding of
`.bubble`, so it does not contribute to the bubble's width. The bubble therefore carries
`min-width: 104px`; removing it makes short messages ("nice one") squeeze the timestamp onto
two lines. The meta row also sets `white-space: nowrap`.

## Testing

There is no test suite in the repo. Verify with a throwaway instance on a spare port and a
fresh data directory, for example:

```bash
BREADGRAM_DATA_DIR=/tmp/bg-data BREADGRAM_UPLOAD_DIR=/tmp/bg-uploads PORT=12101 python app.py
```

Then exercise `/api/auth/register`, `/api/blogs`, `/api/polls`, `/api/groups` and the page
routes with curl or a small Python client. Things that bite when writing checks:

- Test clients often suffix usernames with a timestamp to stay unique; sign in with exactly the
  username you registered rather than a hardcoded name.
- The first account created in a data directory becomes `role: owner`; use it for `/api/admin/*`.
- The Socket.IO client must connect with `auth={"token": ...}` (token is rendered into the chat
  page) or pass the session cookie via headers.
- `call:signal` takes `{call_id, type, payload}` and arrives at the peer as
  `{call_id, from, payload}`; `type: "answer"` flips the call to active.
- Push delivery checks need a TLS mock push service. Start the app with
  `REQUESTS_CA_BUNDLE=<mock-ca.pem>` so `requests`/`pywebpush` trust it, and point any script
  that edits `push_subscriptions.json` at the same `BREADGRAM_DATA_DIR` the server uses.
- Browser verification of the mobile layout is easiest through a same-origin iframe of `/chat`
  sized to 390px — cookies are not sent into cross-origin iframes, so a second server cannot
  host the wrapper.
