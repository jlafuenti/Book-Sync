# Changelog

All notable changes to Tandem are recorded here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the project aims at
[Semantic Versioning](https://semver.org/spec/v2.0.0.html).

One version number covers the whole repository — server, web and Android move together. It is
written out in four files by hand; [docs/releasing.md](docs/releasing.md) says which, and a test
fails if they drift apart. `API_VERSION` in [`server/version.py`](server/version.py) is a
*different* number with its own rule: it is the client-compatibility contract and moves only on a
breaking API change.

**Upgrade notes** belong in the version's own section, under an `### Upgrade notes` heading —
irreversible migrations, removed endpoints, a minimum app version for a given server, anything an
operator must do by hand rather than read about afterwards.

## [Unreleased]

### Security

- `semver`, a tool used only while building the web app, moves to 6.3.2, which fixes a slow
  version-range parse (GHSA-rfgr-cjwv-66j6). It is not part of what the browser loads.
- `glob` moves to 15.0.20 and `minimatch` to 11.0.31, both used only while building the web app.
  This fixes ignore patterns that could be skipped (GHSA-c2rc-mfgr-7g6v, GHSA-hp5p-9wvv-f553) and
  a slow pattern compile (GHSA-p9q2-3w37-w9wr). Neither is part of what the browser loads.

## [0.13.0] - 2026-12-23

### Added

- The Android app can hand the audiobook you are listening to over to a Music Assistant speaker
  (#970), from the full player, alongside Google Cast and the phone's own output, and set up the
  per-person switch and token from its Account screen. It shows only once the server is set up and
  your account is connected, as on the web.

- Next up removals are remembered per account: `GET`/`POST`/`DELETE /api/next-up/dismissals` (#921).
- The web Account page can change your password (#962), as the Android app already could. It
  signs out every device, this browser included, and the login screen says so.
- A `demo` role for the shared account on a public demo server (#963). A demo account reads,
  listens and saves positions like a `user`, but the server refuses it `change-password`,
  self-service account deletion and `logout-all` (403 `demo_account_locked`), and keeps its stored
  theme unchanged. The web and Android Account screens hide those controls for it and say why.
  Admins assign the role from User Management; registration and invites cannot. A demo account is
  never given a forced password reset, so an admin reset is how its password is put back.
- Per-user API keys for headless clients such as Music Assistant (#966). Make one on the web under
  Account → Connected apps, confirming your password and choosing when it expires (30, 90, 180 or
  365 days, or never); it is shown once and sent as `Authorization: Bearer tandem_...`. A key
  reaches only the audiobook list and detail, chapters, audio and cover streaming, and its user's
  positions; every other route answers 403 `api_key_scope`. Revoking a key, a password change, an
  admin reset or signing out everywhere ends it. Managed through `POST`/`GET`/`DELETE
  /api/auth/api-keys`; not offered to the demo account, and a key stops working if its account is
  switched to the demo role.
- A Music Assistant provider (#966): lists your Tandem audiobooks in Music Assistant, streams
  them, resumes at your Tandem position and saves progress back, using an API key. It lives in its
  own repository, [tandem-music-assistant](https://github.com/jlafuenti/tandem-music-assistant), and installs from Music Assistant's community
  catalog (Music Assistant 2.11 or newer).
- Play on Music Assistant speakers: the web player can hand its audiobook to a Music Assistant
  speaker and take it back. An admin makes it available on the System page with Music Assistant's
  address (`music_assistant_enabled`, `music_assistant_url`; **Test address** checks that `/info`
  answers, `POST /api/settings/test-music-assistant`). There is no shared token: each person turns
  it on for themselves on the Account page (Music Assistant speakers → Play on Music Assistant
  speakers, off by default for every account, `users.speakers_enabled`, migration 0038) and connects
  their own Music Assistant long-lived token, which the server checks against Music Assistant before
  storing it encrypted and never sends back (`GET`/`PUT`/`PATCH`/`DELETE /api/speakers/connection`);
  **Check connection** runs the same check again with the token on file and stores nothing (`POST
  /api/speakers/connection/check`). Once a token is saved the section says so and hides the field, on
  the web and in the app alike, because the token is shared; **Replace token** opens an empty one.
  Turning it off keeps the token; deleting an account deletes it.
  The server does the talking, through `GET /api/speakers`, `POST /api/speakers/{player_id}/play`,
  `GET /api/speakers/{player_id}/state` and `POST /api/speakers/{player_id}/command`, always with
  the requesting person's token; switched off is `speaker_disabled` and no token is
  `speaker_not_connected`. Each person also needs the Tandem provider installed in Music Assistant
  with their own API key, and the server refuses (`speaker_account_not_linked`) rather than play
  through someone else's. A provider is tied to a person by its name, `Tandem` followed by their
  username (`Tandem alice`, or with brackets, parentheses, a dash or a colon; any case, the whole
  username), or else, while it keeps the default name `Tandem`, by having already saved a position
  with their key; any other name disables that fallback. A key now remembers the client that last
  wrote a position with it (`api_keys.client_id`, migration 0037), which is how the server knows
  whose provider is whose. While a speaker plays, the browser writes no position: the provider does.
  Not offered to the demo account or to API keys. The speaker button shows only when the feature is
  available, switched on and connected. See `docs/music-assistant.md`.

### Changed

- Next up honours a per-series removal until the series is read again (#920).
- Dependency updates from Dependabot: on the server rapidfuzz 4.0 (#1003), cryptography 51
  (#987), FastAPI 0.168, Starlette 1.10, SQLAlchemy 2.1.10, uvicorn 0.58 and ebooklib 0.21 (#939,
  #948, #958, #992, #1001), with matching worker floors for FastAPI, uvicorn and python-multipart;
  in the web build `@vitejs/plugin-react` 6 (#857), no longer held back, plus Vite 8.4, vitest 5.1,
  jsdom 31 (#947) and `@testing-library/jest-dom` 8 (#957) for the tests; on Android the Cast
  framework 23 (#903), Android Gradle Plugin 9.5, Gradle 9.9.4, kotlinx-serialization 1.13 and
  `androidx.core` 1.20 (#940, #950, #993, #1004); and GitHub Actions updates. 44 Dependabot PRs in
  all since 0.12.0.
- With the Library filtered to a series (`?series=`), each card and row now shows that series and
  the book's number in it, such as "Axis Chronological #6", instead of the book's primary series
  with a `+N` (#917). The unfiltered label is unchanged.
- A book can now belong to several series (#905), such as a Discworld book that is also in its
  Witches sub-series. Each ebook and audiobook keeps an ordered list of `{name, index}` entries,
  and the first is its primary series. The API field is `series_list` on the ebook, audiobook and
  match-result objects and on the metadata PATCH body, which also takes `series_add` to append
  names a book lacks. The old single `series` and `series_index` fields are gone. A normal scan
  still fills only a book with no series; a rescan or an Audiobookshelf enrich now adds the names
  a book is missing, keeps its order and edits, and never removes one. A series you cleared stays
  cleared. The library list, search, the `?series=` filter and the series facet look at every
  series on either half of a pair, and auto-pairing accepts two books when any one of their
  series agrees. The pair-discrepancy view compares the whole list as one `series` field.
- Series are written to and read from files in the formats Audiobookshelf uses (#905). EPUBs get
  one `calibre:series` meta per series, each followed by its `calibre:series_index`, and EPUB3
  `belongs-to-collection` series are read too. Audio files get the grouping tag as `Name #1;
  Other #2.5`, `SERIES` as the names joined by `; `, and `SERIES-PART` as the indexes joined the
  same way, written only when every series has an index. A `;` inside a series name is written as
  a comma. Audiobookshelf's library listing carries the series only as one comma-joined string,
  so a series name that contains a comma is read as two (the same limit Audiobookshelf has).
- The web app shows, edits and browses several series per book (#907). Library cards and rows
  show the primary series with a `+N` for the rest, the book page links every series (each to
  the Library filtered to it, with its own book number), and the Series page lists a book under
  every series it is in. The metadata editor's two series fields become a series list: add,
  remove and reorder entries (the first is the primary), with the library's existing series
  names suggested in a dropdown as you type (typing "quil" lists "The Quill Files"), so an
  existing series is picked rather than retyped; bulk edit's series field suggests them too.
  The Match tab compares and applies a result's whole series list,
  the Unpaired and Transcription filters and searches match any of a book's series, and Home
  "Next up" suggests a book that is in two series once. Bulk edit gains a "Replace series" /
  "Add to series" choice, so a series can be added to many books without touching the ones they
  already have. Needs the server release that returns `series_list`.
- Bulk edit numbers each book in a series on its own (#913). Once a series name is entered, the
  single "Series Index" box becomes a list with one row per selected book (title, author and a
  number box), each starting at the book's current number in that series, with a "Number 1 to N
  in this order" button to fill them in sequence; the editor saves one patch per book. The
  choice is now "Replace all series" / "Add or update this series", because the metadata PATCH's
  `series_add` now changes the number of a series the book already has (keeping its place) when
  the entry carries one, instead of ignoring it. A rescan or enrich still never changes an
  edited number.
- Bulk edit opens with the values the selected books share (#914). Author, publisher, published
  year and the series name are filled in when every selected book has the same value and show
  "Varies — leave blank to keep each" when they differ. A shared series opens in "Add or update
  this series" mode so an unchanged list is never replaced. A prefilled field left as it was is
  not sent, so saving does not rewrite every file for nothing; a blank field still means keep.
- Dependency updates from Dependabot: on the server FastAPI 0.165.1, Uvicorn 0.55, lxml 6.2,
  rapidfuzz 3.14.7, pydantic-settings 2.16.4 and packaging 26.4 (from #983). httpx stays on 0.28:
  audible 0.13.1 caps it below 0.29, so the 0.29 bump in that PR cannot install.

### Fixed

- The server image builds again with the DRM plugins enabled (`INSTALL_DRM_PLUGINS=1`). The DeACSM plugin bundles an
  old oscrypto that could not read a two-digit OpenSSL version such as Debian's 3.5.10, so `calibre-customize` failed
  and the build stopped; the build now patches its version check.
- An M4B whose legacy `chpl` chapter atom is truncated no longer breaks the scan or tag write-back:
  the file is opened with that atom ignored, as files with an undecodable chapter title already were,
  and Troubleshoot Library now lists it under bad chapter encoding so Repair can fix it (#977).
- Sorting the web Library by Series while it is filtered to one series now orders the books by
  their number in that series. Books whose first series is a sub-series came out clumped by
  sub-series instead (#975).
- After the forced password reset, the web went to the login screen without saying why. It now
  says the password changed and to sign in again (#962).
- The metadata PATCH for an ebook or audiobook now says when the row was saved but the file could
  not be written: the response carries `write_back: {ok, error}`, and the web shows the error after
  a save or bulk edit instead of a silent 200 (#894).
- M4B write-back now writes the album as the book's title, as MP3 and FLAC have since #886, so
  Readarr-style managers keep the file on the right book instead of re-filing it under a series
  name left in the album (#929).
- Library files Tandem rewrites keep their mode instead of ending up `0600` (#885). An EPUB
  metadata write-back or a chapter remux replaced the file with a temp file created as `0600`, so
  any program reading the library as a different user lost access to it. A rewritten file now
  keeps the original's mode and, when the server is allowed to set it, its owner, and a file
  placed into the library by an import gets the normal mode for the server's umask. The EPUB
  write-back also stages its temp file next to the book, so the replace is an atomic rename rather
  than a copy between filesystems, which means it now needs write access to the book's folder.
- Writing metadata back to an MP3 or FLAC/Ogg audiobook no longer puts the series in the album
  tag or the series index in the track number (#886). Readarr-style managers identify an
  audiobook by its album, so after a pairing or a metadata edit their folder watcher re-linked
  the file to another book in the same series, within about a minute and again on every later
  write. The album is now the book's title, the series goes to grouping (`Series #N`) plus
  `SERIES` / `SERIES-PART` tags (ID3 `TXXX` frames, Vorbis comments), as M4B files already had,
  and the track number is left alone. Clearing a series now leaves the album in place for M4B
  too. A rescan reads the explicit `SERIES` tag first and falls back to the album only when it
  differs from the title, so a file written before this change keeps its series, and a file
  whose album is simply its title no longer gets the title as its series.
- Applying a Google Books cover no longer saves Google's grey "image not available" placeholder
  (#888). The search asks Google for its largest (`zoom=0`) rendition, and for some volumes that
  answers with the placeholder PNG while the listed thumbnail is the real cover. Apply-cover now
  falls back to the `zoom=1` thumbnail in that case, and refuses the placeholder (HTTP 422) when
  no real cover exists, so the book keeps its current cover and stays on the missing-cover list.
- Writing metadata back to an EPUB now changes only the primary `dc:title`, `dc:creator` and
  `dc:date` instead of setting every repeated element to the same value (#889), so subtitles,
  collection titles, co-authors, illustrators, translators and modification dates survive. Roles
  and title types are read from both `opf:role`/`opf:event` attributes and EPUB 3 `refines` metas.
  The written element moves to the front of its kind so a rescan reads the same value, and a file
  with only secondary elements gains a new primary one. A co-author already named in a joined
  author field is merged into the primary creator rather than credited twice, and removing an
  element also removes the metas refining it.
- Audio metadata is now written into files that had no tags at all; before, a tagless MP3, M4B or
  FLAC was skipped as if it could not be opened (#893).
- Writing audiobook metadata no longer overwrites the M4B track number with the series index, and
  a full release date in the file is kept when its year already matches the library's year, on
  M4B, MP3 and FLAC/Ogg and in the Audiobookshelf write-back (#895).
- An M4B whose chapter titles are not valid UTF-8 (a legacy Nero `chpl` atom) now scans with its
  embedded tags and cover and accepts metadata writes, instead of falling back to the filename and
  silently writing nothing. Tandem reads around the bad atom and no longer repairs the file on its
  own during an Audiobookshelf sync; Troubleshoot still lists the file and its Repair button is
  unchanged (#935).

### Security

- The web build's PWA step no longer pulls in a minimatch version open to a glob-pattern
  denial of service (GHSA-g3hv-75wg-m249). `web/package.json` overrides workbox-build's `glob`
  to 14, which brings minimatch 11. Forcing minimatch 11 under workbox's own glob 11 was tried
  first and rejected: that pair matches no files at all, which would have shipped an empty
  offline cache without failing the build. Build-time only; nothing in the served app changes.

### Upgrade notes

- To lock a public demo account (#963), set its role to `demo` in System → User Management. No
  migration: `role` is already a free-text column. Android builds older than this release do not
  know the role and treat it as unknown, which hides the editor controls a `user` would not see
  anyway; they still show the account controls, which the server now refuses.
- Migrations 0037 (`api_keys.client_id`) and 0038 (`users.speakers_enabled`, off for every existing
  account) run on start. Play on Music Assistant speakers stays hidden for everyone until an admin
  enables it and each person turns it on and connects their own Music Assistant token.
- Migration 0036 adds `api_keys`; it runs on start.
- Migration 0035 adds `next_up_dismissals`; it runs on start.
- Migration `0034_series_entries` runs when the server starts: it moves each book's series into
  the new `ebook_series` and `audiobook_series` tables and turns the old "cleared" marker into a
  `series_cleared` flag. No manual step. It drops the old `series` and `series_index` columns, so
  rolling back means running the downgrade, which keeps only each book's primary series.
- Android builds older than the release that carries #908 do not know `series_list`, so they show
  no series (and no series grouping) until updated. Nothing else about them changes.
- Files are not rewritten on upgrade: a book's file tags change to the new multi-series format
  only the next time it is edited or enriched. Files that already carry one series read back
  exactly as before.
- Files already at `0600` from the #885 bug stay that way, because a rewrite now keeps the mode it
  finds. If another user needs to read them, run this over the library folders once:
  `find <library> -type f -perm 600 -exec chmod 644 {} +`. A library that every program reads as
  the same user is unaffected and doesn't need it.
- Files written before this change keep the series in their album until Tandem writes their
  tags again (a pairing or a metadata edit). Nothing rewrites them automatically, and books
  another tool has already re-linked have to be fixed in that tool.
- Placeholder covers saved before this change stay in place. Re-apply a cover to fix them; the
  placeholder is a 9,103-byte PNG.
- EPUBs flattened by an earlier write-back are not repaired: the lost subtitles and credits are no
  longer in the file. Replace the file from its source to get them back.

## [0.12.0] - 2026-10-30

### Added

- Home: a Next up card's menu can remove that series from Next up until it is read again, with Undo (#922).
- The Transcription queue page shows a banner while the transcription worker is unreachable,
  saying since when and that the queue is on hold rather than failing (#866). It reads a new
  `GET /api/transcription/provider-status`, which reports the queue's own state and never probes
  the worker itself.

### Changed

- The System page is reorganised so library maintenance lives in Troubleshoot Library. The
  Unsupported Files view and the Rebuild Sync Maps card move there. Unsupported files now have a
  single section with every action the old view had: convert one or all, keep or delete
  originals, delete an original already converted, and force-delete. Old `/system/unsupported`
  links open Troubleshoot. On the System page, the Troubleshoot Library entry now shows how many
  issues are open before you click in. Issues already queued for the re-transcription that fixes
  them are left out of that number and named in its tooltip, so the word-timing backfill doesn't
  read as hundreds of problems; the Troubleshoot page itself still lists them all. Hardcover now
  sits beside Audiobookshelf and Updates beside the disk breakdown, Import Sources has a Back to
  System button, and Nook is no longer listed as an import source, since it isn't supported.

- The server's local transcription provider now runs on faster-whisper instead of openai-whisper
  (#843), and returns word timing the same way the Jetson worker does: each sentence keeps the
  words it was built from, grouped by the worker's rules. It runs int8 on the CPU, or float16 on
  CUDA when the GPU libraries are present, and no longer pulls torch. CI now also publishes the
  server image with the local provider built in, as `tandem-server:main-local` beside the plain
  `main`.

- Dependency updates from Dependabot: on the server FastAPI 0.161, Starlette 1.9, SQLAlchemy
  2.1.6, asyncpg 0.32, Pydantic 2.14 and audible 0.13 (#870), with matching FastAPI and nltk
  floors for the worker (#867, #868) and a faster-whisper floor of 1.2.1 (#859); in the web
  build `vite-plugin-pwa` 2.0 (#856), a major version whose only breaking change is the peer
  range for its assets generator, which Tandem does not use (the generated service worker
  precaches the same 45 files with the same rules), plus React 19.3.1, Vite 8.3.4 and vitest
  5.0.5 (#863), serialize-javascript and fast-uri patches (#876, #874); on Android Kotlin
  2.4.21, OkHttp 5.5.1, kotlinx-serialization 1.12, DataStore 1.3 and Gradle 9.8.2 (#871);
  and a GitHub Actions update (#869). `@vitejs/plugin-react` 6 (#857) is still held back for
  the Babel collision described under 0.11.0.

### Fixed

- A transcription worker that restarts mid-job no longer holds up the queue for the full remote
  timeout (#881). The server waits on the upload request for up to that timeout (24 hours by
  default), and a restarted worker never answers it, so the item sat at its last progress with
  nothing logged and nothing else was dispatched. The server now gives up on the request, logs
  a warning and retries the item (which resumes from the worker's checkpoint) when the worker's
  status reports a new instance, when the worker stops running our file for 60 seconds, or when
  the status endpoint is unreachable for 2 minutes. The trade-off: a worker that answers its
  status endpoint but takes over a minute between finishing a job and sending the response would
  now be retried. On production the longest gap measured was about 7 seconds.

- A library scan no longer rewrites every M4B audiobook that Audiobookshelf has a language,
  ISBN, ASIN, tags, explicit or abridged value for (#878). Those values are filled from
  Audiobookshelf whenever the file lacks them, but the tag writer never stores them, so the file
  lacked them again on the next scan and was saved again: on one library, about 240 files and
  158 GB per scan, each one re-hashed afterwards and given a new modification time that other
  library tools read as a changed file. The scan now writes a file back only when it filled a
  field the file can actually hold (title, author, description, year, genres, publisher,
  narrators, series). The other values still reach the library database exactly as before;
  they're just not written into the file. The manual "Enrich from Audiobookshelf" actions are
  unchanged and still write every matched file when run.

- A transcription worker that stays down no longer fails the whole queue one item at a time
  (#866). Each item used to run its own five retries (about 8 minutes at the defaults) and was
  then marked failed, so a worker that was off for two days drained the whole queue into
  `failed`, and every pair went to ERROR, including books that were already synced and still
  had a working sync map. Now, when the worker cannot be reached, the queue asks its health
  check: no answer means the item goes back to pending without spending a retry, nothing new is
  started, and the queue checks again on the same backoff as the retries, every 30 seconds rising
  to every 15 minutes, until the worker answers. So the queue may sit up to 15 minutes after the
  worker returns before it resumes. The retries still apply when the worker answers but keeps
  refusing a job (out of memory, out of disk, a server error), and when those run out on a synced
  book the pair stays SYNCED, since its old map still works; other failures still set ERROR so
  Troubleshoot lists them. The trade-off: a job that hangs the worker so badly that its health
  check stops answering is held rather than failed, until the worker comes back.

- Retrying a failed or cancelled job from the queue's History keeps the job's priority instead of
  resetting it to 100, so retrying a batch no longer scrambles the order (#866).

- A re-transcription that moves a bookmark to another chapter now moves its progress percent
  too (#850). The re-map rewrote the chapter and sentence but kept the old percent, and Home's
  Continue Reading bar is drawn from it, so the bar showed the old place in the book. One case
  on a real library: chapter 30 with a 72% bar left over from chapter 66. On a chapter move the
  percent is now estimated from the new sync map, as the position's share of the map's
  sentences. Measured against what readers' devices reported, that is typically within a point
  or two. Within a chapter the device's own percent is kept. Where a book opens is unaffected;
  readers restore by chapter and sentence. Bookmarks already re-mapped keep their stale percent
  until a device next writes one; listening writes don't send a percent, which is a separate fix
  (#851).

- A transcription that finished while the server was re-attached to it no longer fails with
  "Failed to fetch cached transcription result" (#847). The worker used to report the job done
  about a second before the result was fetchable, and the server treated the resulting 404 as
  final, discarding a complete transcript. The worker now makes the result fetchable before it
  reports the job done, and the server retries the fetch for a few seconds before giving up. With
  word timing the result takes longer to serialise, which is what widened the window.

### Security

- The pip-audit exception for PYSEC-2026-3740 (nltk path traversal in model-artifact APIs) is
  gone (#335). nltk 3.10.4 fixes it, and the security audit now passes with an empty
  allow-list. The exception was only ever a judgement that the vulnerable APIs were not
  reachable from Tandem's code, never a fix. 3.10.4 also runs the sentence splitter's regular
  expressions on the `regex` engine under a 5-second limit per call. Measured on eight
  public-domain novels (58,412 sentences), it splits every sentence exactly as 3.10.3 did, so
  stored sync maps are unaffected. A single call is now 10–15 times slower, about 2 seconds for
  1 MB of text, but Tandem only ever splits one EPUB paragraph or one transcription chunk at a
  time (well under 0.1 s each). Only a single block of several megabytes could reach the limit.

### Upgrade notes

- The local transcription provider changed engine (#843). A server image you build yourself with
  `INSTALL_LOCAL_WHISPER=1` has to be rebuilt to pick it up: `requirements-local.txt` now lists
  `faster-whisper` and no longer lists torch or openai-whisper. The model is downloaded on first
  use into `APP_DATA_DIR/whisper`, not shipped in the image, so the first local job needs network
  access and disk for the model. Models cached by the old provider are not reused. CUDA also needs
  the NVIDIA cuBLAS and cuDNN libraries in the image or on the host; without them set
  `WHISPER_DEVICE=cpu`.
- A new image tag exists, `tandem-server:main-local` (and `<version>-local`, `latest-local`),
  which is the server with local Whisper built in. A deployment that transcribes on the server can
  follow it instead of building; everything else keeps following `main`.

## [0.11.0] - 2026-10-07

### Added

- The server now stores per-word timing from the transcription worker (#835). Each transcript
  keeps the start and end of every word beside its sentences, and aligning a book turns that into
  one audio start time per word of each matched ebook sentence. It is stored with the sync map and
  served by a new endpoint, `GET /api/files/syncmap/{pair_id}/words`; the existing sync map
  response is unchanged. The Android app's read-along (0.11.0) uses it to mark the word being
  read; the web reader does not yet, and neither position matcher reads it.
  A transcript made before this has no word timing and cannot be given any without
  transcribing the audio again.
- Admin endpoints to add word timing to an existing library (#835):
  `GET /api/troubleshoot/word-timing` counts transcripts with and without it, and
  `POST /api/troubleshoot/word-timing/queue` queues every transcribed pair without it for a fresh
  transcription, at a lower priority than ordinary requests so a book you start by hand does not
  wait behind it. It costs a full transcription per book; see
  [docs/operations.md](docs/operations.md), "Adding word timing to an existing library".
- The System page has a new Word timing card (#835), admin-only. It shows how many transcripts
  carry word-level timing and how many of the rest are already waiting in the transcription queue.
  Transcripts made before the worker returned word timing can only get it by being transcribed
  again, so "Queue the rest for re-transcription" queues them all at low priority, behind ordinary
  requests, after a confirmation. It costs a full transcription per book: hours each, and weeks for
  a large library. Running it twice queues nothing new.

### Changed

- The web app now builds with Vite 8 (#516), which bundles with Rolldown instead of Rollup and
  esbuild. The epub.js vendor chunk (#281) moves from Rollup's `manualChunks` to Rolldown's
  `codeSplitting` groups and holds the same packages. React and the API client now get chunks of
  their own as well. Without them, Rolldown puts the helper code epub.js imports in a chunk next
  to the API client, so every API change would make installed PWAs download the ~350 KB epub.js
  chunk again. The cost: chunk file names and hashes all change once, so every installed PWA
  downloads the whole app on its first load after this deploy. `@vitejs/plugin-react` goes to
  5.2, not 6, because version 6's optional Babel 8 chain still collides with `vite-plugin-pwa`'s
  Babel 7 one in npm's resolver.
- Dependency updates from Dependabot: on the server FastAPI 0.142, Uvicorn 0.54, SQLAlchemy 2.1.3,
  PyJWT 2.15.1, cryptography 50.0.2 and tzdata 2026.5 (#828), with matching FastAPI and Uvicorn
  floors for the worker (#820, #821); source-map-js 1.2.2 in the web build, which fixes a
  denial-of-service advisory in that build-time dependency (#827); plus vitest 5.0.3 (#822), the
  torch floor for the optional local-Whisper image (#826) and a GitHub Actions update (#825).

### Fixed

- Queued transcriptions no longer keep saying "Waiting for off-hours window" after the window
  opens or is turned off (#830). The message written while the window was shut stayed on every
  pending item until that item was claimed, which with a long queue meant days, so a running
  queue looked held. The off-hours watcher now puts "Waiting in queue" back within a minute of
  the window opening or being disabled, even while a long job is running. Other messages, such
  as a retry notice, are left alone. Rows still showing the stale text on a running server clear
  themselves on the first watcher tick after this deploy.

- After a server restart, the transcription that was running when the server went down now runs
  next, ahead of everything else in the queue (#819). The server used to pick the top-priority
  pending item instead. When priorities had changed during the job, that was a different book,
  and the remote worker carried on transcribing the old one with no job attached. The new item
  then waited behind it, and the finished transcript survived only in the worker's 24-hour
  in-memory result cache. The trade-off: an item moved to the top while another was running
  waits until the interrupted one finishes, exactly as it would have without the restart.

- Library verify now re-checks pair-plausibility passes that never measured anything (#833).
  Verify leaves a stored pass alone so it can't newly flag a pair that has synced fine (#693),
  but a pass didn't record what it was based on. A pass judged on file size alone (no word
  count), or a "cannot judge" stored because the audiobook had no length yet, looked exactly like
  a real words-per-hour measurement and was never revisited. On a real library that hid an
  abridged edition and an audiobook file that was mostly other books. Each stored pass now says
  whether a word count measured it, and verify re-checks the ones that weren't. Passes measured
  by a word count are still never re-judged. The cost: a book whose EPUB can't be parsed is
  re-parsed on every verify, a few seconds each.

### Upgrade notes

- Migration `0033_word_timing` adds one nullable column to `audio_transcripts` and one to
  `sync_points`. On Postgres that is a catalog-only change, so it is instant whatever the table
  size, and nothing is backfilled.
- Word timing only arrives from a transcription worker that runs the matching change (the worker
  in `jetson/`). A server on this version with an older worker keeps working and stores no words.
  Deploy the worker first if you want new transcriptions to carry them.
- To give books you have already transcribed word timing, an admin queues them with
  `POST /api/troubleshoot/word-timing/queue` (check `GET /api/troubleshoot/word-timing` first). It
  re-transcribes every one of them, which is weeks of worker time on a large library, so it is
  never done automatically.
- The first Library verify after this deploy re-checks every stored pair-plausibility pass once,
  because passes recorded before it don't say what they were based on. That is one EPUB parse
  per pair: about 3½ minutes for ~375 pairs on a real library, that one time. Any pair it finds
  implausible appears under "Pairs whose audio length does not fit the ebook" in Troubleshoot; nothing
  is changed automatically.

## [0.10.0] - 2026-10-04

### Added

- "Re-transcribe from scratch" on the Transcription Editor page (admin only; API `POST
  /api/transcription/{pair_id}/retranscribe`). It queues a fresh transcription that never
  reuses the saved transcript, for one that is wrong in a way the checks cannot see. One case is
  the transcriber drift fixed in #795, which stretches only part of each chunk. The saved
  transcript stays until the new one is finished, so a failed or cancelled job loses nothing,
  and Troubleshoot lists the pair under "Transcripts out of step with their audio" until then.
  It costs a full transcription on the worker.
- Library verify now checks every cached transcript against the audio file it is paired with,
  and Troubleshoot lists the pairs that fail under "Transcripts out of step with their audio".
  A transcript made before audio fingerprints existed (#588) could not tell that its file had
  since been replaced or re-encoded in place. When the new file's length moved by only seconds,
  every check passed, so the old transcript kept being reused, and each realign or sync-map
  rebuild produced a map a sentence or two off everywhere. In read-along, that shows as the
  highlight running ahead of the narrator. The check samples five 150-second windows per book,
  finds the pauses with ffmpeg, and measures the time shift that puts the transcript's sentence
  boundaries into them. Healthy books measure within about half a second of zero; a book is
  flagged when at least three windows are 1.5 s or more out in the same direction. Loudly
  mastered recordings, whose gaps never drop below -35 dB, are retried at -30 dB and then
  -25 dB. A book the check cannot judge (not enough speech, or too short) is not reported, and is
  tried again on the next run rather than cached. It adds a few seconds per transcribed book to
  a verify run.

### Changed

- Dependency updates from Dependabot: WorkManager 2.12 (two minor versions; it needs minSdk 24,
  and the app's is 26) and Gradle 9.8 for the Android build, plus core-ktx, navigation-compose
  and Kover patch updates (#815).

### Fixed

- Re-align and the bulk sync-map rebuild now refuse a transcript that covers under half of its
  audio file, as the transcription queue does since #796 (#814). The queue keeps such a transcript
  cached when it refuses it, so one Re-align used to sync the very map it had just refused. Re-align
  answers 409 with the reason; the rebuild lists the pair as skipped. Convert still realigns, as it
  does for a rejected transcript. A Re-align also records or clears the "covers only part of its
  audio" flag. In Troubleshoot that category now offers Re-transcribe (admins, after a
  confirmation) instead of Re-queue, which reused the same partial transcript and changed nothing.
- A padded audiobook no longer passes as healthy and syncs (#796). An m4b whose container
  stated ~10.3 h held only ~2.7 h of audio (each chapter some minutes of sound, then nothing).
  The integrity check's full decode follows the stream's timestamps across the gaps, so it
  "decoded fully"; the pair-plausibility check used the stated length, so the words-per-hour
  rate looked normal; and the pair went synced from a transcript that ended at 4% of the file.
  Three checks now catch it:
  - **Audio integrity** (Library verify, and the queue's gate before a file is sent to the
    transcriber) reads the header frame count and fails a file whose real audio
    (`frames x samples per frame / sample rate`) is under 80% of its stated length, with a
    detail such as `padded: ~2.7 h of audio in a file stating 10.3 h`. Header only, no extra
    decode. AAC-LC counts 1024 samples per frame and HE-AAC 2048 at the reported rate. A file
    whose header carries no frame count, as most MP3s do, or an unknown codec, is not judged
    and passes as before.
  - **Pair plausibility** judges a padded file on its real length instead of the stated one, at
    pair creation, auto-match and Library verify's re-check.
  - **Transcript coverage**: before a sync map is built, the transcript's last timestamp is
    compared with the audiobook's stated length. Under 50%, the job fails with the reason (for
    example "Transcript covers only 4% of the file's stated length ... possibly padded audio")
    and shows under Troubleshoot's failed transcriptions; the pair is not marked synced. The
    transcript is kept, so a re-queue of the same file costs no transcription time (and fails
    the same way); replacing the file transcribes it afresh. Between 50% and 90%, the pair syncs
    as before and Troubleshoot lists it under a new category, "Transcripts covering only part of
    their audio" (`transcript_partial` in `GET /api/troubleshoot/issues`).

  The thresholds come from a real library: over 413 files with a frame count, the real length
  was 92.9% to 105% of the stated one (median 100%), against 26% for the padded file; over 247
  transcribed books, transcripts reached at least 97.2% of the stated length (median 100%),
  against 4%. Apart from the file that prompted this, no file in that library measured under 80%
  and no transcript under 90%, so no stored result needs clearing. Library verify keeps reusing
  an audio-integrity result while the file's size and modification time are unchanged, so files
  it has already checked are not re-checked for padding until they change; the queue's gate
  runs the check on every new transcription job.
- Auto-match no longer lets a weaker ebook take an audiobook that belongs to a better one (#803).
  It used to give each ebook only its single best-scoring audiobook: if the plausibility check
  rejected that pair (audio far too short for the ebook's word count), the ebook got nothing and
  its next candidate was never tried, so a later, weaker ebook, such as a short companion work,
  could claim the audiobook that was meant for the full novel. A scan now scores every
  ebook/audiobook combination and pairs them best score first, trying the next candidate when
  one fails plausibility. A rejected audiobook stays free for another ebook. Pairs already made
  are not touched, and each ebook is still parsed at most once per scan.
- Transcription no longer drifts on audiobooks merged from many parts (#795). Such an m4b can
  hold frames whose timestamps overlap at the joins. The transcriber decoded each 15-minute
  chunk straight to raw samples, keeping every one, so a chunk came back seconds too long and
  every timestamp in it ran late. The error grew at each join and reset at the next chunk:
  about 4 s by the end of a chunk on one real book, over a minute inside one chunk on another.
  Read-along highlights lagged the narrator by that much. Both the remote worker and the local
  fallback now decode on the file's own timestamps; on a file without overlaps the decoded
  audio is byte-for-byte unchanged.
- A transcript known to be wrong is no longer built from again (#794). Before, Re-align and
  the sync-map rebuild took a transcript that Library verify had found out of step with its
  audio and rebuilt the same error into a map that looked new. Both now refuse it: Re-align
  answers 409, and the rebuild lists the pair as skipped. Both point at Re-queue. Convert still
  realigns such a pair, because a converted ebook needs a map in its own coordinates. And
  when a re-queue is about to reuse an old transcript with no fingerprint, the timing check now
  runs first (a few seconds of ffmpeg): if the transcript is out of step it is transcribed
  afresh; if the check cannot judge it, it is reused as before but no longer stamped with the
  current file's hash.
- Re-queueing a pair whose transcript Library verify found out of step now transcribes it
  afresh. Before, the pipeline reused the cached transcript and stamped the current file's hash
  on it, so the bad timestamps looked verified from then on. A verdict older than the pair's
  current transcript is ignored, so a re-transcribed pair is never discarded a second time.
- Read-along now marks a long sentence whole (#763). Sync points stored only the first 200
  characters of each sentence, and the reader marks exactly the text it is given, so the rest
  of a longer sentence stayed unmarked; about 2% of sentences are that long, and every book has
  some. Sync points now store the whole sentence, which the Transcription Editor also shows in
  full. Matching and saved positions are unchanged in method; they now see the whole sentence
  too. The cost is the extra text in each sync-map download, only the part of long sentences
  past 200 characters: measured on two rebuilt books, +2.1% and +2.4% raw, +3.8% gzipped.
- The EPUB parser no longer adds a space where an inline element starts or ends (#799). It
  joined a block's text pieces with a space, so `<b>Name</b>: text` was stored as "Name : text"
  and `<i>W</i>ord` as "W ord". Stored sentences, and so read-along marking and text matching,
  disagreed with the page, and a split word could not match at all. Text is now joined exactly as
  written, so inline markup adds nothing, while paragraphs, other block elements and `<br>` still
  separate words. The reader's in-page text search reads the page the same way. Measured on two
  rebuilt books, 3 to 4% of sentences change text. Sentence boundaries move in about 0.2% of
  places: a sentence that only reached three words because of a stray space now counts as a
  short fragment and joins its neighbour, so a few chapters end up one or two sentences shorter
  and every later `sentence_index` in that chapter moves with them.
- The sync-map drift audit and the plausibility word count now read inline text the way stored
  sentences do (#810). They still used the older extraction, which broke a line at every tag, so
  `<i>W</i>ord` read as "W" and "ord" there while the stored sentence says "Word". An audit
  needle that crossed such a word could not be found in its own chapter, and the word was counted
  twice. Both now share the sentence parser's rule: inline markup adds nothing, block elements
  and `<br>` still separate. Word counts shift slightly for books with split words: about 0.2%
  and 0.6% lower on two real books. Stored plausibility verdicts are not re-evaluated by this
  change, only as Library verify already does when it re-checks a pair. Stored sentences,
  `sentence_index` and sync maps are unchanged, so no rebuild is needed. The one-time chapter
  re-basing in migration 0004 keeps the old extraction exactly, so a fresh install replays it
  as before.
- Library verify now checks pairs that were never checked for plausibility (#798). The check
  (audio length against the ebook's text) was only recorded when a pair was created, and the
  verify phase only re-ran it for pairs already stored as failing, so a pair with no stored result
  was never judged. Troubleshoot's implausible-pair list can only show pairs with a result, so
  every pair made before the check existed (and any pair from a path that did not record one)
  stayed invisible, even a two-minute audio file paired with a full-length ebook. The last verify
  phase, renamed "Checking pair plausibility", now gives each such pair a first verdict, taking
  a word count only when the audiobook has a duration, as at pair creation. A stored passing
  result is still never re-judged, so a pair that has synced fine is not newly flagged. A pair
  re-pointed at a converted EPUB also gets a fresh verdict for the new file, instead of keeping
  the one for the source. `GET /api/troubleshoot/scan/progress` has a new `plausibility_recheck`
  field with `evaluated`, `failed`, `cleared` and `orphans_removed`, and the server log carries
  the same counts.

### Upgrade notes

- Run Library verify (System → Troubleshoot) once after deploying (#798), so pairs that have
  never been checked get a verdict. Pairs it finds implausible appear in Troubleshoot's
  implausible-pair list; expect some on a long-standing library. They are findings to look at,
  not blocks: nothing is unpaired or re-queued for you. The phase parses one EPUB per such pair,
  so the first run is slower than later ones, which find nothing new to evaluate.

- Deploy the transcription worker (`jetson/`) as well as the server for the drift fix (#795).
  Do it between jobs: a job resumed across the deploy keeps its earlier, drifted chunks.
  Books already transcribed from merged multi-part files keep their drifted transcripts until
  they are transcribed again.
- Run Library verify (System → Troubleshoot) after deploying. Re-queue each pair it lists under
  "Transcripts out of step with their audio". That is a full re-transcription on the worker:
  hours per book, not a realign, because a realign reuses the same transcript.
- Migration 0032 widens `sync_points.epub_text_preview` to `TEXT` (#763); on Postgres this is
  instant. Existing maps keep their 200-character text until they are rebuilt, so after deploying,
  System → "Rebuild sync maps" lists every map as built with older sentence handling (the
  splitter version moves to 3). Run it, dry run first: about ten seconds per book from the cached
  transcript, no re-transcription, saved positions carried over. Each rebuilt map gets a new
  version, so phones fetch it on their next sync. Rolling back past 0032 cuts long sentences back
  to 200 characters.
- The #799 inline-spacing fix moves the splitter version to 4. After deploying, run System →
  "Rebuild sync maps" (dry run first) to bring existing maps in line: same procedure and cost as
  above, no re-transcription. One run covers both this and the #763 rebuild, so skip the
  earlier run if it has not happened yet. Until a map is rebuilt it keeps the old spaced text
  and still works as before.

## [0.9.0] - 2026-10-02

### Added

- Every sync map now records which version of the EPUB sentence splitter built it (#774), and an
  admin-only background job rebuilds the maps that are outdated. `GET`/`POST
  /api/troubleshoot/sync-map-rebuild` (and `.../cancel`) report the count, start a run, or stop it;
  a dry run does the full work, bookmark re-mapping included, reports what it would change and
  discards it. The job reuses each pair's cached transcript, carries saved positions over, skips
  pairs that are queued for transcription, and never starts on its own. While it runs, the
  per-pair realign endpoint answers 409.
- System page card to dry-run and rebuild outdated sync maps (issue #774).

### Changed

- Dependency updates from Dependabot: SQLAlchemy 2.1, Starlette 1.7 and PyJWT 2.15 on the
  server; jsdom 30.1.1 and brace-expansion, both development-only, in the web app.

### Fixed

- The sentence splitter no longer joins a paragraph to the next one, and a fragment under three
  words now stays with its neighbour instead of being dropped. Existing sync maps keep the old
  split until they are rebuilt (#774).
- Rebuilding or realigning a sync map no longer moves a never-read book's placeholder position
  onto the first aligned sentence, which created reading progress for a book the reader had only
  opened (#774).
- Web walkthrough copy (#788): the welcome card now says the book opened along the way "will be put
  back the way it was once the walkthrough ends" (it read as though the book's state at the end
  were what got restored), and the Done card says the book "has been put back", instead of
  repeating the welcome card's promise after the walkthrough is over. Same wording as Android.
- Four confirmation dialogs drew as a bare strip of text and buttons across the page, with no
  panel behind them (#783): System → Rebuild sync maps and Force Delete, and Troubleshoot's remove
  tracks and bulk delete. They passed a `modal-dialog` class that no stylesheet ever defined, which
  replaced the default `.modal` panel. They now use the standard dialog panel, and a test fails on
  any class handed to `Modal` that no stylesheet defines.

### Upgrade notes

- Migration `0031_sync_map_splitter_version` adds a `splitter_version` column to `sync_maps`,
  defaulting to 1. After upgrading, every existing sync map is reported as outdated; nothing is
  rebuilt automatically. An admin starts the rebuild from the System page (or the endpoints above):
  roughly ten seconds per pair, no re-transcription, saved positions are carried over. Run the dry
  run first. A restart in the middle only leaves the remaining maps outdated for the next run.

## [0.8.0] - 2026-09-29

### Added

- A guided walkthrough of the web app (#598): a short, dismissible tour of Home, Library, a book's
  own reader/player round trip, Series, Transcription and (for admins) System, built from whatever
  is actually in your library. Editors get the library-maintenance and Troubleshoot steps, admins
  the System block. It is offered once per account and can be replayed any time from
  Account → Help → Replay the walkthrough.
- Ebooks have a **Print pages** field (#730), set on the edit form or taken from a Google Books
  match, for the reader's print-page numbers.
- The web reader's progress indicator changes when you tap it (#730): percent, then the page in the
  book ("5 of 8"), the page in the chapter, and the time left in the chapter. A new **Ebook pages /
  Print pages** setting beside the font buttons picks which page numbers to show. Print pages come
  from the book's own page list when it has one, otherwise from the ebook's Print pages field; with
  neither, the reader shows ebook pages, saying so briefly ("No print page count, showing ebook
  pages") when you tap into the page view. Ebook pages are counted in the
  background once the book opens, at the current window and font size, and kept on the device so
  the next open is instant. The time left uses your reading speed on this device, learned from
  ordinary page turns. The chosen view and setting are kept per device.
- **System → Troubleshoot Library → Print Page Counts** looks up printed page counts on Google Books for every ebook that
  has none (#739), so existing books get real print pages without editing them one by one. Books
  with an ISBN are matched by it; the rest only when title and author match exactly. It never
  changes a count someone set, runs in the background with live progress, and remembers the books
  it has tried, so a run that stops at Google's daily limit carries on from there the next day.
- **System → Google Books** holds the Google Books API key (#739), stored encrypted like the
  Hardcover token, with a Test Key button and a note on which Google API the key needs. The Match
  search and Print Page Counts both use it; a key saved there wins over `GOOGLE_BOOKS_API_KEY`.
- The profile carries a `web_tour_offered_at` stamp, set once through `PUT /api/auth/me`, so the
  web app offers its guided walkthrough once per user rather than once per browser (#598).

### Fixed

- In a book whose page list names a chapter file that exists in two folders (`a/ch1.xhtml`,
  `b/ch1.xhtml`), the web reader's print page numbers no longer attach to whichever came first;
  an exact path wins, and an ambiguous one is left out (#736). Two tabs counting pages at once no
  longer overwrite each other's saved counts.
- The web reader's first page turns in a large book no longer stutter while it works out page
  numbers (#736): the background page count now waits until the reader has finished its own pass
  over the book, and a count already saved on the device still applies at once. Closing a book, and
  each page count, also no longer leaves a stray window listener behind.
- Auto-pairing no longer misses an audiobook stored as `Author/Book Title/Book Title.m4b` (#712).
  The filename patterns read the book's own folder as its series, and the matcher then refused its
  ebook's real series; a series that reads the same as the title and has no book number is now
  treated as no series, both when scanning and when matching. Series names that differ only by a
  trailing word like Trilogy, Saga, Series or Chronicles now count as the same series.
- The Transcription page's **Edit Transcription** is now **View Alignment** (#713). Edits made
  there never changed where either app lands, because re-aligning rebuilds from the saved
  transcript. The page is read-only now: each ebook sentence beside its audio time and what was
  heard, which sentences were matched and which filled in, a search, and a **Re-align** button
  that rebuilds the alignment without transcribing again. What was heard comes from the book's
  saved transcript (new `GET /api/transcription/{pair_id}/transcript`): the text the old editor
  showed was never filled in by alignment, so its boxes held the ebook's own sentence. The edit
  endpoint `PUT /api/transcription/{pair_id}/text` is removed.
- The web reader no longer shows **0.0%** for the first seconds after opening a book, and no longer
  saves 0% if you turn a page in that time (#733). Until the reader has worked out the book's
  percentages it now shows "…" and leaves the saved percent alone, then saves the real one. The
  stray 0% showed on Home and in Continue Reading, and could un-mark a finished book.
- Next up no longer lists series you never opened, and books you opened once months ago no longer
  sit among the ones you are reading in Continue Reading (#726). Before the #679 fix, a server-side
  rewrite of a position (a realign, an unpair, a batch job) moved a timestamp on positions that had
  never recorded when they were read, and migration 0024 then took that timestamp as the "last
  read" date. Those dates are now moved back, and the server refuses a device's attempt to restore
  one: the phone already holds the false date and would otherwise push it back on its next sync,
  so that write is answered as stale and the phone takes the corrected date. That check also recognises
  the date as held on a book's progress rows, which a batch could stamp seconds after the position
  itself; without it the phone restored some of the false dates.

### Upgrade notes

- Migration `0030_web_tour_offered_at` adds a nullable `web_tour_offered_at` column to `users` and
  fills nothing, so every existing account is offered the web walkthrough once. Its downgrade drops
  the column; once it has run, do not deploy a build older than 0.8.0 without downgrading first.
- `PUT /api/transcription/{pair_id}/text` is removed (#713). A script that edited transcripts
  through it now gets an error (404 or 405); there is no replacement, since those edits never
  reached the alignment.
- After deploying #712, run a library scan: every scan retries the unpaired books, so audiobooks
  the old rule left unpaired get paired then (and queued for transcription if auto-transcribe is on).
  Their stored series still holds the folder name until the book is re-scanned or edited.
- Migration `0028_ebook_print_page_count` adds a nullable column to `ebooks` and fills nothing.
- Migration `0029_print_pages_looked_up` adds another nullable column to `ebooks`, for the print
  page count lookup, and fills nothing. Google refuses almost every lookup without an API key:
  add one under System → Google Books (or keep `GOOGLE_BOOKS_API_KEY`); it needs the Books API
  enabled, and no HTTP-referrer restriction, since the server makes the calls.

- Migration `0027_false_capture_dates` moves those "last read" dates back to the latest time the
  database can vouch for: the position's last recorded move or sync before the false date,
  otherwise the account's creation time. It touches only positions with no device, a date on or
  after 2026-07-20 exactly equal to the row's last update, and no recorded move at that time; it
  changes no schema and has no downgrade step. On the instance this was measured on, it moved 62
  positions and 66 progress rows across two readers.

## [0.7.0] - 2026-09-26

### Added

- The home page's "Continue Series" row is now **Next up** (#716), with the same rule as the
  Android app's new Next up row: the next book in each series you have started or finished a book
  of in the last 90 days. The old row only counted a series while one of its books was in progress,
  so finishing book 3 without starting book 4 dropped the series instead of suggesting book 4; and it
  had no time limit, so a series opened once long ago stayed forever (measured on a real library, one
  reader's list went from 26 series to 4 with the 90-day limit). The next book is the lowest-numbered
  one above the furthest you have read, novellas numbered like 3.5 included; a pair counts once; a
  book merely opened at 0 % does not count as started. A card now opens that book's details page
  rather than the Series page. Both clients are held to the same test cases
  (`server/tests/fixtures/sync_parity/next_up_cases.json`).

- The Account page links to the project's community Discord (#714), where testers ask questions,
  report bugs and suggest features; the Android app's Account screen has the same link. It opens in
  a new tab. The invite is a permanent one, also listed under Contact in the privacy policy.

- The series name on a book's details page opens that series (#717). It was plain text, so
  reaching the next book meant going back and finding the series by hand. The name now opens the
  Library filtered to that series, on the web (`/library?series=<name>`, the same place the Series
  page's own cards lead) and in the Android app, so the series' books are listed straight away; the
  book number stays plain text. The filter is an exact name match, so a pair whose ebook and
  audiobook spell the series differently can be missing from the list opened from one of them.

### Fixed

- A paired book could open at the beginning after being read or listened to (#720). A position
  saved to a paired book's own ebook or audiobook, rather than to the pair, was stored as a separate
  record beside the pair's, and opening the pair only reads the pair's record; when that separate
  record was the only one, the book opened at the start. Such a write now lands on the pair: it is
  judged against the pair's newest position like any other, and the response names the pair.
  Reading or resetting a paired book's own ebook or audiobook is unchanged, so resetting one half
  still leaves the pair's position alone.

### Upgrade notes

- Migration `0026_fold_orphan_positions` moves each position that was a reader's only record for a
  paired book onto the pair, keeping its place, device and timestamps; the book then opens where it
  was left. It changes no schema and has no downgrade step. Positions that sit beside a pair
  position are left as they are, as is a position that also refers to a book outside the pair (what
  unpairing leaves behind). On the instance this was measured on, 23 positions across three
  readers moved.

## [0.6.0] - 2026-09-23

### Added

- Troubleshoot now lists **possible duplicates** as a report-only category alongside the existing
  exact-hash `Duplicate files` check (#692). The exact-hash check only ever catches byte-identical
  files, and a real duplicate almost never is one: a remux, a re-tag, or Tandem's own EPUB
  metadata write-back (#533) changes every byte while leaving the same work behind, so genuine
  duplicates accumulated invisibly. The new category matches audiobooks by duration and ebooks by
  file size, but neither signal is trusted alone — on a library of any size, some pairs of
  genuinely different books turn up within a few seconds or the same byte size purely by chance.
  Every candidate also needs a second, independent signal already on the row before it is
  reported: for ebooks, a matching title or overlapping author is enough on top of the exact size
  match — that combination is a rare coincidence. For audiobooks, a matching title or a shared
  ASIN/ISBN is required to qualify a duration match; a shared author or narrator alone is not
  enough, even together, because one author's backlist and one narrator's whole catalogue
  routinely share similar running times — that was tried first and produced exactly that false
  positive against a real library, which is why the rule is what it is now. Author and narrator
  matches still show up as supporting evidence once a title or identifier has already qualified
  the pair. When one copy of a candidate pair is paired to a book and the other is not, the
  unpaired copy is marked as the likely one to remove. Nothing here is deleted automatically or
  offered a delete/bulk-delete action — a false candidate is expected, not exceptional (two
  different books can be the same size), so the operator judges each one from the evidence in its
  `detail`.

### Fixed

- Accent-coloured text, focus rings and active borders are readable in the default Blueprint
  theme (#705). Blueprint's violet (`#7c3aed`) was used for them directly, and on its own dark
  surfaces it measured 2.5–3.3:1: under the 4.5:1 WCAG AA asks of text, and on cards even under
  the 3:1 it asks of focus rings and other state indicators. That covered the active sidebar link,
  hovered and active filter pills, the active bottom-nav tab, links and focused inputs. A new
  theme token, `--accent-ink`, now draws the accent on a dark surface: Blueprint uses its lighter
  secondary violet (`#a78bfa`, 5.2:1 or better on every surface), and the other four themes keep
  their own accent, which already passed. Filled buttons and badges keep the darker accent, whose
  labels #694 fixed. Trade-off: in Blueprint, that text and those borders are now a lighter
  violet than the filled buttons. A test fails the build if the raw accent is used as text or as a
  line again.

- The web player no longer shows 0:00, or saves a position of 0, while an audiobook is still
  loading (#697). Between opening a book and the audio being ready, which took over 20 seconds
  on a slow connection, the player sat at `0:00 / -0:00` with play enabled. Pressing play there
  rewound from 0, and the next pause saved position 0 as an audiobook-sourced write, which on a
  paired book also moved the ebook back to the start. Until the saved position has been applied,
  the player now shows it (and the book's length) with a spinner, and play, skip and the seek bar
  are disabled; playback starts by itself at the saved position once the audio is ready, as it
  always did. A tab close in that window saves the saved position rather than 0, and a second
  book opened before the first finished loading no longer inherits the first book's start
  position. Trade-off: on a slow link you cannot start, skip or scrub until the audio has loaded.
  Positions already overwritten by the old behaviour are not restored.

- Troubleshoot's file-level items now say which pair a file belongs to (#700). Every file-level
  category (missing, too small, corrupt audio, DRM, unreadable ebook, bad chapter titles,
  unsupported format, duplicates, possible duplicates, missing cover) reported `pair_id: null`
  even for a paired file, so a corrupt audiobook read as an unpaired, low-stakes file when its
  pair was in fact queued for transcription, about to spend hours of worker time on audio that is
  mostly missing. Those items now carry the file's `pair_id`. For the categories that make a
  transcript useless (missing, too small, corrupt audio, DRM, unreadable ebook), the detail also
  ends with "paired, queued for transcription" or "paired, being transcribed now" when the pair
  has a job waiting or running, so the job can be pulled first. Nothing is stored; the page
  computes this on every load, at the cost of one extra query against the queue.

- Labels on accent-coloured buttons and badges are readable in every theme (#694). They were
  hard-coded white, which only suits Blueprint's dark violet. On the light accents of Forest
  Night, Ember, Aurora and Slate, white measured about 2.1–2.4:1 against the fill, well under the
  4.5:1 that WCAG AA asks of normal text. Affected: primary buttons, the sidebar avatar, the player's
  play and speed buttons, active filter and sort pills, count badges, the mobile upload button and
  the placeholder cover's initial. A new theme token, `--on-accent`, now sets that ink: white on
  Blueprint (unchanged) and the theme's own dark background on the other four (5.5:1 or better on
  both the accent and its hover shade). Those labels are now dark rather than white in the four
  light-accent themes. A test fails the build if white text reappears on an accent fill.

- A pair's plausibility verdict now records when it was last checked (#699). Rewriting an
  existing `library_check_results` row updated the verdict but left `checked_at` at the time the
  row was first created, so a pair that "Library verify" had just re-checked and cleared (#693)
  still showed a timestamp from days earlier, as if the re-check had never run. Every write now
  stamps `checked_at`. Rows already stored keep their old time until the next Library verify
  re-checks them; only pairs currently flagged are re-checked, so a passing pair's time still
  reflects when it was paired.

- A passing words-per-hour plausibility check could still be overruled by the imprecise
  bytes-per-hour check, permanently flagging heavily illustrated ebooks (picture books, comics,
  cookbooks) as `implausible_pair` even though their audio narrates them at a completely normal
  pace (#693). `check_pair_plausibility` now treats a passing word-count verdict as final and
  skips the byte check entirely when a word count is available; the byte check only ever runs on
  its own when no word count could be computed for the ebook, and its message now says so
  explicitly. Trade-off: a pair with a plausible word count is no longer checked by file size at
  all — the word count is trusted outright as the more precise signal, so it can no longer act as
  a second line of defense behind a coincidentally plausible-looking word count. Since that verdict
  is only ever recorded at pair creation, fixing the check alone could not clear a false positive
  already stored on a running server, so "Library verify" (Troubleshoot → Verify library) now also
  re-checks any pair whose stored verdict currently says implausible, and clears it if a freshly
  computed word count now passes; a pair whose stored verdict is already plausible is left alone.
  The added scan phase also exposed a small pre-existing display bug: the Troubleshoot page's
  progress bar guessed the total phase count before the server had reported one, so it briefly
  showed "phase 1 of 3" and then flipped once the real total came back. It no longer guesses — the
  phase total only renders once the server has actually reported it.

- A pair is now strictly one-to-one: an ebook can be in at most one `BookPair`, and an audiobook
  can be in at most one. Before, `book_pairs` was only unique on the *combination* of the two ids,
  so the same ebook could end up paired to two different audiobooks at once — once by an
  auto-match during a scan, once by hand through the Pairs page — with nothing objecting. Each
  pair queued its own transcription job for the same book, and because reading position keys on
  `book_pair_id`, a reader's progress could silently split across the two pairs depending on which
  one they happened to open. `POST /api/library/pairs` now returns 409 naming the existing pair
  when the ebook or the audiobook is already paired, `auto_match` already skipped a paired book on
  its own and now cannot double-claim one within a single scan either, and the EPUB-conversion
  relink path refuses (rather than silently dropping a pair) if its target already has one. The
  trade-off: you can no longer keep two recordings of one book (e.g. a straight reading and a
  dramatization) paired at the same time — unpair one first (#691).

- The web reader left open in a tab now catches up with listening done elsewhere (#683, the web
  half of #682). Before, it kept showing the page from before, because it only worked out where to
  open when the book was first opened, and the first page turn from that stale page was saved as
  a reading position over the real, later listening position. Now, when the tab becomes visible
  again, the reader holds its saves, re-reads the position, and, if the audiobook moved on by 30
  seconds or more since the reader last knew, re-opens the book there the same way a fresh open
  would. Costs one position read each time the tab comes back. A page turned in the moment
  between returning to the tab and that read coming back is not saved.

### Upgrade notes

- Run Library verify (Troubleshoot → Verify library) after deploying this change to clear pairs
  that were flagged by file size despite a normal word count (#693).

- Migration `0025_book_pairs_one_to_one` replaces `book_pairs`' `uq_book_pairs_pair` constraint
  with two unique indexes, one on `ebook_id` and one on `audiobook_id`. It refuses to run if any
  existing row already violates that — it will not delete or merge a pair on its own, since
  choosing which one to keep is an operator decision. Find any before upgrading:
  ```sql
  SELECT ebook_id, array_agg(id) FROM book_pairs GROUP BY ebook_id HAVING count(*) > 1;
  SELECT audiobook_id, array_agg(id) FROM book_pairs GROUP BY audiobook_id HAVING count(*) > 1;
  ```
  For each group, keep one pair and delete the others (`DELETE /api/library/pairs/{id}` demotes
  the deleted pair's reading positions onto the surviving ebook/audiobook rather than losing them),
  then re-run the upgrade.

## [0.5.1] - 2026-09-21

### Changed

- Dependency updates since 0.5.0: the Android reader moves to Readium 3.4 (a reading position saved
  under 3.3 was checked to restore to the identical locator), Media3 1.11.1 and the Android Gradle
  plugin 9.4.1; uvicorn 0.53 and alembic 1.20 on the server; and 12 further minor/patch updates
  across the server, web, Jetson and CI actions (#663, #664, #665, #666, #667, #668).

### Fixed

- Realigning a book no longer makes it look recently read. Clients rank "last read" by a
  position's `captured_at` and fall back to `updated_at` when it is empty, and a realign's
  bookmark remap bumps `updated_at`. Most positions written before `captured_at` existed have it
  empty, so every realigned book jumped to the front of Continue Reading and the phone fetched
  its sync map. Migration `0024_captured_at_backfill` copies `updated_at` into an empty
  `captured_at` on `bookmarks` and `user_progress`; the remap pins the old `updated_at` into
  `captured_at` if it finds one still empty; and the web's Continue Reading now sorts by
  `captured_at`, not `updated_at` (#679).
- The ebook could reopen on the page from before a period of listening — reported from a car,
  where Android Auto resumed the audiobook and disconnecting paused it, and the ebook then opened
  on the pre-drive page instead of where listening had stopped. A locator hint captured while
  reading, with no `audio_position_ms` stamped beside it, skipped the drift check that would
  otherwise have dropped it, and a drive that stayed within one chapter never bumped
  `anchor_revision` either — so the stale hint won the restore, online, offline, and for a reader
  left open across the trip. The restore ladder (server, web, Android) now treats a hint with no
  audio anchor as unusable whenever its record is audiobook-sourced, falling through to the audio
  rung instead. Android also re-anchors a reader that returns from the background once the
  canonical record's audio has moved on past a threshold, and no longer lets a page whose
  sync-point lookup missed inherit an older page's audio time (#682).

### Upgrade notes

- Migration `0024_captured_at_backfill` is a one-time data backfill and runs automatically on
  start. Its downgrade does nothing: the copied values stay, and they are the values clients were
  already using. Books realigned before this deploy keep the realign time as their last-read time.

## [0.5.0] - 2026-09-21

### Added

- `GET /api/sync/positions`: every position the caller has (pair, standalone ebook, standalone
  audiobook), paged (`page`/`limit`, default 100, cap 500, same convention as the library list
  endpoints), in the same shape `GET /api/sync/position/{scope}/{ident}` already returns —
  reuses `to_response_dict` so the two cannot drift. Read-only; `PUT /api/sync/position/{scope}/{ident}`
  remains the only write path. Exists because a fresh sign-in on Android pulled positions with
  one `GET /position/{scope}/{ident}` per pair bookmark plus one per paired audiobook, sequentially
  — several hundred round trips against the single-process server on a library of a few hundred
  pairs, with Home's Continue Reading filling in over minutes. Bounded query cost regardless of
  page size (one count, one page of rows, one apiece for the two eager-loaded relationships).
  Android's `PositionRepository.syncAllBookmarksAndProgress` now pulls this list once at sign-in
  instead of looping per pair, falling back to the old per-pair loop when the server predates this
  endpoint (#653).

### Fixed

- Sync maps no longer drift by hours through the middle of a book. The aligner pins its map to
  "anchors" — sentences found exactly once in the audio — and aligns the text between them. Its
  anchor search fuzzy-scored each EPUB sentence against individual transcript sentences with a
  scorer that rates a short fragment ~100 against any long sentence containing its words, and
  narration is full of fragments like "He said." Two of them far apart always tied, so nearly every
  candidate was thrown out as "ambiguous": a 31-hour book kept **2** anchors, and whole books were
  aligned by proportion between three fixed points. Measured against the real transcripts, maps
  were off by up to **+115 min** (a book where every chapter is narrated, #650) and **−155 min**
  (books whose EPUB carries back matter the audiobook never reads, #648). The search now locates a
  slice of each sentence in the whole transcript and anchors only where it occurs exactly once,
  and searches every sentence near the start and end so anchoring runs right up to where the
  narration stops. On the same books it keeps hundreds of anchors, every scored chapter lands
  within a minute of the narration, and aligning is roughly 40× faster. Realign was previously
  deterministic and reproduced the broken map byte for byte; it now produces a correct one (#648,
  #650).

- The SSRF guard no longer resolves DNS on the event loop. `assert_safe_url` looked the hostname
  up with a synchronous `socket.getaddrinfo()`, and three `async def` handlers called it directly —
  cover fetching during matching (reachable by editors, and run once per redirect hop) and the
  System page's Audiobookshelf and transcription-worker connection tests. One uvicorn worker serves
  every request, so for the length of each lookup nothing else was served: position sync,
  streaming, login and `/api/health` all stalled. Invisible with a resolver that answers in
  milliseconds; seconds long with one that has to time out, and the symptom — unrelated endpoints
  timing out — never pointed at the cause. Those callers now use `assert_safe_url_async`, which
  crosses to a worker thread once. What the guard accepts and rejects is unchanged. A source-guard
  test fails the build if any `async def` calls the synchronous guard again (#673).

- A server restart no longer makes an in-progress **remote** transcription look like it restarted
  from zero. `queue_manager.reset_stale_items()` used to re-stamp `started_at` to the restart
  moment and hand every recovered row back to the pipeline exactly like a brand-new item — which
  re-ran the integrity gates (decoding the whole audio file again on the server, for no reason)
  and briefly published `progress≈0.01`/`0.02` with an early-pipeline message before the worker's
  first post-restart status poll corrected it. None of that was true: the remote worker keeps
  running across a server restart and loses nothing (confirmed in production across four restarts
  of the same 13.5-hour job, which went on to complete normally) — only the server's picture of
  the job was wrong, and it was wrong in the one direction that looks like six hours of GPU time
  destroyed. `reset_stale_items()` now leaves `started_at` alone and flags the row instead
  (`_recovered_at_startup`), so `_process_next_item` treats it like a resume — skipping the
  integrity gates and the startup-sequence progress numbers, and writing "Reattaching to
  transcription after restart..." rather than a message that implies either a restart or a
  checkpointed resume, neither of which is what happened. A genuinely new or genuinely failed item
  is unaffected: the flag is one-shot, consumed the moment the row is claimed (#661).
- A position write that moves `epub_chapter` without carrying an `epub_sentence_index` now clears
  the stored index (and the `sync_map_version` attesting to it) instead of leaving the previous
  chapter's index beside the new chapter. A sentence index is a coordinate *within* a chapter, so
  a chapter change invalidates it; the stored pair is the portable cross-device anchor every client
  restores from, and a mismatched pair resolved to a position the reader was never at — confidently,
  because nothing marked it as suspect. Android's reader sends exactly this shape whenever its
  sync-point lookup misses (#644 fixed the client's own local row; this is the canonical record's
  half, and it also covers app builds predating that fix, which keep sending this shape for as long
  as they are installed). Deliberately narrow: only a write that *states* a different chapter clears
  the index. A write carrying no chapter at all — an audio heartbeat, a completion toggle — still
  leaves every anchor alone, which is what stops background saves eating a real position. Clearing
  the index moves the anchor, so hints captured against the old one correctly stop being served as
  current (#658).

### Upgrade notes

- **Sync maps built before this release keep their drift until they are realigned** — the fix is in
  how a map is built, not in the maps already stored. After deploying, realign the affected pairs;
  the sync-map audit's timing check flags them. Realigning bumps the map's version, which marks
  readers' saved positions for re-anchoring against the new map (#55, #116), so pairs with active
  readers are worth doing deliberately rather than in one sweep. Pairs aligned for the first time
  after deploying need nothing (#648, #650).

- The bulk positions endpoint (#653) needs no action. An app build that predates this release keeps
  working against a server that has it (it simply never calls the new endpoint), and an app build that has it falls back to the
  old per-pair loop against a server that predates it.

## [0.4.2] - 2026-09-18

### Fixed

- `_filter_chunked_segment_drift` (0.4.0, #620) demoted nearly every matched point in a large
  anchor-bounded gap instead of just the genuinely displaced ones, making realign strictly worse
  than doing nothing on exactly the pairs it was meant to repair — production re-realigns of the
  12 affected pairs all came back with fewer matched points and *more* audit timing mismatches
  than before (one pair: 12,268 matched -> 252; 8/74 mismatches -> 62/74). Root cause: the filter
  judges every point in a segment against one straight line drawn between its two bracketing
  anchors, but that line is only accurate when the epub:whisper density is uniform across the
  *whole* segment — and a segment large enough to need chunked alignment in the first place (up
  to a whole book, on the sparse-anchor fallback) is exactly where it is least likely to be. An
  ordinary pacing difference between two large stretches of a real book was then enough to put
  correct matches on the far side of the difference outside tolerance for the rest of the
  segment, and because they were all off in the same direction the run-length check did nothing
  to contain it. `CHUNK_DRIFT_MAX_DEMOTION_FRACTION` (30%) bounds the damage: if applying the
  filter would demote more than that share of a segment's matches, the reference itself is the
  more likely thing that's wrong, and the segment's chunked output is now left untouched instead
  (#635).
- Android: **Report a problem** attaches the Android Auto diagnostics log as well as the app's,
  when each exists, and the message names which logs it carries — plus how to switch on
  whichever is missing. A report about the car used to arrive with none of the evidence about
  the car (#636).

### Upgrade notes

- The 12 pairs from #635's production re-audit (and any others the sync-map audit flags
  `status: "realign"`) need to be realigned again after this deploys — the 0.4.1 realign that hit
  this bug left them with fewer matched sync points than before, and only a fresh realign under
  the fix restores them.
- This narrows what #620's chunked-drift fix (0.4.0) actually corrects: a genuinely displaced run
  that is a small minority of a large gap's points is still caught and repaired, but a gap whose
  matches are *mostly* correct and simply spread across a non-uniform pace is now left alone
  rather than being "corrected" into a straight-line interpolation that #635 showed is typically a
  worse estimate than the original chunked output. A smarter, locally-scoped reference (instead of
  one chord per segment) would let the filter safely re-cover that case; not attempted here in the
  interest of shipping the regression fix first.

## [0.4.1] - 2026-09-18

Android only. Nothing in the server or the web app changed since 0.4.0, so a deployment has
nothing to do. Android normally carries its notes in Play rather than here; this one is listed
because it repairs something 0.4.0 shipped broken.

### Fixed

- The reader's **Define** worked for no word at all in 0.4.0. The dictionary lookup moved to
  Wiktionary in that release, but the app identified itself to Wikimedia only by the HTTP
  library's default name, which Wikimedia's robot policy refuses with 403 — and the fallback to
  the previous dictionary ran only when a word was genuinely absent, so every lookup ended as
  "No definition available". The app now identifies itself properly (its name, version, site and
  support address — nothing about the device or the reader), and any failure of the first source
  falls back to the second. A lookup reports failure only when both sources fail.

## [0.4.0] - 2026-09-17

### Added

- `implausible_pair` (`GET /api/troubleshoot/library`) now also checks words-per-hour, not just
  bytes-per-hour: a real unabridged reading lands around 8,000-12,000 words/hour, and file size
  alone can miss an abridgement or excerpt whose EPUB happens to carry heavy images/fonts (two
  real pairs — an abridgement at ~29.3k words/h and a one-hour excerpt at ~80.8k words/h — slipped
  past the byte-based check for exactly that reason) (#620). The same check now runs *before*
  `auto_match_books` creates a pairing, not only after — a word-rate-implausible pair is no longer
  auto-matched (and, with auto-transcribe on, queued) in the first place; a manual pairing still
  only warns, unchanged from before.

### Changed

- Android app 0.4.0 (versionCode 400) ships a guided walkthrough: a five-minute tour over the
  real screens — Home, a book's menu and details, the sync map, the reader and the player
  (including hopping between them at a sentence), Library, Downloaded and Account — where the
  user taps the real controls, can quit at any time, and can replay it from Account → Help. It
  is offered once after the first sign-in. The book it opens is put back the way it was when
  the tour ends. The reader's selection-toolbar "Sync to Audio" now also works while
  streaming, not only with a downloaded audiobook (#597).
- Widened the rule that un-finishes a book when its position moves back out of the end stretch
  (#584): it used to clear `is_completed` only on the *transition* out of the end zone, so a book
  already sitting mid-book when it was marked finished — for example, re-listened from the middle
  on a build that predated that rule — had both its before and after positions outside the zone on
  the next write, and could never un-finish. Now any write that *moves* the stored position (the
  new value differs from what's stored) to somewhere outside the end zone clears the flag,
  regardless of which side of the boundary the previous position was already on. A write that
  doesn't move the position — a heartbeat, or a resend of the same value — still never clears it,
  which is what keeps a manual "mark finished" sticking. Applies to both the server rule (every
  client inherits it) and Android's local mirror for standalone books (#613).
- Alignment's degraded-map classifier (#586/#595) no longer fires on a tiny anchor pool: with very
  few anchors surviving the outlier filter (2-25 raw, seen in production), the local trend a
  rejected run is judged against is too sparse to trust, and a small book's ordinary fuzzy-match
  noise could look exactly like a genuine reordered block. `MIN_KEPT_ANCHORS_FOR_DEGRADED` (20)
  gates the fraction/run rule on enough surviving anchors first; the sync-map audit
  (`GET /api/troubleshoot/sync-map-audit`) separately lets a clean, well-sampled timing check
  (`timing_status == "ok"` over 20+ checked points) override a leftover alignment-time flag instead
  of compounding with it (#620).
- Alignment could drift smoothly for hundreds of sentences (up to hours, on a real book) and then
  recover, inside a single large anchor-bounded gap whose local epub:whisper sentence-count ratio
  varies (footnotes, chapter headings or other content present in the epub but never spoken,
  clustered unevenly) — `_chunk_align`'s fixed-size windows assume one ratio for the whole gap, and
  a wrong-sized window can force a *confident* match to the wrong audio, with the error carrying
  into the next window until the true content reappears in range. `_filter_chunked_segment_drift`
  checks chunked output against the gap's own two bracketing anchors and demotes a sustained
  displaced run back to unmatched so it re-interpolates instead (#620).

## [0.3.0] - 2026-09-17

### Added

- The sync-map audit (`GET /api/troubleshoot/sync-map-audit`) checks timings as well as text. For a
  sample of 80 sync points it finds each sentence in the cached transcript and compares
  timestamps, and flags the pair when at least 10% of the located points are more than 2 minutes
  off *and* at least 3 of those are consecutive. That is the signature of an audiobook whose
  narration is reordered relative to the ebook, which the hash and text checks never caught.
  Flagged pairs report `status: "degraded"` with the suggested action `check_audio_order`:
  re-aligning cannot fix reordered audio, the file has to be corrected first. The web Troubleshoot
  page has a new on-demand "Sync-Map Audit" section (#586).
- Alignment marks a sync map as degraded (`sync_maps.degraded`, `degraded_reason`) when the anchor
  filter throws away a large, contiguous, consistently displaced run of matches — a reordered
  block that used to be papered over with interpolated timestamps. Scattered rejections from
  ordinary noise do not trip it (#586).

### Changed

- A finished book is un-finished when its position moves back out of the end stretch — the mirror
  of the rule that finishes it on entering. Re-listening or re-reading from the middle used to
  leave the book off every Continue Listening / Continue Reading list for good. Rewinding from the
  final minute to replay the ending now also un-finishes the book until it reaches the end again.
  The server applies the rule for every client; Android also applies it locally to standalone
  books so they reappear straight away (#584).
- The sync-map audit tells a map problem from an audio problem. When the cached transcript is in
  book order, a flagged pair now gets `suggested_action: "realign"` instead of
  `check_audio_order`, and the reason names the affected chapters. `check_audio_order` stays for
  transcripts that really are out of order, or when there is no transcript to check (#595).

### Fixed

- The transcript cache no longer trusts the audiobook's path alone. A transcript now records the
  fingerprint (file hash and duration) of the audio it was made from, and is reused only when that
  still matches. Tandem's own tag write-backs move the fingerprint forward, so they never look like
  a new file (#588).
- A library scan, rescan-all or single rescan notices when the file at a known audiobook path has
  changed. A duration change of more than 2 seconds is treated as a replaced recording: the cached
  transcript is dropped and a synced pair goes back to `manual_matched`, exactly as
  `POST /api/troubleshoot/replace/audiobook/{id}` already did. A changed hash with the same
  duration is treated as a tag edit made outside Tandem (Audiobookshelf, a tag editor): the stored
  hash and size are refreshed and the transcript is kept. Reading positions are untouched either
  way (#588).
- A transcript with no fingerprint yet is checked against the file's current duration before it is
  reused; one that ends well short of the file or runs past its end is re-transcribed instead of
  being trusted (#588).
- Android: Define and Sync to Audio read the selection from the page on screen. After moving to an
  adjacent chapter they used to read a neighbouring chapter's page, giving "Select a word to
  define", a definition for an earlier word, or a "select more text" error. Switch to Audio reads
  the visible chapter for the same reason. Curly apostrophes, possessives and invisible characters
  are cleaned out of a word before it is looked up (#582).
- Android Auto's Continue Listening and Library refresh while they are on screen, instead of
  showing a stale list until the app is reopened (#583).

- Alignment no longer lets one wrong match far ahead survive and drag the surrounding stretch of
  the map toward it — the "exact, then hours off, decaying back to exact" shape. Each kept match
  is judged against the trend its neighbours imply and outliers are dropped. On a real affected
  22-hour book the drift of up to 4 hours disappeared and more sentences matched directly, at
  about 1.3x the alignment time (#595).
- The sync-map audit flags maps whose chapter order disagrees with the EPUB's spine — maps built
  when chapters were ordered by file name (`part1, part10, part2 …`) — and suggests realigning
  them (#595).
- Android: a guided walkthrough introduces every screen, spotlighting the real control and having
  you tap through the app yourself, including the hop from a sentence to the matching moment in
  the audiobook. It can be quit at any time and replayed from Account (#597).

### Upgrade notes

- Two migrations run on start-up. `0022_sync_map_degraded` adds `sync_maps.degraded` (existing
  maps default to false) and `degraded_reason`. `0023_audio_fingerprint` adds the transcript
  fingerprint columns, empty for existing transcripts; they are filled in the next time each
  transcript is used, so nothing is re-transcribed on deploy.
- Existing sync maps are not re-examined automatically. Run **Sync-Map Audit** on the Troubleshoot
  page once. Pairs marked `realign` are fixed with **Realign** from their cached transcript, with
  no re-transcription; only `check_audio_order` needs the audio file itself looked at. Existing
  maps are not realigned automatically.

## [0.2.3] - 2026-09-16

Android only. Nothing in the server or the web app changed, so a deployment has nothing to do —
this release exists to ship the Android build. Android normally carries its notes in Play rather
than here (see the note at the top of this file); they are listed because a version with an empty
section reads like an oversight.

### Fixed

- Android Auto refuses to browse, search or play anything while no account is signed in. The
  browse tree is built from a local cache that signing out deliberately keeps, so a head unit went
  on listing the previous account's library and playing its downloaded books (#573).
- The local library cache is cleared when it belongs to a different server, including the
  downloaded files and cached covers, which were keyed by id alone and could show the wrong book's
  artwork after a switch. An account change on the same server keeps both, because a Tandem
  server's library is shared by its users (#575).
- Android Auto's Continue Listening is ordered by when each book was last played, across paired
  and standalone books, and the cap is applied after that ordering rather than before. The voice
  query with no title shared the bug and is fixed with it (#574).
- The phone's own media controls show cover art again: the artwork is published as image data
  rather than a file link the system UI has no permission to open (#570).

## [0.2.2] - 2026-09-15

### Fixed

- A cleared or changed audiobook description now sticks through the next library scan for every
  format. Clearing an M4B's description also removes its `©des` atom, which the scanner reads
  first, and a new description is written there too, so a stale `©des` no longer outranks it.
  Clearing a FLAC or Ogg description also removes `summary`, and a new MP3 description replaces
  any comment frame a ripper left behind rather than sitting beside it (#538).
- The book being transcribed appears once, not twice, under In Progress on the phone-width
  Transcription page, and its card shows the queue's live progress (#562).
- ACSM imports of Adobe-DRM books that also carry obfuscated fonts work again. The DeDRM plugin
  release the image pins (10.0.3) crashes on those books — it rewrites `META-INF/encryption.xml`
  for the leftover font entries from a value it never stored — and the import failed with a bare
  "ACSM conversion failed (exit 6)". The DRM image build now applies upstream's two-line fix, the
  same way it already patches DeACSM, and fails the build if the patch stops applying. A
  decryption failure also reports itself as one, naming the exception, instead of reading like an
  expired loan or a missing Adobe authorization (#566).
- EPUBs whose chapters are XHTML files without an `.xhtml` or `.html` name extract their text. The
  server picked content documents by file extension, but EPUB identifies them by the manifest
  media-type, and some publishers name them `chapter01.xml` or give them no extension at all. A
  book built that way throughout extracted no text, failed transcription at the integrity check and
  was listed under DRM in Troubleshoot; a book built that way in part got a sync map missing those
  chapters. Chapters that were already read keep their chapter and sentence numbers (#561).
- EPUBs that only obfuscate their embedded fonts are no longer reported as DRM-encrypted or refused
  for transcription. Every `META-INF/encryption.xml` uses the XML encryption vocabulary, and the
  check treated any such file as Adobe ADEPT, but font obfuscation leaves the text readable in
  every reader. Calibre writes these files when it converts a book with embedded fonts, so books
  from Tandem's own Convert flow were affected. A book is now DRM-encrypted only when the manifest
  encrypts something other than fonts. The ACSM import's post-decryption check uses the same
  rule (#560).

### Upgrade notes

- Migration `0020` deletes the cached "ebook produced almost no text" integrity failures again: a
  Library verify run after 0.2.1 re-cached them for books this bug still broke. A pair already
  synced from an EPUB that was only partly affected is missing those chapters until you realign it.
- Migration `0021` deletes the cached "EPUB is DRM-encrypted" integrity failures; books that really
  are encrypted fail again when re-checked.
- After upgrading, run Library verify once, then retry any transcription that was refused as
  DRM-encrypted or for "almost no text".
- The DeDRM fix lives in the image, so a deployment that imports ACSM files must **rebuild** with
  `docker compose build --build-arg INSTALL_DRM_PLUGINS=1` rather than only restarting; pulling a
  published image is enough only if it was built with that flag. Re-try any ACSM loan that failed
  with "ACSM conversion failed (exit 6)". The default image is unchanged: it still ships no DRM
  tooling.

## [0.2.1] - 2026-09-15

### Fixed

- EPUBs whose content files have spaces (or other escaped characters) in their names extract their
  text again. The server read each manifest href as a literal file name, but hrefs are URLs
  (`Text/Axis%20Test_1.html`), so those chapters came out empty. A book named that way throughout
  failed transcription at the integrity check and was listed under DRM in Troubleshoot. A book
  named that way only in part got a sync map missing those chapters (#554).

### Upgrade notes

- Migration `0019` deletes the cached "ebook produced almost no text" integrity failures, which
  this bug caused. Run Library verify once after upgrading to re-check those books.
- A transcription that failed with "Ebook failed integrity check — ebook produced almost no text"
  should be retried; it runs normally now.
- A pair already synced from an affected EPUB is missing the chapters that read as empty. Realign
  it (`POST /api/transcription/{pair_id}/realign`, or Realign on the pair) to add them. Existing
  positions and sync points keep their coordinates.

## [0.2.0] - 2026-09-14

### Added

- The System page says when the transcription worker is behind the server. The Jetson worker
  now reports the release it was built from (`worker_version` on `/v1/health`, the fourth of
  the version literals a release bumps together); the server asks its configured worker every
  few hours and on every change of the worker URL, and the Updates card shows "The transcription
  worker is on X — this server is Y" with the rebuild steps. A worker that predates the field is
  reported as not reporting a version, never as current. This is a call to the operator's own
  worker and is not gated by the GitHub update-check toggle.

### Changed

- Password hashing calls the `bcrypt` module directly instead of going through `passlib`,
  whose 1.7.4 backend self-test raises under bcrypt 5. Existing `$2b$` hashes and the
  72-byte password truncation both keep working unchanged (#515).
- The web image builds on Node 22 (`node:22-alpine`); Node 20 reached end of life in April 2026.
  CI tests the web app on the same Node line, and Dependabot now watches the three Dockerfiles
  and the compose templates so a base image cannot age out unnoticed again.
- A release tag publishes versioned images: `ghcr.io/jlafuenti/tandem-server:X.Y.Z` and
  `tandem-web:X.Y.Z`, plus `latest`. Pulling them is now a documented deploy route beside
  building from source (`docs/releasing.md`).
- Dependency updates since 0.1.0, all via Dependabot: numpy 2 (`>=2.5.3`), bcrypt 4.3.0,
  psycopg2-binary 2.9.13, audible-cli 0.6, tzdata 2026.3, torch `>=2.14` and tqdm `>=4.70`
  (server); mutagen 1.48 and python-multipart 0.0.32 (Jetson worker); jsdom 30 (web, dev
  only); Compose BOM 2026.09 and six minor/patch Android libraries; and the GitHub Actions
  majors `actions/checkout` 7, `actions/upload-artifact` 7, `gradle/actions/setup-gradle` 6
  plus `actions/setup-java` 6.0.1. Held back with issues: vite 8 / `@vitejs/plugin-react` 6
  (#516), pytest 9 (#517).
- Android app 0.2.0 (versionCode 200) ships with this release. Opening or switching a pair
  whose transcription has not finished now says so — not transcribed, in the queue at
  position n, transcribing, or failed — with "Open anyway" always available and a Transcribe
  button for editors; the sync map downloads on its own once transcription finishes, while
  the app is open. The app also maps the server's real transcription status values, so
  "transcribing" and "error" no longer display as "not transcribed" (#535, #536, #537).

### Fixed

- Database writes are committed before the response is sent. Under the pinned FastAPI the
  session dependency's commit had been running *after* the response, so a client that read
  straight after a write (the web app refreshing a list after an unpair, a phone re-syncing)
  saw the old row, and a failed commit was reported as success. Every route now declares the
  session with `scope="function"`, pinned by a test that walks the whole app (#524).
- `normalize_author` no longer treats every comma as a `Last, First` separator. A co-author
  list (`Ann Axis, Bob Bartleby`), a name with a suffix (`Ann Axis, Jr.`), an author with a
  narrator tacked on, or a value with two or more commas is now left as-is instead of being
  swapped into a fabricated name. This ran on every ingest and on `POST
  /api/library/normalize`, so a rescan or a library-wide normalize used to re-mangle values
  that had already been corrected by hand (issue #514).
- The library scan no longer descends into hidden (dot-prefixed) directories and files, or the
  Synology `@eaDir`/`#recycle` system folders — a hand-made `.recyclebin/`, a macOS `._*`
  resource fork or a hidden `.unimported-*` copy parked beside a real file could otherwise be
  imported as its own book row. The multi-file audiobook detector and the targeted (post-upload)
  scan use the same filter, so a hidden track can no longer make a normal folder look like a
  multi-file audiobook either.
- `PATCH /api/library/ebooks/{id}`, `PATCH /api/library/audiobooks/{id}` and
  `POST /api/library/pairs/{id}/resolve-discrepancies` now write metadata back to the EPUB or
  audio file in a worker thread (`asyncio.to_thread`) instead of blocking the event loop, so
  editing a book's metadata no longer stalls unrelated requests for the length of the file
  rewrite.
- Clearing an ebook's series (`PATCH /api/library/ebooks/{id}` with `{"series": ""}`) now
  actually sticks. `write_ebook_metadata` only removed the `calibre:series` /
  `calibre:series_index` OPF metas when a series was being *set*, so an empty series left the old
  tags in the file and the next library scan's fill-empty-fields step read them straight back
  onto the row. The EPUB writer now matches the audio writer's existing behavior for an empty
  string: delete both metas rather than leaving them untouched.
- Editing a paired ebook's metadata no longer marks its sync map `stale` in the drift audit.
  `PATCH /api/library/ebooks/{id}` and the ebook side of
  `POST /api/library/pairs/{id}/resolve-discrepancies` rewrite the EPUB's OPF in place, which
  changes the whole-file hash the audit compares even though the book's text is untouched; both
  now recompute and store the file's hash right after a successful write-back, on the ebook's own
  `file_hash` and on its sync map's recorded provenance hash. The audiobook equivalents refresh
  the audiobook's own `file_hash` the same way. A file replaced by something other than the
  server is unaffected and is still reported as drifted (#533).
- Clearing an audiobook's description now also survives the next library scan. `extract_metadata`
  falls back to a comment-shaped tag when no description tag is present — ID3 `COMM` frames and
  `TXXX:comment`, or MP4 `©cmt` — but `write_audiobook_metadata` only cleared the description
  tags, so a description that came from one of those was read straight back in on the next scan.
  The audio writer now removes the comment tags too when the description is cleared; writing a
  real description leaves them untouched (#538).

## [0.1.0] - 2026-09-13

The first tagged release. `0.1.0` is the version string the code has carried since the beginning,
and everything from the start of the project is covered by it: the transcription queue and
alignment engine, the sentence-level position contract, the web app and PWA, the Android
reader/player, multi-user accounts and roles, library scanning and auto-pairing, the import
sources, and the backup/restore system. The entries below record what changed from the point this
changelog was introduced.

### Upgrade notes

- **The update check is off until an admin turns it on.** After upgrading, the System page asks
  "Check for updates automatically?". Enabling it makes the server ask `api.github.com` for the
  latest Tandem release every few hours; GitHub sees the server's address and nothing else is sent.
  It can be changed later under System → Updates (#463).
- **Secrets move out of compose `environment:` and into files.** An existing install has to create
  `secrets/jwt_secret_key`, `secrets/postgres_password` and `secrets/credential_enc_keys` holding
  **the values it already uses** — not new ones — and switch the compose file to the `*_FILE`
  variables. A regenerated `credential_enc_keys` makes every stored import-source credential
  undecryptable; a regenerated `jwt_secret_key` signs every device out. The step-by-step migration
  (copying the values without printing them), the verification and the rollback are in
  [docs/operations.md](docs/operations.md#secrets). The plain-`environment:` path still works if
  you prefer it (#180).

### Added

- Update check: the System page says when a newer Tandem release is published — "Tandem X.Y.Z is
  available", with a link to the release notes and the upgrade steps. It compares the running
  `APP_VERSION` with GitHub's latest *release* using semantic versioning, the way `docs/releasing.md`
  already defines releases, so it announces deliberate releases rather than every commit. Opt-in,
  asked once on the System page; notify-only, since updating from inside the app would need the
  Docker socket (#463).
- Troubleshoot: a pair whose audio cannot plausibly cover its ebook — two minutes of audio against
  a full-length novel, say — is flagged instead of matching, transcribing and reaching `synced`
  with a meaningless sync map. Judged from the EPUB's file size against the audio's duration, with a
  deliberately wide band, because nothing stores a book's word count (#458).
- Security headers at the edge: `Caddyfile.example` is now the complete internet-facing proxy
  recipe — TLS, HSTS, `nosniff`, frame denial, a minimal `Permissions-Policy`, no version
  advertising, and a Content-Security-Policy derived from the web sources, shipped Report-Only
  first. The web nginx hides its version and repeats the cheap headers for deployments without
  Caddy; tests pin the header set and the inline-script hash (#178).
- API-version handshake: the server reports `app_version`/`api_version` from `/api/health`, and the
  Android app compares it against the version it was built for and shows a banner on a mismatch
  (#349).
- Android: first-run setup screen, Request Access flow, and externalised string resources (#342).
- Android: audio streams when a book is not downloaded, and the ebook auto-downloads on first open
  (#361).
- Per-device sign-out — one device's logout no longer ends every other session — plus in-place
  transcript replacement for re-transcribes (#362).
- Retry for failed queue jobs, series-level Mark Complete / Reset, and a pending-registration badge
  for admins (#356).
- Audit-log retention setting with background pruning, and a cap on stored failed-login detail
  (#347).
- Web: a switch-to-ebook control in the mini-player, and batched media tokens so a page of covers
  costs one request (#352).
- Web: URL-driven Library search on mobile, with a clear control (#344).
- Repo: this changelog, a release runbook ([docs/releasing.md](docs/releasing.md)), and a
  public-facing README top — what Tandem is, what it needs, its status and its limitations.

### Changed

- The server refuses to boot when the environment asks for more than one worker: the transcription
  queue, cancellation state and the import/backup schedulers are single-process by construction
  (#357).
- Transcription: exponential retry ladder, non-destructive chapter repair, and throttled progress
  writes (#355).
- NLTK data is baked into the image with a fixed `NLTK_DATA`, and `file_path`/foreign-key indexes
  were added (#343).
- Android: the player service is the sole owner of pause-position writes (#339), and NEW/
  acknowledged state syncs with the server (#341).
- Web: route-level code splitting and a separate epub.js vendor chunk; two dead pages removed
  (#358). Defined CSS tokens, scrollable admin tables, mobile card actions, and a pinned manifest
  `start_url` (#350).
- Repo: compose-template drift fixed, `docs/README.md` added as the single docs index, stale Jetson
  documentation and shipped implementation plans removed (#348).
- Web: React 19 (#453).
- The shared "which format does a tap open" rule (`web/src/lib/pairOpenTarget.js`, mirrored on
  Android) separates a format that can be *opened* from one already *on the device*, so a book that
  was streamed resumes in the player. The web passes neither new field and behaves exactly as
  before (#486).
- Dependency updates from Dependabot: on the server, a group of 16 minor and patch updates and
  `aiofiles` 25.1, plus `openai-whisper` 20250625 for the opt-in local-Whisper image and the dev-only
  `aiosqlite` 0.22; on the web, `react-markdown` 10.1 — whose escaping the no-raw-HTML rule relies
  on, pinned by `BookDetailsPage.test.jsx` — and test tooling (#394, #395, #397, #406, #407, #408,
  #429, #442).
- Repo: a PR that changes `server/` or `web/` must now add an entry here, enforced by a `changelog`
  CI check; the version itself moves only when a release is cut. `CONTRIBUTING.md` now describes
  the branch ruleset actually in force.
- Tests: golden vectors for auto-matching and the real pipeline in the queue-manager tests (#353);
  Android test backfill with the Kover floor raised to 40 (#337); `PlayerViewModel`'s restore,
  poll loop and download mirror and the interceptor edges are driven directly, floor raised to
  56 (#217).

### Fixed

- Server: future `captured_at` values are clamped, auto-transcribe is queued in the request
  session, and user deletion cascades instead of leaving orphan rows (#340).
- Server: the integrity gate reports what it actually checked, the remote transcription timeout is
  honoured, and unattributed sync hints are no longer written (#346).
- Position restore: when the audiobook is the format being listened to, its position is tried before
  the ebook's chapter, text and percentage — which only a reader save refreshes — so a book listened
  to for hours no longer reopens at a page last read long before (#479).
- Web: the audio player clears its seek-flush and sleep timers when it unmounts, so neither can fire
  into a player that has gone (#469).
- EPUB write-back works again: tag editing takes its XML tree builders from the standard library
  (#428).
- ACSM import: an unreadable home directory — `/root` under a non-root container — counts as having
  no Calibre configuration instead of failing the import (#443).
- Web: handoff resume rewind, visible stream failures instead of a silent stall, and source-driven
  pair routing (#351).

### Security

- Secrets are read from files instead of the container environment. `JWT_SECRET_KEY`,
  `CREDENTIAL_ENC_KEYS` and the Postgres password were visible to `docker inspect` and in
  `/proc/1/environ`; every secret setting now also accepts `<NAME>_FILE`, which wins over the plain
  variable and is a startup error rather than a silent fallback when the file is missing,
  unreadable or empty. The compose template ships file-backed `secrets:`, and the server assembles
  `DATABASE_URL` from the Postgres password so one secret feeds both containers (#180).
- Editor-only pair actions are gated by role, and the two overlapping delete controls collapsed
  into one (#360).
- The reader's XML parser is patched: an npm override lifts `@xmldom/xmldom` to 0.8.15, fixing the
  serialization advisories reached through epub.js 0.3.x, and the audit allow-list that had been
  ignoring them is removed, so dropping the override now fails CI instead of passing silently.
  epub.js stays on 0.3.93 — 0.4.2 depends on the abandoned unscoped `xmldom`, which has a critical
  advisory and no fixed version (#345, #447).

### Removed

- `SERVER_HOST` / `SERVER_PORT` settings. Nothing outside `server/config.py` ever read them — the
  listen address is fixed on uvicorn's command line in `server/entrypoint.sh` — so they advertised
  a knob that did nothing (#182).
