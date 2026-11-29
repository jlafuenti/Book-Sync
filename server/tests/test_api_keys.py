"""
Per-user API keys -- "Connected apps" (issue #966).

A headless client such as a Music Assistant provider cannot do the interactive
login, so a user makes it a key on the Account page and the client sends it as
``Authorization: Bearer tandem_...``. Pinned here:

* create / list / revoke, and that only the SHA-256 of a key is ever stored: the
  plaintext exists in exactly one response;
* isolation between users, the demo refusal and the per-user ceiling;
* what a key can reach -- the library read, audio and cover streaming, the
  user's positions -- and that the same key on any other route is 403
  ``api_key_scope`` (the route-by-route sweep over the whole app is in
  ``test_api_key_scope_sweep.py``);
* that a key honours the same kill switches as a session: ``token_version``
  (password change, admin reset, logout-all), ``is_active`` and
  ``must_reset_password``, while a per-device logout leaves it alone;
* the write shapes the Music Assistant provider will send, end to end.
"""

import contextlib
import hashlib
from datetime import timedelta

import pytest
import pytest_asyncio
from fastapi import FastAPI, Request
from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select, update

from config import settings
from database import async_session
from models.api_key import ApiKey
from models.audit_log import AuditLog
from models.user import User
from routers import auth
from models.book import AudioBook
from tests.factories import make_book_pair
from utils import utcnow

SCOPE_DENIED = "api_key_scope"


@contextlib.asynccontextmanager
async def _client():
    """The routers a key can reach, mounted the way `main.py` mounts them --
    chapters included under `/api/library`, which is the prefix the scope check
    has to see through."""
    from rate_limit import limiter
    from routers import chapters, files, library, sync

    limiter.enabled = False
    app = FastAPI()
    app.state.limiter = limiter
    app.include_router(auth.router)
    app.include_router(sync.router)
    app.include_router(library.router)
    app.include_router(files.router)
    app.include_router(chapters.router, prefix="/api/library")
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


@pytest_asyncio.fixture
async def c():
    async with _client() as client:
        yield client


@pytest.fixture(autouse=True)
def _reset_password_failure_tracker():
    from rate_limit import failed_password_changes

    failed_password_changes.reset()
    yield
    failed_password_changes.reset()


# What `make_user` gives every account unless told otherwise.
PASSWORD = "password123"


def _key(key: str) -> dict:
    return {"Authorization": f"Bearer {key}"}


async def _create(c, user, auth_header, name="Music Assistant", password=PASSWORD):
    r = await c.post("/api/auth/api-keys", headers=auth_header(user),
                     json={"name": name, "password": password})
    assert r.status_code == 201, r.text
    return r.json()


async def _rows(user_id=None):
    async with async_session() as s:
        stmt = select(ApiKey).order_by(ApiKey.id)
        if user_id is not None:
            stmt = stmt.where(ApiKey.user_id == user_id)
        return (await s.execute(stmt)).scalars().all()


async def _audiobook(db, path, filename="book.m4b"):
    book = AudioBook(title="Streamed", filename=filename, file_path=str(path))
    db.add(book)
    await db.commit()
    await db.refresh(book)
    return book


async def _set_user(user_id, **values):
    async with async_session() as s:
        await s.execute(update(User).where(User.id == user_id).values(**values))
        await s.commit()


# ---------------------------------------------------------------------------
# Create / list / revoke
# ---------------------------------------------------------------------------

async def test_create_returns_the_key_once_and_stores_only_its_hash(c, make_user, auth_header):
    user = await make_user(username="ma_owner")

    body = await _create(c, user, auth_header, name="Kitchen speaker")

    assert set(body) == {"id", "name", "key_prefix", "created_at", "last_used_at", "expires_at", "key"}
    key = body["key"]
    assert key.startswith("tandem_")
    assert len(key) >= len("tandem_") + 40
    assert body["name"] == "Kitchen speaker"
    assert body["last_used_at"] is None
    assert key.startswith(body["key_prefix"])
    assert len(body["key_prefix"]) <= 16

    (row,) = await _rows(user.id)
    assert row.key_hash == hashlib.sha256(key.encode()).hexdigest()
    # The plaintext is in no column of the row.
    for column in ApiKey.__table__.columns:
        assert getattr(row, column.name) != key
    assert row.token_version == user.token_version


