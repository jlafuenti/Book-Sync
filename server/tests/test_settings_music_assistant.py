"""
Music Assistant connection settings ("Play on speaker").

The admin keeps only the off switch and the address: `music_assistant_enabled`
and `music_assistant_url` are `system_settings` rows, and an admin-only test
endpoint checks that the address answers like Music Assistant. There is no
admin token any more: each person saves their own from the Account page
(tests/test_speakers_router.py). A plain user sees one derived, non-secret
boolean, `music_assistant_configured` (enabled and an address saved).
"""

import json

import httpx
import pytest
from cryptography.fernet import Fernet

from config import settings as app_settings
from database import async_session
from routers import settings as settings_router
from services import credentials
from services import music_assistant as ma

_MASK = "********"
MA_URL = "http://ma.example.com:8095"


@pytest.fixture
def enc_key(monkeypatch):
    monkeypatch.setattr(app_settings, "credential_enc_keys", Fernet.generate_key().decode())


@pytest.fixture
def mock_ma(monkeypatch):
    seen = []

    def install(handler):
        def wrapped(request):
            seen.append(request)
            return handler(request)
        monkeypatch.setattr(ma, "_TRANSPORT", httpx.MockTransport(wrapped))
        return seen

    return install


def _healthy(request):
    if request.url.path == "/info":
        return httpx.Response(200, json={"server_id": "s1", "server_version": "2.10.0", "schema_version": 28})
    cmd = json.loads(request.content)["command"]
    if request.headers.get("Authorization") != "Bearer good-token":
        return httpx.Response(401, json={"error": "unauthorized"})
    if cmd == "players/all":
        return httpx.Response(200, json=[{"player_id": "a"}, {"player_id": "b"}])
    if cmd == "providers":
        return httpx.Response(200, json=[
            {"domain": "tandem", "instance_id": "t1", "name": "Tandem [alice]"},
            {"domain": "spotify", "instance_id": "s1", "name": "Spotify"},
        ])
    return httpx.Response(400, json={"details": "unknown command"})


async def test_defaults_are_off(make_client, make_user, auth_header):
    admin = await make_user(username="adm", role="admin")
    async with make_client(settings_router.router) as c:
        body = (await c.get("/api/settings/", headers=auth_header(admin))).json()
    assert body["music_assistant_enabled"] is False
    assert body["music_assistant_url"] == ""
    assert body["music_assistant_configured"] is False


async def test_there_is_no_admin_token_setting(make_client, make_user, auth_header, enc_key):
    """The token is per person now. A client that still sends the old key is
    ignored: nothing is stored, as a setting row or a credential."""
    from sqlalchemy import select

    from models.settings import SystemSetting

    admin = await make_user(username="adm", role="admin")
    async with make_client(settings_router.router) as c:
        put = await c.put("/api/settings/", headers=auth_header(admin), json={
            "music_assistant_enabled": True, "music_assistant_url": MA_URL,
            "music_assistant_token": "ma-secret",
        })
        assert put.status_code == 200
        assert "music_assistant_token" not in put.json()
        body = (await c.get("/api/settings/", headers=auth_header(admin))).json()
    assert "music_assistant_token" not in body
    assert "ma-secret" not in json.dumps(body)
    async with async_session() as s:
        assert await credentials.get_credential(s, ma.LEGACY_CREDENTIAL) is None
        row = (await s.execute(
            select(SystemSetting).where(SystemSetting.key == "music_assistant_token")
        )).scalar_one_or_none()
    assert row is None


async def test_saving_settings_deletes_a_leftover_household_token(make_client, make_user, auth_header, enc_key):
    """The old global credential is ignored everywhere and removed on the next
    save, never handed to any one person."""
    admin = await make_user(username="adm", role="admin")
    async with async_session() as s:
        await credentials.set_credential(s, ma.LEGACY_CREDENTIAL, "household-token")
        await ma.save_token(s, admin.id, "admins-own")
        await s.commit()
    async with make_client(settings_router.router) as c:
        r = await c.put("/api/settings/", headers=auth_header(admin), json={"backup_hour": 4})
        assert r.status_code == 200
    async with async_session() as s:
        assert await credentials.get_credential(s, ma.LEGACY_CREDENTIAL) is None
        # A person's own token is not touched.
        assert await ma.has_token(s, admin.id) is True


async def test_configured_means_enabled_with_an_address(make_client, make_user, auth_header):
    admin = await make_user(username="adm", role="admin")
    async with make_client(settings_router.router) as c:
        body = (await c.put("/api/settings/", headers=auth_header(admin), json={
            "music_assistant_enabled": True, "music_assistant_url": MA_URL,
        })).json()
        assert body["music_assistant_configured"] is True
        body = (await c.put("/api/settings/", headers=auth_header(admin), json={
            "music_assistant_enabled": False,
        })).json()
    assert body["music_assistant_configured"] is False


