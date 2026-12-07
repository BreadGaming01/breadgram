# Breadgram

A compact, self-hosted real-time messenger built with **Flask**, **Flask-SocketIO**,
vanilla **HTML/CSS/JS** and **local JSON files**. No frontend framework, no database
server, no build step — one Flask process serves the pages, the Socket.IO endpoint,
the JSON API and the uploaded files.

![Breadgram](static/logo.svg)

## Features

- Account registration, login, "remember me", logout
- Real-time messaging over Socket.IO (instant delivery, no refresh)
- One-to-one chats and group chats (admins, add/remove members, invite links)
- Typing indicators, sent / delivered / read receipts, unread counts
- Replies, edits, forwards, pins, stars, reactions, delete for me / everyone
- Message search inside a conversation, jump-to-quoted-message
- Images, video, audio and documents uploaded to the server and served back
- In-conversation media gallery (photos, videos, audio, documents, links)
- Automatic link detection with optional link previews (title, description, thumbnail)
- Browser-native voice and video calls over WebRTC, signalled through Socket.IO
- Group audio/video calls (full mesh, capped at a small number of peers)
- Call history, call duration, mute, camera toggle, screen wake lock
- Status updates (text and image) with viewers and 24-hour expiry
- Contacts, favourites, blocking, per-chat mute and archive
- Notification centre, desktop notifications and a soft in-app chime
- **Web Push** (VAPID): messages, missed calls and social activity reach the
  device even when the tab is closed, with a per-kind mute list and an opt-in
  message preview
- Profiles (avatar, display name, bio), presence, last seen, "in a call" state
- Privacy settings (last seen, online status, photo, about, status updates)
- Light and dark themes, remembered per browser
- Responsive layout for phone, tablet and desktop
- JSON HTTP API designed to be reused by a future Android/mobile client

### Social layer

Breadgram also ships a social side that shares the same accounts, storage and
session as the messenger:

- **Blogs** — long-form articles with a rich-text editor, cover image, category,
  tags, drafts, likes, threaded comments and per-author pages
- **Universe** — a single feed of official announcements, blog highlights,
  community posts (text, images, video, links), polls and events
- **Polls** — multi-option polls with live results and one vote per person
- **Events** — title, description, place, start time, "going / interested" lists
- **Creator profiles** — `/u/<username>` with follower counts, published writing
  and recent posts
- **Moderation** — report posts and comments, an admin queue, user suspension,
  role changes (owner / admin / moderator / user), official announcements and an
  activity log
- **Group administration** — owner/admin/moderator roles, granular permissions
  (who may post, send files, start calls, mention everyone, pin, edit info),
  slow mode, read-only groups, announcement-only groups, join requests, mutes and
  a per-group activity trail

The first account created on a fresh install becomes the platform owner and sees
`/admin`. Everyone else can read blogs, post in the Universe, comment, vote and
react.

## Requirements

- Python 3.9 or newer
- A modern browser (Chrome, Edge, Firefox, Safari)

## Install and run

```bash
python3 -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -r requirements.txt

python app.py                      # http://127.0.0.1:5000
```

On first start the app creates `data/*.json` and the `uploads/` sub-folders and
sends you to the registration page, because no accounts exist yet. After the first
account is created the root URL redirects to the login page.

### Configuration

All settings are environment variables; every one is optional.

| Variable | Default | Purpose |
| --- | --- | --- |
| `PORT` | `5000` | Port used by `python app.py` |
| `HOST` | `0.0.0.0` | Bind address |
| `FLASK_DEBUG` | `0` | `1` enables the Flask debugger (development only) |
| `SECRET_KEY` | generated | Session signing key. A random key is written to `data/.secret_key` if unset. **Set it explicitly in production** so sessions survive restarts. |
| `ALLOWED_ORIGINS` | `*` | Comma-separated origins allowed to open a Socket.IO connection |
| `MAX_UPLOAD_MB` | `32` | Maximum upload size |
| `SOCKETIO_ASYNC_MODE` | `threading` | Socket.IO async mode. Keep `threading` on a normal WSGI host; use `eventlet` when the host runs an eventlet/gevent worker |
| `BREADGRAM_DATA_DIR` | `./data` | Where the JSON files live (useful for read-only code directories) |
| `BREADGRAM_UPLOAD_DIR` | `./uploads` | Where uploads live |
| `COOKIE_SECURE` | `0` | `1` marks the session cookie `Secure` — set it when serving only over HTTPS |
| `VAPID_SUBJECT` | `mailto:admin@example.com` | Contact address sent with every Web Push request |
| `VAPID_PUBLIC_KEY` / `VAPID_PRIVATE_KEY` | generated | Optional override; by default keys are generated once into `data/vapid_*.pem` |
| `PUSH_TIMEOUT` | `8` | Seconds to wait for a push service before giving up and queueing the job |
| `STUN_URL` | `stun:stun.l.google.com:19302` | STUN server handed to browsers |
| `TURN_URL` | unset | TURN server URL, e.g. `turn:turn.example.com:3478` |
| `TURN_USERNAME` / `TURN_CREDENTIAL` | unset | TURN credentials |