async def test_two_keys_are_different(c, make_user, auth_header):
    user = await make_user(username="two_keys")
    a = await _create(c, user, auth_header, name="a")
    b = await _create(c, user, auth_header, name="b")
    assert a["key"] != b["key"]


async def test_list_never_shows_the_key_or_its_hash_and_is_newest_first(c, make_user, auth_header):
    user = await make_user(username="lister")
    first = await _create(c, user, auth_header, name="first")
    second = await _create(c, user, auth_header, name="second")

    r = await c.get("/api/auth/api-keys", headers=auth_header(user))

    assert r.status_code == 200
    listed = r.json()
    assert [k["id"] for k in listed] == [second["id"], first["id"]]
    for k in listed:
        assert set(k) == {"id", "name", "key_prefix", "created_at", "last_used_at", "expires_at"}
    assert first["key"] not in r.text and second["key"] not in r.text
    row_hash = (await _rows(user.id))[0].key_hash
    assert row_hash not in r.text


@pytest.mark.parametrize("raw, stored", [("  Music Assistant  ", "Music Assistant"), ("x" * 100, "x" * 100)])
async def test_name_is_trimmed(c, make_user, auth_header, raw, stored):
    user = await make_user(username="trimmer")
    assert (await _create(c, user, auth_header, name=raw))["name"] == stored


@pytest.mark.parametrize("name", ["", "   ", "x" * 101])
async def test_name_must_be_1_to_100_characters(c, make_user, auth_header, name):
    user = await make_user(username="namer")
    r = await c.post("/api/auth/api-keys", headers=auth_header(user), json={"name": name, "password": PASSWORD})
    assert r.status_code == 422
    assert await _rows(user.id) == []


async def test_revoke_ends_the_key_and_drops_it_from_the_list(c, make_user, auth_header):
    user = await make_user(username="revoker")
    made = await _create(c, user, auth_header)
    assert (await c.get("/api/auth/me", headers=_key(made["key"]))).status_code == 200

    r = await c.delete(f"/api/auth/api-keys/{made['id']}", headers=auth_header(user))

    assert r.status_code == 204
    (row,) = await _rows(user.id)
    assert row.revoked_at is not None
    assert (await c.get("/api/auth/api-keys", headers=auth_header(user))).json() == []
    denied = await c.get("/api/auth/me", headers=_key(made["key"]))
    assert denied.status_code == 401
    assert denied.json()["detail"] == "Invalid authentication credentials"
    # Revoking it twice is a key that is not there any more.
    again = await c.delete(f"/api/auth/api-keys/{made['id']}", headers=auth_header(user))
    assert again.status_code == 404


async def test_users_cannot_see_or_revoke_each_others_keys(c, make_user, auth_header):
    alice = await make_user(username="alice_k")
    bob = await make_user(username="bob_k")
    alices = await _create(c, alice, auth_header)

    assert (await c.get("/api/auth/api-keys", headers=auth_header(bob))).json() == []
    r = await c.delete(f"/api/auth/api-keys/{alices['id']}", headers=auth_header(bob))
    assert r.status_code == 404
    assert (await _rows(alice.id))[0].revoked_at is None
    assert (await c.delete("/api/auth/api-keys/99999", headers=auth_header(alice))).status_code == 404

    # Alice's key authenticates as Alice, not as whoever asks.
    me = await c.get("/api/auth/me", headers=_key(alices["key"]))
    assert me.json()["username"] == "alice_k"


async def test_the_demo_account_cannot_make_list_or_revoke_keys(c, make_user, auth_header):
    demo = await make_user(username="demo_k", role="demo")

    made = await c.post("/api/auth/api-keys", headers=auth_header(demo), json={"name": "x", "password": PASSWORD})
    listed = await c.get("/api/auth/api-keys", headers=auth_header(demo))
    revoked = await c.delete("/api/auth/api-keys/1", headers=auth_header(demo))

    for r in (made, listed, revoked):
        assert r.status_code == 403
        assert r.json()["detail"] == "demo_account_locked"
    assert await _rows() == []


async def test_at_most_twenty_live_keys_and_revoking_frees_a_slot(c, make_user, auth_header):
    user = await make_user(username="hoarder")
    made = [await _create(c, user, auth_header, name=f"k{i}") for i in range(20)]

    over = await c.post("/api/auth/api-keys", headers=auth_header(user), json={"name": "21", "password": PASSWORD})
    assert over.status_code == 409
    assert len(await _rows(user.id)) == 20

    await c.delete(f"/api/auth/api-keys/{made[0]['id']}", headers=auth_header(user))
    await _create(c, user, auth_header, name="replacement")


