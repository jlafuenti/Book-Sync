"""
`/api/speakers` -- "Play on speaker" through Music Assistant.

Tandem's server tells Music Assistant (MA) to play an audiobook on a speaker
the user picked. MA is faked with `httpx.MockTransport` behind
`services.music_assistant._TRANSPORT`; nothing touches the network.

What is pinned here:

* every route needs a signed-in user, refuses the demo account, and refuses an
  API key (`api_key_scope`) -- a speaker is not a headless client's business;
* not configured is a cheap 200 on the list and a stable 409 elsewhere;
* each MA failure maps to a stable `detail` code and a 502/504, never a 500;
* the provider instance is resolved per user and the server refuses rather
  than guess (`speaker_account_not_linked`, `speaker_provider_missing`);
* the server never writes a position for speaker playback.
"""

import json
from datetime import datetime, timezone

import httpx
import pytest
from cryptography.fernet import Fernet
from sqlalchemy import func, select

from config import settings as app_settings
from database import async_session
from models.bookmark import Bookmark
from models.settings import SystemSetting
from routers import auth, speakers
from services import credentials
from services import music_assistant as ma
from tests.factories import make_audiobook

MA_URL = "http://ma.example.com:8095"


class FakeMA:
    """A tiny Music Assistant: players, providers, queues, and a command log."""

    def __init__(self):
        self.players = [
            {"player_id": "kitchen", "name": "Kitchen", "available": True, "type": "player",
             "playback_state": "idle", "volume_level": 30},
            {"player_id": "group1", "name": "Downstairs", "available": True, "type": "group",
             "playback_state": "idle", "volume_level": None},
            {"player_id": "lounge", "name": "Lounge", "available": True, "type": "player",
             "synced_to": "group1"},
            {"player_id": "attic", "name": "Attic", "available": False, "type": "player"},
        ]
        self.providers = [
            {"domain": "tandem", "instance_id": "t-alice", "name": "Tandem [alice]", "available": True},
            {"domain": "tandem", "instance_id": "t-bob", "name": "Tandem [bob]", "available": True},
        ]
        self.queues = {}
        self.commands = []
        self.fail = None  # a callable(request) -> Response, or an exception to raise

    def queue_for(self, player_id, uri=None, state="playing", elapsed=125.0, name="Bartleby"):
        self.queues[player_id] = {
            "queue_id": player_id, "display_name": player_id, "available": True, "state": state,
            "elapsed_time": elapsed, "elapsed_time_last_updated": 1_700_000_000.0,
            "current_item": None if uri is None else {
                "name": name, "duration": 3600, "media_item": {"uri": uri, "name": name},
            },
        }

    def __call__(self, request):
        if self.fail is not None:
            if isinstance(self.fail, Exception):
                raise self.fail
            return self.fail(request)
        if request.url.path == "/info":
            return httpx.Response(200, json={"server_version": "2.10.0", "schema_version": 28})
        assert request.headers["Authorization"] == "Bearer ma-token"
        body = json.loads(request.content)
        cmd, args = body["command"], body["args"]
        self.commands.append((cmd, args))
        if cmd == "players/all":
            return httpx.Response(200, json=self.players)
        if cmd == "providers":
            return httpx.Response(200, json=self.providers)
        if cmd == "player_queues/get_active_queue":
            q = self.queues.get(args["player_id"])
            if q is None:
                q = {"queue_id": args["player_id"], "state": "idle", "current_item": None}
            return httpx.Response(200, json=q)
        if cmd == "player_queues/play_media":
            instance = args["media"][0].split("://")[0]
            self.queue_for(args["queue_id"], args["media"][0], elapsed=0.0)
            assert instance
            return httpx.Response(200, json=None)
        if cmd in ("player_queues/pause", "player_queues/play", "player_queues/stop",
                   "player_queues/seek", "players/cmd/volume_set"):
            return httpx.Response(200, json=None)
        return httpx.Response(400, json={"details": f"unknown command {cmd}"})

    def sent(self, name):
        return [args for cmd, args in self.commands if cmd == name]