### Storage layout

```
data/users.json          accounts, password hashes, profile fields
data/conversations.json  one record per pair of users
data/messages.json       every message, oldest first
data/settings.json       per-user preferences (muted conversations, ...)
data/calls.json          call log
uploads/profiles/        profile pictures
uploads/files/           images, video, audio and documents
```

Every JSON file is guarded by a per-file `threading.Lock` and written with
write-to-temp-then-`os.replace()`, so a crash mid-write cannot corrupt a file.
Missing files are created automatically.

**Limits, honestly stated.** JSON files are read and written in full, under a
process-local lock. That is fine for a personal server with a handful of people.
It does **not** scale: run exactly one process (no `--workers > 1`, no multiple
gunicorn workers) and expect writes to be the bottleneck as the message file grows.

### MongoDB storage

Set `MONGODB_URI` and the same stores are served by MongoDB instead — one
collection per JSON file, same record shape. Nothing else in the application
changes; `mongo_store.make_store()` returns a `MongoStore` when the URI is set and
a `JsonStore` when it is not.

```bash
export MONGODB_URI='mongodb+srv://user:pass@cluster.mongodb.net/?retryWrites=true&w=majority'
export MONGODB_DATABASE=breadgram

python migrate_to_mongo.py --dry-run   # what would be copied
python migrate_to_mongo.py             # copy + create indexes + verify
python migrate_to_mongo.py --verify    # re-compare JSON and MongoDB
python app.py
```

The migration copies every `data/*.json` file, keeps the original ids, backs the
JSON files up to `data/backup/<timestamp>/` first, and never deletes or edits the
JSON files — they stay as the rollback path. Re-running it is safe: records are
upserted by id, so nothing is duplicated. Interrupted runs resume on the next run.

List stores (`users`, `messages`, ...) keep one document per record, `_id` = the
record's existing `id`. Dict stores (`settings`, `contacts`, `followers`,
`push_preferences`) keep a single `{"_id": "root", "data": {...}}` document.

Writes take a per-collection lease in `_locks` (30 s, renewed per transaction), so
two worker processes cannot interleave a read-modify-write; only changed records
are written back (`bulk_write`), not the whole collection. Indexes are created on
first request (23 of them: unique username/email, conversation timelines,
notification inboxes, status expiry, ...). If legacy data contains duplicates, the
unique index degrades to a non-unique one with a warning instead of failing.

**Known gap.** The application still reads whole collections into Python and
filters there — the store API predates MongoDB. At personal scale (hundreds of
records) this is fine and keeps every existing code path working unchanged. A
proper query layer (`MongoStore.find()` is already available) is the next step if
the dataset grows; do not mistake this for a fully optimised MongoDB data model.

MongoDB 5.0+ is required (dict stores use nested documents; Atlas ships 6/7).

## Calling: what actually works where

- Voice/video calls use `getUserMedia` + `RTCPeerConnection`; the Flask server only
  relays signalling messages (`call:invite`, `call:accept`, `call:signal`, ...).
  Media flows browser to browser and never touches the server.
- **Camera and microphone require a secure context**: `https://` or `http://localhost`.
  On plain HTTP over a LAN IP the browser will refuse and the app shows
  "No microphone or camera was found on this device."
- Direct connections work when both peers can reach each other (same LAN, or
  cone-NAT networks with STUN). Symmetric NAT, corporate firewalls and some mobile
  carriers need a **TURN relay**. Without TURN the call will ring, connect, and then
  stay silent or show no video. This is a network limitation, not a bug.