async def test_create_and_revoke_are_audited_without_the_key(c, make_user, auth_header):
    user = await make_user(username="audited")
    made = await _create(c, user, auth_header, name="Speaker")
    await c.delete(f"/api/auth/api-keys/{made['id']}", headers=auth_header(user))

    async with async_session() as s:
        rows = (await s.execute(
            select(AuditLog).where(AuditLog.action.in_(["api_key_created", "api_key_revoked"]))
            .order_by(AuditLog.id)
        )).scalars().all()
    assert [r.action for r in rows] == ["api_key_created", "api_key_revoked"]
    key_hash = hashlib.sha256(made["key"].encode()).hexdigest()
    for r in rows:
        assert r.user_id == user.id
        assert made["key"] not in (r.details or "")
        assert key_hash not in (r.details or "")
        assert made["key_prefix"][len("tandem_"):] not in (r.details or "")


async def test_deleting_the_account_deletes_its_keys(c, make_user, auth_header):
    user = await make_user(username="leaver", password="pw12345")
    await _create(c, user, auth_header, password="pw12345")

    r = await c.request("DELETE", "/api/auth/me", headers=auth_header(user),
                        json={"password": "pw12345"})

    assert r.status_code == 204, r.text
    assert await _rows() == []


async def test_an_admin_deleting_the_account_deletes_its_keys(make_user, make_client, auth_header):
    from routers import users

    admin = await make_user(username="boss", role="admin")
    user = await make_user(username="target")
    async with _client() as c:
        await _create(c, user, auth_header)
    async with make_client(users.router) as uc:
        r = await uc.delete(f"/api/users/{user.id}", headers=auth_header(admin))
    assert r.status_code == 200, r.text
    assert await _rows() == []


# ---------------------------------------------------------------------------
# Authentication
# ---------------------------------------------------------------------------

async def test_an_unknown_key_is_401(c):
    r = await c.get("/api/auth/me", headers=_key("tandem_not-a-real-key"))
    assert r.status_code == 401
    assert r.json()["detail"] == "Invalid authentication credentials"


async def test_token_version_bump_kills_the_key(c, make_user, auth_header):
    user = await make_user(username="bumped")
    made = await _create(c, user, auth_header)
    await _set_user(user.id, token_version=user.token_version + 1)

    assert (await c.get("/api/auth/me", headers=_key(made["key"]))).status_code == 401


async def test_logout_all_kills_the_key(c, make_user, auth_header):
    user = await make_user(username="lostphone")
    made = await _create(c, user, auth_header)

    assert (await c.post("/api/auth/logout-all", headers=auth_header(user))).status_code == 200
    assert (await c.get("/api/auth/me", headers=_key(made["key"]))).status_code == 401


async def test_a_password_change_kills_the_key(c, make_user, auth_header):
    user = await make_user(username="changer", password="oldpassword1")
    made = await _create(c, user, auth_header, password="oldpassword1")

    r = await c.post("/api/auth/change-password", headers=auth_header(user),
                     json={"old_password": "oldpassword1", "new_password": "newpassword2"})

    assert r.status_code == 200, r.text
    assert (await c.get("/api/auth/me", headers=_key(made["key"]))).status_code == 401


async def test_a_per_device_logout_leaves_the_key_working(c, make_user):
    await make_user(username="browser", password="pw12345")
    login = await c.post("/api/auth/login", json={
        "username": "browser", "password": "pw12345", "device_id": "web-1",
    })
    tokens = login.json()
    session = {"Authorization": f"Bearer {tokens['access_token']}"}
    made = (await c.post("/api/auth/api-keys", headers=session, json={"name": "MA", "password": "pw12345"})).json()

    out = await c.post("/api/auth/logout", headers=session,
                       json={"refresh_token": tokens["refresh_token"]})

    assert out.json()["scope"] == "device"
    assert (await c.get("/api/auth/me", headers=_key(made["key"]))).status_code == 200


async def test_an_inactive_user_key_is_401(c, make_user, auth_header):
    user = await make_user(username="suspended")
    made = await _create(c, user, auth_header)
    await _set_user(user.id, is_active=False)

    assert (await c.get("/api/auth/me", headers=_key(made["key"]))).status_code == 401


