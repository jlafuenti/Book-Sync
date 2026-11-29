"""
The Music Assistant client (`services/music_assistant.py`): "Play on speaker".

Two layers, tested separately:

* the pure helpers -- parse a player, parse a queue, build a media URI, read the
  Tandem audiobook id back off a queue, pick the provider instance that belongs
  to a Tandem user -- which are plain functions over the JSON MA returns;
* the transport -- one function per MA command, over `httpx`, with every MA
  failure turned into a typed error carrying a stable `code`.

MA is stubbed with `httpx.MockTransport` through the module's `_TRANSPORT`
seam, so nothing here touches the network. Hosts are documentation names.
"""

import json

import httpx
import pytest

from services import music_assistant as ma

MA_URL = "http://ma.example.com:8095"
CONN = ma.Connection(url=MA_URL, token="test-token")


# ---------------------------------------------------------------------------
# Pure helpers
# ---------------------------------------------------------------------------

def test_parse_player_reads_the_fields_the_picker_shows():
    raw = {
        "player_id": "kitchen", "name": "Kitchen", "available": True, "type": "player",
        "playback_state": "playing", "volume_level": 35, "powered": True,
    }
    assert ma.parse_player(raw) == {
        "id": "kitchen", "name": "Kitchen", "available": True, "state": "playing",
        "volume": 35, "kind": "player", "synced_to": None,
    }


def test_parse_player_is_defensive_about_missing_and_odd_fields():
    # An older MA calls the state `state`; volume may be null; name may be missing.
    p = ma.parse_player({"player_id": "x", "state": "idle", "volume_level": None})
    assert p["name"] == "x"
    assert p["state"] == "idle"
    assert p["volume"] is None
    assert p["available"] is False
    assert p["kind"] == "player"
    assert ma.parse_player({"name": "no id"}) is None
    assert ma.parse_player("not a dict") is None
    assert ma.parse_player({"player_id": "v", "volume_level": "loud"})["volume"] is None


def test_parse_player_reads_an_enum_shaped_state():
    assert ma.parse_player({"player_id": "x", "playback_state": {"value": "paused"}})["state"] == "paused"


def test_visible_players_hides_synced_children_disabled_and_hidden():
    raws = [
        {"player_id": "group", "name": "Downstairs", "type": "group", "available": True},
        {"player_id": "child", "name": "Lounge", "synced_to": "group", "available": True},
        {"player_id": "off", "name": "Disabled", "enabled": False, "available": True},
        {"player_id": "hid", "name": "Hidden", "hidden": True, "available": True},
        {"player_id": "b", "name": "bedroom", "available": False},
        "junk",
    ]
    out = ma.visible_players(raws)
    assert [p["id"] for p in out] == ["b", "group"]  # sorted by name, case-insensitive
    assert "synced_to" not in out[0]


def test_visible_players_tolerates_a_non_list():
    assert ma.visible_players(None) == []
    assert ma.visible_players({"oops": 1}) == []


def test_build_uri():
    assert ma.build_uri("tandem--abc", 42) == "tandem--abc://audiobook/42"


def _queue(uri, **extra):
    return {
        "queue_id": "kitchen", "state": "playing", "elapsed_time": 125.5,
        "elapsed_time_last_updated": 1_700_000_000.0,
        "current_item": {"name": "Bartleby", "duration": 3600,
                         "media_item": {"uri": uri, "name": "Bartleby"}},
        **extra,
    }


def test_parse_queue():
    q = ma.parse_queue(_queue("tandem--abc://audiobook/7"))
    assert q == {
        "queue_id": "kitchen", "state": "playing", "elapsed_s": 125.5,
        "elapsed_updated_at": 1_700_000_000.0, "current_uri": "tandem--abc://audiobook/7",
        "current_name": "Bartleby", "current_duration_s": 3600.0,
        "current_refs": [],
    }


def test_parse_queue_is_defensive():
    assert ma.parse_queue(None) is None
    q = ma.parse_queue({"queue_id": "k", "elapsed_time": "soon", "current_item": None})
    assert q["elapsed_s"] is None
    assert q["current_uri"] is None
    assert q["state"] == "idle"
    # A queue item that carries the uri itself rather than on media_item.
    q = ma.parse_queue({"queue_id": "k", "current_item": {"uri": "tandem://audiobook/3"}})
    assert q["current_uri"] == "tandem://audiobook/3"