- To add TURN, run coturn and set `TURN_URL`, `TURN_USERNAME`, `TURN_CREDENTIAL`.

## Notifications (Web Push)

Socket.IO only reaches an open tab. Web Push reaches the device when the tab is
closed, which is what makes missed calls and messages useful on a phone.

- On first start the server generates a VAPID key pair into `data/vapid_private.pem`
  and `data/vapid_public.txt`. The private key is `0600`, never served, and must be
  backed up with the rest of `data/`. `python generate_vapid_keys.py --force`
  rotates it — every device then has to enable push again.
- Each browser subscribes through a service worker (`/sw.js`, scope `/`). The
  subscription is stored per account, so one account can ring several devices and
  one device can hold several accounts.
- Messages, missed calls, new followers, group additions, blog comments and likes
  each produce a push, filtered by the account's master switch and per-kind list.
- `message_preview` is off by default: the notification reads "New message from
  Alice" unless the account opts into text previews.
- Delivery runs in a worker thread, so a slow push service never delays sending a
  message. Failures are written to `data/push_outbox.json` and retried with
  backoff by `tasks/process_push_queue.py`.
- Endpoints that answer `404`/`410` are retired automatically.

Honest limits:

- **HTTPS is required** (`http://localhost` also counts). On iOS, Safari only
  delivers push to sites added to the Home Screen (16.4+), and only after the user
  taps "Enable".
- Push needs the browser vendor's push service (`fcm.googleapis.com`,
  `updates.push.services.mozilla.com`, ...). A network that blocks those hosts
  receives nothing, and the settings screen will say so.
- Notification permission can only be requested after a click, so the app shows a
  banner and a button in Settings instead of prompting on load.

## Scheduled tasks

Three small scripts keep storage tidy. They are plain Python files, so cron,
systemd timers, PythonAnywhere tasks or any scheduler can run them:

| Script | Suggested cadence | What it does |
| --- | --- | --- |
| `tasks/process_push_queue.py` | every 5 minutes | Retries push jobs that failed or were queued while the site was down |
| `tasks/cleanup_expired_statuses.py` | hourly | Deletes statuses past their 24-hour TTL together with their media |
| `tasks/prune_storage.py` | weekly | Drops old notifications, finished push jobs and orphaned uploads (`--dry-run` previews) |

Run them with the same `BREADGRAM_DATA_DIR` / `BREADGRAM_UPLOAD_DIR` environment as
the app; each prints a one-line JSON summary.

## Testing with two accounts

1. Start the server: `python app.py`.
2. Open `http://localhost:5000` in a normal window, register **Account A**.
3. Open a private/incognito window (or another browser), register **Account B**.
4. In A, click the compose button, search for B's username, and start a chat.
5. Send messages both ways: they appear instantly, with typing indicators and ticks.
6. Drag an image or pick a file with the paperclip; the other side receives it.
7. Refresh both tabs — history is still there (it lives in `data/messages.json`).
8. Click the phone or camera icon in the chat header to place a call. Accept it in
   the other window. Use `localhost` or HTTPS so the browser grants device access.
9. Open **Settings → Notifications**, press **Enable push**, allow the prompt, then
   **Send test**. A notification should appear even with the tab in the background.
   Close the tab, send a message from the other account, and the notification
   should still arrive (this needs HTTPS or `localhost`).

### What is verified, and how

The repository is tested with throwaway HTTP clients against a live server, not by
clicking buttons and assuming. The checks below all pass on a clean data directory:

| Area | Checks |
| --- | --- |
| Accounts | register, duplicate username rejected, login, logout, session survives restart, profile edit, avatar upload, password change |
| Messaging | send, receive, history paging, read receipts, edit, delete for me / everyone, reactions, pins, stars, forwarding, search, link previews |
| Realtime | Socket.IO delivery, typing start/stop, presence, in-app notification, delivery/read status events |
| Calls | invite, accept, reject, end, busy signal for a second call, missed-call notification, WebRTC offer/answer/ICE relay |
| Uploads | image, video, audio and document uploads served back to the other account with correct type and size |
| Status | create, view, react, reply, expiry, privacy rules, close friends, purge of expired media |
| Social | groups (create, members, messages), blogs (publish, like, comment, feed), Universe posts (react, comment), polls (vote, single choice), events (interest), reports and the admin queue |
| Push | VAPID signing, aes128gcm encryption, subscribe / dedupe / unsubscribe, per-kind preferences, test delivery to several devices, `410` retirement, outbox retry with backoff |
| Storage | atomic writes, concurrent sends from two accounts, corrupt-file quarantine |
| Deployment | `application` WSGI entry point, `/api/health`, service worker served from the site root |