@pytest.fixture
def fake_ma(monkeypatch):
    fake = FakeMA()
    monkeypatch.setattr(ma, "_TRANSPORT", httpx.MockTransport(fake))
    return fake


@pytest.fixture
def enc_key(monkeypatch):
    monkeypatch.setattr(app_settings, "credential_enc_keys", Fernet.generate_key().decode())


@pytest.fixture
async def configured(enc_key):
    async with async_session() as s:
        s.add(SystemSetting(key="music_assistant_enabled", value="True"))
        s.add(SystemSetting(key="music_assistant_url", value=MA_URL))
        await credentials.set_credential(s, ma.CREDENTIAL, "ma-token")
        await s.commit()


@pytest.fixture
async def alice(make_user):
    return await make_user(username="alice")


@pytest.fixture
async def book(db):
    return await make_audiobook(db, title="Bartleby")


def _client(make_client):
    return make_client(speakers.router)


# ---------------------------------------------------------------------------
# Listing
# ---------------------------------------------------------------------------

async def test_list_when_not_configured_is_a_cheap_200(make_client, alice, auth_header, fake_ma):
    async with _client(make_client) as c:
        r = await c.get("/api/speakers", headers=auth_header(alice))
    assert r.status_code == 200
    assert r.json() == {"configured": False, "players": []}
    assert fake_ma.commands == []


async def test_list_hides_synced_children(make_client, alice, auth_header, fake_ma, configured):
    async with _client(make_client) as c:
        r = await c.get("/api/speakers", headers=auth_header(alice))
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["configured"] is True
    assert body["players"] == [
        {"id": "attic", "name": "Attic", "available": False, "state": "idle", "volume": None, "kind": "player"},
        {"id": "group1", "name": "Downstairs", "available": True, "state": "idle", "volume": None, "kind": "group"},
        {"id": "kitchen", "name": "Kitchen", "available": True, "state": "idle", "volume": 30, "kind": "player"},
    ]


async def test_signed_out_is_401(make_client, fake_ma):
    async with _client(make_client) as c:
        r = await c.get("/api/speakers")
    assert r.status_code == 401


async def test_demo_account_is_refused(make_client, make_user, auth_header, fake_ma, configured, book):
    demo = await make_user(username="demo", role="demo")
    async with _client(make_client) as c:
        for method, path, body in (
            ("GET", "/api/speakers", None),
            ("POST", "/api/speakers/kitchen/play", {"audiobook_id": book.id}),
            ("GET", "/api/speakers/kitchen/state", None),
            ("POST", "/api/speakers/kitchen/command", {"action": "pause"}),
        ):
            r = await c.request(method, path, json=body, headers=auth_header(demo))
            assert r.status_code == 403, path
            assert r.json()["detail"] == auth.DEMO_ACCOUNT_LOCKED
    assert fake_ma.commands == []


async def test_an_api_key_is_refused(make_client, alice, fake_ma, configured, book):
    """Not on API_KEY_ALLOWED_ROUTES, on purpose: the MA provider has no business
    driving speakers through Tandem, and neither has any other key holder."""
    from models.api_key import ApiKey

    key = auth.generate_api_key()
    async with async_session() as s:
        s.add(ApiKey(user_id=alice.id, name="k", key_prefix=key[:12],
                     key_hash=auth.hash_api_key(key), token_version=alice.token_version))
        await s.commit()
    headers = {"Authorization": f"Bearer {key}"}
    async with _client(make_client) as c:
        for method, path, body in (
            ("GET", "/api/speakers", None),
            ("POST", "/api/speakers/kitchen/play", {"audiobook_id": book.id}),
            ("GET", "/api/speakers/kitchen/state", None),
            ("POST", "/api/speakers/kitchen/command", {"action": "pause"}),
        ):
            r = await c.request(method, path, json=body, headers=headers)
            assert r.status_code == 403, path
            assert r.json()["detail"] == "api_key_scope"
    assert fake_ma.commands == []
    for route in speakers.router.routes:
        for method in route.methods:
            assert (method, route.path) not in auth.API_KEY_ALLOWED_ROUTES