def test_tandem_audiobook_id_only_for_the_named_instance():
    q = ma.parse_queue(_queue("tandem--abc://audiobook/7"))
    assert ma.tandem_audiobook_id(q, "tandem--abc") == 7
    # Played through somebody else's instance: not ours.
    assert ma.tandem_audiobook_id(q, "tandem--other") is None
    # No instance resolved: never claim it.
    assert ma.tandem_audiobook_id(q, None) is None


@pytest.mark.parametrize("uri", [
    "spotify://track/7", "tandem--abc://track/7", "tandem--abc://audiobook/x",
    "tandem--abc://audiobook/", "garbage", None,
])
def test_tandem_audiobook_id_rejects_anything_else(uri):
    q = ma.parse_queue(_queue(uri))
    assert ma.tandem_audiobook_id(q, "tandem--abc") is None


def _library_queue(*, mappings=None, streamdetails=None, media_type="audiobook"):
    """A queue whose item MA reports from its own library, as it does for a
    book the Tandem provider has synced."""
    item = {
        "name": "Bartleby", "duration": 3600,
        "media_item": {
            "uri": "library://audiobook/41", "media_type": media_type,
            "provider_mappings": mappings or [],
        },
    }
    if streamdetails is not None:
        item["streamdetails"] = streamdetails
    return {"queue_id": "kitchen", "state": "playing", "current_item": item}


def test_tandem_audiobook_id_from_a_library_item_mapping():
    q = ma.parse_queue(_library_queue(mappings=[
        {"provider_instance": "tandem--other", "provider_domain": "tandem", "item_id": "9"},
        {"provider_instance": "tandem--abc", "provider_domain": "tandem", "item_id": "7"},
    ]))
    assert q["current_uri"] == "library://audiobook/41"
    assert ma.tandem_audiobook_id(q, "tandem--abc") == 7
    assert ma.tandem_audiobook_id(q, "tandem--other") == 9
    assert ma.tandem_audiobook_id(q, "tandem--nobody") is None


def test_tandem_audiobook_id_from_streamdetails():
    q = ma.parse_queue(_library_queue(streamdetails={
        "provider": "tandem--abc", "item_id": "7", "media_type": "audiobook",
    }))
    assert ma.tandem_audiobook_id(q, "tandem--abc") == 7


def test_library_item_that_is_not_an_audiobook_is_never_ours():
    q = ma.parse_queue(_library_queue(
        media_type="track",
        mappings=[{"provider_instance": "tandem--abc", "item_id": "7"}],
    ))
    assert ma.tandem_audiobook_id(q, "tandem--abc") is None


def test_library_item_refs_are_read_defensively():
    q = ma.parse_queue(_library_queue(
        mappings=["junk", {"provider_instance": None, "item_id": "7"},
                  {"provider_instance": "tandem--abc", "item_id": True},
                  {"provider_instance": "tandem--abc", "item_id": "x"}],
        streamdetails="junk",
    ))
    assert ma.tandem_audiobook_id(q, "tandem--abc") is None


def test_tandem_audiobook_id_of_no_queue():
    assert ma.tandem_audiobook_id(None, "tandem--abc") is None


# --- provider instance resolution ------------------------------------------

def _prov(instance_id, name, *, domain="tandem", available=True):
    return {"instance_id": instance_id, "name": name, "domain": domain,
            "type": "music", "available": available}


def test_resolve_by_name_postfix_case_insensitive():
    providers = [_prov("t1", "Tandem [Alice]"), _prov("t2", "Tandem [bob]")]
    assert ma.resolve_instance(providers, "alice", set()) == "t1"
    assert ma.resolve_instance(providers, "BOB", set()) == "t2"


def test_resolve_by_evidence_when_no_name_matches():
    providers = [_prov("t1", "Tandem")]
    assert ma.resolve_instance(providers, "alice", {"t1"}) == "t1"


def test_name_wins_over_evidence():
    providers = [_prov("t1", "Tandem [alice]"), _prov("t2", "Tandem")]
    assert ma.resolve_instance(providers, "alice", {"t2"}) == "t1"


