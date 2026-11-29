"""
"Play on speaker": the web player hands an audiobook to a Music Assistant
speaker, through Tandem's server.

The browser never talks to Music Assistant (MA): MA is plain HTTP on the LAN,
the web app is HTTPS, and MA's token stays here.

**Per person.** The admin sets only whether the feature exists and MA's
address (System page). Each person switches it on for themselves
(`User.speakers_enabled`, off by default) and connects their *own* MA
long-lived token (`/connection` below); every route here calls MA with the
requesting person's token and the admin's URL. No route here takes an address:
the URL is fetched with `allow_private=True`, which is sound only while an
admin chose it. Every MA call goes through
`services/music_assistant.py`, and every MA failure leaves this router as a
stable `detail` code with a 4xx/502/504 -- never a 500.

**This router writes no positions.** Once a speaker is playing, the Tandem
provider inside MA is the writer, every 30 s and on pause/stop, under its own
device id `music-assistant:<instance_id>`. A write from here would be a second
writer racing it. The web player suppresses its own writes while a speaker
plays for the same reason (docs/position-sync-contract.md, "Playing on a
speaker").

Access: a signed-in user, not the demo account (a public demo visitor must not
drive real speakers), and not an API key -- none of these routes is on
`auth.API_KEY_ALLOWED_ROUTES`, deliberately.

Which MA provider instance plays the book is resolved per user and refused
rather than guessed (`music_assistant.resolve_instance`): an instance holds
one Tandem account's key, and playing through someone else's would move their
bookmark.
"""

import logging
from typing import List, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from database import get_db
from models.book import AudioBook
from models.user import User
from routers.auth import refuse_demo
from schemas import StrictResponse
from services import music_assistant as ma

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/speakers", tags=["speakers"])


# ---------------------------------------------------------------------------
# Shapes
# ---------------------------------------------------------------------------

class SpeakerPlayer(StrictResponse):
    id: str
    name: str
    available: bool
    state: str
    volume: Optional[int] = None
    kind: str


class SpeakerList(StrictResponse):
    configured: bool
    players: List[SpeakerPlayer]


class SpeakerState(StrictResponse):
    """What a speaker is doing. `audiobook_id` is set only when it is playing a
    Tandem audiobook through *this user's* provider instance; otherwise it,
    the position and the title are null, so nothing about someone else's
    listening is disclosed."""

    state: str
    position_s: Optional[float] = None
    # Unix seconds at which MA sampled `position_s`; the web interpolates from it.
    position_updated_at: Optional[float] = None
    duration_s: Optional[float] = None
    audiobook_id: Optional[int] = None
    title: Optional[str] = None
    volume: Optional[int] = None


class ConnectionStatus(StrictResponse):
    """This person's side of Play on speaker. Never the token itself."""

    # The admin enabled it and saved an address.
    available: bool
    # This person switched it on for their account.
    enabled: bool
    # This person has a token of their own on file.
    connected: bool


class ConnectionResult(ConnectionStatus):
    """What connecting a token found, from MA with that token."""

    server_version: Optional[str] = None
    player_count: int
    # Tandem provider instances visible to this token.
    tandem_provider_count: int
    # Whether one of them could be tied to this person (`resolve_instance`);
    # when not, `link_code` is the stable code play would refuse with.
    linked: bool
    link_code: Optional[str] = None


# A long-lived MA token is a JWT of a few hundred characters; this is generous.
_TOKEN_MAX = 4096


class ConnectRequest(BaseModel):
    # `extra="forbid"`: a `url` (or anything else) is refused, not ignored, so
    # there is visibly no way for a non-admin to name an address.
    model_config = ConfigDict(extra="forbid")

    token: str = Field(min_length=1, max_length=_TOKEN_MAX)

    @model_validator(mode="after")
    def _not_blank(self):
        self.token = self.token.strip()
        if not self.token:
            raise ValueError("token must not be blank")
        return self


class EnableRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool


class PlayRequest(BaseModel):
    audiobook_id: int


class CommandRequest(BaseModel):
    action: Literal["pause", "resume", "stop", "seek", "volume"]
    position_s: Optional[float] = Field(default=None, ge=0)
    volume: Optional[int] = Field(default=None, ge=0, le=100)

    @model_validator(mode="after")
    def _needs_its_argument(self):
        if self.action == "seek" and self.position_s is None:
            raise ValueError("seek needs position_s")
        if self.action == "volume" and self.volume is None:
            raise ValueError("volume needs volume")
        return self


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _http(e: ma.MusicAssistantError) -> HTTPException:
    if e.status >= 500:
        logger.warning("Music Assistant call failed (%s): %s", e.code, e)
    return HTTPException(status_code=e.status, detail=e.code)


async def _find_player(conn: ma.Connection, player_id: str) -> dict:
    raws = await ma.get_players(conn)
    for raw in raws if isinstance(raws, list) else []:
        player = ma.parse_player(raw)
        if player and player["id"] == player_id:
            return player
    raise HTTPException(status_code=404, detail="speaker_not_found")