# ---------------------------------------------------------------------------
# MA failures map to stable codes
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("failure, status, code", [
    (httpx.ConnectError("refused"), 502, "speaker_unreachable"),
    (httpx.ConnectTimeout("slow"), 504, "speaker_unreachable"),
    (lambda r: httpx.Response(401, json={}), 502, "speaker_auth_failed"),
    (lambda r: httpx.Response(500, json={"details": "boom"}), 502, "speaker_error"),
    (lambda r: httpx.Response(200, content=b"<html>"), 502, "speaker_error"),
])
async def test_ma_failures_are_never_a_500(make_client, alice, auth_header, fake_ma, configured, book,
                                           failure, status, code):
    fake_ma.fail = failure
    async with _client(make_client) as c:
        for method, path, body in (
            ("GET", "/api/speakers", None),
            ("POST", "/api/speakers/kitchen/play", {"audiobook_id": book.id}),
            ("GET", "/api/speakers/kitchen/state", None),
            ("POST", "/api/speakers/kitchen/command", {"action": "pause"}),
        ):
            r = await c.request(method, path, json=body, headers=auth_header(alice))
            assert r.status_code == status, (path, r.text)
            assert r.json()["detail"] == code


async def test_not_configured_is_409_elsewhere(make_client, alice, auth_header, fake_ma, book):
    async with _client(make_client) as c:
        for method, path, body in (
            ("POST", "/api/speakers/kitchen/play", {"audiobook_id": book.id}),
            ("GET", "/api/speakers/kitchen/state", None),
            ("POST", "/api/speakers/kitchen/command", {"action": "pause"}),
        ):
            r = await c.request(method, path, json=body, headers=auth_header(alice))
            assert r.status_code == 409, path
            assert r.json()["detail"] == "speakers_not_configured"
    assert fake_ma.commands == []


# ---------------------------------------------------------------------------
# Play
# ---------------------------------------------------------------------------

async def test_play_sends_the_users_instance_uri(make_client, alice, auth_header, fake_ma, configured, book):
    async with _client(make_client) as c:
        r = await c.post("/api/speakers/kitchen/play", json={"audiobook_id": book.id}, headers=auth_header(alice))
    assert r.status_code == 200, r.text
    assert fake_ma.sent("player_queues/play_media") == [
        {"queue_id": "kitchen", "media": [f"t-alice://audiobook/{book.id}"], "option": "replace"},
    ]
    body = r.json()
    assert body["audiobook_id"] == book.id
    assert body["state"] == "playing"
    assert body["title"] == "Bartleby"


async def test_play_uses_the_active_queue_id(make_client, alice, auth_header, fake_ma, configured, book):
    fake_ma.queues["group1"] = {"queue_id": "group1-queue", "state": "idle", "current_item": None}
    async with _client(make_client) as c:
        r = await c.post("/api/speakers/group1/play", json={"audiobook_id": book.id}, headers=auth_header(alice))
    assert r.status_code == 200, r.text
    assert fake_ma.sent("player_queues/play_media")[0]["queue_id"] == "group1-queue"


async def test_play_writes_no_position(make_client, alice, auth_header, fake_ma, configured, book):
    """The MA provider is the writer for speaker playback, under its own
    device id. A server-side write here would be a second, competing one."""
    async with _client(make_client) as c:
        await c.post("/api/speakers/kitchen/play", json={"audiobook_id": book.id}, headers=auth_header(alice))
    async with async_session() as s:
        assert (await s.execute(select(func.count()).select_from(Bookmark))).scalar_one() == 0


async def test_play_unknown_audiobook_is_404_before_any_ma_call(make_client, alice, auth_header, fake_ma, configured):
    async with _client(make_client) as c:
        r = await c.post("/api/speakers/kitchen/play", json={"audiobook_id": 9999}, headers=auth_header(alice))
    assert r.status_code == 404
    assert r.json()["detail"] == "Audiobook not found"
    assert fake_ma.commands == []


async def test_play_validates_the_body(make_client, alice, auth_header, fake_ma, configured):
    async with _client(make_client) as c:
        r = await c.post("/api/speakers/kitchen/play", json={"audiobook_id": "x"}, headers=auth_header(alice))
    assert r.status_code == 422


