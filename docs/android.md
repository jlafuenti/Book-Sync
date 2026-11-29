# Android app

The Android client reads EPUBs (Readium), plays audiobooks (Media3), and shares one reading
position with the web app through the server. Requires **Android 8.0 (API 26)** or newer.

## Building

There is no published APK — build and sideload it yourself:

```bash
cd android && ./gradlew assembleDebug
```

The APK lands in `android/app/build/outputs/apk/debug/`.

### Release builds and signing

`assembleRelease` (APK) and `bundleRelease` (AAB, the Play upload format) both run R8. Both
work on a clean clone with no configuration at all — they simply produce an **unsigned**
artifact, which is what CI builds on every PR so the minified path cannot rot unnoticed.

To produce a *signed* build, create an upload keystore **outside the checkout**:

```bash
keytool -genkeypair -v -keystore tandem-upload.jks -keyalg RSA -keysize 4096 -validity 10000 -alias upload
```

then add four properties to `android/local.properties` (gitignored, alongside
`tandem.defaultServerUrl`):

```properties
tandem.signing.storeFile=/absolute/path/to/tandem-upload.jks
tandem.signing.storePassword=...
tandem.signing.keyAlias=upload
tandem.signing.keyPassword=...
```

The signing config is applied **only when `storeFile` points at a file that exists**, so a
missing or partial configuration degrades to an unsigned build rather than a broken one.

**Keep the keystore outside the checkout** and never name its path or password in a tracked
file. `.gitignore` refuses `*.jks`/`*.keystore`/`*.p12` as a backstop, but a Play upload key
cannot be rotated without Google's help, so don't rely on the backstop — store it in a password
manager plus one offline copy.

**Keep `app/build/outputs/mapping/release/mapping.txt` for every release you ship** and upload
it to Play. Without it, Vitals crash reports are obfuscated stack traces and effectively
unreadable.

To smoke-test a minified build without the upload key, sign the release APK with the SDK's
debug keystore (password `android`, not a secret) — the R8 output is identical:

```bash
apksigner sign --ks ~/.android/debug.keystore --ks-pass pass:android   --out app-release-signed.apk app/build/outputs/apk/release/app-release-unsigned.apk
```

### Publishing to Play

