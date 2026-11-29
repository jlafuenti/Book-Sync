"""The Tandem HTTP client: auth header, paging, typed results, and key hygiene."""

from __future__ import annotations

from datetime import UTC, datetime

import aiohttp
import pytest

from fake_tandem import API_KEY, FakeTandem, book, position
from tandem.client import (
    TandemAuthError,
    TandemClient,
    TandemConnectionError,
    TandemError,
    TandemNotFoundError,
    normalize_base_url,
)


@pytest.fixture
def client(http_session: aiohttp.ClientSession, base_url: str) -> TandemClient:
    return TandemClient(http_session, base_url, API_KEY)


# -- base URL ------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("https://tandem.example.com", "https://tandem.example.com"),
        ("https://tandem.example.com/", "https://tandem.example.com"),
        ("  http://192.0.2.10:8000//  ", "http://192.0.2.10:8000"),
        ("https://tandem.example.com/books/", "https://tandem.example.com/books"),
    ],
)
def test_base_url_is_trimmed(raw: str, expected: str) -> None:
    assert normalize_base_url(raw) == expected


@pytest.mark.parametrize(
    "raw",
    [
        "",
        "tandem.example.com",
        "ftp://tandem.example.com",
        "https://",
        "https://user:pw@tandem.example.com",
        "https://tandem.example.com/?token=abc",
        "https://tandem.example.com/#frag",
    ],
)
def test_bad_base_urls_are_refused(raw: str) -> None:
    with pytest.raises(ValueError):
        normalize_base_url(raw)


def test_a_refused_url_is_not_echoed_back() -> None:
    # A URL with userinfo carries a password; the error must not repeat it.
    with pytest.raises(ValueError) as exc:
        normalize_base_url("https://user:hunter2@tandem.example.com")
    assert "hunter2" not in str(exc.value)


def test_an_empty_key_is_refused(http_session: aiohttp.ClientSession) -> None:
    with pytest.raises(ValueError):
        TandemClient(http_session, "https://tandem.example.com", "  ")


def test_the_key_is_not_in_the_repr(http_session: aiohttp.ClientSession) -> None:
    c = TandemClient(http_session, "https://tandem.example.com", API_KEY)
    assert API_KEY not in repr(c)


# -- auth ----------------------------------------------------------------------


async def test_every_request_sends_the_bearer_header(
    client: TandemClient, tandem: FakeTandem
) -> None:
    tandem.books = [book(1)]
    await client.get_me()
    await client.get_audiobook("1")
    assert tandem.requests
    for req in tandem.requests:
        assert req.headers["Authorization"] == f"Bearer {API_KEY}"


async def test_the_key_never_appears_in_a_url(client: TandemClient, tandem: FakeTandem) -> None:
    tandem.books = [book(1)]
    tandem.covers = {"audiobook_1.jpg": b"jpg"}
    await client.get_me()
    async for _ in client.iter_audiobooks():
        pass
    await client.get_audiobook("1")
    await client.get_chapters("1")
    await client.get_position("audiobook", 1)
    await client.put_audiobook_position("1", {"audio_position_ms": 1000})
    await client.get_cover("audiobook_1.jpg")
    async with client.open_audio("1", "bytes=0-9") as resp:
        await resp.read()
    for req in tandem.requests:
        assert API_KEY not in req.path
        assert all(API_KEY not in v for v in req.query.values())
        assert "token" not in req.query


async def test_me_returns_the_user(client: TandemClient) -> None:
    me = await client.get_me()
    assert me["username"] == "reader"


@pytest.mark.parametrize("status", [401, 403])
async def test_401_and_403_raise_the_auth_error(
    client: TandemClient, tandem: FakeTandem, status: int
) -> None:
    tandem.fail[("GET", "/api/auth/me")] = status
    with pytest.raises(TandemAuthError) as exc:
        await client.get_me()
    assert exc.value.status == status