def test_evidence_never_claims_an_instance_named_for_someone_else():
    providers = [_prov("t1", "Tandem [bob]")]
    with pytest.raises(ma.AccountNotLinked):
        ma.resolve_instance(providers, "alice", {"t1"})


def test_refuses_rather_than_guessing_with_one_unnamed_instance():
    """One Tandem instance in MA, no name and no evidence: it might be anybody's
    key, and playing through it would move that person's bookmark."""
    with pytest.raises(ma.AccountNotLinked) as e:
        ma.resolve_instance([_prov("t1", "Tandem")], "alice", set())
    assert e.value.code == "speaker_account_not_linked"
    assert e.value.status == 409


def test_no_tandem_provider_is_its_own_code():
    with pytest.raises(ma.ProviderMissing) as e:
        ma.resolve_instance([_prov("s1", "Spotify", domain="spotify")], "alice", {"s1"})
    assert e.value.code == "speaker_provider_missing"


def test_an_unavailable_instance_is_its_own_code():
    with pytest.raises(ma.ProviderUnavailable) as e:
        ma.resolve_instance([_prov("t1", "Tandem [alice]", available=False)], "alice", set())
    assert e.value.code == "speaker_provider_unavailable"


def test_an_available_twin_beats_an_unavailable_one():
    providers = [_prov("t1", "Tandem [alice]", available=False), _prov("t2", "Tandem [alice] ")]
    assert ma.resolve_instance(providers, "alice", set()) == "t2"


def test_resolve_ignores_junk_rows():
    providers = ["junk", {"domain": "tandem"}, _prov("t1", "Tandem [alice]")]
    assert ma.resolve_instance(providers, "alice", set()) == "t1"
    with pytest.raises(ma.ProviderMissing):
        ma.resolve_instance(None, "alice", set())


def test_name_postfix():
    assert ma.name_postfix("Tandem [Alice]") == "alice"
    assert ma.name_postfix("Tandem") is None
    assert ma.name_postfix(None) is None


@pytest.mark.parametrize("name", [
    "Tandem [alice]", "Tandem (alice)", "Tandem alice", "Tandem - alice", "Tandem: alice",
    "tandem ALICE", "TANDEM [Alice]", "  Tandem   alice  ", "Tandem\talice", "Tandem[alice]",
    "Tandem - [alice]", "Tandem: (alice) ",
])
def test_the_name_link_accepts_the_natural_spellings(name):
    assert ma.name_postfix(name) == "alice"
    assert ma.resolve_instance([_prov("t1", name)], "alice", set()) == "t1"


@pytest.mark.parametrize("name", [
    "Tandem alice2", "Tandem alic", "Tandem [alice] extra", "Tandem alice bob",
    "Tandemalice", "My Tandem alice", "alice", "Audiobooks [alice]",
])
def test_the_name_link_is_exact_not_a_substring_or_prefix(name):
    """The username is the WHOLE remainder after `Tandem` and a separator."""
    with pytest.raises(ma.AccountNotLinked):
        ma.resolve_instance([_prov("t1", name)], "alice", set())


@pytest.mark.parametrize("name", ["Tandem", "tandem", " Tandem ", "Tandem []", "Tandem ()", "Tandem -", "", None])
def test_the_default_name_names_nobody_so_evidence_still_links(name):
    assert ma.name_postfix(name) is None
    assert ma.names_someone(name) is False
    assert ma.resolve_instance([_prov("t1", name)], "alice", {"t1"}) == "t1"


@pytest.mark.parametrize("name", ["Tandem kitchen", "Tandem [bob]", "Tandem alice2", "Audiobooks", "Tandemalice"])
def test_a_custom_label_names_somebody_and_disables_the_evidence_fallback(name):
    """Any name other than the default is a claim about whose instance it is;
    the evidence rule never overrides it."""
    assert ma.names_someone(name) is True
    with pytest.raises(ma.AccountNotLinked):
        ma.resolve_instance([_prov("t1", name)], "alice", {"t1"})