async def test_play_unknown_speaker(make_client, alice, auth_header, fake_ma, configured, book):
    async with _client(make_client) as c:
        r = await c.post("/api/speakers/nope/play", json={"audiobook_id": book.id}, headers=auth_header(alice))
    assert r.status_code == 404
    assert r.json()["detail"] == "speaker_not_found"
    assert fake_ma.sent("player_queues/play_media") == []


async def test_play_unavailable_speaker(make_client, alice, auth_header, fake_ma, configured, book):
    async with _client(make_client) as c:
        r = await c.post("/api/speakers/attic/play", json={"audiobook_id": book.id}, headers=auth_header(alice))
    assert r.status_code == 409
    assert r.json()["detail"] == "speaker_unavailable"


async def test_play_with_no_tandem_provider(make_client, alice, auth_header, fake_ma, configured, book):
    fake_ma.providers = [{"domain": "spotify", "instance_id": "s1", "name": "Spotify"}]
    async with _client(make_client) as c:
        r = await c.post("/api/speakers/kitchen/play", json={"audiobook_id": book.id}, headers=auth_header(alice))
    assert r.status_code == 409
    assert r.json()["detail"] == "speaker_provider_missing"


async def test_play_refuses_when_the_account_is_not_linked(make_client, make_user, auth_header, fake_ma,
                                                           configured, book):
    carol = await make_user(username="carol")
    async with _client(make_client) as c:
        r = await c.post("/api/speakers/kitchen/play", json={"audiobook_id": book.id}, headers=auth_header(carol))
    assert r.status_code == 409
    assert r.json()["detail"] == "speaker_account_not_linked"
    assert fake_ma.sent("player_queues/play_media") == []


async def test_play_with_the_users_instance_unavailable(make_client, alice, auth_header, fake_ma, configured, book):
    fake_ma.providers[0]["available"] = False
    async with _client(make_client) as c:
        r = await c.post("/api/speakers/kitchen/play", json={"audiobook_id": book.id}, headers=auth_header(alice))
    assert r.status_code == 409
    assert r.json()["detail"] == "speaker_provider_unavailable"


async def test_play_links_by_position_evidence(make_client, make_user, auth_header, fake_ma, configured, book, db):
    """An unnamed instance that already writes positions as this user is theirs."""
    from schemas import PositionScope, PositionUpdate
    from services.position_service import ScopeRef, apply_position

    carol = await make_user(username="carol")
    fake_ma.providers = [{"domain": "tandem", "instance_id": "t-carol", "name": "Tandem", "available": True}]
    await apply_position(db, carol.id, ScopeRef(PositionScope.AUDIOBOOK, audiobook_id=book.id), PositionUpdate(
        audio_position_ms=5000, device_id="music-assistant:t-carol",
        captured_at=datetime.now(timezone.utc).replace(tzinfo=None),
    ))
    async with _client(make_client) as c:
        r = await c.post("/api/speakers/kitchen/play", json={"audiobook_id": book.id}, headers=auth_header(carol))
    assert r.status_code == 200, r.text
    assert fake_ma.sent("player_queues/play_media")[0]["media"] == [f"t-carol://audiobook/{book.id}"]


# ---------------------------------------------------------------------------
# State
# ---------------------------------------------------------------------------

async def test_state_of_our_book(make_client, alice, auth_header, fake_ma, configured, book):
    fake_ma.queue_for("kitchen", f"t-alice://audiobook/{book.id}", state="playing", elapsed=125.5)
    async with _client(make_client) as c:
        r = await c.get("/api/speakers/kitchen/state", headers=auth_header(alice))
    assert r.status_code == 200, r.text
    assert r.json() == {
        "state": "playing", "position_s": 125.5, "position_updated_at": 1_700_000_000.0,
        "duration_s": 3600.0, "audiobook_id": book.id, "title": "Bartleby", "volume": 30,
    }


async def test_state_of_something_else_says_so_and_hides_its_title(make_client, alice, auth_header, fake_ma,
                                                                   configured):
    fake_ma.queue_for("kitchen", "spotify://track/1", name="Some Song")
    async with _client(make_client) as c:
        body = (await c.get("/api/speakers/kitchen/state", headers=auth_header(alice))).json()
    assert body["audiobook_id"] is None
    assert body["title"] is None
    assert body["position_s"] is None


