# Tandem for Music Assistant

A [Music Assistant](https://music-assistant.io) music provider that plays the audiobooks in your
Tandem library on any speaker Music Assistant can reach, starts each book where you left off in
Tandem, and saves your place back to Tandem while you listen. Pick the book up later in the Tandem
app or the web reader and it opens at the spot the speaker stopped.

It is a plain Music Assistant provider package (`tandem/`) that talks to Tandem only through its
public API, with a per-user API key. Nothing on the Tandem server has to change.

**Status: beta.** The provider's own logic is unit tested (see [Tests](#tests)), but it has not
been exercised inside a running Music Assistant by this repository's CI: Music Assistant is not
published as a Python package, so the tests run against a stand-in for its server classes. Treat
the first install as a trial and read [Troubleshooting](#troubleshooting) if something is off.

It has been tried by hand once, on Music Assistant 2.10.14: library sync with covers, playback,
resume at Tandem's position for a paired book, progress written back, the "In progress" row and a
reset in Tandem clearing it all behaved as described here. Moving between speakers has not been
tried.

## Requirements

- **Tandem** new enough to have API keys (Account → Connected apps, issue #966).
- **Music Assistant** with the interactive *setup flow* provider API. The provider was written
  against Music Assistant's `stable` branch as of November 2026, which pins
  `music-assistant-models==1.1.205` and `aiohttp==3.14.4` and requires Python 3.14. Older Music
  Assistant releases, whose providers declare their settings in a module-level
  `get_config_entries()`, are **not** supported: the provider will not show a setup form there.
- Music Assistant running in **Docker** (see [Home Assistant app](#home-assistant-app) for why).
- The Music Assistant container must be able to reach Tandem's URL.

## Install (Music Assistant in Docker)

Music Assistant only loads providers from its own `music_assistant/providers/` folder, so the
`tandem/` folder from this repository is bind-mounted there.

1. Get this repository onto the Docker host, e.g.
   `git clone https://github.com/jlafuenti/Book-Sync.git /opt/book-sync`.
   Only `integrations/music-assistant/tandem/` is needed.
2. Find the providers folder inside your Music Assistant container:

   ```bash
   docker exec <music-assistant-container> python -c "import music_assistant, os; print(os.path.join(os.path.dirname(music_assistant.__file__), 'providers'))"
   ```

   On the official image (`ghcr.io/music-assistant/server`) this is currently
   `/app/venv/lib/python3.14/site-packages/music_assistant/providers`, because the image's
   virtualenv is `/app/venv`. Use what the command prints, not this example: the Python version
   in the path changes when Music Assistant moves to a new Python.
3. Mount the folder as `<providers folder>/tandem`, read-only, in your compose file:

   ```yaml
   services:
     music-assistant:
       image: ghcr.io/music-assistant/server:stable
       network_mode: host
       volumes:
         - ./data:/data
         # the Tandem provider; left side: where you cloned this repository
         - /opt/book-sync/integrations/music-assistant/tandem:/app/venv/lib/python3.14/site-packages/music_assistant/providers/tandem:ro
   ```

4. Recreate the container (`docker compose up -d`). On start, Music Assistant reads every
   `manifest.json` under `providers/`, so Tandem now appears in its provider list.

The mount must name the `tandem` folder itself, and the folder name must stay `tandem`: it is the
provider's domain.

## Home Assistant app

Music Assistant's recommended install, the Home Assistant app (formerly add-on), runs a container
whose files you cannot add to: Home Assistant gives no way to bind-mount a folder into an app's
Python packages, and Music Assistant has no setting for loading a provider from anywhere else. So
**this provider cannot be installed in the Home Assistant app** today. What works:

- run Music Assistant in Docker as above (it still integrates with Home Assistant), or
- wait for the provider to be offered upstream to Music Assistant, which would ship it in the app.

Copying the `tandem` folder into the app's container by hand does work (it is how the manual
trial above was done), but it needs host-level access to Home Assistant, is lost whenever the app
is updated or recreated, and is not a supported install, so it is not described here.

## Set up

1. In Tandem, open **Account → Connected apps → Connect an app**, give the key a name such as
   "Music Assistant", confirm your password, and copy the key (`tandem_…`). It is shown once.
2. In Music Assistant, open **Settings → Providers → Add provider → Tandem**.
3. Enter the **Tandem URL** (the address you open Tandem at, e.g. `https://tandem.example.com`)
   and the **API key**, and save. The provider checks both against Tandem right away and says on
   the form if the URL does not answer or the key is refused.
4. Music Assistant then imports your audiobooks into its library. That first import fetches each
   book's chapter list, which Tandem reads from the file, so a large library takes a little while
   the first time.

**One instance per person.** A key is one Tandem account, and positions are saved for that
account. For a household, each person makes their own key and adds their own Tandem instance in
Music Assistant; with more than one, Music Assistant names them "Tandem [username]". Music
Assistant's user settings can limit each person to their own instance.

## How resume and progress work

- **Starting a book.** Right before playback Music Assistant asks Tandem for the position. For a
  book that is **paired** with an ebook in Tandem, that is the pair's shared position, so it
  includes reading you did in the ebook; for an audiobook on its own, it is the audiobook's
  position. If Tandem has none, Music Assistant uses its own record, which for a book never
  played starts at the beginning. When both exist, Music Assistant takes Tandem's if it was
  saved more recently than its own, and otherwise the further of the two.
- **While you listen.** Music Assistant reports progress every 30 seconds and when you pause,
  stop or skip; each report is saved to Tandem. The first save after you press play also marks
  the audiobook as what you were last doing, so the Tandem apps open that book in the player next
  time; later saves only move the position.
- **Finishing.** When Music Assistant says the book is fully played, Tandem marks it completed.
  A "fully played" report far from the end, which a misbehaving speaker can send, is ignored.
- **Marking unplayed.** "Mark as unplayed" in Music Assistant clears the completed flag in
  Tandem. It does not move or delete the saved position: an API key cannot delete a position,
  so reset it in Tandem if you want to start over.
- **Somebody listened further elsewhere.** If Tandem already holds a newer position (you kept
  reading on your phone), Tandem refuses the older one and the next report saves the live
  position. Nothing is retried in the background.
- **"In progress" in Music Assistant.** After each library sync, and every 5 minutes while the
  provider is loaded, Tandem's positions are copied into Music Assistant's own play history: a
  book you started on your phone or in the ebook (for a paired book) shows in Music Assistant's
  "In progress" row, and a book finished in Tandem shows as played. This only reads from Tandem;
  it never writes a position back or marks a book as what you were last doing. A book is
  updated only when its Tandem position changed, and not when Music Assistant itself played it
  more recently than Tandem's position was saved. Resetting a book's progress in Tandem
  removes it from Music Assistant's history on the next copy, whether the book got there by this
  copy or by playing it through Music Assistant.
- Saved positions show **Music Assistant** as the device.

## Limitations

- Audiobooks only: no podcasts, playlists, artists or search inside the provider (Music
  Assistant's own library search covers the imported books). Authors and narrators are shown as
  text, not as browsable artists.
- Books Tandem holds as a folder of many tracks are not in Tandem's audiobook list at all
  (Troubleshoot Library lists them), so they do not appear here either.
- Chapters are read when a book is first imported and re-read when its file changes; a chapter
  title edited in Tandem shows up after the next library sync.
- The ebook side is not touched: the readers work out their page from the audio position the next
  time they open the book.
- Playback is streamed from Tandem through Music Assistant: the Tandem server must be reachable
  from Music Assistant for as long as you listen.

## Security notes

- The key is sent only in the `Authorization` header. It is never put in a URL, never logged and
  never included in an error message.
- Audio reaches Music Assistant's player pipeline through a small proxy route on Music
  Assistant's own stream server. Each stream URL carries a random token that unlocks one
  audiobook, expires when unused for six hours, and is discarded when the provider unloads; it is
  not your API key and cannot reach anything else in Tandem.
- What the key can reach in Tandem is fixed by the server: reading the audiobook library,
  streaming audio and covers, and reading and saving that user's positions (docs/api.md, "API
  keys"). It cannot change the account or reach any admin route.
- Revoke the key in Tandem (Account → Connected apps) to cut Music Assistant off at once.

## Troubleshooting

- **"Tandem refused the API key" / the provider shows a login error (HTTP 401).** The key is
  mistyped, expired, or revoked, or the account's password was changed or all devices were signed
  out (both end every key). Make a new key and re-run the provider's setup in Music Assistant.
- **HTTP 403.** The account must set a new password first (sign in to Tandem on the web once), or
  the key was used for something it is not allowed to reach.
- **"Could not reach Tandem".** Check the URL from inside the Music Assistant container, e.g.
  `docker exec <music-assistant-container> python -c "import urllib.request; print(urllib.request.urlopen('https://tandem.example.com/api/health').status)"`.
- **Tandem is not in Music Assistant's provider list.** The mount path is wrong or the folder is
  not named `tandem`: run the command from [Install](#install-music-assistant-in-docker) step 2
  again, check `docker exec <music-assistant-container> ls <providers folder>/tandem` shows
  `manifest.json`, and restart Music Assistant.
- **Books are listed but do not play.** Look for the Tandem provider's warnings in Music
  Assistant's log. A line like `Tandem GET /api/files/audiobook/12 answered HTTP
  404` means the file is missing on the Tandem server.
- **Updating.** `git pull` in your clone, then restart Music Assistant. After a Music Assistant
  update, check that step 2's path has not changed (a new Python version changes it) and fix the
  mount if it has.

## What is and is not tested

`tests/` covers the HTTP client (auth header, key hygiene, paging, error typing), the mapping of
Tandem's JSON to Music Assistant fields, the progress rules above, the copy of Tandem's positions
into the playlog, the stream proxy (Range requests, status and header forwarding, chunked copy,
token expiry), the setup flow, and the glue against the real `music-assistant-models` package with a
stub of the Music Assistant server classes (`tests/ma_stub`). Not covered by these tests, only by
the one manual trial: loading inside a real Music Assistant, the setup form as its frontend renders
it, playback on real players, and how its "In progress" row shows the copied positions.

## Tests

```bash
cd integrations/music-assistant
python3.14 -m venv .venv && .venv/bin/pip install -r requirements-dev.txt
.venv/bin/python -m pytest -q
```

CI runs the same suite (`.github/workflows/music-assistant-tests.yml`) when anything under
`integrations/music-assistant/` changes.
