"""
Music Assistant client for "Play on speaker".

Music Assistant (MA) is a home music server that plays to speakers (Cast,
Sonos, AirPlay, ...). A Tandem *provider* installed in MA (domain `tandem`)
lets MA browse a person's audiobooks, play them, resume from Tandem's saved
position, and write the position back to Tandem -- under its own device id,
`music-assistant:<provider instance_id>` (docs/position-sync-contract.md,
"Headless clients (Music Assistant)").

This module is the other half: Tandem's *server* asking MA to play an
audiobook on a speaker the user picked in the web player. The browser never
talks to MA directly -- MA is plain HTTP on the LAN, the web app is HTTPS, and
MA's token must stay on the server.

**Who supplies what.** The admin supplies the address (`music_assistant_url`)
and the off switch (`music_assistant_enabled`); each person supplies their
*own* MA long-lived token, stored encrypted under `user_credential(user_id)`,
and turns the feature on for themselves (`User.speakers_enabled`). The URL
stays admin-only on purpose: the server fetches it with `allow_private=True`,
which is only sound while an admin chose the address. A user's token never
changes where the server connects.

**Tandem does not write positions for speaker playback.** The MA provider
does, as its own device. Nothing here, and nothing in `routers/speakers.py`,
touches the position tables except to *read* which provider instances already
write as a given user.

Every MA command name and argument shape lives in the `# --- commands ---`
section below and nowhere else, so a correction to MA's API is a one-line
change. The shapes come from MA 2.10's `/api-docs` and the official
`music-assistant-client`; any field MA sends is read defensively, because a
missing or oddly-typed field must not become a 500.

Every failure is a `MusicAssistantError` carrying a stable `code` (the HTTP
`detail` the web maps to a friendly message) and an HTTP `status`.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from typing import Any, Iterable, Optional
from urllib.parse import urlparse

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from models.api_key import ApiKey
from models.bookmark import Bookmark, BookmarkLog
from models.progress import UserProgress
from models.settings import SystemSetting
from services import credentials as credential_store
from services.url_safety import UnsafeUrlError, assert_safe_url_async

logger = logging.getLogger(__name__)

# The credential-store key that once held ONE household-wide MA token. It is
# never read: a token is per person now (`user_credential`). The System page's
# save deletes it (`forget_legacy_token`); it is not migrated to anyone, since
# that would hand one person's MA identity to another.
LEGACY_CREDENTIAL = "music_assistant"
# MA's provider domain for the Tandem provider.
PROVIDER_DOMAIN = "tandem"
# The device id prefix the Tandem provider writes positions under.
DEVICE_ID_PREFIX = "music-assistant:"

SETTING_ENABLED = "music_assistant_enabled"
SETTING_URL = "music_assistant_url"

# MA answers on the LAN in milliseconds; a speaker command that takes longer
# than this is not going to succeed, and the web player is waiting on it.
TIMEOUT = httpx.Timeout(6.0, connect=3.0)

# Test seam: tests install an `httpx.MockTransport` here. Production leaves it
# None, so httpx uses its default transport.
_TRANSPORT: Optional[httpx.AsyncBaseTransport] = None


# ---------------------------------------------------------------------------
# Errors
# ---------------------------------------------------------------------------

class MusicAssistantError(Exception):
    """Any MA failure. `code` is the stable `detail` the API returns."""

    code = "speaker_error"
    status = 502

    def __init__(self, message: str = "", *, code: Optional[str] = None, status: Optional[int] = None):
        super().__init__(message or self.code)
        if code is not None:
            self.code = code
        if status is not None:
            self.status = status


class NotConfigured(MusicAssistantError):
    code = "speakers_not_configured"
    status = 409


class Unreachable(MusicAssistantError):
    code = "speaker_unreachable"
    status = 502


class AuthRefused(MusicAssistantError):
    code = "speaker_auth_failed"
    status = 502


class NotConnected(MusicAssistantError):
    """This person has not saved their own MA token (or removed it)."""

    code = "speaker_not_connected"
    status = 409


class Disabled(MusicAssistantError):
    """This person has Play on speaker switched off for their account."""

    code = "speaker_disabled"
    status = 409


class ProviderMissing(MusicAssistantError):
    code = "speaker_provider_missing"
    status = 409


class ProviderUnavailable(MusicAssistantError):
    code = "speaker_provider_unavailable"
    status = 409


class AccountNotLinked(MusicAssistantError):
    code = "speaker_account_not_linked"
    status = 409


# ---------------------------------------------------------------------------
# Connection
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Connection:
    url: str  # base URL, no trailing slash
    token: str


def validate_url(url: str) -> str:
    """Syntactic check of an admin-entered MA URL; returns it normalised.

    http/https with a hostname and no credentials. Where it *resolves* is the
    SSRF guard's job, at request time (`load_connection`).
    """
    parsed = urlparse((url or "").strip())
    if parsed.scheme not in ("http", "https"):
        raise ValueError("must start with http:// or https://")
    if not parsed.hostname:
        raise ValueError("has no host name")
    if parsed.username or parsed.password:
        raise ValueError("must not carry a user name or password")
    return url.strip().rstrip("/")


async def _setting(db: AsyncSession, key: str) -> Optional[str]:
    return (await db.execute(
        select(SystemSetting.value).where(SystemSetting.key == key)
    )).scalar_one_or_none()


def user_credential(user_id: int) -> str:
    """Credential-store key for one person's MA token."""
    return f"{LEGACY_CREDENTIAL}:user:{int(user_id)}"