@pytest.mark.parametrize("username, name", [
    ("mary-jane", "Tandem mary-jane"),
    ("mary-jane", "Tandem - mary-jane"),
    ("mary-jane", "Tandem [Mary-Jane]"),
    ("j.doe", "Tandem j.doe"),
    ("j.doe", "Tandem: (J.Doe)"),
    ("ann lee", "Tandem ann lee"),
    ("ann lee", "Tandem [ann lee]"),
    ("-dash-", "Tandem - -dash-"),
    ("-dash-", "Tandem [-dash-]"),
])
def test_usernames_with_dashes_dots_and_spaces(username, name):
    """Usernames are free text (3-50 characters), so a dash, dot or space
    inside one is part of the name, not a separator."""
    assert ma.resolve_instance([_prov("t1", name)], username, set()) == "t1"


def test_one_leading_dash_or_colon_is_the_separator():
    """One reading per name, so one name can never link two accounts: after
    `Tandem`, a single leading dash or colon is the separator."""
    assert ma.name_postfix("Tandem -dash-") == "dash-"
    assert ma.name_postfix("Tandem :x:") == "x:"


def test_a_dotted_username_is_not_a_pattern():
    with pytest.raises(ma.AccountNotLinked):
        ma.resolve_instance([_prov("t1", "Tandem jxdoe")], "j.doe", set())


# ---------------------------------------------------------------------------
# URL validation (syntactic, for the settings PUT)
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("url", ["http://ma.example.com:8095", "https://ma.example.com/", "http://192.0.2.10:8095"])
def test_valid_urls(url):
    assert ma.validate_url(url) == url.rstrip("/")


@pytest.mark.parametrize("url", ["ftp://ma.example.com", "file:///etc/passwd", "ma.example.com:8095",
                                 "http://", "http://user:pw@ma.example.com"])
def test_invalid_urls(url):
    with pytest.raises(ValueError):
        ma.validate_url(url)


# ---------------------------------------------------------------------------
# Transport
# ---------------------------------------------------------------------------

@pytest.fixture
def mock_ma(monkeypatch):
    """Install a MockTransport; returns the list of requests it saw."""
    seen = []

    def install(handler):
        def wrapped(request):
            seen.append(request)
            return handler(request)
        monkeypatch.setattr(ma, "_TRANSPORT", httpx.MockTransport(wrapped))
        return seen

    return install


def _body(request):
    return json.loads(request.content)


async def test_command_posts_json_with_the_bearer_token(mock_ma):
    seen = mock_ma(lambda r: httpx.Response(200, json=[{"player_id": "k"}]))
    out = await ma.get_players(CONN)
    assert out == [{"player_id": "k"}]
    (req,) = seen
    assert req.method == "POST"
    assert str(req.url) == f"{MA_URL}/api"
    assert req.headers["Authorization"] == "Bearer test-token"
    assert _body(req) == {"command": "players/all", "args": {}}


@pytest.mark.parametrize("call, command, args", [
    (lambda: ma.get_providers(CONN), "providers", {}),
    (lambda: ma.get_active_queue(CONN, "k"), "player_queues/get_active_queue", {"player_id": "k"}),
    (lambda: ma.play_media(CONN, "k", "tandem--a://audiobook/1"), "player_queues/play_media",
     {"queue_id": "k", "media": ["tandem--a://audiobook/1"], "option": "replace"}),
    (lambda: ma.queue_pause(CONN, "k"), "player_queues/pause", {"queue_id": "k"}),
    (lambda: ma.queue_resume(CONN, "k"), "player_queues/play", {"queue_id": "k"}),
    (lambda: ma.queue_stop(CONN, "k"), "player_queues/stop", {"queue_id": "k"}),
    (lambda: ma.queue_seek(CONN, "k", 61.7), "player_queues/seek", {"queue_id": "k", "position": 61}),
    (lambda: ma.set_volume(CONN, "k", 40), "players/cmd/volume_set", {"player_id": "k", "volume_level": 40}),
])
async def test_each_command_shape(mock_ma, call, command, args):
    seen = mock_ma(lambda r: httpx.Response(200, json=None))
    await call()
    assert _body(seen[0]) == {"command": command, "args": args}


async def test_server_info_needs_no_token(mock_ma):
    seen = mock_ma(lambda r: httpx.Response(200, json={"server_version": "2.10.0", "schema_version": 28}))
    info = await ma.server_info(MA_URL)
    assert info["server_version"] == "2.10.0"
    assert str(seen[0].url) == f"{MA_URL}/info"
    assert "Authorization" not in seen[0].headers