async def test_a_plain_user_sees_only_the_boolean(make_client, make_user, auth_header, enc_key):
    admin = await make_user(username="adm", role="admin")
    user = await make_user(username="reader", role="user")
    async with make_client(settings_router.router) as c:
        before = (await c.get("/api/settings/", headers=auth_header(user))).json()
        assert before["music_assistant_configured"] is False

        await c.put("/api/settings/", headers=auth_header(admin), json={
            "music_assistant_enabled": True, "music_assistant_url": MA_URL,
        })
        body = (await c.get("/api/settings/", headers=auth_header(user))).json()

    assert body["music_assistant_configured"] is True
    for leaked in ("music_assistant_url", "music_assistant_token", "music_assistant_enabled"):
        assert leaked not in body


@pytest.mark.parametrize("role", ["user", "editor"])
async def test_a_non_admin_cannot_set_the_address(make_client, make_user, auth_header, role):
    """The URL is fetched with allow_private=True, which is only sound while
    an admin chose it. The settings PUT is admin-only; the per-user speaker
    routes have no URL field at all (tests/test_speakers_router.py)."""
    user = await make_user(username=f"u_{role}", role=role)
    async with make_client(settings_router.router) as c:
        r = await c.put("/api/settings/", headers=auth_header(user), json={
            "music_assistant_enabled": True, "music_assistant_url": "http://192.0.2.66:8095",
        })
    assert r.status_code == 403
    async with async_session() as s:
        assert await ma.is_available(s) is False


async def test_the_derived_boolean_is_never_stored(make_client, make_user, auth_header, enc_key):
    from sqlalchemy import select

    from models.settings import SystemSetting

    admin = await make_user(username="adm", role="admin")
    async with make_client(settings_router.router) as c:
        await c.put("/api/settings/", headers=auth_header(admin), json={"music_assistant_configured": True})
    async with async_session() as s:
        row = (await s.execute(
            select(SystemSetting).where(SystemSetting.key == "music_assistant_configured")
        )).scalar_one_or_none()
    assert row is None


@pytest.mark.parametrize("bad", ["ftp://ma.example.com", "ma.example.com:8095", "http://u:p@ma.example.com"])
async def test_put_rejects_a_malformed_url_and_writes_nothing(make_client, make_user, auth_header, bad):
    admin = await make_user(username="adm", role="admin")
    async with make_client(settings_router.router) as c:
        r = await c.put("/api/settings/", headers=auth_header(admin), json={
            "music_assistant_url": bad, "music_assistant_enabled": True,
        })
        assert r.status_code == 422
        assert "music_assistant_url" in r.json()["detail"]
        body = (await c.get("/api/settings/", headers=auth_header(admin))).json()
    assert body["music_assistant_enabled"] is False


async def test_put_normalises_the_url_and_allows_clearing_it(make_client, make_user, auth_header):
    admin = await make_user(username="adm", role="admin")
    async with make_client(settings_router.router) as c:
        body = (await c.put("/api/settings/", headers=auth_header(admin),
                            json={"music_assistant_url": MA_URL + "/ "})).json()
        assert body["music_assistant_url"] == MA_URL
        body = (await c.put("/api/settings/", headers=auth_header(admin),
                            json={"music_assistant_url": ""})).json()
    assert body["music_assistant_url"] == ""


# ---------------------------------------------------------------------------
# Test address (admin): /info only, no token
# ---------------------------------------------------------------------------

async def test_address_check_reports_the_version_and_sends_no_token(
    make_client, make_user, auth_header, mock_ma
):
    seen = mock_ma(_healthy)
    admin = await make_user(username="adm", role="admin")
    async with make_client(settings_router.router) as c:
        r = await c.post("/api/settings/test-music-assistant", headers=auth_header(admin),
                         json={"url": MA_URL})
    assert r.status_code == 200, r.text
    assert r.json() == {"success": True, "server_version": "2.10.0", "schema_version": 28}
    assert [req.url.path for req in seen] == ["/info"]
    assert all("Authorization" not in req.headers for req in seen)


async def test_address_check_ignores_a_token_a_stale_client_sends(make_client, make_user, auth_header, mock_ma):
    seen = mock_ma(_healthy)
    admin = await make_user(username="adm", role="admin")
    async with make_client(settings_router.router) as c:
        r = await c.post("/api/settings/test-music-assistant", headers=auth_header(admin),
                         json={"url": MA_URL, "token": "good-token"})
    assert r.status_code == 200
    assert all("Authorization" not in req.headers for req in seen)


