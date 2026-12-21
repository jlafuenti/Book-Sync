# API reference

The server is the integration surface: the web app, the Android app and any script you write all
speak to the same HTTP API. This page is the hand-written orientation — the base URL, how you
authenticate, what the roles mean, and where each family of routes lives. The complete,
machine-readable inventory of every route, request body and response model is
**[openapi.json](openapi.json)**, generated from the running app and kept in sync by CI.

## Base URL and prefix

Every route is under `/api` except the root banner. These three need no token:

| Path | What it is |
|---|---|
| `GET /` | Name, version, status. Unauthenticated. |
| `GET /api/health` | Readiness: verifies the database answers. `503 {"status": "unhealthy", "db": "down"}` when it does not. The healthy body carries `app_version` and `api_version` — the version handshake a client can make **before** it has credentials. |
| `GET /api/livez` | Liveness: static `200` while the process is up. |

A typical deployment puts a reverse proxy in front and forwards `/api/*` to the server and
everything else to the web container, so the API's public base is the same origin as the web app.
Clients therefore use relative `/api/...` paths; the Android app takes the server's base URL and
appends `/api`.

## Authentication

JWT bearer tokens, HS256, signed with `JWT_SECRET_KEY`.

```
POST /api/auth/login       {"username": "...", "password": "...", "device_id": "..."}
  -> 200 {"access_token": "...", "refresh_token": "...", "token_type": "bearer"}
```

Send the access token on every subsequent request:

```
Authorization: Bearer <access_token>
```