The [Gradle Play Publisher](https://github.com/Triple-T/gradle-play-publisher) plugin uploads a
signed bundle through the Play Developer API, so a release does not need the Play Console in a
browser:

```bash
cd android && ./gradlew publishReleaseBundle
```

That builds the signed `.aab`, uploads it, and releases it to the **internal** testing track.
Internal is the default on purpose, so a bare command lands somewhere recoverable. Wider tracks are
an explicit choice:

```bash
cd android && ./gradlew publishReleaseBundle --track alpha
cd android && ./gradlew promoteReleaseArtifact --from-track internal --promote-track production
```

The bundle carries its own R8 mapping, so there is no separate `mapping.txt` upload. Every upload
still needs a higher `versionCode` than any build Play has seen ([releasing.md](releasing.md)); the
plugin fails rather than overwrite.

**Release notes** go in `app/src/main/play/release-notes/en-US/<track>.txt` (or `default.txt`),
500 characters at most. With no file the plugin copies the previous release's notes.

**Two things stay in the Console:** the app's very first upload (already done for Tandem), and the
policy forms — Data safety, content rating, App access. The API cannot fill those in.

#### One-time setup: a service account

The plugin authenticates as a Google Cloud **service account**, not as you.

1. In the [Google Cloud console](https://console.cloud.google.com/), pick or create a project and
   enable the **Google Play Android Developer API**.
2. Under **IAM & Admin → Service accounts**, create a service account. It needs no Cloud roles.
   Open it, then **Keys → Add key → JSON**, and save the file **outside the checkout**.
3. In Play Console, **Users and permissions → Invite new user**, paste the service account's e-mail
   (the `client_email` field in the JSON), and grant it the Tandem app with **Release to testing
   tracks** — plus **Release to production** only if you want Gradle to be able to do that. It can
   take up to 24 hours before the API accepts the new account.
4. Point the build at the key in `android/local.properties`:

   ```properties
   tandem.play.serviceAccountFile=/absolute/path/to/play-service-account.json
   ```

   Alternatively, put the JSON *contents* in the `ANDROID_PUBLISHER_CREDENTIALS` environment
   variable; the plugin reads it when no file is configured.

There is no dry run that exercises the credentials. The first `publishReleaseBundle` to the
internal track is the check; if the account or its Play permissions are not in place yet, it fails
with an authorization error and nothing reaches testers.

**The key can publish the app**, to every track you granted it. Treat it like the upload keystore:
outside the checkout, in a password manager, never in a tracked file. The build reads it only when
`tandem.play.serviceAccountFile` names a file that exists, so a clean clone and CI configure without
one. `server/tests/test_repo_hygiene.py` fails the build if a service account key is ever
committed, and `BuildConfigPinsTest` fails if a key path is written into `build.gradle.kts` or the
default track stops being `internal`. If a key does leak, delete it in the Cloud console first —
removing the file from git does not revoke it.

Unit tests:

```bash
cd android && ./gradlew :app:testDebugUnitTest
```

### SDK levels

`minSdk` is 26 (Android 8.0). `compileSdk` is **37** and `targetSdk` is pinned to **36** in
`android/app/build.gradle.kts`. They are deliberately different, and each moves for its own
reason:

- **`compileSdk` follows what the dependencies link against.** okhttp-android 5.5.0,
  `androidx.core` 1.19.0, `androidx.lifecycle` 2.11.0 and `androidx.hilt` 1.4.0 all fail
  `checkDebugAarMetadata` below 37, which left the app unable to take *any* library update while
  it sat on 36 (issue #454). Raising it is a build-time change and needs no device pass.
- **`targetSdk` is a behaviour switch, so it is pinned explicitly** — permissions,
  foreground-service rules, edge-to-edge and orientation handling all key off it, and bumping
  `compileSdk` for an unrelated reason must not drag it along (issue #148).

Google Play raises the floor for new apps and updates every year, roughly at the end of August;
API 36 became the minimum on 2026-08-31. When it moves again, raise `targetSdk` in its own change
and walk the behaviour changes for the new level on a device —
[target API level requirements](https://developer.android.com/google/play/requirements/target-sdk).
`BuildConfigPinsTest` fails if `targetSdk` leaves 36 without that deliberate step, if `compileSdk`
drops below the dependency floor, or if either falls below Play's floor.

The toolchain moves with `compileSdk`: AGP 9.0.x caps at `compileSdk` 36, so 37 requires
**AGP 9.4.0**, which in turn requires **Gradle 9.6.0** (`android/gradle/wrapper/`). AGP 9.4 is
built for Java 17 bytecode, so CI's JDK 17 still runs it.

## Pointing the app at your server

The app ships with **no server URL baked in**. On first launch the login screen opens with its
**Advanced** section already expanded and the Server URL field empty; Sign In stays disabled until
you fill it in. Enter your server's origin — e.g. `https://tandem.example.com` — and press
**Save**. It takes effect on the next request — no restart (issue #228; the base
URL is read per request by `BaseUrlInterceptor`).

A build made with the `tandem.demo*` settings below also offers **Try the demo** on that first
screen — one tap to a public demo server, for anyone who has not set one up yet.

You can change it later from **Account → Server URL**. Doing so **signs you out**:
the previous server's tokens are cleared rather than sent to the new host. Your
downloaded library is kept — it is stored per server and per user, so switching
back restores it without re-downloading.

**Prefer HTTPS.** Android blocks cleartext HTTP unless the host is listed in the app's network
security config, which by default exempts only `localhost`, `127.0.0.1`, and the emulator's
`10.0.2.2`. A plain-HTTP server on your LAN needs to be added explicitly — see
[Machine-local build settings](#machine-local-build-settings) below. Android matches these entries
by hostname, **not** CIDR range, so "allow my whole subnet" isn't expressible; each host is listed
by name or address.

## Machine-local build settings

Nothing that identifies your machine — a server hostname, a LAN address, a password — is
committed. These build settings cover it, all defaulting to empty so a clean clone builds
something generic:

| Setting | Effect |
|---|---|
| `tandem.defaultServerUrl` | Server the app starts on before one is configured. Becomes `BuildConfig.DEFAULT_SERVER_URL`. |
| `tandem.cleartextHosts` | Comma-separated extra hosts allowed to serve plain HTTP, on top of the loopback/emulator entries. |
| `tandem.demoUrl` | Public demo server offered by the first-run screen's **Try the demo** button. Becomes `BuildConfig.DEMO_URL`. |
| `tandem.demoUser` | Demo account username. `BuildConfig.DEMO_USER`. |
| `tandem.demoPassword` | Demo account password. `BuildConfig.DEMO_PASSWORD`. |
| `tandem.signing.*` | Upload keystore and its passwords. See [Release builds and signing](#release-builds-and-signing). |
| `tandem.play.serviceAccountFile` | Google service account key used by `publishReleaseBundle`. See [Publishing to Play](#publishing-to-play). |

Put them in **`android/local.properties`** — gitignored, and the conventional Android home for
machine-specific config:

```properties
tandem.defaultServerUrl=https://tandem.example.com
tandem.cleartextHosts=192.0.2.10
```

A Gradle property overrides the file, for CI or a one-off build:

```bash
cd android && ./gradlew assembleDebug -Ptandem.defaultServerUrl=https://tandem.example.com
```

`tandem.defaultServerUrl` applies only when nothing is stored yet — a URL you've already saved on
the device is never overwritten by a rebuild.

`tandem.cleartextHosts` feeds a generated `res/xml/network_security_config.xml` (the
`generateNetworkSecurityConfig` Gradle task). That file is **generated, not committed** — don't
look for it in `src/main/res/xml/`, and don't edit the copy under `app/build/`; change the setting
and rebuild. To see what your build produced:

```bash
cd android && ./gradlew :app:generateNetworkSecurityConfig && cat app/build/generated/res/generateNetworkSecurityConfig/xml/network_security_config.xml
```

`server/tests/test_android_no_personal_hosts.py` guards this: it fails if a private-network address
or a personal hostname reappears in the committed Android sources.

The three `tandem.demo*` settings are all-or-nothing (issue #147): set all three and the first-run
screen grows a **Try the demo** button that connects to that server and signs in with that account
in one tap; leave any of them blank — as a clean clone does — and no button is rendered at all.
`BuildConfigPinsTest` fails the build if any of the three is ever written into `build.gradle.kts`
as a literal instead of being read from a setting. A public demo exists because Play reviewers and
closed-test testers have no server of their own (#147).

**The demo password ships inside the APK**, where anyone can read it. That is accepted: the account
is `role=user` on a server holding nothing but public-domain books. Never point these settings at a
server whose contents matter.

## Streaming, downloads and offline use

**Audio streams by default.** Press play on any audiobook and it starts, whether or not it is on
the device — the player fetches `GET /api/files/audiobook/{id}` through the app's own OkHttp
client, so it carries the same `Authorization: Bearer` header as every other request and refreshes
the token mid-stream if it expires. Nothing goes in the URL: the server also accepts a scoped
`?token=` media token for consumers that cannot send a header, and Android deliberately does not
use it, because a URL ends up in logcat. Seeking works because the endpoint honours HTTP Range.

The rule is in `player/MediaSourceSelector.kt` and is the only place the app decides: **a
downloaded file if there is one, the server otherwise.** A downloaded book never touches the
network.

**Where a stream starts.** "Listen" on a book's overflow menu, and the detail page's primary
button, which reads "Listen" for a pair with nothing on the device. Both ask whether the book can
be *opened* rather than whether it has been downloaded — `pairMenuActions` /
`audiobookMenuActions` in `ui/components/CardOverflowMenu.kt` and `primaryAction` in
`ui/details/BookDetailsScreen.kt`. With no connection those rows disappear and the download is
the offer again. Until issue #484 they all asked `audiobookDownloaded` instead, so streaming
existed with nothing anywhere to start it.

**Ebooks download on open.** An EPUB is small and Readium wants a real file, so opening a paired
ebook that is not on the device fetches it and opens the reader by itself, with progress and a
Cancel button rather than a prompt to press Download first.

**Which format a cover tap opens.** `bookmarks.source` — the format last actually consumed —
decides, and the rule is shared with the web through
`server/tests/fixtures/sync_parity/pair_open_target.json`. It asks two questions, not one
(issue #484): the claim is honoured against what can be **opened** (downloaded, or streamable
while online), because following a claim acts on a choice already made; with no claim, only
something already **on the device** is opened. A pair with nothing local and no history lands on
its details screen instead, where the stream and the download are both offered — routing it to
the reader would start a download from a tap that only meant "open this". Every surface asks
`resolvePairOpenTarget`; the Downloaded tab used to decide for itself and ignored `source`
entirely.

**Downloading is for offline — and for Cast.** Books can be downloaded from a book's detail page,
from the player's "Download for offline" button, and managed on the Downloaded screen. For a pair
you can fetch the ebook, the audio, or both — plus the pair's sync map, so switching between
reading and listening keeps working with no network. Unpaired ebooks and audiobooks can be
downloaded on their own too.

**Not synced yet.** Opening a pair whose transcription has not finished (from any screen), or
pressing switch-to-audio in the reader / switch-to-reader in the player, shows a dismissible dialog
saying why the place will not carry over: not transcribed, in the queue at position n, transcribing
at p %, or failed. "Open anyway" / "Switch anyway" always work. Editors and above get a Transcribe
button (the server's own floor for `POST /api/transcription/{id}/start`); anyone else is told to
ask whoever runs the server. The dialog stops on its own once the sync map is on the device.
(Issue #536.)

**The sync map arrives on its own — for downloaded books only.** After every library refresh (app
start, pull-to-refresh, and a refresh that fires when a pair leaves the transcription queue while
the app is open), a synced pair that has the ebook or audiobook on the device but no cached sync
map queues a `SYNC_MAP` download. No background job: if the app is closed when transcription
finishes, the next launch fetches it. (Issue #537.)

**A cached sync map follows the last download.** Deleting a pair's last downloaded file (ebook or
audiobook) deletes its cached sync map too, and nothing prefetches a map for a book that has never
been downloaded — opening it in the reader or the player still caches one, because sync needs it
while the book is in use, but that same library refresh sweep drops it again once neither format is
downloaded and the book isn't open right now (in the reader, or loaded in the player/Android Auto).
The accepted cost: a streamed book played in Android Auto without a recent open may resume at an
older listening position, because its map has to be fetched inside the resume budget rather than
already being on hand — download the book to avoid it. A map can also be removed by hand from Book
Details, the card menu, or Account → Storage; removing it this way keeps the sweep above from
re-fetching it until the book is downloaded again or "Refresh sync data" is used. (Issue #678.)

Two things need the file rather than the stream:

- **Offline.** With no connection and no local copy, the transport controls are disabled and the
  player says so — that is the only state where they are.
- **Chromecast.** `LocalCastHttpServer` serves the phone's own copy to the receiver over the LAN,
  and a Cast receiver cannot send a bearer token, so there is no server-side Cast path. The Cast
  button is disabled until the book is downloaded, and the service refuses the handoff rather than
  handing the television a URL it cannot authenticate.

**Cleartext.** Streaming needs no separate allowance: it goes out on the same OkHttp client as the
API calls, and Android's network security config is process-wide, so a plain-HTTP server already
listed in `tandem.cleartextHosts` (see [Machine-local build settings](#machine-local-build-settings))
streams as well as it logs in. A host that is *not* listed cannot do either.

Writes made while offline (position updates, bookmarks) are queued locally in `pending_sync` and
drained when connectivity returns — on app start, when the network comes back, and when the
library screen loads. The drain is serialized behind a mutex so two triggers can't replay the same
write twice.

## Backup and device transfer

The manifest opts into Auto Backup and Android 12+ device-to-device transfer, and both are
governed by an **include-list**: `res/xml/data_extraction_rules.xml` (API 31+) and
`res/xml/backup_rules.xml` (API 26-30), kept in step and pinned by `ManifestBackupRulesTest`.
Anything not named there never leaves the device. That is deliberate — an exclude-list has to be
updated every time a file is added and silently leaks whatever nobody remembered (issue #176).

What leaves: **shared preferences only** — reader and player settings. What stays: the DataStore
holding the access and refresh tokens, the server URL and the device id; the downloaded books; the
diagnostic logs.

**The Room database is excluded too, as of issue #364.** Room runs SQLite in WAL mode, so the
durable state at any instant is split between `booksync.db` and its `-wal` sidecar. A backup or
transfer taken without a checkpoint — or restored without the sidecar — produces a file that fails
`PRAGMA journal_mode` with `SQLITE_NOTADB`, and Android's default corruption handler responds by
**deleting it**. The next launch then starts from an empty database with nothing on screen to say
so: every unsynced position, the `pending_sync` offline queue and the acknowledged-items table
gone. That is the same silent wipe issue #168 removed `fallbackToDestructiveMigration` to stop.

Positions are server-synced, so what a restore now loses is a cache that refills on the next
sign-in. Putting the database back would mean a `BackupAgent` that checkpoints and switches to
`TRUNCATE` journalling before every backup, and that explicitly excludes the `-wal`/`-shm`
sidecars — a lot of machinery to make a cache survive. If you ever add one, update
`ManifestBackupRulesTest` in the same change; it currently fails if the `database` domain comes
back.

Corruption from any other cause is now at least visible: `corruptionLoggingOpenHelperFactory`
(`data/local/DatabaseCorruptionLogging.kt`) wraps Room's open-helper callback and appends one line
to the app diagnostics log before the platform deletes the file. It does **not** prevent the
deletion — refusing it would leave the app unable to open its own database — and it writes whether
or not a diagnostics capture is running, because nobody has one running when this fires.

## Android Auto

The app exposes a media browse tree to Android Auto. The root is titled **Tandem** and has exactly
two tabs, each holding leaf items — so the tree is two levels deep, and no node returns more than
`AUTO_MAX_ITEMS_PER_NODE` (100) rows:

```
[root] "Tandem"
├── continue_listening  — books with progress, most recently played first
└── library             — every book, alphabetical, pairs and standalone de-duplicated
```

Since streaming landed (issue #171) the Library tab lists books that are **not** downloaded too;
they stream from the server exactly as they do on the phone. **Continue Listening is built the
same way** — from audio progress alone, with no download filter (issue #569). It had one until
then, which meant a book started in the car from Library could never come back in the tab whose
job is to offer it back. The consequence is that a row can be listed that will not play with the
server unreachable; that is already true of the Library tab, it is what checklist row 11 walks,
and the alternative — hiding the book you are half-way through — is the worse of the two.

**Continue Listening is one recency order across both kinds of book, and the cap comes after the
sort** (issue #574). Paired and standalone books are two Room queries, each already sorted by its
own timestamp; `continueListeningBooks` merges them by `lastPlayedAtMs` and only then takes the
first `AUTO_MAX_ITEMS_PER_NODE`. It used to concatenate and cap, so every paired book with any
progress outranked a standalone one played a minute earlier, and 100 in-progress pairs would have
pushed the standalones off the list entirely. The two sources spell the timestamp differently —
`bookmarks.updatedAt` is an epoch-millis *string*, `user_progress.updatedAt` a *Long* — so both go
through `lastPlayedAtMs` (`data/repository/PositionRepository.kt`), the same normalisation Home's
Continue Reading uses (issue #476). `bookmarks.updatedAt` holds that one shape only because
`PositionResponse.toBookmarkEntity` converts the server's ISO datetime on the way in (issue #617);
it used to store whichever spelling wrote it last, and `getRecentlyPlayedPairs` sorts the column as
TEXT, where an ISO value outranks every epoch-millis one regardless of age. The search index's "recent first" half is built from the same
call, so it carries the merged order too.

**Connecting to a car never starts playback.** `onPlaybackResumption` deliberately returns a failed
future for local playback, so Auto falls back to the browse UI and the driver presses play. This is
both a car app quality rule and a correctness one — the resumption path used to read a
SharedPreferences position that was only written at service shutdown, so a killed service resumed
at 0.

**Voice search** is implemented in two places that meet in the same matcher
(`com.booksync.auto.AutoSearch`): the session's `onSearch` / `onGetSearchResult` (what the car and
Assistant use), and `MEDIA_PLAY_FROM_SEARCH` on `MainActivity` (what a phone-side Assistant request
uses). Both end up as a `MediaItem` carrying only a search query, which `onSetMediaItems` resolves
to a `pair_N` / `audiobook_N` id. An empty query means "play something" and resolves to the most
recently played book.

**Tapping the notification opens the player** (issue #684). Media3 sends a tap on the
notification's cover art or body through the session's *session activity* — a PendingIntent used
as the notification's content intent, unrelated to the transport button actions, which keep
working exactly as before. `AudioPlayerService` sets one when the session is built (opens
`MainActivity` with nothing loaded yet) and replaces it in `onMediaItemTransition` with one
carrying the now-playing item's media id and `ACTION_OPEN_PLAYER`. `MainActivity` reads that action
in both `onCreate` and `onNewIntent` — a cold start from the notification goes through the former,
an already-running instance through the latter — and records the resolved route in
`PendingPlayerNavigation`, a `StateFlow` rather than a one-shot event so a cold start (where the
intent arrives before `BookSyncNavigation` has composed) still sees it. `BookSyncNavigation`
applies the route only once signed in and past any forced password reset, `launchSingleTop` so a
second tap doesn't stack a second player screen; a tap that arrives signed out is dropped outright
rather than queued for after a later login.

**Browse content never waits on the server.** The rows come from Room. Cover art has a network rung
(issue #331), so the browse path fetches art in parallel under a 4 s budget and renders without it
if the server is slow or unreachable.

**Browse rows carry a cover URI; the playing item carries cover bytes** (issue #570). A browse node
can hold a hundred rows, so each one gets a `content://` FileProvider URI — cheap, and explicitly
granted to Android Auto with `grantUriPermission`. The item that is about to *play* gets
`artworkData` instead and no URI at all, because its metadata goes on the media session, which
SystemUI reads in its own process to draw the notification shade's media player, the lock screen
and quick settings. The covers provider is `android:exported="false"` and nothing grants SystemUI
anything, so a URI there threw a `SecurityException` on every publish and the controls were blank.
Bytes need no grant. They do cross a Binder, so `com.booksync.player.MediaArtwork` bounds them —
512 px, 256 KB, stepping down a small encode ladder — and publishes nothing at all rather than
falling back to a URI. **Never set `android:exported="true"` on that provider**: it fronts
app-private files, and exporting it would open them to every app on the device.

**An empty node always says why** rather than showing a blank list: "No books yet…" when signed in
with an empty library, "Nothing started yet…" for an untouched Continue Listening tab, and
"Tandem couldn't load your library…" when reading the cache itself failed.

**Signed out, Android Auto serves nothing** (issue #573). Sign-out clears the tokens and the role
and nothing else — the Room cache and the downloaded audio files stay, deliberately, because that
is what makes signing back in cheap. On the phone that is harmless; every screen is behind the
login screen. In the car it was not: the browse tree is built from that cache, and a downloaded
file needs no token to play, so a signed-out head unit listed the previous account's whole library
with artwork and played their audiobook at their stored position.

The fix is a gate, not a cache wipe. `com.booksync.auto.AutoAccountGate` asks one question —
`autoHasAccount(tokenManager.cachedAccessToken())` — and every Auto surface asks it before it
reads anything:

| Surface | Signed out |
|---|---|
| `onGetChildren` (root, both tabs, any remembered node id) | one leaf, "Open Tandem on your phone to sign in"; the loader never runs, so the cache is not read |
| `onSearch` / `onGetSearchResult` | nothing — not a message row, which a browser would render as a hit |
| `onSetMediaItems` (browse tap, voice, Assistant, `MEDIA_PLAY_FROM_SEARCH`) | refused above the Cast branch and above every resolve |
| `onGetItem`, `onAddMediaItems` | refused |
| `onPlaybackResumption` (media button, notification, Cast) | refused |
| a book already loaded when you signed out | the service watches the token and stops + clears the session |

The gate is on the account, never on the size of a list — that distinction *is* issue #573. The
message existed before and was pinned by a test, but the only route to it was the empty-list
fallback, so it could appear only on a device whose cache happened to be empty. `AutoWiringTest`
now carries a source guard that fails if the check is removed or reduced to that shape again.

**Signed *in* as someone else, the library cache is checked against its owner** (issue #575). The
gate above cannot help here — an account is signed in, it is simply not the one whose books are
cached. Issue #314 partitioned the reading tables by `(server, user)`; the library tables
(`book_pairs`, `ebooks`, `audiobooks`, and `sync_points` derived from them) were left global
because one Tandem's catalogue really is shared by every account on it. Nothing refreshed or
cleared them at login, so a second sign-in listed the previous account's books on the phone and in
the car, put them in the voice index, and played a **downloaded** one straight off the disk.
Offline that window never closed.

`com.booksync.data.local.LibraryCacheOwner` records which `(server, user)` the cache belongs to and
compares it at every authentication:

| What changed | What happens |
|---|---|
| nothing | nothing — a re-login must not cost the user their downloads |
| the **user**, same server | rows and files stand; the in-memory Auto search results are dropped and the owner re-stamped. One server's library is shared, so deleting would cost a large re-download and buy no privacy — and the *positions* are already scoped, so Continue Listening is correctly empty for the new account |
| the **server** | `book_pairs` / `ebooks` / `audiobooks` / `sync_points` / `sync_point_words` cleared, and `files/ebooks`, `files/audiobooks` and `files/covers` emptied — at a server change everything in them came from the outgoing server. Row ids are per-server, and `CoverArtHelper` caches at `filesDir/covers/{audiobookId}.jpg` — **id alone** — so another Tandem's artwork would be drawn onto this one's book of the same id |
| the owner cannot be read | `Unverified`: the browse node says "Tandem couldn't load your library…", search returns nothing, and no media id resolves. Failing open here is the bug |

**This is a check on state, not a hook on sign-out, and that is deliberate — do not "fix" it back.**
Sign-out is an event that gets missed: a session revoked from another device, a refresh token that
expired, the process killed mid-sign-out, a backup restored onto a different phone. A state check
catches all of those; a hook catches none of them. Clearing on sign-out is also actively harmful,
because it would re-download gigabytes for the ordinary same-account sign-out and sign-in, and it
would undo the property the section above builds on. Nothing on the logout path touches the cache,
and `LibraryCacheOwnerWiringTest` fails if that changes.

The recorded owner lives in the app's DataStore and is **not** removed by `TokenManager.clearTokens`
— it has to outlive the session or the next sign-in has nothing to compare against.

The check runs from `UserScopeProvider.onAuthenticated()`, which covers every phone entry (login,
demo sign-in, app start), **and from inside `AudioPlayerService`** before the browse tree, the
search index or a media-id resolve reads Room. That second half is not belt-and-braces: Android
Auto and system media resumption start the service with no Activity alive, so none of the phone
paths has run in that process.

Auto behavior is hard to debug from the car, so the app can record a log: **Account →
Diagnostics** starts a timed capture on either the *Android Auto* or *Tandem App* channel, shows
an ongoing notification while it runs, and lets you share the resulting log file.

### Desktop Head Unit walk-through (before every Play submission)

While the app is opted in to Android Auto distribution in Play Console, **every** submission is
reviewed against the [car app quality guidelines](https://developer.android.com/docs/quality-guidelines/car-app-quality),
and a failure there blocks the whole release, not just the Auto feature. Neither CI nor the emulator
can exercise Auto, so this pass is manual and has to be done by hand each time.

The JVM tests in `app/src/test/java/com/booksync/auto/` pin the parts that can be pinned —
tree shape, node caps, ordering, the empty-state leaf, search ranking, and (as source guards in
`AutoWiringTest`) the rules the service must keep. They are not a substitute for the walk-through;
they are what stops it from regressing between walk-throughs.

**Setup, once per machine**

1. Android Studio → **SDK Manager → SDK Tools** → check **Android Auto Desktop Head Unit Emulator**.
   It installs to `$ANDROID_HOME/extras/google/auto/`.
2. On the phone, enable Auto's developer mode: **Android Auto** settings → tap *Version* ten times →
   overflow → **Start head unit server**.
3. With the phone plugged in:

   ```bash
   adb forward tcp:5277 tcp:5277
   "$ANDROID_HOME/extras/google/auto/desktop-head-unit"     # .exe on Windows
   ```

**Checklist to walk (record the result in the release checklist)**

| # | Check | Pass looks like |
|---|---|---|
| 1 | Connect the phone with the app **not** running | The car shows the browse tree. Nothing starts playing on its own. |
| 2 | Browse root | Two tabs, "Continue Listening" and "Library", and the Tandem icon. |
| 3 | Open each tab | Content appears in a couple of seconds, well inside the ~10 s budget. |
| 4 | Open Library with a large library | Alphabetical, no book listed twice, and books that are not downloaded are present. |
| 5 | Play a downloaded book, then a book that is not downloaded | Both start; the second streams. |
| 6 | Pause, then resume from the car's transport controls | Resumes where it stopped. |
| 7 | Disconnect and reconnect mid-book | The book is at the top of Continue Listening at the right position, and **nothing auto-plays**. |
| 8 | Voice: "Play *&lt;a book title&gt;* on Tandem" | That book starts. |
| 9 | Voice: search by author or series name in Auto's search UI | Matching books are listed and playable. |
| 10 | Voice: "Play Tandem" with no title | The most recently played book starts. |
| 11 | Turn the server off (or airplane-mode the phone) and browse | Downloaded books still browse and play; nothing hangs waiting for the server. |
| 12 | Sign out on the phone, then browse in the car | A single row reading "Open Tandem on your phone to sign in" — not a blank list, and not the library. Then check the rest of #573: a voice query resolves nothing, and a **downloaded** book cannot be played by any route. |

Rows 1, 7, 11 and 12 are the ones most likely to fail a review, and rows 8–10 are the voice-actions
checklist item that used to be advertised in the manifest without being implemented at all.

If Auto ever becomes not worth the review dimension, **opting out is a Play Console listing change,
not a code change** — the browse tree keeps working for sideloaded users either way.

## Crash reporting

There is no crash SDK — no Crashlytics, no Sentry, nothing that ships data to a third party
(issue #230). What exists instead is two pieces:

- **Uncaught exceptions are written to the app diagnostics log.** `BookSyncApp.onCreate`
  installs `CrashLogHandler` as the process-wide default handler. It appends the stack trace
  plus app version/build, device model and Android version to `files/app_diagnostics.log` and
  then delegates to the handler it replaced, so the process still dies the way Android expects
  and Play Vitals still sees the crash. The write is **not** gated on diagnostics being
  enabled: nobody turns diagnostics on before a crash they did not know was coming.
- **Account → Report a problem** shares that log, with the same version/device facts repeated
  in the message body (share targets are free to drop attachments, and several do silently).

To see it work on a debug build: `adb shell am crash com.booksync`, then
`adb shell run-as com.booksync cat files/app_diagnostics.log` — the report is delimited by
`=== Tandem crash ===` / `=== end of crash ===`.

**Release builds are minified, so a trace is only readable with that release's `mapping.txt`.**
Upload `app/build/outputs/mapping/release/mapping.txt` to Play for every release you ship, and
keep a copy: it is what turns both a Vitals report and a user-shared log into named frames. A
report from a version whose mapping was never kept is close to unusable.

## Google Cast

Audio can be cast to a Chromecast, but only a **downloaded** book. A receiver cannot send a bearer
token, so the phone serves its own copy of the file to the speaker over the local network
(`LocalCastHttpServer`) instead of the receiver fetching it from the Tandem server. The Cast
control channel is outbound from the phone, but the speaker's fetch is a new connection *to* the
phone, so a network that isolates speakers (for example, on their own VLAN) must allow them to
reach the phone on the **cast port**. The port is **8484** by default and can be changed under
Account > Google Cast (1024-65535; applied at the next cast), which also shows the address the
speaker fetches from. If that port is busy the phone falls back to a random one for that session
and says so on the same screen; a firewall rule for the configured port will not cover that
session. When a speaker does not fetch within about eight seconds of accepting the load, or
reports an error, the app ends the Cast session, resumes playback on the phone and shows why on
the player screen (issues #931, #932).

## Music Assistant speakers

A second, separate way out of the phone (issue #966): the speaker button next to the Cast button
hands the book to a Music Assistant speaker through the Tandem server, which drives Music
Assistant with the person's own token. It needs no download, but needs the phone online, and it
appears only when the server reports the feature on and connected for the signed-in person; with
it off, the player is unchanged. Each person sets it up under Account > Music Assistant speakers,
right below Google Cast (the same server setting as the web's Account page, so a token connected
on the web is already there and the screen says so; never for the demo account). The admin's half
is on the web's System page.

The parts: `SpeakerRepository` (the `/api/speakers` routes; an older server's 404 reads as "not
available"), `SpeakerSession` (the app-wide speaker mode: hand-off, polling, the way back), the
pure rules in `player/speaker/` and `ui/account/SpeakerConnectionModel`. While a speaker has the
book the phone writes no positions; how that is enforced is in
[position-sync-contract.md](position-sync-contract.md), "Playing on a speaker", and the user-facing
behaviour in [music-assistant.md](music-assistant.md), "On Android".

## Privacy

The user-facing statement of what leaves the device is **[privacy.md](privacy.md)**, and it is
the document Play's listing links to. In short: the app talks to the server the user configured
and to nothing else, with one exception — the reader's **Define** action sends the selected word
to `en.wiktionary.org` on demand, unauthenticated, on its own OkHttp client with no Bearer
interceptor (`AppModule.provideWiktionaryOkHttpClient`), falling back to `api.dictionaryapi.dev`
(`AppModule.provideDictionaryOkHttpClient`) when Wiktionary has no English entry for the word
(issue #608). No analytics, ads or crash-reporting SDK is present in the build.

Two things carry an identity to the user's own server on every position write: the app-generated
install id from `DeviceIdManager` (a random UUID, not a hardware identifier) and the device name,
which defaults to `Build.MANUFACTURER + Build.MODEL` and is user-overridable.

`server/tests/test_android_no_personal_hosts.py` pins that `en.wiktionary.org` and
`api.dictionaryapi.dev` stay the only hard-coded third-party hosts under `app/src/main/java`.
**A new destination fails that test on purpose** — adding one means updating the policy and the
Data safety answers in [play-listing.md](play-listing.md) in the same change.

## Walkthrough

A guided, five-minute tour (issue #597) runs over the real UI on first sign-in on a fresh
install, and any time after that from Account → Help → **Replay the walkthrough**. It covers
Home's three sections, opening a book from Library through the overflow sheet and its Details
screen, the reader (bringing up the toolbar, the page-level Switch to Audio jump, Follow audio,
which keeps the page in step with the audiobook with the sentence highlighted and the spoken word
marked inside it, and the selection menu's Sync to Audio and Read along), the player paused at
that sentence, Switch to Reader back,
Library's filters and search, the Downloaded tab, and Account's Storage/Server rows — ending on
the replay row itself.

Each step spotlights one real control with a scrim and a card (`ui/tour/TourOverlay.kt`); most are
**guided taps** — the user taps the highlighted control themselves and the tour advances on the
resulting event, not on a timer or a Next button. `TourController` (`ui/tour/TourController.kt`)
is the state machine behind this, app-scoped rather than tied to a ViewModel because the reader is
a second Activity; `TourAnchorRegistry` is how a real element, Compose or View-based, reports
where it currently is on screen.

**Degradation is explained, never silent.** The tour runs against any server: the demo library
guarantees every step has something to point at, but an ordinary library can be missing a synced
pair, a Refresh sync data row, or (for a non-editor) Unlink pair. A step whose control never shows
up within its anchor-timeout window renders centred with `emptyBody` copy saying why, rather than
being skipped outright; a run with no qualifying pair at all collapses every pair-dependent step
into one explained skip card instead of silently dropping them.

**The reader's selection step streams.** "Press and hold a word, drag to select a sentence, then
tap Sync to Audio" needs a synced pair whose audio is reachable — either already downloaded or
reachable over the network right now (`selectionSyncAvailable` in
`ui/reader/ReaderSelectionAvailability.kt`) — not a downloaded audiobook specifically: the match
itself resolves through the cached sync map and the player streams the result, the same way the
ordinary selection-toolbar "Sync to Audio" action does outside the tour. The step only degrades
when the device is offline with nothing local for that pair, in which case Skip runs the
page-level sync instead.

## Reader

`ReaderActivity` hosts Readium's `EpubNavigatorFragment`. Two things it does to the publication
before the navigator ever sees it are worth knowing about.

### The `<head/>` transformer

Readium 3.1.2 injects its stylesheet and its JavaScript into every XHTML resource by finding a
literal `</head>` and splicing its tags in front of it. A self-closing `<head/>` is well-formed
XHTML and has no such tag, so the injector throws `No </head> closing tag found in this resource`
*while the WebView is streaming the response*. The WebView renders its own error page for that
spine item — and since the tap that reveals the toolbar and the swipe that turns the page are
both driven by the JavaScript that never got injected, the reader is then a dead end for that
book, with only the system Back button. Calibre writes exactly this shape for the SVG cover title
page it generates, so it is not a rare content bug (issue #373).

`normalizeEpubHead` in `ui/reader/EpubHeadNormalizer.kt` rewrites `<head/>` to `<head></head>`
and returns its input untouched otherwise. It is deliberately the narrowest possible rewrite:
this code runs over every page of every book, so anything looser would be a general-purpose
content rewriter nobody asked for. The byte-level wrapper decodes as ISO-8859-1 — the one charset
that round-trips any byte sequence — so a UTF-8 resource comes back byte-identical.

It is wired in through `PublicationOpener(onCreatePublication = ...)`, which is the one hook
Readium 3.1.2 offers between parsing and building a publication: it hands over the
`Publication.Builder`, and `ReaderActivity.normalizeHeads` replaces `builder.container` with a
`TransformingContainer` that decorates XHTML/HTML entries only. There is no separate resource-
transformer registry in this version of the toolkit; the container wrapper *is* the supported
interposition point, and it sits below the navigator's `WebViewServer`, so the injector sees the
rewritten bytes. **The user's files are never modified** — the rewrite happens in memory, per
read.

### The escape hatch

Because any resource failure produces the same dead end, `ReaderActivity` also implements
Readium's `Navigator.Listener.onResourceLoadFailed`: it reveals the toolbar (which the missing
JavaScript can no longer do) and shows a snackbar, *This page could not be displayed*, with a
**Next chapter** action that calls `navigator.go(nextLink)`. `ResourceFailurePolicy` holds the
decision — which resource has already been reported, whether the bars need revealing, whether
there is a next resource at all — so it can be unit-tested without a WebView, the same way
`PositionSavePolicy` and `PageAudioHandoff` are.

One limit worth recording: Readium calls `onResourceLoadFailed` from `WebViewServer` when the
*container* fails to produce a resource, which is upstream of the HTML injection. An injector
failure like the `<head/>` one surfaces only as a broken response stream, so it does **not** reach
this callback. The transformer is what fixes that case; the escape hatch covers everything else
(a missing or unreadable spine item, a truncated download) and keeps any future variant a
nuisance rather than a lock-out.

### Read-along (issue #762)

While the audiobook plays, the reader can follow it: the current sentence is
marked (highlight by default, underline from Display Settings → Reading), the
word being spoken is marked inside it when the sync map carries word timing,
and the page turns when the sentence leaves it.

- **Entry.** "Read along" on the player opens the reader on the matching page
  and keeps playing. "Follow audio" in the reader toolbar starts the audio at
  the visible page (the same page→audio match as Switch to Audio) and plays.
  Both go through the readiness gate: no sync map, no following.
  Pressing the toolbar button again stops following and pauses the audio
  (the reader's audio controls go with it); leaving the reader does not
  touch playback.
- **Logic.** `ui/reader/ReadAlongController.kt` is pure Kotlin: audio
  position → sync point via `SyncMatcher.pointForAudioPosition` (no new
  matching rule, parity fixtures unchanged), decorate on sentence change, jump
  only when the page reports the sentence off screen, and a 1.5 s echo window
  after our own jump. A locator emission outside that window is only a
  suspect manual turn: the reader waits for the page to settle (700 ms) and
  asks the page whether the sentence is still on screen. If it is, the
  emission was Readium's own snap-back or settle and following carries on; if
  it is not, following pauses without pausing the audio and "Back to audio"
  appears. A paused follow resumes by itself when the sentence returns to the
  screen, or when "Back to audio" is tapped.
- **Position.** While following, `ReaderActivity.savePosition` drops every
  save, so `AudioPlayerService`'s heartbeat is the only writer and the record
  stays `audiobook`-sourced (`docs/position-sync-contract.md`). A manual turn
  or switching following off lifts that; the next reader save claims `ebook`
  as before. Resume re-anchoring is skipped while following.
- **Marking.** One Readium `Decoration` in group `read-along`, anchored by
  the sync point's `epub_text_preview` as a text quote. Only the first line of
  the preview is quoted: a preview can span two paragraphs (the server joins a
  dangling fragment to the next sentence), and a quote across a block boundary
  never matches the page text.
  The preview is the whole sentence for maps aligned since issue #763; an older
  map holds only its first 200 characters until it is realigned, so a longer
  sentence is marked up to that cut, and a preview of exactly 200 characters
  gets no context after it. While following is paused the mark stays on the
  sentence that was current.
- **Word mark (issue #836).** Inside the marked sentence, the word being read
  gets its own stronger mark. The data is per-word start times from
  `GET /api/files/syncmap/{pairId}/words`, one value per whitespace token of
  the sentence's `epub_text_preview` (the token rule is `WordTokens`, pinned by
  the shared `word_tokens_cases.json` parity fixture). They are fetched after
  the sync map is saved, cached in the `sync_point_words` table (database v24),
  dropped wherever the sync points are, and fetched once on demand when
  following starts with none cached. The word is found 150 ms at a time:
  `ReadAlongController.onAudioPosition` binary-searches the sentence's starts
  and yields an `Action.Word` only when the token changes. It is drawn with the
  CSS Custom Highlight API (`CSS.highlights`, registered as `tandem-word`)
  rather than a Readium decoration: the page search in `WordMark.kt` builds one
  DOM `Range` per token once per sentence, and each word change is a single
  `CSS.highlights.set`. The sentence `Decoration` and its 700 ms relayout are
  unchanged. It falls back to the sentence mark alone, never a wrong word, when
  the sentence has no word timing (an interpolated point, or a transcript made
  without words), when the number of ranges the page search built differs from
  the number of timed words, when the whole sentence cannot be found on the
  page, or when the WebView has no `CSS.highlights`. The mark is cleared when
  following stops or pauses for a manual turn, and on Back to audio before the
  sentence is marked again.
- **Page turn on the word (issue #841).** `wordMarkSetScript` also reports
  whether the word it painted lies in the current column, past the right edge,
  or past the left edge. A word past the right edge means the sentence runs onto
  the next page, so the reader turns forward at once
  (`ReadAlongController.onWordOffPage`: one turn per sentence, and it arms the
  same echo window as a jump). The sentence-start visibility check above stays
  as it was and is what turns the page for sentences without word timing.
- **Audio.** The reader attaches its own `MediaController` to the running
  service and polls every 150 ms (500 ms before the word mark; the player and
  the mini player still poll at 500 ms). Sentence work is idempotent, so the
  finer cadence costs one binary search per tick. Its pause button announces
  `CMD_USER_PAUSE` first, like the player's.
- **From a selection.** "Read along" in the text-selection toolbar (next to
  Define and Sync to Audio, same availability rule as Sync to Audio) looks the
  selected sentence up in the sync map and starts following from it, without
  leaving the reader. Unlike Sync to Audio it writes no handoff bookmark and
  sets no pending audio seek. It works while following is already on or
  paused: it seeks, and following resumes with the "Back to audio" chip
  hidden. All three entry points share one start path
  (`ReaderActivity.startFollowing(FollowStart)`).
- **Toolbar allow-list.** The selection toolbar keeps only Copy and Tandem's own
  items; every other item, system or OEM, is removed whatever its title
  (`selectionNoiseItemIds`). The system's Read aloud is removed on purpose:
  Read along replaces it.
- **No rewind on a read-along start.** A page or selection start looks the
  audio up with `rewindMs = 0` and sends `CMD_SUPPRESS_NEXT_RESUME_REWIND`
  before it seeks and plays, so `ResumeRewindPlayer` skips its resume rewind
  for that one play. Ordinary resumes, Sync to Audio and the reader's own
  play/pause button keep the 5 s rewind.

## Position sync

The Android app writes position through the same endpoint as the web app and follows the same
anchor rules — chapter + sentence index is portable, the Readium locator is a device-local hint.
Before changing anything in the reader's save/restore path, read
[docs/position-sync-contract.md](position-sync-contract.md); the failure mode (reopening at the
wrong page) is silent.

Two chapter numberings meet in the reader (issue #804). The server's `epub_chapter` counts every
OPF spine item; Readium's `readingOrder` leaves out `linear="no"` ones. `SpineChapterMap` maps
between them, and `ReaderActivity` applies it only where a chapter crosses to or from something
server-shaped: `serverChapterOf(locator)` for saves, match hints and handoffs, and
`chapterNumbering` for the restore ladder and the read-along locator. Inside the reader, indexes
stay reading-order indexes (`readingOrderIndexOf`). A book that cannot be mapped gets the identity,
which is the behaviour from before the map existed.

Sync-matching logic is duplicated on server and Android on purpose and pinned by shared golden
vectors in `server/tests/fixtures/sync_parity/`. Never change matcher behavior on one platform
alone.

## API version handshake

`SUPPORTED_API_VERSION` in `app/src/main/java/com/booksync/data/remote/VersionCompat.kt` is the
app's claim about what it needs from a server. It is compared against the `api_version` the server
reports from `GET /api/health`, once per process — on Home (the first screen with both a server and
a session) and on the first-run "Check connection", whichever happens first. A mismatch raises a
non-blocking banner naming the side that is behind; a server that reports no version at all raises
nothing.

**Bump `SUPPORTED_API_VERSION` only in the same change that starts requiring server behaviour an
older server does not have** — a field, an endpoint, or a parameter added on the server side that
this app now depends on. Bumping it without such a requirement tells every operator running a
perfectly good server to go upgrade it, and the banner stops being read.

When you do bump it:

1. Bump `API_VERSION` in `server/version.py` to the same number, in the same PR — the client's
   constant is meaningless unless a server actually advertises it.
2. Update the support window in [operations.md](operations.md) if the guidance there changes.
3. Expect operators to see the "upgrade the server" banner until they deploy. That is the point.

Neither number is a release counter: `versionName`/`versionCode` in `app/build.gradle.kts` and
`APP_VERSION` in `server/version.py` move every release, `API_VERSION` moves almost never.