async def test_a_wrong_key_is_an_auth_error(
    http_session: aiohttp.ClientSession, base_url: str
) -> None:
    wrong = "tandem_" + "y" * 24
    c = TandemClient(http_session, base_url, wrong)
    with pytest.raises(TandemAuthError) as exc:
        await c.get_me()
    assert wrong not in str(exc.value)


async def test_errors_name_method_path_and_status_only(
    client: TandemClient, tandem: FakeTandem
) -> None:
    tandem.fail[("GET", "/api/library/audiobooks/{book_id}")] = 500
    tandem.books = [book(1)]
    with pytest.raises(TandemError) as exc:
        await client.get_audiobook("1")
    message = str(exc.value)
    assert "GET" in message
    assert "/api/library/audiobooks/1" in message
    assert "500" in message
    assert API_KEY not in message
    assert "Bearer" not in message


async def test_unreachable_server_is_a_connection_error(
    http_session: aiohttp.ClientSession,
) -> None:
    # Port 9 on the loopback: nothing listens there in a test environment.
    c = TandemClient(http_session, "http://127.0.0.1:9", API_KEY)
    with pytest.raises(TandemConnectionError) as exc:
        await c.get_me()
    assert API_KEY not in str(exc.value)
    assert exc.value.status is None


# -- library -------------------------------------------------------------------


async def test_iter_audiobooks_walks_every_page(client: TandemClient, tandem: FakeTandem) -> None:
    tandem.books = [book(i) for i in range(1, 8)]
    seen = [row["id"] async for row in client.iter_audiobooks(page_size=3)]
    assert seen == [1, 2, 3, 4, 5, 6, 7]
    pages = [r.query["page"] for r in tandem.requests if r.path == "/api/library/audiobooks"]
    assert pages == ["1", "2", "3"]
    assert all(
        r.query["limit"] == "3" for r in tandem.requests if r.path == "/api/library/audiobooks"
    )


async def test_iter_audiobooks_on_an_empty_library(
    client: TandemClient, tandem: FakeTandem
) -> None:
    assert [row async for row in client.iter_audiobooks()] == []
    assert len([r for r in tandem.requests if r.path == "/api/library/audiobooks"]) == 1


async def test_iter_audiobooks_stops_on_an_empty_page(
    client: TandemClient, tandem: FakeTandem
) -> None:
    # A total that overstates the rows must not loop forever.
    tandem.books = [book(1)]
    tandem.total_override = 1000
    rows = [row async for row in client.iter_audiobooks(page_size=1)]
    assert [r["id"] for r in rows] == [1]


async def test_get_audiobook_includes_pair_id(client: TandemClient, tandem: FakeTandem) -> None:
    tandem.books = [book(4)]
    tandem.pair_ids = {4: 40}
    detail = await client.get_audiobook("4")
    assert detail["pair_id"] == 40


async def test_get_audiobook_404_is_not_found(client: TandemClient) -> None:
    with pytest.raises(TandemNotFoundError):
        await client.get_audiobook("999")


async def test_get_chapters(client: TandemClient, tandem: FakeTandem) -> None:
    tandem.books = [book(1)]
    tandem.chapters = {1: [{"id": 0, "start_time": 0.0, "end_time": 10.5, "title": "One"}]}
    assert await client.get_chapters("1") == tandem.chapters[1]


# -- positions -----------------------------------------------------------------


async def test_get_position_204_is_none(client: TandemClient) -> None:
    assert await client.get_position("audiobook", 3) is None


async def test_get_position_returns_the_record(client: TandemClient, tandem: FakeTandem) -> None:
    tandem.positions[("pair", 40)] = {"audio_position_ms": 5000, "is_completed": False}
    assert (await client.get_position("pair", 40))["audio_position_ms"] == 5000