The push tests use a local HTTPS "push service" with a self-signed CA, so the
encryption and VAPID headers are checked for real instead of being mocked. Nothing
in the suite contacts Google or Mozilla.

## Deploying

Any host that runs a Python WSGI app works. Use **one** process; Socket.IO needs a
shared message queue to scale across workers, which this project deliberately
avoids.

### PythonAnywhere

Read this first: PythonAnywhere's classic **Web** tab is a plain WSGI host without
WebSockets. Socket.IO falls back to long-polling there, which works for chat but
keeps a request open per connected browser, so it is fine for a couple of people
and not much more. PythonAnywhere also runs a beta **async site** (gunicorn +
eventlet) with real WebSockets, which is the better fit when you can use it.

#### A. Async site — WebSockets (recommended if available)

1. Clone or upload the project to `/home/<user>/breadgram`.
2. In a Bash console:
   ```bash
   cd ~/breadgram
   python3 -m venv .venv && source .venv/bin/activate
   pip install -r requirements.txt gunicorn eventlet
   python generate_vapid_keys.py
   python -c "import app"        # creates data/*.json and the upload folders
   ```
3. Create the site with the beta runner (`pa` is only present on accounts in the
   beta; otherwise ask support to enable async sites):
   ```bash
   pa website create --domain <user>.pythonanywhere.com \
     --command '/home/<user>/breadgram/.venv/bin/gunicorn \
       --worker-class eventlet -w 1 \
       --chdir /home/<user>/breadgram \
       --bind unix:${DOMAIN_SOCKET} \
       --env SOCKETIO_ASYNC_MODE=eventlet \
       --env SECRET_KEY=<long-random-string> \
       --env VAPID_SUBJECT=mailto:you@example.com \
       app:application'
   ```
4. Open `https://<user>.pythonanywhere.com`.

`-w 1` is not a typo: the JSON store is a single-writer design, and a second
worker would double every socket connection and fight over the same files.

#### B. Classic WSGI web app — long-polling

1. Follow step 1 and step 2 above, but do not install `gunicorn`/`eventlet`.
2. **Web** tab → **Add a new web app** → **Manual configuration** → pick the same
   Python version as the virtualenv.
3. Set the virtualenv path to `/home/<user>/breadgram/.venv`.
4. Replace the default WSGI file with:
   ```python
   import os
   import sys

   sys.path.insert(0, "/home/<user>/breadgram")
   os.environ.setdefault("SECRET_KEY", "<long-random-string>")
   os.environ.setdefault("VAPID_SUBJECT", "mailto:you@example.com")
   os.environ.setdefault("SOCKETIO_ASYNC_MODE", "threading")

   from app import application as application   # noqa: F401
   ```
5. Optional but faster: add a static files mapping, URL `/static/` → directory
   `/home/<user>/breadgram/static`.
6. Reload the web app and open the HTTPS URL.

#### Notes that apply to both paths

- Add the three scripts from **Scheduled tasks** in the **Tasks** tab
  (`python3 /home/<user>/breadgram/tasks/process_push_queue.py`, and so on). The
  free tier allows one daily task; hourly or five-minutely jobs need a paid plan.
  Without the push queue task, pushes that fail once are retried on the next visit
  instead of automatically.
- Free accounts have a restricted outbound network. Link previews to arbitrary
  sites may fail (the message still renders a normal clickable link), and push to
  the browser vendors' endpoints should be checked with **Send test** in
  Settings → Notifications.
- Uploads count against the free 512 MB disk quota: run
  `tasks/prune_storage.py --dry-run` occasionally, then without the flag.
- Calls work because PythonAnywhere serves HTTPS, but the free tier has no TURN
  server; peer-to-peer calls succeed only between friendly networks.