async def test_server_info_that_is_not_an_object_is_an_error(mock_ma):
    mock_ma(lambda r: httpx.Response(200, json=["x"]))
    with pytest.raises(ma.MusicAssistantError):
        await ma.server_info(MA_URL)


@pytest.mark.parametrize("status", [401, 403])
async def test_auth_refused(mock_ma, status):
    mock_ma(lambda r: httpx.Response(status, json={"error": "nope"}))
    with pytest.raises(ma.AuthRefused) as e:
        await ma.get_players(CONN)
    assert e.value.code == "speaker_auth_failed"
    assert e.value.status == 502


async def test_ma_error_status(mock_ma):
    mock_ma(lambda r: httpx.Response(500, json={"error_code": 999, "details": "boom"}))
    with pytest.raises(ma.MusicAssistantError) as e:
        await ma.get_players(CONN)
    assert e.value.code == "speaker_error"
    assert e.value.status == 502


async def test_a_redirect_is_not_followed(mock_ma):
    seen = mock_ma(lambda r: httpx.Response(302, headers={"Location": "http://203.0.113.9/api"}))
    with pytest.raises(ma.MusicAssistantError) as e:
        await ma.get_players(CONN)
    assert e.value.code == "speaker_error"
    assert len(seen) == 1


async def test_non_json_body(mock_ma):
    mock_ma(lambda r: httpx.Response(200, content=b"<html>proxy</html>"))
    with pytest.raises(ma.MusicAssistantError) as e:
        await ma.get_players(CONN)
    assert e.value.code == "speaker_error"


async def test_unreachable(mock_ma):
    def boom(request):
        raise httpx.ConnectError("refused", request=request)
    mock_ma(boom)
    with pytest.raises(ma.Unreachable) as e:
        await ma.get_players(CONN)
    assert e.value.code == "speaker_unreachable"
    assert e.value.status == 502


async def test_timeout_is_504(mock_ma):
    def slow(request):
        raise httpx.ReadTimeout("slow", request=request)
    mock_ma(slow)
    with pytest.raises(ma.Unreachable) as e:
        await ma.get_players(CONN)
    assert e.value.status == 504


async def test_an_empty_200_is_none(mock_ma):
    mock_ma(lambda r: httpx.Response(200, content=b""))
    assert await ma.queue_pause(CONN, "k") is None


# ---------------------------------------------------------------------------
# Connection settings and position evidence (DB)
# ---------------------------------------------------------------------------

@pytest.fixture
def enc_key(monkeypatch):
    from cryptography.fernet import Fernet

    from config import settings as app_settings

    monkeypatch.setattr(app_settings, "credential_enc_keys", Fernet.generate_key().decode())


async def _set(db, **values):
    from models.settings import SystemSetting

    for k, v in values.items():
        db.add(SystemSetting(key=k, value=str(v)))
    await db.commit()


class _User:
    """Just what load_connection reads off the signed-in user."""

    def __init__(self, id=1, speakers_enabled=True):
        self.id = id
        self.speakers_enabled = speakers_enabled


def test_the_credential_key_is_per_user_and_fits_the_store():
    from models.import_source import ImportSourceCredential

    assert ma.user_credential(7) == "music_assistant:user:7"
    assert ma.user_credential(7) != ma.user_credential(8)
    # The store's key column is String(50); a large id still fits.
    limit = ImportSourceCredential.__table__.c.source_key.type.length
    assert len(ma.user_credential(2**63 - 1)) <= limit


async def test_load_connection_not_configured_by_default(db):
    with pytest.raises(ma.NotConfigured) as e:
        await ma.load_connection(db, _User())
    assert e.value.code == "speakers_not_configured"
    assert await ma.is_available(db) is False
    assert await ma.is_configured(db, _User()) is False


async def test_available_needs_enabled_and_url_but_no_token(db):
    await _set(db, music_assistant_enabled="True")
    assert await ma.is_available(db) is False
    await _set(db, music_assistant_url=MA_URL)
    assert await ma.is_available(db) is True