async def has_token(db: AsyncSession, user_id: int) -> bool:
    return bool(await credential_store.get_credential(db, user_credential(user_id)))


async def save_token(db: AsyncSession, user_id: int, token: str) -> None:
    await credential_store.set_credential(db, user_credential(user_id), token)


async def forget_token(db: AsyncSession, user_id: int) -> None:
    """Remove a person's MA token: on disconnect and on account deletion."""
    await credential_store.delete_credential(db, user_credential(user_id))


async def forget_legacy_token(db: AsyncSession) -> None:
    """Delete the old household-wide token, if one is still on file."""
    await credential_store.delete_credential(db, LEGACY_CREDENTIAL)


async def _address(db: AsyncSession) -> tuple[bool, str]:
    enabled = str(await _setting(db, SETTING_ENABLED) or "").lower() == "true"
    url = (await _setting(db, SETTING_URL) or "").strip()
    return enabled, url


async def is_available(db: AsyncSession) -> bool:
    """The admin enabled the feature and saved an address. No network call."""
    enabled, url = await _address(db)
    return bool(enabled and url)


async def is_configured(db: AsyncSession, user) -> bool:
    """Available, switched on by this person, with their token on file. No
    network call."""
    return bool(
        await is_available(db) and getattr(user, "speakers_enabled", False)
        and await has_token(db, user.id)
    )


async def load_address(db: AsyncSession) -> str:
    """The admin's MA URL, checked, or `NotConfigured` / `speaker_url_rejected`.

    The URL is admin-supplied and is expected to be a private LAN address, so
    the SSRF guard runs with `allow_private=True` -- the same admin-gated
    decision as the Audiobookshelf and Jetson URLs (services/url_safety.py).
    Loopback, link-local and cloud-metadata addresses stay refused.
    """
    enabled, url = await _address(db)
    if not (enabled and url):
        raise NotConfigured()
    try:
        url = validate_url(url)
        await assert_safe_url_async(url, allow_private=True)
    except (ValueError, UnsafeUrlError) as e:
        # UnsafeUrlError is a ValueError too; both mean the same to a caller.
        logger.warning("Music Assistant URL refused: %s", e)
        raise MusicAssistantError(str(e), code="speaker_url_rejected", status=409)
    return url


async def load_connection(db: AsyncSession, user) -> Connection:
    """The admin's URL with *this user's* token.

    In order: `NotConfigured` (admin has not enabled it or saved an address),
    `Disabled` (this person switched it off), `NotConnected` (no token of
    theirs on file), then the URL check of `load_address`.
    """
    if not await is_available(db):
        raise NotConfigured()
    if not getattr(user, "speakers_enabled", False):
        raise Disabled()
    token = await credential_store.get_credential(db, user_credential(user.id))
    if not token:
        raise NotConnected()
    return Connection(url=await load_address(db), token=token)


def unreachable_message(e: "Unreachable", url: str) -> str:
    """Words for an `Unreachable`: what someone can act on, not httpx's class."""
    if e.status == 504:
        return ("Could not reach Music Assistant: it did not answer in time. Check the address, "
                "and that a firewall lets the Tandem server reach it.")
    if (url or "").lower().startswith("https://"):
        # Music Assistant's own port speaks plain HTTP, and https:// against
        # it dies in the TLS handshake exactly as a closed port would.
        return ("Could not reach Music Assistant over https. Its own port (8095) is plain HTTP: "
                "try the same address starting with http://, unless it sits behind an HTTPS proxy.")
    return ("Could not reach Music Assistant: the connection failed. Check the address and "
            "port, and that a firewall lets the Tandem server reach it.")


# ---------------------------------------------------------------------------
# Transport
# ---------------------------------------------------------------------------