async def test_address_check_refuses_something_that_is_not_music_assistant(
    make_client, make_user, auth_header, mock_ma
):
    mock_ma(lambda request: httpx.Response(200, json={"hello": "world"}))
    admin = await make_user(username="adm", role="admin")
    async with make_client(settings_router.router) as c:
        r = await c.post("/api/settings/test-music-assistant", headers=auth_header(admin),
                         json={"url": MA_URL})
    assert r.status_code == 400
    assert "music assistant" in r.json()["detail"].lower()


async def test_address_check_refuses_non_json(make_client, make_user, auth_header, mock_ma):
    mock_ma(lambda request: httpx.Response(200, content=b"<html>"))
    admin = await make_user(username="adm", role="admin")
    async with make_client(settings_router.router) as c:
        r = await c.post("/api/settings/test-music-assistant", headers=auth_header(admin),
                         json={"url": MA_URL})
    assert r.status_code == 400


async def test_connection_unreachable(make_client, make_user, auth_header, mock_ma):
    def down(request):
        raise httpx.ConnectError("refused", request=request)
    mock_ma(down)
    admin = await make_user(username="adm", role="admin")
    async with make_client(settings_router.router) as c:
        r = await c.post("/api/settings/test-music-assistant", headers=auth_header(admin),
                         json={"url": MA_URL})
    assert r.status_code == 400
    detail = r.json()["detail"]
    assert detail.lower().count("could not reach") == 1
    assert "ConnectError" not in detail
    # A plain-http URL gets no https hint.
    assert "https" not in detail.lower()


async def test_connection_unreachable_over_https_suggests_http(make_client, make_user, auth_header, mock_ma):
    """Music Assistant's own port is plain HTTP; https:// against it fails in
    the TLS handshake, which looks like the server being down."""
    def down(request):
        raise httpx.ConnectError("wrong version number", request=request)
    mock_ma(down)
    admin = await make_user(username="adm", role="admin")
    async with make_client(settings_router.router) as c:
        r = await c.post("/api/settings/test-music-assistant", headers=auth_header(admin),
                         json={"url": MA_URL.replace("http://", "https://")})
    assert r.status_code == 400
    assert "http://" in r.json()["detail"]


async def test_connection_rejects_a_bad_scheme_before_any_request(make_client, make_user, auth_header, mock_ma):
    seen = mock_ma(_healthy)
    admin = await make_user(username="adm", role="admin")
    async with make_client(settings_router.router) as c:
        r = await c.post("/api/settings/test-music-assistant", headers=auth_header(admin),
                         json={"url": "file:///etc/passwd"})
    assert r.status_code == 400
    assert "Invalid URL" in r.json()["detail"]
    assert seen == []


async def test_connection_needs_a_url(make_client, make_user, auth_header, mock_ma):
    seen = mock_ma(_healthy)
    admin = await make_user(username="adm", role="admin")
    async with make_client(settings_router.router) as c:
        r = await c.post("/api/settings/test-music-assistant", headers=auth_header(admin), json={"url": " "})
    assert r.status_code == 400
    assert seen == []


async def test_connection_allows_a_private_lan_url(make_client, make_user, auth_header, mock_ma):
    """Deliberate, and pinned: MA lives on the LAN, so this admin-only endpoint
    and the speaker routes reach private addresses (allow_private=True), the
    same decision as test-abs and test-remote. Loopback and link-local stay
    refused -- see the next test. Only an admin ever supplies this address."""
    mock_ma(_healthy)
    admin = await make_user(username="adm", role="admin")
    async with make_client(settings_router.router) as c:
        r = await c.post("/api/settings/test-music-assistant", headers=auth_header(admin),
                         json={"url": "http://192.0.2.20:8095"})
    assert r.status_code == 200


# Link-local / cloud-metadata refusal is the shared guard's, pinned in
# tests/test_url_safety.py; loopback stands in for it here.
@pytest.mark.parametrize("url", ["http://127.0.0.1:8095", "http://[::1]:8095"])
async def test_connection_refuses_loopback(make_client, make_user, auth_header, mock_ma, url):
    seen = mock_ma(_healthy)
    admin = await make_user(username="adm", role="admin")
    async with make_client(settings_router.router) as c:
        r = await c.post("/api/settings/test-music-assistant", headers=auth_header(admin),
                         json={"url": url})
    assert r.status_code == 400
    assert seen == []


@pytest.mark.parametrize("role", ["user", "editor"])
async def test_connection_is_admin_only(make_client, make_user, auth_header, mock_ma, role):
    seen = mock_ma(_healthy)
    user = await make_user(username=f"u_{role}", role=role)
    async with make_client(settings_router.router) as c:
        r = await c.post("/api/settings/test-music-assistant", headers=auth_header(user),
                         json={"url": MA_URL})
    assert r.status_code == 403
    assert seen == []