- Web Push and the service worker need HTTPS, which PythonAnywhere provides.


### VPS / any Linux box (gunicorn)

```bash
pip install gunicorn
SECRET_KEY="..." gunicorn -w 1 --threads 100 -b 0.0.0.0:8000 \
  --worker-class gthread app:application
```

`-w 1` is intentional: several workers would each hold their own socket
connections and their own view of the JSON files. Put nginx in front for TLS and
`client_max_body_size 32m;`, and proxy `/socket.io/` with WebSocket upgrade
headers:

```nginx
location /socket.io/ {
    proxy_pass http://127.0.0.1:8000/socket.io/;
    proxy_http_version 1.1;
    proxy_set_header Upgrade $http_upgrade;
    proxy_set_header Connection "upgrade";
    proxy_set_header Host $host;
}
```

### HTTPS

Browsers only expose `getUserMedia` on secure origins. Use a real certificate
(Let's Encrypt) or a tunnel that terminates TLS for you. Session cookies are set
`SameSite=Lax`; if you serve the app from a different origin than the API, also
adjust `ALLOWED_ORIGINS`.

## JSON API (for a future mobile app)

The HTML pages and the API share the same storage, so a mobile client sees exactly
the same users, conversations, messages and files. Authentication is a bearer
token, returned by login, so a native client never needs cookies.

| Method | Path | Notes |
| --- | --- | --- |
| POST | `/api/auth/register` | `{username, display_name, email, password, confirm_password}` |
| POST | `/api/auth/login` | `{identifier, password}` → `data.token` |
| POST | `/api/auth/logout` | Bearer token |
| GET | `/api/auth/me` | Current profile |
| PATCH | `/api/users/profile` | `{display_name, bio, ...}` |
| POST | `/api/users/profile/avatar` | multipart avatar upload |
| POST | `/api/users/password` | `{current_password, new_password}` |
| GET | `/api/users/search?q=` | Find people to chat with |
| GET | `/api/users/<id>` | Public profile |
| GET | `/api/conversations` | Conversation list with last message and unread count |
| POST | `/api/conversations` | `{user_id}` → existing or new conversation |
| POST | `/api/conversations/<id>/mute` | Mute or unmute |
| GET | `/api/messages?conversation_id=&before=&limit=` | Paged history |
| POST | `/api/messages/send` | `{conversation_id, content, type}` |
| POST | `/api/messages/read` | Mark conversation read |
| DELETE | `/api/messages/<id>` | `?scope=me\|all` |
| POST | `/api/upload` | multipart file → `{url, name, size, kind}` |
| GET | `/api/calls` | Call history |
| GET | `/api/link-preview?url=` | Preview metadata (server-side fetch, public hosts only) |
| GET | `/api/health` | Liveness probe |
| GET | `/api/blogs` | Published articles (`?q=&tag=&category=`) |
| POST | `/api/blogs` | Create or update an article |
| POST | `/api/blogs/<id>/like` | Like or unlike |
| POST | `/api/blogs/<id>/comments` | Comment on an article |
| GET | `/api/posts` | Universe feed (`?tab=latest\|trending\|official\|following`) |
| POST | `/api/posts` | Publish a post (`{title, body, kind}`) |
| POST | `/api/posts/<id>/react` | `{emoji}` from the supported set |
| POST | `/api/posts/<id>/comments` | Comment on a post |
| GET | `/api/polls` | Polls, newest first |
| POST | `/api/polls` | Create a poll (`{question, options}`) |
| POST | `/api/polls/<id>/vote` | `{option_ids: [...]}`, one vote per person |
| GET | `/api/events` | Upcoming events |
| POST | `/api/events` | Create an event |
| POST | `/api/events/<id>/interest` | `{state: "going"\|"interested"\|"none"}` |
| POST | `/api/reports` | Report a post or comment |
| POST | `/api/follow/<user_id>` | Follow, request to follow, or unfollow |
| GET | `/api/notifications` | Notification inbox |
| GET | `/vapid-public-key` | Public VAPID key for the browser subscription |
| GET | `/api/push/status` | Configured? how many devices? preferences |
| POST | `/api/push/subscribe` | Store a `PushSubscription` JSON from the browser |
| POST | `/api/push/unsubscribe` | `{endpoint}` — forget one device |
| POST | `/api/push/preferences` | `{enabled, message_preview, kinds: {...}}` |
| POST | `/api/push/test` | Send one test notification to this account |
| GET | `/api/admin/overview` | Platform statistics (owner/admin only) |
| GET | `/api/admin/reports` | Moderation queue |
| PATCH | `/api/admin/users/<id>` | Role or suspension change |
| GET | `/api/groups/<id>/activity` | Group audit trail |
| POST | `/api/groups/<id>/requests/<rid>` | Approve or decline a join request |

Every response is `{"ok": true, "data": ...}` or
`{"ok": false, "error": {"code": "...", "message": "..."}}`.

Real-time events for a native client are plain Socket.IO (connect with
`auth={"token": ...}`): `message:new`, `message:read`, `message:deleted`,
`typing:start`, `typing:stop`, `presence`, plus the `call:*` signalling family.
Any Socket.IO client library — Python, Java, Kotlin, Swift — can speak it.

A native client should also POST its push subscription to `/api/push/subscribe`
using the FCM (or APNs-via-FCM) token flow: the endpoint expects the same
`{endpoint, keys: {p256dh, auth}}` shape the browser produces.

## Project layout

```
app.py               Flask app: routes, API, Socket.IO handlers, JSON storage
requirements.txt     pinned dependencies
data/                JSON database (created at runtime)
uploads/             user files (profiles/, files/)
breadgram_social.py  social blueprint: blogs, universe, polls, events, moderation
templates/
  auth.html          login and registration, one template two modes
  chat.html          the application shell
  social_base.html   shared shell for the social pages
  blogs.html         blog index
  blog_view.html     article page with comments
  blog_editor.html   article editor
  universe.html      community feed
  post_editor.html   post, poll and event composer
  creator.html       public creator profile
  admin.html         platform administration
static/
  style.css          design tokens, light/dark themes, all components
  app.js             chat client: rendering, socket events, composer, uploads
  features.js        groups, group admin, status, contacts, notifications, settings
  social.js          blogs, universe, polls, events, moderation client
  social.css         social layout and components
  calls.js           WebRTC session handling, direct and group call UI
  auth.js            login/registration behaviour
  socket.io.min.js   vendored client (no CDN, works offline)
  logo.svg           brand mark
  favicon.svg        app icon
```

## Pending integrations (not implemented)

Breadgram runs on its own Flask accounts today. Three integrations from the target
architecture are **not** in the codebase, because implementing them needs
credentials and accounts that only the owner can create, and shipping untested
auth or upload code into a working app would be worse than leaving it out:

| Service | Intended role | Status |
| --- | --- | --- |
| MongoDB Atlas | primary database | **done** — code + migration tested against MongoDB 7; point `MONGODB_URI` at Atlas |
| Clerk | authentication, Google sign-in | not started — needs a Clerk application |
| Firebase | presence, typing relay, FCM push | not started — needs a Firebase project + service account |
| Google Drive | large-file storage | not started — needs an OAuth client + consent |

`presence`, `typing` and push notifications currently work without Firebase:
presence is tracked in-process from Socket.IO connections, typing is a Socket.IO
event, and push uses the Web Push/VAPID stack in `push_service.py`.

When credentials exist, each integration is additive and can be verified end to
end before it is switched on. `.env.example` lists the variable names they will use.

## Known quirks

- With the built-in Werkzeug server, the Socket.IO WebSocket handshake is hijacked
  before Flask writes a response, so the console logs a harmless
  `AssertionError: write() before start_response` line for each upgraded socket.
  The socket itself is connected; polling is unaffected. Use gunicorn (or any
  production WSGI server with a WebSocket-capable worker) to keep the log clean.
- The link-preview fetcher only reaches public hosts; private and loopback
  addresses are refused on purpose.

## Security notes

- Passwords are hashed with PBKDF2-HMAC-SHA256 and per-user salts.
- Sessions are signed cookies; API calls may use a signed bearer token instead.
- Uploads are stored under a random name with a whitelisted extension, served with
  `X-Content-Type-Options: nosniff` and only to authenticated users.
- Link previews refuse private/loopback hosts (SSRF guard) and strip tags from the
  fetched metadata.
- Set `SECRET_KEY` in production, serve over HTTPS, and keep `data/` out of any
  public directory.