def _client() -> httpx.AsyncClient:
    # Redirects are never followed: a 3xx from MA is an error, not a hop to a
    # host nobody validated.
    return httpx.AsyncClient(timeout=TIMEOUT, follow_redirects=False, transport=_TRANSPORT)


def _decode(resp: httpx.Response) -> Any:
    if resp.status_code in (401, 403):
        raise AuthRefused(f"Music Assistant refused the token (HTTP {resp.status_code})")
    if resp.status_code >= 300:
        detail = ""
        try:
            body = resp.json()
            if isinstance(body, dict):
                detail = str(body.get("details") or body.get("error") or "")[:200]
        except ValueError:
            pass
        logger.warning("Music Assistant answered HTTP %s %s", resp.status_code, detail)
        raise MusicAssistantError(f"Music Assistant answered HTTP {resp.status_code}")
    if not resp.content:
        return None
    try:
        return resp.json()
    except ValueError:
        raise MusicAssistantError("Music Assistant answered with something that is not JSON")


async def _send(method: str, url: str, **kwargs) -> Any:
    try:
        async with _client() as client:
            resp = await client.request(method, url, **kwargs)
    except httpx.TimeoutException as e:
        raise Unreachable(f"Music Assistant did not answer in time: {e.__class__.__name__}", status=504)
    except httpx.HTTPError as e:
        raise Unreachable(f"Could not reach Music Assistant: {e.__class__.__name__}")
    return _decode(resp)


async def server_info(url: str) -> dict:
    """`GET /info` -- needs no token."""
    info = await _send("GET", f"{url.rstrip('/')}/info")
    if not isinstance(info, dict):
        raise MusicAssistantError("Music Assistant /info did not return an object")
    return info


async def command(conn: Connection, name: str, args: Optional[dict] = None) -> Any:
    """One MA command: `POST /api` with `{"command", "args"}`; returns its result."""
    return await _send(
        "POST", f"{conn.url}/api",
        json={"command": name, "args": args or {}},
        headers={"Authorization": f"Bearer {conn.token}"},
    )


# --- commands ---------------------------------------------------------------
# The only place MA command names and argument shapes are written down.

async def get_players(conn: Connection) -> Any:
    return await command(conn, "players/all")


async def get_providers(conn: Connection) -> Any:
    return await command(conn, "providers")


async def get_active_queue(conn: Connection, player_id: str) -> Any:
    return await command(conn, "player_queues/get_active_queue", {"player_id": player_id})


async def play_media(conn: Connection, queue_id: str, uri: str) -> Any:
    return await command(conn, "player_queues/play_media",
                         {"queue_id": queue_id, "media": [uri], "option": "replace"})


async def queue_pause(conn: Connection, queue_id: str) -> Any:
    return await command(conn, "player_queues/pause", {"queue_id": queue_id})


async def queue_resume(conn: Connection, queue_id: str) -> Any:
    return await command(conn, "player_queues/play", {"queue_id": queue_id})


async def queue_stop(conn: Connection, queue_id: str) -> Any:
    return await command(conn, "player_queues/stop", {"queue_id": queue_id})


async def queue_seek(conn: Connection, queue_id: str, position_s: float) -> Any:
    # MA takes whole seconds into the current item.
    return await command(conn, "player_queues/seek", {"queue_id": queue_id, "position": int(position_s)})


async def set_volume(conn: Connection, player_id: str, volume: int) -> Any:
    return await command(conn, "players/cmd/volume_set", {"player_id": player_id, "volume_level": int(volume)})


def build_uri(instance_id: str, audiobook_id: int) -> str:
    """The media URI MA plays a Tandem audiobook from."""
    return f"{instance_id}://audiobook/{audiobook_id}"


# ---------------------------------------------------------------------------
# Pure helpers over MA's JSON
# ---------------------------------------------------------------------------

def _enum_str(value: Any) -> Optional[str]:
    """MA serialises enums as strings; tolerate an object carrying `value`."""
    if isinstance(value, dict):
        value = value.get("value")
    return value if isinstance(value, str) and value else None


def _number(value: Any) -> Optional[float]:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def parse_player(raw: Any) -> Optional[dict]:
    """One MA player as the picker shows it, or None for a row with no id."""
    if not isinstance(raw, dict):
        return None
    player_id = raw.get("player_id")
    if not isinstance(player_id, str) or not player_id:
        return None
    volume = _number(raw.get("volume_level"))
    synced_to = raw.get("synced_to")
    return {
        "id": player_id,
        "name": raw.get("display_name") or raw.get("name") or player_id,
        "available": raw.get("available") is True,
        "state": _enum_str(raw.get("playback_state")) or _enum_str(raw.get("state")) or "idle",
        "volume": None if volume is None else int(round(volume)),
        "kind": _enum_str(raw.get("type")) or "player",
        "synced_to": synced_to if isinstance(synced_to, str) and synced_to else None,
    }