async def test_must_reset_password_refuses_the_key_everywhere(c, make_user, auth_header, tmp_path):
    user = await make_user(username="resetme")
    made = await _create(c, user, auth_header)
    await _set_user(user.id, must_reset_password=True)

    # GET /api/auth/me is on the reset allow-list for a session; a key has no
    # business completing a reset, so it is refused there too.
    for path in ("/api/auth/me", "/api/library/audiobooks", "/api/files/audiobook/1"):
        r = await c.get(path, headers=_key(made["key"]))
        assert r.status_code == 403, path
        assert r.json()["detail"] == "password_reset_required", path


async def test_a_key_is_not_accepted_as_a_query_token(c, make_user, auth_header, db, tmp_path,
                                                     monkeypatch):
    user = await make_user(username="querier")
    made = await _create(c, user, auth_header)
    audio = tmp_path / "a.m4b"
    audio.write_bytes(b"0123456789")
    book = await _audiobook(db, audio)
    covers = tmp_path / "covers"
    covers.mkdir()
    (covers / "c.jpg").write_bytes(b"jpeg")
    monkeypatch.setattr(settings, "covers_dir", str(covers))

    for path in (f"/api/files/audiobook/{book.id}", "/api/files/covers/c.jpg"):
        r = await c.get(path, params={"token": made["key"]})
        assert r.status_code == 401, path


async def test_a_jwt_access_token_still_works_everywhere_a_key_cannot_go(c, make_user, auth_header):
    """The scope gate is for keys only: a session reaches the key routes."""
    user = await make_user(username="session_user")
    assert (await c.get("/api/auth/api-keys", headers=auth_header(user))).status_code == 200
    assert (await c.get("/api/library/ebooks", headers=auth_header(user))).status_code == 200


# ---------------------------------------------------------------------------
# What a key can reach
# ---------------------------------------------------------------------------

async def test_allowed_reads_work_with_a_key(c, make_user, auth_header, db):
    user = await make_user(username="ma_reader")
    made = await _create(c, user, auth_header)
    pair = await make_book_pair(db)
    h = _key(made["key"])

    me = await c.get("/api/auth/me", headers=h)
    assert me.status_code == 200 and me.json()["username"] == "ma_reader"

    listing = await c.get("/api/library/audiobooks", headers=h)
    assert listing.status_code == 200
    assert [b["id"] for b in listing.json()["items"]] == [pair.audiobook_id]

    detail = await c.get(f"/api/library/audiobooks/{pair.audiobook_id}", headers=h)
    assert detail.status_code == 200
    assert detail.json()["pair_id"] == pair.id

    # The file is not on disk, so there are no chapters -- but the route
    # answered, which is what is being pinned: chapters is mounted under the
    # `/api/library` include prefix, not its own router's.
    chapters = await c.get(f"/api/library/audiobooks/{pair.audiobook_id}/chapters", headers=h)
    assert chapters.status_code == 200 and chapters.json() == []

    assert (await c.get(f"/api/sync/position/pair/{pair.id}", headers=h)).status_code == 204
    positions = await c.get("/api/sync/positions", headers=h)
    assert positions.status_code == 200 and positions.json()["items"] == []
    # No sync map: the route ran and said so, rather than refusing the key.
    to_epub = await c.get(f"/api/sync/audio-to-epub/{pair.id}", headers=h,
                          params={"audio_ms": 1000})
    assert to_epub.status_code == 404
    assert to_epub.json()["detail"] == "No sync map found for this pair"


@pytest.mark.parametrize("method, path", [
    ("GET", "/api/auth/api-keys"),
    ("POST", "/api/auth/api-keys"),
    ("DELETE", "/api/auth/api-keys/1"),
    ("PUT", "/api/auth/me"),
    ("POST", "/api/auth/change-password"),
    ("POST", "/api/auth/logout"),
    ("POST", "/api/auth/logout-all"),
    ("GET", "/api/auth/media-token"),
    ("POST", "/api/auth/media-token/batch"),
    ("DELETE", "/api/auth/me"),
    ("DELETE", "/api/sync/position/pair/1"),
    ("GET", "/api/sync/progress"),
    ("GET", "/api/library/ebooks"),
    ("PATCH", "/api/library/audiobooks/1"),
    ("PUT", "/api/library/audiobooks/1/chapters"),
    ("GET", "/api/files/ebook/1"),
    ("GET", "/api/files/syncmap/1"),
])
async def test_a_key_is_refused_off_the_allow_list(c, make_user, auth_header, method, path):
    user = await make_user(username="ma_scoped", role="superadmin")
    made = await _create(c, user, auth_header)

    r = await c.request(method, path, headers=_key(made["key"]))

    assert r.status_code == 403, (method, path, r.text)
    assert r.json()["detail"] == SCOPE_DENIED
    # Nothing it tried changed the account.
    assert len(await _rows(user.id)) == 1
    assert (await _rows(user.id))[0].revoked_at is None


