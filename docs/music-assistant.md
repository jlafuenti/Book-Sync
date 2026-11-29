# Play on Music Assistant speakers

The web player and the Android app can hand the audiobook they are playing to a speaker — a Cast
device, a Sonos, an AirPlay receiver, a speaker group — through
[Music Assistant](https://music-assistant.io). You pick the speaker from the player; the speaker
picks up at your saved position; when you come back to the browser or the phone, it picks up where
the speaker left off.

Tandem's **server** does the talking. Neither the browser nor the phone contacts Music Assistant:
Music Assistant is plain HTTP on your LAN, the web app is HTTPS, and Music Assistant tokens stay on
the server.

It is **per person**. The admin decides whether the feature exists and where Music Assistant is;
each person turns it on for themselves and connects their *own* Music Assistant account, so
speakers are driven as that person and nobody borrows a household-wide identity.

## What it needs

1. **Music Assistant 2.10 or later**, reachable from the Tandem server container.
2. **An admin** to make it available on the System page (below).
3. **For each person who wants it:**
   - their own **Music Assistant long-lived token**, created in Music Assistant under their
     profile, connected on Tandem's Account page; and
   - **the Tandem provider installed in Music Assistant** with their own Tandem API key (web:
     **Account → Connected apps**; see [api.md](api.md), "API keys"). The provider is what lets
     Music Assistant read the audiobook and its saved position, and it is what writes the position
     back to Tandem while the speaker plays.

The feature is off until an admin enables it, and then off for each person until they turn it on.
Nothing contacts Music Assistant before then.

## Setting it up

**Admin, once** — on the **System** page, open **Music Assistant**:

- **Enable Play on Music Assistant speakers.**
- **Music Assistant URL** — as the Tandem server reaches it: a Docker service name such as
  `http://music-assistant:8095`, or a LAN address. Private addresses are expected and allowed here,
  and only here: the server reaches this address with private ranges allowed, which is sound only
  because an admin chose it, so no per-person setting can change it. Loopback and link-local
  addresses are refused, and redirects are not followed.
- **Test address** checks that Music Assistant answers at that address (`/info`) and shows its
  version. No token is involved.

There is no admin token. A Music Assistant token saved by an earlier build of this feature is
ignored and deleted the next time the System settings are saved; it is not handed to anyone.

**Each person** — on the **Account** page, under **Music Assistant speakers** (shown once the
admin has enabled it; never for the demo account). The Android app's Account screen has the same
section, right below Google Cast, editing the same setting: a token connected on the web is the one
the app uses, and the app says a token is saved rather than asking for it again; the admin's half stays on the web's System page, and the API key
for the provider is made on the web (**Connected apps**):

1. Turn on **Play on Music Assistant speakers**. It is off by default, and turning it off later
   keeps the token, so turning it back on is one click.
2. In Music Assistant, open your profile and create a long-lived token. Paste it into **Music
   Assistant token** and press **Connect**. Tandem checks it against Music Assistant first and
   says how many players and Tandem providers it can see, and whether one of them can be tied to
   your account yet (see below). A refused token is not saved. The token is stored encrypted and
   never shown again; **Check connection** runs the same check again with the token on file (after
   you rename the provider, say) without pasting it; **Disconnect** removes it, and deleting your
   account removes it too. A token that works but has no provider tied to you yet is shown as a
   caution with the fix, not as a success: the speakers will not play until it is linked.
3. Make sure your own Tandem provider is set up in Music Assistant with your own API key.

The speaker button appears in the full player once all three hold: the admin enabled it, you
turned it on, and you connected a token.

## Which provider plays a person's book

A Tandem provider instance in Music Assistant holds **one** person's API key and writes positions
to **that** person's account. If Alice's request were played through Bob's instance, Bob's bookmark
would move. So the server works out which instance is the requesting person's, from the providers
*that person's* Music Assistant token can see, and refuses rather than guesses:

1. An instance whose **name is `Tandem` followed by the username** — `Tandem alice` is the
   simplest; `Tandem [alice]`, `Tandem (alice)`, `Tandem - alice` and `Tandem: alice` work too.
   Case and surrounding spaces do not matter, but the username must be the whole rest of the name:
   `Tandem alice2` is not `alice`. A dot, dash or space inside a username is part of it
   (`Tandem mary-jane`, `Tandem j.doe`). **Name each person's instance this way**; it is the strong
   link. The name is set on the provider in Music Assistant under **Settings → Music sources**
   (not Player providers).
2. Otherwise, an instance that has already written a position with this person's API key and still
   carries the **default name `Tandem`**. The provider names itself
   `music-assistant:<instance id>` on every write, and the key remembers the last id it was used
   under (`api_keys.client_id`), so the link survives other devices saving afterwards. Device ids
   are client-supplied, so an instance named by two accounts counts for neither.
   **A custom label disables this fallback**: `Tandem kitchen` or `Audiobooks` might name somebody
   else, so the server will not tie it to anyone by evidence. Leave the default name or use your
   username.
3. Otherwise the request is refused with `speaker_account_not_linked`. Fix it by naming the
   instance `Tandem yourusername`, or — with the default name — by playing a Tandem book for about a
   minute from Music Assistant's own interface, which makes the provider save a position with that
   person's key.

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
- Read-along following a speaker, Android Auto, and grouping speakers from Tandem are not part of
  it yet.

### On Android

The same rules, with these differences:

- **The speaker button** sits next to the Cast button in the full player, and only when the
  feature is on and connected for you (the server says so); otherwise the player is exactly as
  before. Google Cast and the phone's own or Bluetooth output are untouched.
- **No download is needed** — unlike Google Cast, the speaker streams from the Tandem server — but
  **the phone must be online** to drive it. The button is disabled offline, while the player is
  still restoring its position, and during a Google Cast session.
- **While a speaker plays,** the phone writes no positions at all: not the heartbeat, the pause or
  seek save, the half-hourly save, the end-of-book save, nor the save when the player screen
  closes. Play/pause, skip, seek and volume drive the speaker. Playback speed and the sleep timer
  are unavailable while a speaker plays (disabled, not sent to the speaker), and the player
  screen's reader and read-along buttons are hidden.
- **The reader is not held back.** The ebook opened from the library during speaker mode still
  saves its own reading position as it always does. For a paired book that is the same record the
  speaker's provider writes, so turning pages while a speaker plays can move it until the
  provider's next write (within 30 s). Read-along following a speaker is not supported yet: the
  reader does not move with what the speaker is reading.
  The notification's play button is refused, so the phone cannot start playing over the speaker;
  the mini player above the tabs shows "Playing on <speaker>" in place of its play button, and
  tapping it opens the full player.
- **Starting Google Cast while a speaker has the book** moves the book to Cast: the phone first
  comes back from the speaker exactly as "This phone" does (stops it, waits for the provider's final
  write, re-reads the server), then Cast loads the book from there, playing if the speaker was. Cast
  still needs the book downloaded; if it is not, the speaker is stopped all the same and the book
  stays on the phone, paused. The other way round stays closed: the speaker button is disabled
  during a Cast session.
- **Polling** is every 5 s while the player is on screen and every 30 s otherwise, so speaker mode
  outlives the player screen and ends on its own when the speaker stops or moves on.
- **Coming back** ("This phone") stops the speaker, waits for the provider's final write, re-reads
  the server and seeks the phone there; it carries on playing only if the speaker was playing.
  Speaker mode is held in memory only: when Android ends the app, it ends, as a reload does on the
  web, and the speaker carries on saving. Signing out ends it the same way — the speaker is not
  stopped and the phone writes nothing — so the next account to sign in is never left with its
  writes for that book switched off.
- **The token** is typed into a field that is never saved on the phone and is cleared once the
  server accepts it.

## When it says no

| Message code | Means |
|---|---|
| `speakers_not_configured` | The admin has not enabled it or saved an address. |
| `speaker_disabled` | You have Play on Music Assistant speakers switched off on your Account page. |
| `speaker_not_connected` | You have not connected a Music Assistant token, or removed it. |
| `speaker_url_rejected` | The saved URL resolves to an address the server refuses (loopback, link-local). |
| `speaker_unreachable` | Music Assistant did not answer (`502`), or not in time (`504`). |
| `speaker_auth_failed` | Music Assistant refused your token. Make a new long-lived one and connect it again. |
| `speaker_error` | Music Assistant answered with an error, a redirect, or something that is not JSON. |
| `speaker_provider_missing` | Music Assistant has no Tandem provider at all. |
| `speaker_provider_unavailable` | The person's Tandem provider is loaded but not available. |
| `speaker_account_not_linked` | No Tandem provider can be tied to this person; see above. |
| `speaker_not_found` / `speaker_unavailable` | The speaker is gone, or offline. |
| `speaker_not_playing_yours` | A command for a speaker that is no longer playing this person's book. |

The routes are in [api.md](api.md), "Speakers (Music Assistant)"; the position rules in
[position-sync-contract.md](position-sync-contract.md), "Playing on a speaker".