def visible_players(raws: Any) -> list[dict]:
    """The speakers worth offering, sorted by name.

    A player synced to another (`synced_to` set) is a member of a group that is
    listed itself, so it is hidden and the group shows once. Players MA itself
    hides or has disabled are hidden too.
    """
    if not isinstance(raws, list):
        return []
    out = []
    for raw in raws:
        player = parse_player(raw)
        if player is None or player["synced_to"]:
            continue
        if raw.get("enabled") is False or raw.get("hidden") is True:
            continue
        player.pop("synced_to")
        out.append(player)
    return sorted(out, key=lambda p: str(p["name"]).casefold())


def parse_queue(raw: Any) -> Optional[dict]:
    """A player queue: what it plays and where it is."""
    if not isinstance(raw, dict):
        return None
    item = raw.get("current_item")
    item = item if isinstance(item, dict) else {}
    media = item.get("media_item")
    media = media if isinstance(media, dict) else {}
    uri = media.get("uri") or item.get("uri")
    return {
        "current_refs": _provider_refs(item, media),
        "queue_id": raw.get("queue_id") if isinstance(raw.get("queue_id"), str) else None,
        "state": _enum_str(raw.get("state")) or "idle",
        "elapsed_s": _number(raw.get("elapsed_time")),
        "elapsed_updated_at": _number(raw.get("elapsed_time_last_updated")),
        "current_uri": uri if isinstance(uri, str) else None,
        "current_name": item.get("name") or media.get("name") or None,
        "current_duration_s": _number(item.get("duration")),
    }


def _provider_refs(item: dict, media: dict) -> list[tuple[str, str]]:
    """`(provider instance_id, provider item id)` pairs for a queue item.

    The item's own `uri` is not enough. The Tandem provider syncs its books
    into MA's library, and MA hands a library item back for a provider URI, so
    a book started as `<instance>://audiobook/7` is reported with the uri
    `library://audiobook/<MA's own row id>`. Where it really came from is in
    the item's `provider_mappings` and, once the stream is open, in
    `streamdetails`. Only audiobooks are reported.
    """
    refs: list[tuple[str, str]] = []
    media_type = _enum_str(media.get("media_type")) or _enum_str(item.get("media_type"))
    if media_type not in (None, "audiobook"):
        return refs
    mappings = media.get("provider_mappings")
    for m in mappings if isinstance(mappings, list) else []:
        if isinstance(m, dict):
            refs.append((m.get("provider_instance"), m.get("item_id")))
    details = item.get("streamdetails")
    if isinstance(details, dict):
        details_type = _enum_str(details.get("media_type"))
        if details_type in (None, "audiobook"):
            refs.append((details.get("provider"), details.get("item_id")))
    return [
        (inst, str(item_id)) for inst, item_id in refs
        if isinstance(inst, str) and inst and isinstance(item_id, (str, int))
        and not isinstance(item_id, bool)
    ]


def tandem_audiobook_id(queue: Optional[dict], instance_id: Optional[str]) -> Optional[int]:
    """The Tandem audiobook the queue is playing through *this* instance, or None.

    Something played through another person's Tandem instance is not ours: its
    position writes go to their account.
    """
    if not queue or not instance_id:
        return None
    uri = queue.get("current_uri")
    if isinstance(uri, str) and "://" in uri:
        scheme, _, path = uri.partition("://")
        kind, _, item_id = path.partition("/")
        if scheme == instance_id and kind == "audiobook" and item_id.isdigit():
            return int(item_id)
    # A book in MA's library is reported as `library://...`: see _provider_refs.
    for inst, item_id in queue.get("current_refs") or []:
        if inst == instance_id and item_id.isdigit():
            return int(item_id)
    return None


# The provider's display name links it to an account: `Tandem` (any case),
# a separator, then the username -- `Tandem alice`, `Tandem [alice]`,
# `Tandem (alice)`, `Tandem - alice`, `Tandem: alice`.
_PREFIX = re.compile(r"^\s*tandem(?=[\s\[(:-]|$)", re.IGNORECASE)
_BRACKETS = (("[", "]"), ("(", ")"))
_DEFAULT_NAME = "tandem"