async def test_load_connection_uses_this_users_token_with_the_admins_url(db, enc_key):
    from services import credentials

    await _set(db, music_assistant_enabled="True", music_assistant_url=MA_URL + "/")
    with pytest.raises(ma.NotConnected) as e:
        await ma.load_connection(db, _User(1))
    assert e.value.code == "speaker_not_connected"
    assert e.value.status == 409

    await ma.save_token(db, 1, "tok-one")
    await ma.save_token(db, 2, "tok-two")
    await db.commit()
    assert await credentials.get_credential(db, "music_assistant:user:1") == "tok-one"
    assert await ma.is_configured(db, _User(1)) is True
    assert await ma.load_connection(db, _User(1)) == ma.Connection(url=MA_URL, token="tok-one")
    assert await ma.load_connection(db, _User(2)) == ma.Connection(url=MA_URL, token="tok-two")
    with pytest.raises(ma.NotConnected):
        await ma.load_connection(db, _User(3))


async def test_a_disabled_user_is_refused_even_with_a_token(db, enc_key):
    await _set(db, music_assistant_enabled="True", music_assistant_url=MA_URL)
    await ma.save_token(db, 1, "tok")
    await db.commit()
    off = _User(1, speakers_enabled=False)
    with pytest.raises(ma.Disabled) as e:
        await ma.load_connection(db, off)
    assert (e.value.code, e.value.status) == ("speaker_disabled", 409)
    assert await ma.is_configured(db, off) is False


async def test_a_global_token_is_never_used(db, enc_key):
    """The old admin-wide credential grants nobody anything now."""
    from services import credentials

    await _set(db, music_assistant_enabled="True", music_assistant_url=MA_URL)
    await credentials.set_credential(db, ma.LEGACY_CREDENTIAL, "household-token")
    await db.commit()
    with pytest.raises(ma.NotConnected):
        await ma.load_connection(db, _User(1))


async def test_forget_token_and_has_token(db, enc_key):
    await ma.save_token(db, 1, "tok")
    await ma.save_token(db, 2, "other")
    await db.commit()
    assert await ma.has_token(db, 1) is True
    await ma.forget_token(db, 1)
    await db.commit()
    assert await ma.has_token(db, 1) is False
    assert await ma.has_token(db, 2) is True
    await ma.forget_token(db, 1)  # idempotent


async def test_forget_legacy_token(db, enc_key):
    from services import credentials

    await credentials.set_credential(db, ma.LEGACY_CREDENTIAL, "household-token")
    await ma.save_token(db, 1, "mine")
    await db.commit()
    await ma.forget_legacy_token(db)
    await db.commit()
    assert await credentials.get_credential(db, ma.LEGACY_CREDENTIAL) is None
    assert await ma.has_token(db, 1) is True


async def test_load_connection_disabled_wins(db, enc_key):
    await _set(db, music_assistant_enabled="false", music_assistant_url=MA_URL)
    await ma.save_token(db, 1, "tok")
    await db.commit()
    assert await ma.is_available(db) is False
    with pytest.raises(ma.NotConfigured):
        await ma.load_connection(db, _User(1))


async def test_load_connection_runs_the_ssrf_guard_with_private_allowed(db, enc_key, monkeypatch):
    """The MA URL is admin-supplied and is expected to be on the LAN, so the
    guard runs with allow_private=True -- the same admin-gated decision as the
    Audiobookshelf and Jetson URLs. Loopback and link-local stay refused.
    Only an admin sets the URL; a user supplies a token, never an address."""
    calls = []

    async def fake_guard(url, *, allow_private=False):
        calls.append((url, allow_private))

    monkeypatch.setattr(ma, "assert_safe_url_async", fake_guard)
    await _set(db, music_assistant_enabled="True", music_assistant_url=MA_URL)
    await ma.save_token(db, 1, "tok")
    await db.commit()
    await ma.load_connection(db, _User(1))
    assert calls == [(MA_URL, True)]
    calls.clear()
    assert await ma.load_address(db) == MA_URL
    assert calls == [(MA_URL, True)]


async def test_load_connection_refuses_a_loopback_url(db, enc_key):
    await _set(db, music_assistant_enabled="True", music_assistant_url="http://127.0.0.1:8095")
    await ma.save_token(db, 1, "tok")
    await db.commit()
    with pytest.raises(ma.MusicAssistantError) as e:
        await ma.load_connection(db, _User(1))
    assert e.value.code == "speaker_url_rejected"
    with pytest.raises(ma.MusicAssistantError) as e:
        await ma.load_address(db)
    assert e.value.code == "speaker_url_rejected"