async def test_a_head_request_is_not_on_the_allow_list(c, make_user, auth_header):
    """Methods are matched exactly: HEAD is not GET. Fails closed."""
    user = await make_user(username="header")
    made = await _create(c, user, auth_header)
    r = await c.head("/api/auth/me", headers=_key(made["key"]))
    assert r.status_code in (403, 405)


async def test_audio_streams_with_a_key_including_a_range(c, make_user, auth_header, db, tmp_path):
    user = await make_user(username="streamer")
    made = await _create(c, user, auth_header)
    audio = tmp_path / "book.m4b"
    audio.write_bytes(b"0123456789abcdef")
    book = await _audiobook(db, audio)
    h = _key(made["key"])

    full = await c.get(f"/api/files/audiobook/{book.id}", headers=h)
    assert full.status_code == 200
    assert full.content == b"0123456789abcdef"

    part = await c.get(f"/api/files/audiobook/{book.id}", headers={**h, "Range": "bytes=4-7"})
    assert part.status_code == 206
    assert part.content == b"4567"
    assert part.headers["content-range"] == "bytes 4-7/16"


async def test_a_cover_is_served_with_a_key(c, make_user, auth_header, tmp_path, monkeypatch):
    user = await make_user(username="looker")
    made = await _create(c, user, auth_header)
    covers = tmp_path / "covers"
    covers.mkdir()
    (covers / "cover.jpg").write_bytes(b"jpeg-bytes")
    monkeypatch.setattr(settings, "covers_dir", str(covers))

    r = await c.get("/api/files/covers/cover.jpg", headers=_key(made["key"]))

    assert r.status_code == 200
    assert r.content == b"jpeg-bytes"


async def test_media_routes_refuse_dead_keys(c, make_user, auth_header, db, tmp_path):
    user = await make_user(username="deadstream")
    made = await _create(c, user, auth_header)
    audio = tmp_path / "book.m4b"
    audio.write_bytes(b"abc")
    book = await _audiobook(db, audio)
    url = f"/api/files/audiobook/{book.id}"

    assert (await c.get(url, headers=_key("tandem_nope"))).status_code == 401
    await _set_user(user.id, token_version=user.token_version + 5)
    assert (await c.get(url, headers=_key(made["key"]))).status_code == 401


async def test_last_used_is_recorded_at_most_every_five_minutes(c, make_user, auth_header, db,
                                                               tmp_path):
    user = await make_user(username="tracked")
    made = await _create(c, user, auth_header)
    h = _key(made["key"])

    assert (await c.get("/api/auth/me", headers=h)).status_code == 200
    (row,) = await _rows(user.id)
    first = row.last_used_at
    assert first is not None
    listed = (await c.get("/api/auth/api-keys", headers=auth_header(user))).json()
    assert listed[0]["last_used_at"] is not None

    await c.get("/api/auth/me", headers=h)
    assert (await _rows(user.id))[0].last_used_at == first

    long_ago = utcnow() - timedelta(minutes=10)
    async with async_session() as s:
        await s.execute(update(ApiKey).where(ApiKey.id == row.id).values(last_used_at=long_ago))
        await s.commit()
    # Through the media resolver too, which commits through its own get_db.
    audio = tmp_path / "x.m4b"
    audio.write_bytes(b"abc")
    book = await _audiobook(db, audio)
    assert (await c.get(f"/api/files/audiobook/{book.id}", headers=h)).status_code == 200
    assert (await _rows(user.id))[0].last_used_at > long_ago


def test_scope_check_fails_closed_without_a_matched_route():
    request = Request({"type": "http", "method": "GET", "path": "/api/auth/me",
                       "headers": [], "query_string": b""})
    assert auth.api_key_may_reach(request) is False


def _scoped_request(method, path, route_template, root_path=""):
    from types import SimpleNamespace

    return Request({
        "type": "http", "method": method, "path": path, "root_path": root_path,
        "headers": [], "query_string": b"",
        "route": SimpleNamespace(path_format=route_template),
    })