def _name_remainder(name: Any) -> Optional[str]:
    """What follows `Tandem` and its separator, case-folded; "" for the bare
    default name; None for a name that does not start with the word Tandem.

    One reading per name, so one name can never link two accounts: a single
    leading `-` or `:` is the separator, then one pair of brackets or
    parentheses around the whole rest is unwrapped. Anything inside -- a dot,
    a dash, a space -- belongs to the username, which is free text.
    """
    if not isinstance(name, str):
        return None
    m = _PREFIX.match(name)
    if not m:
        return None
    rest = name[m.end():].strip()
    if rest[:1] in ("-", ":"):
        rest = rest[1:].strip()
    for left, right in _BRACKETS:
        if rest.startswith(left) and rest.endswith(right):
            rest = rest[1:-1].strip()
            break
    return rest.casefold()


def name_postfix(name: Any) -> Optional[str]:
    """The username a provider name like `Tandem alice` spells, case-folded,
    or None when it spells none (`Tandem`, a custom label, not a string)."""
    return _name_remainder(name) or None


def names_someone(name: Any) -> bool:
    """Whether a provider name is anything but MA's default `Tandem`.

    Any other name is a claim about whose instance it is -- `Tandem bob`, but
    also `Tandem kitchen` or `Audiobooks` -- and the evidence rule never
    overrides that claim: a custom label disables the evidence fallback.
    """
    if not isinstance(name, str) or not name.strip():
        return False
    return _name_remainder(name) != ""


def resolve_instance(providers: Any, username: str, evidence: Iterable[str]) -> str:
    """Which Tandem provider instance in MA belongs to `username`.

    An instance holds ONE Tandem account's API key and writes positions to that
    account, so playing user B's request through user A's instance would move
    A's bookmark. This refuses rather than guesses:

    1. an instance named `Tandem <username>` (`name_postfix`: brackets,
       parentheses, a dash or a colon allowed; case-insensitive; the whole
       remainder, never a prefix or substring);
    2. else an instance Tandem already holds writes from as this user
       (`evidence`: instance ids from `linked_instance_ids`) -- but only one
       still carrying the default name `Tandem` (`names_someone`): any other
       name might name somebody else;
    3. else `AccountNotLinked`.

    No Tandem instance at all is `ProviderMissing`; a matching instance that MA
    reports unavailable is `ProviderUnavailable`.
    """
    rows = providers if isinstance(providers, list) else []
    tandem = [
        p for p in rows
        if isinstance(p, dict) and p.get("domain") == PROVIDER_DOMAIN
        and isinstance(p.get("instance_id"), str) and p.get("instance_id")
    ]
    if not tandem:
        raise ProviderMissing()

    me = (username or "").casefold()
    evidence = set(evidence)
    by_name = [p for p in tandem if name_postfix(p.get("name")) == me]
    by_evidence = [
        p for p in tandem
        if p["instance_id"] in evidence and not names_someone(p.get("name"))
    ]
    for matches in (by_name, by_evidence):
        if not matches:
            continue
        for p in matches:
            if p.get("available", True) is not False:
                return p["instance_id"]
        raise ProviderUnavailable()
    raise AccountNotLinked()


# ---------------------------------------------------------------------------
# Evidence: which MA instances already write as a user
# ---------------------------------------------------------------------------

async def linked_instance_ids(db: AsyncSession, user_id: int) -> set[str]:
    """Provider instance ids with position writes on this user's records.

    Read from the id each of the user's live API keys was last used under,
    which outlives other devices' writes, and from the device ids the position
    tables keep: the canonical record's last writer, its history rows and the
    progress projection. A device id is
    client-supplied, so an instance that appears under more than one account is
    evidence for none of them.
    """
    like = DEVICE_ID_PREFIX + "%"
    queries = [
        select(Bookmark.user_id, Bookmark.device_id).where(Bookmark.device_id.like(like)),
        select(Bookmark.user_id, BookmarkLog.device_id)
        .join(Bookmark, Bookmark.id == BookmarkLog.bookmark_id)
        .where(BookmarkLog.device_id.like(like)),
        select(UserProgress.user_id, UserProgress.device_id).where(UserProgress.device_id.like(like)),
        # The durable one: the id a live key's own writes named (see
        # `ApiKey.client_id`). The rows above only remember the last writer.
        select(ApiKey.user_id, ApiKey.client_id)
        .where(ApiKey.client_id.like(like), ApiKey.revoked_at.is_(None)),
    ]
    owners: dict[str, set[int]] = {}
    for q in queries:
        for uid, device_id in (await db.execute(q.distinct())).all():
            instance = device_id[len(DEVICE_ID_PREFIX):]
            if instance:
                owners.setdefault(instance, set()).add(uid)
    return {inst for inst, uids in owners.items() if uids == {user_id}}