async def _resolve(db: AsyncSession, conn: ma.Connection, user: User) -> str:
    """This user's Tandem provider instance in MA, or a typed refusal."""
    providers = await ma.get_providers(conn)
    evidence = await ma.linked_instance_ids(db, user.id)
    return ma.resolve_instance(providers, user.username, evidence)


async def _resolve_or_none(db: AsyncSession, conn: ma.Connection, user: User) -> Optional[str]:
    try:
        return await _resolve(db, conn, user)
    except (ma.ProviderMissing, ma.ProviderUnavailable, ma.AccountNotLinked):
        return None


async def _queue(conn: ma.Connection, player_id: str) -> Optional[dict]:
    return ma.parse_queue(await ma.get_active_queue(conn, player_id))


def _state(player: dict, queue: Optional[dict], instance_id: Optional[str]) -> dict:
    audiobook_id = ma.tandem_audiobook_id(queue, instance_id)
    ours = audiobook_id is not None
    state = (queue or {}).get("state") or player["state"]
    return {
        "state": state,
        "position_s": queue["elapsed_s"] if ours else None,
        "position_updated_at": queue["elapsed_updated_at"] if ours else None,
        "duration_s": queue["current_duration_s"] if ours else None,
        "audiobook_id": audiobook_id,
        "title": queue["current_name"] if ours else None,
        "volume": player["volume"],
    }


async def _status(db: AsyncSession, user: User) -> dict:
    return {
        "available": await ma.is_available(db),
        "enabled": bool(user.speakers_enabled),
        "connected": await ma.has_token(db, user.id),
    }


# ---------------------------------------------------------------------------
# This person's connection
# ---------------------------------------------------------------------------

@router.get("/connection", response_model=ConnectionStatus)
async def get_connection(
    db: AsyncSession = Depends(get_db, scope="function"),
    user: User = Depends(refuse_demo),
):
    """Whether Play on speaker is available, switched on and connected for the
    caller. Reads the database only; never contacts MA, so the player can ask
    on every open."""
    return await _status(db, user)


async def _check(db: AsyncSession, user: User, conn: ma.Connection) -> dict:
    """Ask MA, with `conn`'s token, what it can see: the `ConnectionResult`
    fields beyond the status. Stores nothing.

    A refused token or an unreachable/misbehaving MA is a 400 with a reason a
    person can act on, not a stable code: it answers someone looking at the
    Account page, not the player.
    """
    try:
        info = await ma.server_info(conn.url)
        players = await ma.get_players(conn)
        providers = await ma.get_providers(conn)
    except ma.AuthRefused:
        raise HTTPException(status_code=400, detail="Music Assistant refused the token. Create a long-lived "
                                                    "token in your Music Assistant profile and paste it here.")
    except ma.Unreachable as e:
        raise HTTPException(status_code=400, detail=ma.unreachable_message(e, conn.url))
    except ma.MusicAssistantError as e:
        raise HTTPException(status_code=400, detail=str(e))

    link_code = None
    try:
        ma.resolve_instance(providers, user.username, await ma.linked_instance_ids(db, user.id))
    except (ma.ProviderMissing, ma.ProviderUnavailable, ma.AccountNotLinked) as e:
        link_code = e.code

    version = info.get("server_version")
    tandem = [p for p in (providers if isinstance(providers, list) else [])
              if isinstance(p, dict) and p.get("domain") == ma.PROVIDER_DOMAIN]
    return {
        "server_version": version if isinstance(version, str) else None,
        "player_count": len(players) if isinstance(players, list) else 0,
        "tandem_provider_count": len(tandem),
        "linked": link_code is None,
        "link_code": link_code,
    }


@router.put("/connection", response_model=ConnectionResult)
async def connect_token(
    body: ConnectRequest,
    db: AsyncSession = Depends(get_db, scope="function"),
    user: User = Depends(refuse_demo),
):
    """Check the caller's own MA token against the admin's address, then store
    it encrypted. Refused (400, a readable reason) means nothing was stored and
    any token already on file is kept. Does not switch the feature on.
    """
    try:
        url = await ma.load_address(db)
    except ma.MusicAssistantError as e:
        raise _http(e)
    found = await _check(db, user, ma.Connection(url=url, token=body.token))
    await ma.save_token(db, user.id, body.token)
    return {**await _status(db, user), "connected": True, **found}


@router.post("/connection/check", response_model=ConnectionResult)
async def check_connection(
    db: AsyncSession = Depends(get_db, scope="function"),
    user: User = Depends(refuse_demo),
):
    """The `PUT` check again, with the token the caller already has on file:
    "Check connection" without pasting the token. Stores nothing.

    409 `speakers_not_configured` / `speaker_disabled` / `speaker_not_connected`
    / `speaker_url_rejected` as `load_connection` gives them; a refused token or
    an unreachable MA is a 400 with the same reasons as `PUT` (the token stays
    on file either way).
    """
    try:
        conn = await ma.load_connection(db, user)
    except ma.MusicAssistantError as e:
        raise _http(e)
    return {**await _status(db, user), **await _check(db, user, conn)}


