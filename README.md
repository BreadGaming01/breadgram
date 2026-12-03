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
Moving to SQLite or Postgres later means replacing the four `read_json` /
`write_json` helpers in `app.py` — the rest of the code does not care.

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

## Deploying

Any host that runs a Python WSGI app works. Use **one** process; Socket.IO needs a
shared message queue to scale across workers, which this project deliberately
avoids.

### PythonAnywhere

PythonAnywhere is a good fit: free accounts support long-polling, which
Socket.IO falls back to automatically (WebSockets need a paid account, and are
optional — the app works either way).

1. Upload the project (or `git clone`) into `/home/<user>/breadgram`.
2. In a Bash console:
   ```bash
   cd ~/breadgram
   python3 -m venv .venv && source .venv/bin/activate
   pip install -r requirements.txt
   python -c "import app"        # creates data/*.json
   ```
3. Web tab → **Add a new web app** → **Manual configuration** → pick the same
   Python version as your virtualenv.
4. Set the virtualenv path to `/home/<user>/breadgram/.venv`.
5. Edit the WSGI configuration file and replace its contents with:
   ```python
   import sys
   sys.path.insert(0, "/home/<user>/breadgram")
   from app import application as application   # noqa: F401
   ```
6. Under **Static files**, map URL `/static/` to `/home/<user>/breadgram/static`.
7. Set environment variables in the WSGI file *before* the import, or in
   `~/.bashrc` — the important one is `SECRET_KEY`:
   ```python
   import os
   os.environ.setdefault("SECRET_KEY", "a-long-random-string")
   ```
8. Reload the web app and open `https://<user>.pythonanywhere.com`.

Notes for the free tier: outbound internet is restricted to a whitelist, so link
previews for arbitrary sites will fail — the message still renders the plain
clickable link, which is the documented fallback. Calls work over HTTPS, but
PythonAnywhere's free tier has limited bandwidth and no TURN server, so expect
peer-to-peer calls to work only between friendly networks.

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
| GET | `/api/universe/posts` | Community feed (`?tab=latest\|trending\|official\|following`) |
| POST | `/api/universe/posts` | Create a post, poll or event |
| GET | `/api/polls/<id>` | Poll with results |
| POST | `/api/polls/<id>/vote` | Cast one vote |
| GET | `/api/events/<id>` | Event with attendees |
| POST | `/api/events/<id>/interest` | `{state: "going"\|"interested"\|"none"}` |
| POST | `/api/users/<id>/follow` | Follow or unfollow |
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