def test_scope_check_sees_through_a_root_path():
    request = _scoped_request("GET", "/tandem/api/auth/me", "/api/auth/me", root_path="/tandem")
    assert auth.api_key_may_reach(request) is True


@pytest.mark.parametrize("method, path, template", [
    ("POST", "/api/auth/me", "/api/auth/me"),            # right route, wrong method
    ("GET", "/api/auth/me/x", "/me/x"),                   # a path nothing listed matches
    ("GET", "/api/library/audiobooks/1/chapters/x", "/{book_id}/chapters/x"),
    ("GET", "/elsewhere/audiobooks/1/chapters", "/audiobooks/{book_id}/chapters"),
])
def test_scope_check_needs_method_template_and_path_to_agree(method, path, template):
    assert auth.api_key_may_reach(_scoped_request(method, path, template)) is False


def test_the_allow_list_is_what_issue_966_names():
    assert auth.API_KEY_ALLOWED_ROUTES == frozenset({
        ("GET", "/api/auth/me"),
        ("GET", "/api/library/audiobooks"),
        ("GET", "/api/library/audiobooks/{book_id}"),
        ("GET", "/api/library/audiobooks/{book_id}/chapters"),
        ("GET", "/api/files/audiobook/{audiobook_id}"),
        ("GET", "/api/files/covers/{filename}"),
        ("GET", "/api/sync/position/{scope}/{ident}"),
        ("PUT", "/api/sync/position/{scope}/{ident}"),
        ("GET", "/api/sync/positions"),
        ("GET", "/api/sync/audio-to-epub/{pair_id}"),
    })


# ---------------------------------------------------------------------------
# The Music Assistant write shapes (docs/position-sync-contract.md,
# "Headless clients")
# ---------------------------------------------------------------------------

MA_DEVICE = "music-assistant:test-instance"


async def test_music_assistant_writes_end_to_end(c, make_user, auth_header, db):
    user = await make_user(username="ma_listener")
    made = await _create(c, user, auth_header)
    pair = await make_book_pair(db)
    h = _key(made["key"])
    url = f"/api/sync/position/audiobook/{pair.audiobook_id}"

    # The reader was last used for this book: the pair's source is the ebook.
    seeded = await c.put(f"/api/sync/position/pair/{pair.id}", headers=auth_header(user), json={
        "source": "ebook", "epub_chapter": 2, "device_id": "web",
        "captured_at": "2025-01-01T10:00:00Z",
    })
    assert seeded.status_code == 200, seeded.text

    # A heartbeat omits `source`: it moves the audio position and leaves the
    # format the clients open next alone. It lands on the pair record.
    beat = await c.put(url, headers=h, json={
        "audio_position_ms": 60_000, "device_id": MA_DEVICE,
        "captured_at": "2025-01-01T11:00:00Z",
    })
    assert beat.status_code == 200, beat.text
    assert beat.json()["scope"] == "pair"
    assert beat.json()["book_pair_id"] == pair.id
    assert beat.json()["source"] == "ebook"
    assert beat.json()["audio_position_ms"] == 60_000

    # The user pressed play in Music Assistant: that write claims the format.
    play = await c.put(url, headers=h, json={
        "source": "audiobook", "audio_position_ms": 61_000, "device_id": MA_DEVICE,
        "captured_at": "2025-01-01T11:01:00Z",
    })
    assert play.status_code == 200, play.text
    assert play.json()["source"] == "audiobook"

    # A sample older than what is stored is stale: 409 with the server's
    # position, which the client adopts.
    stale = await c.put(url, headers=h, json={
        "audio_position_ms": 5_000, "device_id": MA_DEVICE,
        "captured_at": "2025-01-01T10:30:00Z",
    })
    assert stale.status_code == 409, stale.text
    assert stale.json()["audio_position_ms"] == 61_000

    # Only writes fold onto the pair. A read at the audiobook's own scope
    # answers for the standalone record, which a paired book does not have, so
    # the client resumes from the pair scope: the audiobook detail names it,
    # and so does every write's response.
    assert (await c.get(url, headers=h)).status_code == 204
    detail = await c.get(f"/api/library/audiobooks/{pair.audiobook_id}", headers=h)
    assert detail.json()["pair_id"] == pair.id
    read = await c.get(f"/api/sync/position/pair/{pair.id}", headers=h)
    assert read.json()["audio_position_ms"] == 61_000
    async with async_session() as s:
        from models.bookmark import Bookmark
        count = (await s.execute(
            select(func.count()).select_from(Bookmark).where(Bookmark.user_id == user.id)
        )).scalar_one()
    assert count == 1