- **Access token: 24 hours.** Carries `sub` (user id), `ver` (the account's `token_version`) and
  `sid` (the session it was minted from).
- **Refresh token: 30 days.** Exchange it for a fresh pair:

  ```
  POST /api/auth/refresh   {"refresh_token": "...", "device_id": "..."}
  ```

  Refresh re-issues **for the same session** rather than replacing it. The presented refresh token
  stays valid until its own expiry — this is deliberately *not* rotation, so a refresh whose
  response is lost cannot strand a device with a dead token and no way to renew. Clients
  single-flight their refreshes (`web/src/api.js`, Android's `TokenAuthenticator`) so concurrent
  401s produce one refresh, not a stampede.

- `GET /api/auth/registration` — **unauthenticated.** `{"mode": "open" | "invite" | "closed"}`.
  The login screens read it before anyone has a credential, to decide whether to offer a request
  form, a form with an invite-code field, or nothing. One field on purpose.
- `POST /api/auth/register` — self-registration. Body takes an optional `invite_code`, required by
  a server in `invite` mode. New accounts land inactive; an admin approves them
  (`POST /api/users/{id}/approve`). Logging in before approval returns
  `403 "Your account is pending admin approval"`.

  **The response is deliberately uninformative** (issue #210). Accepted, duplicate username,
  duplicate email, missing/wrong/spent invite code, and a full pending queue all return the same
  `201 {"message": "Access request submitted…"}` — anything else would tell a caller which
  accounts exist. The endpoint pays for the bcrypt hash on every path, so timing does not answer
  it either. `closed` is the exception and refuses with a 403 that is the same for everyone.
  See docs/operations.md, "Registration and invites".
- `POST /api/auth/invites`, `GET /api/auth/invites`, `DELETE /api/auth/invites/{id}` — **admin.**
  Create returns the code once; the list never carries one (only a SHA-256 is stored). Invites are
  single-use and expire after `invite_expiry_days`.
- `GET /api/auth/me`, `PUT /api/auth/me` — the current user's profile. `PUT` also accepts
  `web_tour_offered: true` to record that the web walkthrough was offered, exposed as
  `web_tour_offered_at` on `GET` (issue #598).
- `POST /api/auth/change-password`.

### Sessions and sign-out (issue #250)

Every login opens a **session**: a `refresh_tokens` row holding the refresh token's `jti` plus the
client's `device_id`. Access and media tokens minted from it carry the same value as `sid`, and both
the auth dependency and the media resolver refuse a token whose session has been revoked.

| Route | Effect |
|---|---|
| `POST /api/auth/logout` | Revokes **one** session — the calling device. Every other device stays signed in. Responds `{"message": ..., "scope": "device"}`. |
| `POST /api/auth/logout-all` | Bumps `users.token_version`, invalidating every token the account holds, everywhere. Responds with `"scope": "all"`. |

`token_version` is the account-wide kill switch; it is also bumped by a password change and by an
admin password reset. A token issued before sessions existed (no `jti`/`sid`) is still accepted on
its `ver` alone, so a client that has not been updated keeps working across a deploy.

Signing out one device rather than all of them matters because the phone is usually the device
holding unsynced reading positions — see [position-sync-contract.md](position-sync-contract.md).

### Media tokens

Cover images and audio are fetched by URLs that cannot carry an `Authorization` header — an `<img>`
tag, a Cast receiver, an `<audio>` element. For those, mint a short-lived token scoped to one
resource:

```
GET  /api/auth/media-token?resource_type=cover&resource_id=<id>
POST /api/auth/media-token/batch   {"resources": [{"resource_type": "...", "resource_id": "..."}]}
```

`resource_type` is `cover` or `audiobook`; anything else is `400`. The batch form takes up to 200
resources in one round-trip (the library grid mints every visible cover at once) and returns a map
keyed `"<type>:<id>"`. Both responses carry `expires_in` in seconds. The token belongs to the same
session as the access token that requested it, so revoking the session kills the media URLs too.

### API keys (issue #966)

A headless client that cannot do the interactive login — the first is a
Music Assistant provider, and a script you write is another —
authenticates with a per-user **API key** instead. Make one on the web under **Account → Connected
apps → Connect an app**. The key is shown once, at creation; the server keeps only its SHA-256, so
copy it then. Send it exactly like an access token:

```
Authorization: Bearer tandem_<your key>
```

Header only. A key in `?token=` is refused (`401`): that parameter is for the resource-scoped media
tokens above, and a URL ends up in logs and browser history.

**Scope.** A key is the user it belongs to, but it reaches only these routes, and the check fails
closed — every other route, including any added later, answers `403 {"detail": "api_key_scope"}`:

| Route | For |
|---|---|
| `GET /api/auth/me` | Who the key belongs to |
| `GET /api/library/audiobooks`, `GET /api/library/audiobooks/{book_id}`, `GET /api/library/audiobooks/{book_id}/chapters` | Browsing the audiobooks |
| `GET /api/files/audiobook/{audiobook_id}` (Range requests too), `GET /api/files/covers/{filename}` | Streaming audio and covers |
| `GET` and `PUT /api/sync/position/{scope}/{ident}`, `GET /api/sync/positions`, `GET /api/sync/audio-to-epub/{pair_id}` | Reading and saving that user's positions |

So a key cannot reach an admin or editor route whatever its user's role, cannot change the account
(password, profile, deletion, sign-out), cannot mint media tokens, and cannot make, list or revoke
keys. Methods are matched exactly: `HEAD` is not `GET`. How to write positions from such a client
is in [position-sync-contract.md](position-sync-contract.md), "Headless clients".
The Music Assistant provider that uses a key is in
[tandem-music-assistant](https://github.com/jlafuenti/tandem-music-assistant).

**Managing keys** — session only, and refused for the `demo` account (`403 demo_account_locked`):

- `POST /api/auth/api-keys` `{"name": "Music Assistant", "password": "<your account password>", "expires_in_days": 90}` → `201` with `id`, `name`, `key_prefix`,
  `created_at`, `last_used_at`, `expires_at` and `key`. `expires_in_days` is 30, 90, 180 or 365;
  omitted or `null`, the key never expires. An expired key answers `401` and stays in the list
  until it is revoked. A key also answers `401` once its account is given the `demo` role. The name is trimmed and must be 1–100 characters. A user
  may hold 20 live keys; the 21st is `409`.
  The password is re-checked because a key outlives the session that made it; a wrong one is `403`,
  and repeated failures answer `429` from the same per-user bucket as a password change. The
  response is sent `Cache-Control: no-store`.
- `GET /api/auth/api-keys` → the caller's live keys, newest first, without `key`. `last_used_at` is
  refreshed at most every five minutes.
- `DELETE /api/auth/api-keys/{id}` → `204`. Another user's key, an unknown id or an already
  revoked key is `404`.

**What ends a key.** Revoking it. And the account-wide kill switch: a key is bound to the
account's `token_version` when it is made, so a password change, an admin password reset and
`POST /api/auth/logout-all` end every key along with every session. A per-device
`POST /api/auth/logout` does not. A deactivated account's keys are `401`, and an account flagged
`must_reset_password` gets `403 password_reset_required` from a key on every route, including
`GET /api/auth/me`. Deleting the account deletes its keys.

### Forced password reset

The bootstrap superadmin (and any admin-reset account) is flagged `must_reset_password`. Until the
password is changed the server refuses **every** route except `GET /api/auth/me`,
`POST /api/auth/change-password` and `POST /api/auth/logout`, with `403 password_reset_required`.
This is enforced server-side, so it holds for `curl` exactly as it does for the web app.

### Rate limits and lockout

`/api/auth/login` and `/api/auth/register` are rate-limited (5/minute). On top of that, repeated
failures for one username lock that username briefly: `429` with a `Retry-After` header, refused
before the password is even checked so it cannot be used as a password oracle.

`/api/auth/register` carries a second, configurable per-IP bucket — `registration_rate_limit`
(5) per `registration_rate_window_seconds` (600) — and a ceiling on unapproved accounts,
`registration_pending_max` (20). Over the bucket is `429` with `Retry-After`; over the ceiling is
the same neutral `201` as everything else, with nothing stored.

## Roles

Four roles, strictly ordered, plus `demo` alongside `user`:

| Role | Can |
|---|---|
| `demo` | Everything `user` can, but not change its own account: `POST /api/auth/change-password`, `DELETE /api/auth/me` and `POST /api/auth/logout-all` answer `403 {"detail": "demo_account_locked"}`, and `PUT /api/auth/me` leaves the stored theme alone. For the shared account on a public demo server, whose password is published (#963). Never given a forced password reset. |
| `user` | Read the library, read and write **their own** reading positions, bookmarks and progress. |
| `editor` | Everything above, plus write to the library: upload, edit metadata, pair/unpair, delete, scan, run the troubleshooter, and the maintenance endpoints (`GET /api/library/verify`, `GET /api/library/debug-metadata/...`). |
| `admin` | Everything above, plus system settings, users, import sources, backups, and the rest of transcription control. |
| `superadmin` | Everything above, plus the destructive backup routes (restore, delete) and any change to another superadmin's account. Bootstrapped on first run. |

The floors are per route, not per prefix, and the OpenAPI document does not encode them (it only
records that a route needs a bearer token). The authoritative answer is the `Depends(...)` on the
route — `get_current_user`, `get_editor_user`, `get_admin_user`, `get_superadmin_user` in
`server/routers/auth.py`. Some routes add a further inline check on top: an admin cannot, for
example, change a superadmin's role.

A route below your role answers `403 {"detail": "Requires <role> role or higher"}`.

Two role-scoped responses are worth knowing about because they are not simply allow/deny:

- **`GET /api/settings/`** returns the full configuration to an admin, and to everyone else only
  `{"abs_enabled": bool, "hardcover_configured": bool, "music_assistant_configured": bool,
  "registration_mode": str}` — the facts the
  reader UI actually needs. `registration_mode` is there because the login screens need it; it is
  also readable without any token at `GET /api/auth/registration`. Secrets are masked as `"********"` in the admin payload and never appear in the trimmed
  one; `hardcover_configured` is a derived boolean, not the token (issue #263), and
  `music_assistant_configured` means only that an admin enabled Play on Music Assistant speakers
  and saved an address (whether *this* person connected is `GET /api/speakers/connection`).
- **Positions** are always scoped to the calling user. There is no route that reads another user's
  position.

## Route families

| Prefix | Covers | Typical floor |
|---|---|---|
| `/api/auth` | Login, refresh, logout, profile, media tokens | open / `user` |
| `/api/users` | Account listing, approval, roles, password reset, audit log | `admin` |
| `/api/library` | Ebooks, audiobooks, pairs, uploads, scanning, metadata, chapters, metadata matching | `user` to read, `editor` to write |
| `/api/sync` | Reading position, progress, bookmarks, text matching | `user` (own data) |
| `/api/next-up` | Per-account "Next up" removals (list, add, undo) | `user` (own data) |
| `/api/files` | Cover images, ebook and audiobook bytes, sync maps | media token or `user` |
| `/api/transcription` | Queue, status, transcript text, realignment | `user` to read, `editor` to queue/cancel, `admin` for the rest |
| `/api/settings` | System settings, connection tests | `admin` to write; trimmed read for everyone else |
| `/api/speakers` | Play on a Music Assistant speaker: your own connection, list, play, state, transport | `user`, not `demo`, never an API key |
| `/api/import` | Audible and ACSM import sources | `admin` |
| `/api/troubleshoot` | Library scans, repairs, bulk fixes | `editor` (a couple of reads at `user`) |
| `/api/stats` | Disk usage, backups, restore | `admin`, and `superadmin` for the destructive backup routes |

Position and bookmark writes all go through `PUT /api/sync/position/{scope}/{ident}` — there is no
other write path, and the rules are non-obvious. **Read
[position-sync-contract.md](position-sync-contract.md) before touching them.**

## Speakers (Music Assistant)

The web player's "Play on Music Assistant speakers" ([music-assistant.md](music-assistant.md)). The server talks to
Music Assistant; a client never does. Every route needs a signed-in session: the `demo` account is
refused (`403 demo_account_locked`) and an API key is refused (`403 api_key_scope`) — none is on
the key allow-list, deliberately. Every call to Music Assistant uses **the caller's own** Music
Assistant token with the admin's address; no route here takes an address.

- `GET /api/speakers/connection` → `{"available": bool, "enabled": bool, "connected": bool}`:
  the admin enabled it and saved an address; the caller switched it on (off by default); the caller
  has a token on file. Reads the database only, never Music Assistant. The token is never returned.
- `PUT /api/speakers/connection` `{"token": "<Music Assistant long-lived token>"}` → checks the
  token against Music Assistant (`/info`, then `players/all` and `providers` with it) and stores it
  encrypted; answers the status above plus `{"server_version", "player_count",
  "tandem_provider_count", "linked": bool, "link_code"}`, where `link_code` is the code play would
  refuse with (`speaker_account_not_linked`, `speaker_provider_missing`,
  `speaker_provider_unavailable`) or `null`. A refused or unreachable token is `400` with a
  readable reason and nothing stored (a token already on file is kept). `409
  speakers_not_configured` / `speaker_url_rejected` when the admin side is missing or refused.
  Does not switch the feature on. Any field other than `token` is `422`.
- `POST /api/speakers/connection/check` (no body) → the same answer as `PUT`, from the same check
  run with the token the caller **already has on file**, so "Check connection" needs no pasting.
  Stores nothing. `409 speakers_not_configured` / `speaker_disabled` / `speaker_not_connected` /
  `speaker_url_rejected` as for the speaker routes below; a stored token Music Assistant now refuses,
  or a Music Assistant that does not answer, is `400` with the same readable reasons as `PUT` (the
  token stays on file).
- `PATCH /api/speakers/connection` `{"enabled": bool}` → the status. Switching off keeps the token;
  switching on needs none.
- `DELETE /api/speakers/connection` → the status, with `connected: false`. Idempotent; leaves the
  switch alone. Deleting the account also deletes the token.

- `GET /api/speakers` → `{"configured": bool, "players": [{"id", "name", "available", "state",
  "volume", "kind"}]}`. Not configured, switched off or not connected is a `200` with `configured:
  false`, no players and no Music Assistant call. A player
  synced into a group is left out, so the group shows once.
- `POST /api/speakers/{player_id}/play` `{"audiobook_id": 7}` → the speaker state below. Replaces
  whatever the speaker plays; Music Assistant resumes at the server's saved position, so save first.
  `404 Audiobook not found` comes before any Music Assistant call.
- `GET /api/speakers/{player_id}/state` → `{"state", "position_s", "position_updated_at",
  "duration_s", "audiobook_id", "title", "volume"}`. `audiobook_id`, the position and the title are
  set only while the speaker plays a Tandem audiobook through the caller's own provider instance;
  otherwise they are `null`. `position_updated_at` is Music Assistant's Unix time for the sample.
- `POST /api/speakers/{player_id}/command` `{"action": "pause" | "resume" | "stop" | "seek" |
  "volume", "position_s": 90, "volume": 40}` → the speaker state. `seek` needs `position_s` (≥ 0,
  whole seconds are sent), `volume` needs `volume` (0–100); otherwise `422`. Refused with `409
  speaker_not_playing_yours` unless the speaker is playing the caller's book.

These routes write **no position**: the Tandem provider inside Music Assistant does, as
`music-assistant:<instance id>`.

Failures carry a stable `detail` code, never a `500`: `409` for `speakers_not_configured`,
`speaker_disabled` (the caller switched it off), `speaker_not_connected` (no token of the caller's),
`speaker_url_rejected`, `speaker_provider_missing`, `speaker_provider_unavailable`,
`speaker_account_not_linked`, `speaker_unavailable` and `speaker_not_playing_yours`; `404
speaker_not_found`; `502` for `speaker_unreachable`, `speaker_auth_failed` and `speaker_error`; `504
speaker_unreachable` when Music Assistant does not answer in time.

The admin side is two settings: `music_assistant_enabled` and `music_assistant_url` (there is no
admin token; a `music_assistant_token` sent to `PUT /api/settings/` is ignored, and a token left
from an earlier build is deleted on the next save). `POST /api/settings/test-music-assistant`
`{"url"}` (admin) checks the address only: it answers `{"success", "server_version",
"schema_version"}` when `/info` answers like Music Assistant, or `400` with a reason.

## Error shapes

FastAPI's conventions, unchanged:

```json
{"detail": "Requires editor role or higher"}
```

Request-validation failures (`422`) return the structured form instead:

```json
{"detail": [{"loc": ["body", "username"], "msg": "field required", "type": "missing"}]}
```

| Status | Means |
|---|---|
| `400` | Malformed input the route validated itself (a bad `resource_type`, an unsafe URL). |
| `401` | Missing, expired, malformed or revoked token. Refresh, then retry. |
| `403` | Authenticated but not allowed — wrong role, inactive account, or `password_reset_required`. |
| `404` | No such row, or a scope identifier that resolves to nothing. |
| `409` | Conflict. Two flavours: a duplicate (username taken, pair already exists, already queued), and a **stale position write** — `PUT /api/sync/position/...` returns `409` with the authoritative `PositionResponse` body and changes nothing, so the client can reconcile. |
| `413` | Upload larger than `UPLOAD_MAX_BYTES`. Refused before the multipart parser runs, so it is reachable without a token. |
| `422` | Body or query failed schema validation. |
| `429` | Rate limit or login lockout. Honour `Retry-After`. |
| `503` | `GET /api/health` only: the database is unreachable. |

## Getting the full schema

**The committed export.** [`docs/openapi.json`](openapi.json) is the complete OpenAPI 3.1 document,
regenerated from the app and drift-gated in CI (`server/tests/test_openapi_export.py` locally). Feed
it to a client generator, or read it directly. Regenerate it after changing any route:

```bash
python server/scripts/export_openapi.py           # rewrite docs/openapi.json
python server/scripts/export_openapi.py --check   # fail if it has drifted
```

**The interactive UI, in dev only.** With `APP_ENV=dev` the server serves Swagger UI at `/docs`,
ReDoc at `/redoc` and the live document at `/openapi.json`. With `APP_ENV=prod` — the default —
all three return `404`: publishing the full route inventory to anyone who can reach the port buys
nothing, and the container's published port is normally reachable on the LAN even when the reverse
proxy forwards only `/api/*` (issues #260, #263).

```bash
APP_ENV=dev uvicorn main:app --reload   # from server/, then open http://localhost:8000/docs
```

Note that a fair number of routes still return hand-built dicts with no declared `response_model`,
so their responses show as untyped in the schema. That set only ever shrinks:
`server/tests/test_openapi_contract.py` holds the allow-list and fails on any new untyped route.