@router.patch("/connection", response_model=ConnectionStatus)
async def set_enabled(
    body: EnableRequest,
    db: AsyncSession = Depends(get_db, scope="function"),
    user: User = Depends(refuse_demo),
):
    """Switch Play on speaker on or off for the caller. Off keeps the stored
    token, so switching back on is one step; on needs no token yet."""
    user.speakers_enabled = body.enabled
    await db.flush()
    return await _status(db, user)


@router.delete("/connection", response_model=ConnectionStatus)
async def disconnect(
    db: AsyncSession = Depends(get_db, scope="function"),
    user: User = Depends(refuse_demo),
):
    """Remove the caller's MA token. Idempotent; leaves the switch alone."""
    await ma.forget_token(db, user.id)
    await db.flush()
    return await _status(db, user)


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------

@router.get("", response_model=SpeakerList)
async def list_speakers(
    db: AsyncSession = Depends(get_db, scope="function"),
    user: User = Depends(refuse_demo),
):
    """The speakers MA offers this person. Not configured by the admin, switched
    off, or no token of theirs is a 200 with `configured: false` and no MA
    call, so the web can hide the picker without treating it as an error."""
    if not await ma.is_configured(db, user):
        return {"configured": False, "players": []}
    try:
        conn = await ma.load_connection(db, user)
        players = ma.visible_players(await ma.get_players(conn))
    except ma.MusicAssistantError as e:
        raise _http(e)
    return {"configured": True, "players": players}


@router.post("/{player_id}/play", response_model=SpeakerState)
async def play_on_speaker(
    player_id: str,
    body: PlayRequest,
    db: AsyncSession = Depends(get_db, scope="function"),
    user: User = Depends(refuse_demo),
):
    """Start this audiobook on the speaker, replacing whatever it plays.

    MA asks the Tandem provider for the resume point itself, so playback starts
    at the server's saved position: the web flushes its own position before
    calling this.
    """
    # The same visibility rule as GET /api/library/audiobooks/{id}: any
    # signed-in user may open any audiobook in the library.
    found = (await db.execute(
        select(AudioBook.id).where(AudioBook.id == body.audiobook_id)
    )).scalar_one_or_none()
    if found is None:
        raise HTTPException(status_code=404, detail="Audiobook not found")

    try:
        conn = await ma.load_connection(db, user)
        instance_id = await _resolve(db, conn, user)
        player = await _find_player(conn, player_id)
        if not player["available"]:
            raise HTTPException(status_code=409, detail="speaker_unavailable")
        queue = await _queue(conn, player_id)
        # A plain player's queue id is its player id; a group's may differ.
        queue_id = (queue or {}).get("queue_id") or player_id
        await ma.play_media(conn, queue_id, ma.build_uri(instance_id, body.audiobook_id))
        return _state(player, await _queue(conn, player_id), instance_id)
    except ma.MusicAssistantError as e:
        raise _http(e)


@router.get("/{player_id}/state", response_model=SpeakerState)
async def speaker_state(
    player_id: str,
    db: AsyncSession = Depends(get_db, scope="function"),
    user: User = Depends(refuse_demo),
):
    """What the speaker is playing and where. Polled by the web player every
    few seconds while a speaker has the book."""
    try:
        conn = await ma.load_connection(db, user)
        player = await _find_player(conn, player_id)
        instance_id = await _resolve_or_none(db, conn, user)
        return _state(player, await _queue(conn, player_id), instance_id)
    except ma.MusicAssistantError as e:
        raise _http(e)


@router.post("/{player_id}/command", response_model=SpeakerState)
async def speaker_command(
    player_id: str,
    body: CommandRequest,
    db: AsyncSession = Depends(get_db, scope="function"),
    user: User = Depends(refuse_demo),
):
    """Transport for a speaker playing this user's book.

    Refused (`speaker_not_playing_yours`) when the speaker is playing anything
    else: a person's MA token typically reaches every speaker in the house,
    and a Tandem account may drive only its own hand-off.
    """
    try:
        conn = await ma.load_connection(db, user)
        player = await _find_player(conn, player_id)
        instance_id = await _resolve_or_none(db, conn, user)
        queue = await _queue(conn, player_id)
        if ma.tandem_audiobook_id(queue, instance_id) is None:
            raise HTTPException(status_code=409, detail="speaker_not_playing_yours")
        queue_id = queue.get("queue_id") or player_id

        if body.action == "pause":
            await ma.queue_pause(conn, queue_id)
        elif body.action == "resume":
            await ma.queue_resume(conn, queue_id)
        elif body.action == "stop":
            await ma.queue_stop(conn, queue_id)
        elif body.action == "seek":
            await ma.queue_seek(conn, queue_id, body.position_s)
        else:
            await ma.set_volume(conn, player_id, body.volume)

        return _state(player, await _queue(conn, player_id), instance_id)
    except ma.MusicAssistantError as e:
        raise _http(e)
