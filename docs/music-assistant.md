# Play on speaker (Music Assistant)

The web player can hand the audiobook it is playing to a speaker — a Cast device, a Sonos, an
AirPlay receiver, a speaker group — through [Music Assistant](https://music-assistant.io). You pick
the speaker from the player; the speaker picks up at your saved position; when you come back to
the browser, it picks up where the speaker left off.

Tandem's **server** does the talking. The browser never contacts Music Assistant: Music Assistant
is plain HTTP on your LAN, the web app is HTTPS, and Music Assistant's token stays on the server.

## What it needs

1. **Music Assistant 2.10 or later**, reachable from the Tandem server container.
2. **The Tandem provider installed in Music Assistant, once per person**, each with that person's
   own Tandem API key (web: **Account → Connected apps**; see [api.md](api.md), "API keys"). The
   provider is what lets Music Assistant read the audiobook and its saved position, and it is what
   writes the position back to Tandem while the speaker plays.
3. **A long-lived Music Assistant token** for Tandem's server, created in Music Assistant under your
   profile settings.

The feature is off until an admin configures it. Nothing contacts Music Assistant before then.

## Setting it up

On the **System** page (admin), open **Music Assistant**:

- **Enable Play on speaker.**
- **Music Assistant URL** — as the Tandem server reaches it: a Docker service name such as
  `http://music-assistant:8095`, or a LAN address. Private addresses are expected and allowed here
  (the field is admin-only); loopback and link-local addresses are refused, and redirects are not
  followed.
- **Music Assistant token** — the long-lived token. It is stored encrypted, shown afterwards as
  `********`, and saving the mask leaves it unchanged.
- **Test Connection** reports Music Assistant's version, how many players it has and how many
  Tandem providers are installed. "No Tandem provider yet" means step 2 above is still to do.

Once saved, every signed-in account except the demo account sees a speaker button in the full
player.

## Which provider plays a person's book

A Tandem provider instance in Music Assistant holds **one** person's API key and writes positions
to **that** person's account. If Alice's request were played through Bob's instance, Bob's bookmark
would move. So the server works out which instance is the requesting person's and refuses rather
than guesses:

1. An instance whose name ends in `[username]` (case-insensitive) — Music Assistant names
   instances `Tandem [<username>]` when a household has several. **Name each person's instance
   this way**; it is the strong link.
2. Otherwise, an instance that has already written a position with this person's API key and
   whose name does not name someone else. The provider names itself
   `music-assistant:<instance id>` on every write, and the key remembers the last id it was used
   under (`api_keys.client_id`), so the link survives other devices saving afterwards. Device ids
   are client-supplied, so an instance named by two accounts counts for neither.
3. Otherwise the request is refused with `speaker_account_not_linked`. Fix it by renaming the
   instance, or by playing a Tandem book for a moment from Music Assistant's own interface, which
   makes the provider save a position with that person's key.

## Behaviour

- **Handing off.** The browser pauses, saves its position and waits for the save, then asks the
  server to play. Music Assistant resumes from the server's saved position, so the save must land
  first.
- **While a speaker plays,** the Tandem provider in Music Assistant writes the position every 30 s
  and on pause and stop. The browser writes none. Its transport — play/pause, skip, seek, volume
  and the sleep timer — drives the speaker, and the position it shows is polled every 5 s while the
  tab is visible, interpolated in between. Playback speed is the browser's; a speaker plays at 1×.
- **Coming back** ("This device"): the speaker is stopped, the browser waits a moment for the
  provider's final write, re-reads the position from the server and carries on here. If the speaker
  stops by itself, starts playing something else, or cannot be reached, the browser leaves speaker
  mode on its own (without stopping something else) and does not start playing.
- **A reload ends speaker mode** in the browser. The speaker keeps playing and keeps saving; open
  the book again to continue from wherever it got to. Speaker mode is not restored after a reload
  in this version.
- Android, read-along following a speaker, and grouping speakers from Tandem are not part of it
  yet.

## When it says no

| Message code | Means |
|---|---|
| `speakers_not_configured` | Not enabled, or no URL or token saved. |
| `speaker_url_rejected` | The saved URL resolves to an address the server refuses (loopback, link-local). |
| `speaker_unreachable` | Music Assistant did not answer (`502`), or not in time (`504`). |
| `speaker_auth_failed` | Music Assistant refused the token. Make a new long-lived one. |
| `speaker_error` | Music Assistant answered with an error, a redirect, or something that is not JSON. |
| `speaker_provider_missing` | Music Assistant has no Tandem provider at all. |
| `speaker_provider_unavailable` | The person's Tandem provider is loaded but not available. |
| `speaker_account_not_linked` | No Tandem provider can be tied to this person; see above. |
| `speaker_not_found` / `speaker_unavailable` | The speaker is gone, or offline. |
| `speaker_not_playing_yours` | A command for a speaker that is no longer playing this person's book. |

The routes are in [api.md](api.md), "Speakers (Music Assistant)"; the position rules in
[position-sync-contract.md](position-sync-contract.md), "Playing on a speaker".