async def test_iter_positions_walks_every_page(client: TandemClient, tandem: FakeTandem) -> None:
    for i in range(1, 6):
        tandem.positions[("audiobook", i)] = position("audiobook", i)
    seen = [row["audiobook_id"] async for row in client.iter_positions(page_size=2)]
    assert seen == [1, 2, 3, 4, 5]
    listed = [r for r in tandem.requests if r.path == "/api/sync/positions"]
    assert [r.query["page"] for r in listed] == ["1", "2", "3"]
    assert all(r.query["limit"] == "2" for r in listed)


async def test_iter_positions_with_none(client: TandemClient, tandem: FakeTandem) -> None:
    assert [row async for row in client.iter_positions()] == []
    assert len([r for r in tandem.requests if r.path == "/api/sync/positions"]) == 1


async def test_iter_positions_stops_on_an_empty_page(
    client: TandemClient, tandem: FakeTandem
) -> None:
    tandem.positions[("audiobook", 1)] = position("audiobook", 1)
    tandem.total_override = 1000
    assert len([row async for row in client.iter_positions(page_size=1)]) == 1


async def test_iter_positions_errors_are_typed(client: TandemClient, tandem: FakeTandem) -> None:
    tandem.fail[("GET", "/api/sync/positions")] = 401
    with pytest.raises(TandemAuthError) as exc:
        _ = [row async for row in client.iter_positions()]
    assert str(exc.value) == "Tandem GET /api/sync/positions answered HTTP 401"


async def test_put_position_accepted(client: TandemClient, tandem: FakeTandem) -> None:
    tandem.books = [book(1)]
    body = {
        "audio_position_ms": 1234,
        "captured_at": datetime(2026, 1, 2, tzinfo=UTC).isoformat(),
    }
    result = await client.put_audiobook_position("1", body)
    assert result.accepted is True
    assert result.position["audio_position_ms"] == 1234
    put = [r for r in tandem.requests if r.method == "PUT"][-1]
    assert put.path == "/api/sync/position/audiobook/1"
    assert put.body == body


async def test_put_position_409_is_a_typed_result_not_an_error(
    client: TandemClient, tandem: FakeTandem
) -> None:
    tandem.conflict_body = {"audio_position_ms": 99000, "is_completed": False}
    result = await client.put_audiobook_position("1", {"audio_position_ms": 1})
    assert result.accepted is False
    assert result.position["audio_position_ms"] == 99000


# -- files ---------------------------------------------------------------------


async def test_get_cover_returns_bytes(client: TandemClient, tandem: FakeTandem) -> None:
    tandem.covers = {"audiobook_1.jpg": b"\xff\xd8jpeg"}
    assert await client.get_cover("audiobook_1.jpg") == b"\xff\xd8jpeg"


async def test_get_cover_quotes_the_filename(client: TandemClient, tandem: FakeTandem) -> None:
    tandem.covers = {"a b.jpg": b"x"}
    assert await client.get_cover("a b.jpg") == b"x"
    with pytest.raises(ValueError):
        await client.get_cover("../secret")


async def test_open_audio_forwards_range(client: TandemClient, tandem: FakeTandem) -> None:
    tandem.books = [book(1)]
    async with client.open_audio("1", "bytes=10-19") as resp:
        assert resp.status == 206
        assert resp.headers["Content-Range"].startswith("bytes 10-19/")
        assert len(await resp.read()) == 10
    audio = [r for r in tandem.requests if r.path == "/api/files/audiobook/1"][-1]
    assert audio.headers["Range"] == "bytes=10-19"


async def test_open_audio_without_range(client: TandemClient, tandem: FakeTandem) -> None:
    tandem.books = [book(1)]
    async with client.open_audio("1", None) as resp:
        assert resp.status == 200
    audio = [r for r in tandem.requests if r.path == "/api/files/audiobook/1"][-1]
    assert "Range" not in audio.headers


async def test_ids_are_validated_before_they_reach_a_path(client: TandemClient) -> None:
    for bad in ("1/../../auth", "abc", "", "-1"):
        with pytest.raises(TandemNotFoundError):
            await client.get_audiobook(bad)