@pytest.mark.parametrize("status, url, expect, absent", [
    (504, "http://ma.example.com:8095", "did not answer in time", "https"),
    (502, "https://ma.example.com:8095", "http://", None),
    (502, "http://ma.example.com:8095", "firewall", "https"),
])
def test_unreachable_message(status, url, expect, absent):
    msg = ma.unreachable_message(ma.Unreachable("x", status=status), url)
    assert expect in msg
    assert msg.lower().count("could not reach") == 1
    if absent:
        assert absent not in msg.lower()


async def test_linked_instance_ids_reads_this_users_ma_writes(db, make_user):
    from datetime import datetime, timezone

    from schemas import PositionScope, PositionUpdate
    from services.position_service import ScopeRef, apply_position
    from tests.factories import make_audiobook

    alice = await make_user(username="alice")
    bob = await make_user(username="bob")
    ab = await make_audiobook(db)

    async def write(user, device, ms, log=False):
        await apply_position(db, user.id, ScopeRef(PositionScope.AUDIOBOOK, audiobook_id=ab.id), PositionUpdate(
            audio_position_ms=ms, device_id=device, append_to_log=log,
            captured_at=datetime.now(timezone.utc).replace(tzinfo=None),
        ))
        await db.commit()

    # Alice's speaker wrote a session boundary, then the browser wrote last:
    # the bookmark names the browser now, the history row still names MA.
    await write(alice, "music-assistant:t-alice", 1000, log=True)
    await write(alice, "web-device", 2000)
    await write(bob, "music-assistant:t-bob", 1000)

    assert await ma.linked_instance_ids(db, alice.id) == {"t-alice"}
    assert await ma.linked_instance_ids(db, bob.id) == {"t-bob"}


async def test_an_instance_with_writes_for_two_accounts_is_evidence_for_neither(db, make_user):
    """Device ids are client-supplied. If two accounts both carry writes from
    one instance, nothing says which one its key belongs to."""
    from datetime import datetime, timezone

    from schemas import PositionScope, PositionUpdate
    from services.position_service import ScopeRef, apply_position
    from tests.factories import make_audiobook

    alice = await make_user(username="alice")
    bob = await make_user(username="bob")
    ab = await make_audiobook(db)
    for user in (alice, bob):
        await apply_position(db, user.id, ScopeRef(PositionScope.AUDIOBOOK, audiobook_id=ab.id), PositionUpdate(
            audio_position_ms=1000, device_id="music-assistant:shared",
            captured_at=datetime.now(timezone.utc).replace(tzinfo=None),
        ))
    await db.commit()
    assert await ma.linked_instance_ids(db, alice.id) == set()


async def _key_row(db, user, client_id, *, revoked=False):
    from models.api_key import ApiKey
    from utils import utcnow

    row = ApiKey(
        user_id=user.id, name="Music Assistant", key_prefix="tandem_test",
        key_hash=f"{user.id}-{client_id}-{revoked}".ljust(64, "0")[:64],
        token_version=user.token_version, client_id=client_id,
        revoked_at=utcnow() if revoked else None,
    )
    db.add(row)
    await db.commit()
    return row


async def test_linked_instance_ids_reads_the_client_a_key_was_used_by(db, make_user):
    """The durable link: a key-authenticated write named the instance, and the
    key row remembers it whatever device wrote the position last."""
    alice = await make_user(username="alice")
    bob = await make_user(username="bob")
    await _key_row(db, alice, "music-assistant:t-alice")
    await _key_row(db, bob, "some-script")

    assert await ma.linked_instance_ids(db, alice.id) == {"t-alice"}
    assert await ma.linked_instance_ids(db, bob.id) == set()


async def test_a_revoked_keys_client_is_not_a_link(db, make_user):
    alice = await make_user(username="alice")
    await _key_row(db, alice, "music-assistant:t-old", revoked=True)
    assert await ma.linked_instance_ids(db, alice.id) == set()


async def test_an_instance_named_by_two_accounts_keys_links_neither(db, make_user):
    alice = await make_user(username="alice")
    bob = await make_user(username="bob")
    await _key_row(db, alice, "music-assistant:shared")
    await _key_row(db, bob, "music-assistant:shared")
    assert await ma.linked_instance_ids(db, alice.id) == set()
    assert await ma.linked_instance_ids(db, bob.id) == set()