# -- Making a key re-checks the password ------------------------------------
#
# A key outlives the session that made it: a per-device sign-out does not end
# it. Without this, a stolen 24 h access token could mint itself a credential
# that never expires, which is the same reason change-password and account
# deletion ask for the password again (#264).

async def test_create_needs_the_password(c, make_user, auth_header):
    user = await make_user()
    r = await c.post("/api/auth/api-keys", headers=auth_header(user), json={"name": "MA"})
    assert r.status_code == 422
    assert await _rows(user.id) == []


async def test_create_refuses_a_wrong_password_and_audits_it(c, make_user, auth_header):
    from models.audit_log import AuditLog
    from database import async_session
    from sqlalchemy import select

    user = await make_user()
    r = await c.post("/api/auth/api-keys", headers=auth_header(user),
                     json={"name": "MA", "password": "not-the-password"})
    assert r.status_code == 403
    assert r.json()["detail"] == "Password is incorrect"
    assert await _rows(user.id) == []
    async with async_session() as s:
        actions = (await s.execute(select(AuditLog.action))).scalars().all()
    assert "api_key_create_failed" in actions


async def test_wrong_passwords_lock_key_creation_like_a_password_change(c, make_user, auth_header):
    from rate_limit import failed_password_changes

    user = await make_user()
    for _ in range(failed_password_changes.limit):
        r = await c.post("/api/auth/api-keys", headers=auth_header(user),
                         json={"name": "MA", "password": "wrong"})
        assert r.status_code == 403
    # Locked: even the right password is answered 429, so it is no oracle.
    locked = await c.post("/api/auth/api-keys", headers=auth_header(user),
                          json={"name": "MA", "password": PASSWORD})
    assert locked.status_code == 429
    assert "Retry-After" in locked.headers
    assert await _rows(user.id) == []


async def test_the_create_response_is_not_cacheable(c, make_user, auth_header):
    user = await make_user()
    r = await c.post("/api/auth/api-keys", headers=auth_header(user),
                     json={"name": "MA", "password": PASSWORD})
    assert r.status_code == 201
    assert r.headers["cache-control"] == "no-store"


# -- Expiry ------------------------------------------------------------------

@pytest.mark.parametrize("days", [30, 90, 180, 365])
async def test_a_key_can_be_given_an_expiry(c, make_user, auth_header, days):
    from datetime import timedelta
    from utils import utcnow

    user = await make_user()
    before = utcnow()
    r = await c.post("/api/auth/api-keys", headers=auth_header(user),
                     json={"name": "MA", "password": PASSWORD, "expires_in_days": days})
    assert r.status_code == 201, r.text
    row = (await _rows(user.id))[0]
    assert before + timedelta(days=days) <= row.expires_at <= utcnow() + timedelta(days=days)
    assert r.json()["expires_at"] is not None
    listed = (await c.get("/api/auth/api-keys", headers=auth_header(user))).json()
    assert listed[0]["expires_at"] == r.json()["expires_at"]


@pytest.mark.parametrize("body", [{}, {"expires_in_days": None}])
async def test_a_key_with_no_expiry_never_expires(c, make_user, auth_header, body):
    user = await make_user()
    r = await c.post("/api/auth/api-keys", headers=auth_header(user),
                     json={"name": "MA", "password": PASSWORD, **body})
    assert r.status_code == 201, r.text
    assert r.json()["expires_at"] is None
    assert (await _rows(user.id))[0].expires_at is None


@pytest.mark.parametrize("days", [0, -1, 1, 45, 366, 100000, "soon"])
async def test_only_the_offered_lifetimes_are_accepted(c, make_user, auth_header, days):
    user = await make_user()
    r = await c.post("/api/auth/api-keys", headers=auth_header(user),
                     json={"name": "MA", "password": PASSWORD, "expires_in_days": days})
    assert r.status_code == 422
    assert await _rows(user.id) == []