async def test_state_of_another_users_tandem_book_is_not_ours(make_client, alice, auth_header, fake_ma,
                                                              configured, book):
    fake_ma.queue_for("kitchen", f"t-bob://audiobook/{book.id}")
    async with _client(make_client) as c:
        body = (await c.get("/api/speakers/kitchen/state", headers=auth_header(alice))).json()
    assert body["audiobook_id"] is None


async def test_state_when_the_account_is_not_linked_is_still_a_200(make_client, make_user, auth_header, fake_ma,
                                                                   configured, book):
    carol = await make_user(username="carol")
    fake_ma.queue_for("kitchen", f"t-alice://audiobook/{book.id}")
    async with _client(make_client) as c:
        r = await c.get("/api/speakers/kitchen/state", headers=auth_header(carol))
    assert r.status_code == 200
    assert r.json()["audiobook_id"] is None


async def test_state_of_an_idle_speaker(make_client, alice, auth_header, fake_ma, configured):
    async with _client(make_client) as c:
        body = (await c.get("/api/speakers/kitchen/state", headers=auth_header(alice))).json()
    assert body["state"] == "idle"
    assert body["audiobook_id"] is None


async def test_state_unknown_speaker(make_client, alice, auth_header, fake_ma, configured):
    async with _client(make_client) as c:
        r = await c.get("/api/speakers/nope/state", headers=auth_header(alice))
    assert r.status_code == 404
    assert r.json()["detail"] == "speaker_not_found"


# ---------------------------------------------------------------------------
# Commands
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("body, command, args", [
    ({"action": "pause"}, "player_queues/pause", {"queue_id": "kitchen"}),
    ({"action": "resume"}, "player_queues/play", {"queue_id": "kitchen"}),
    ({"action": "stop"}, "player_queues/stop", {"queue_id": "kitchen"}),
    ({"action": "seek", "position_s": 300.9}, "player_queues/seek", {"queue_id": "kitchen", "position": 300}),
    ({"action": "volume", "volume": 55}, "players/cmd/volume_set", {"player_id": "kitchen", "volume_level": 55}),
])
async def test_command_routing(make_client, alice, auth_header, fake_ma, configured, book, body, command, args):
    fake_ma.queue_for("kitchen", f"t-alice://audiobook/{book.id}")
    async with _client(make_client) as c:
        r = await c.post("/api/speakers/kitchen/command", json=body, headers=auth_header(alice))
    assert r.status_code == 200, r.text
    assert fake_ma.sent(command) == [args]
    assert r.json()["audiobook_id"] == book.id


@pytest.mark.parametrize("body", [
    {"action": "dance"},
    {"action": "seek"},
    {"action": "seek", "position_s": -1},
    {"action": "volume"},
    {"action": "volume", "volume": 101},
    {"action": "volume", "volume": -1},
])
async def test_command_validation(make_client, alice, auth_header, fake_ma, configured, body):
    async with _client(make_client) as c:
        r = await c.post("/api/speakers/kitchen/command", json=body, headers=auth_header(alice))
    assert r.status_code == 422
    assert fake_ma.commands == []


async def test_command_refused_when_the_speaker_plays_something_else(make_client, alice, auth_header, fake_ma,
                                                                     configured):
    """Tandem's token reaches every speaker in the house; a Tandem user may
    drive only what their own hand-off is playing."""
    fake_ma.queue_for("kitchen", "spotify://track/1")
    async with _client(make_client) as c:
        r = await c.post("/api/speakers/kitchen/command", json={"action": "stop"}, headers=auth_header(alice))
    assert r.status_code == 409
    assert r.json()["detail"] == "speaker_not_playing_yours"
    assert fake_ma.sent("player_queues/stop") == []


async def test_command_unknown_speaker(make_client, alice, auth_header, fake_ma, configured):
    async with _client(make_client) as c:
        r = await c.post("/api/speakers/nope/command", json={"action": "pause"}, headers=auth_header(alice))
    assert r.status_code == 404
    assert r.json()["detail"] == "speaker_not_found"