async def test_an_expired_key_is_401_everywhere_but_stays_listed(c, make_user, auth_header, db, tmp_path):
    from datetime import timedelta
    from sqlalchemy import update
    from database import async_session
    from models.api_key import ApiKey
    from utils import utcnow

    user = await make_user()
    made = (await c.post("/api/auth/api-keys", headers=auth_header(user),
                         json={"name": "MA", "password": PASSWORD, "expires_in_days": 30})).json()
    book = await _audiobook(db, tmp_path / "book.m4b")
    assert (await c.get("/api/auth/me", headers=_key(made["key"]))).status_code == 200

    async with async_session() as s:
        await s.execute(update(ApiKey).where(ApiKey.id == made["id"])
                        .values(expires_at=utcnow() - timedelta(seconds=1)))
        await s.commit()

    for path in ("/api/auth/me", f"/api/files/audiobook/{book.id}"):
        r = await c.get(path, headers=_key(made["key"]))
        assert r.status_code == 401, path
    # Still in the list, so its owner can see why the app stopped and revoke it.
    listed = (await c.get("/api/auth/api-keys", headers=auth_header(user))).json()
    assert [k["id"] for k in listed] == [made["id"]]


async def test_a_key_dies_when_its_account_becomes_the_demo_account(c, make_user, auth_header, db, tmp_path):
    """The demo account may hold no key (#963). One made while the account was
    an ordinary user must not survive the switch -- its owner could not even
    revoke it, because the demo account is refused on the key endpoints."""
    user = await make_user(username="soon_demo")
    made = await _create(c, user, auth_header)
    book = await _audiobook(db, tmp_path / "book.m4b")
    assert (await c.get("/api/auth/me", headers=_key(made["key"]))).status_code == 200

    await _set_user(user.id, role="demo")

    for path in ("/api/auth/me", "/api/library/audiobooks", f"/api/files/audiobook/{book.id}"):
        r = await c.get(path, headers=_key(made["key"]))
        assert r.status_code == 401, path


# --- which client a key is used by (Play on speaker) -----------------------

async def _put_position(c, headers, audiobook_id, device_id, ms=1000):
    from datetime import datetime, timezone
    return await c.put(f"/api/sync/position/audiobook/{audiobook_id}", headers=headers, json={
        "audio_position_ms": ms, "device_id": device_id, "device_name": "Music Assistant",
        "captured_at": datetime.now(timezone.utc).isoformat(),
    })


async def test_a_key_write_records_the_client_that_used_the_key(c, make_user, auth_header, db):
    """The Music Assistant provider names itself `music-assistant:<instance>`
    on every write. Remembering that on the key is what later tells the server
    whose provider instance it is, after other devices have written."""
    from models.api_key import ApiKey

    user = await make_user(username="ma_writer")
    made = await _create(c, user, auth_header)
    pair = await make_book_pair(db)

    r = await _put_position(c, _key(made["key"]), pair.audiobook_id, "music-assistant:tandem--abc")
    assert r.status_code == 200

    db.expire_all()
    row = (await db.execute(select(ApiKey).where(ApiKey.id == made["id"]))).scalar_one()
    assert row.client_id == "music-assistant:tandem--abc"


async def test_a_refused_stale_key_write_still_records_the_client(c, make_user, auth_header, db):
    from models.api_key import ApiKey

    user = await make_user(username="ma_stale")
    made = await _create(c, user, auth_header)
    pair = await make_book_pair(db)
    # The browser is further along and wrote later.
    newer = await _put_position(c, auth_header(user), pair.audiobook_id, "web-device", ms=90_000)
    assert newer.status_code == 200
    from datetime import datetime, timedelta, timezone
    stale = await c.put(f"/api/sync/position/audiobook/{pair.audiobook_id}", headers=_key(made["key"]), json={
        "audio_position_ms": 1000, "device_id": "music-assistant:tandem--abc",
        "captured_at": (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat(),
    })
    assert stale.status_code == 409

    db.expire_all()
    row = (await db.execute(select(ApiKey).where(ApiKey.id == made["id"]))).scalar_one()
    assert row.client_id == "music-assistant:tandem--abc"


async def test_a_session_write_records_no_client_on_any_key(c, make_user, auth_header, db):
    from models.api_key import ApiKey

    user = await make_user(username="ma_session")
    made = await _create(c, user, auth_header)
    pair = await make_book_pair(db)
    r = await _put_position(c, auth_header(user), pair.audiobook_id, "music-assistant:forged")
    assert r.status_code == 200

    db.expire_all()
    row = (await db.execute(select(ApiKey).where(ApiKey.id == made["id"]))).scalar_one()
    assert row.client_id is None
