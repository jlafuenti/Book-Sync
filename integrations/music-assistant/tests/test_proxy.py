"""The local stream proxy: ffmpeg gets a key-free local URL, Tandem gets the header."""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator

import aiohttp
import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

from fake_tandem import API_KEY, AUDIO_BYTES, FakeTandem, book
from tandem.client import TandemClient
from tandem.proxy import StreamTokens, proxy_audio

LOGGER = logging.getLogger("test.proxy")


class FakeClock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


@pytest.fixture
def tokens(clock: FakeClock) -> StreamTokens:
    return StreamTokens(ttl_s=600, clock=clock)


@pytest.fixture
async def proxy_url(
    tandem: FakeTandem,
    base_url: str,
    http_session: aiohttp.ClientSession,
    tokens: StreamTokens,
) -> AsyncIterator[str]:
    tandem.books = [book(1)]
    client = TandemClient(http_session, base_url, API_KEY)

    async def handler(request: web.Request) -> web.StreamResponse:
        return await proxy_audio(request, tokens=tokens, client=client, logger=LOGGER)

    app = web.Application()
    app.router.add_route("*", "/stream", handler)
    server = TestServer(app)
    await server.start_server()
    try:
        yield str(server.make_url("/stream"))
    finally:
        await server.close()


# -- tokens --------------------------------------------------------------------


def test_tokens_resolve_to_their_book(tokens: StreamTokens) -> None:
    t = tokens.issue("1")
    assert tokens.resolve(t) == "1"
    assert tokens.resolve("nope") is None
    assert tokens.resolve("") is None


def test_tokens_are_unguessable_and_unique(tokens: StreamTokens) -> None:
    issued = {tokens.issue("1") for _ in range(50)}
    assert len(issued) == 50
    assert all(len(t) >= 32 for t in issued)
    assert all(API_KEY not in t for t in issued)


def test_tokens_expire_and_use_extends_them(tokens: StreamTokens, clock: FakeClock) -> None:
    t = tokens.issue("1")
    clock.now += 500
    assert tokens.resolve(t) == "1"  # extends to now + ttl
    clock.now += 500
    assert tokens.resolve(t) == "1"
    clock.now += 601
    assert tokens.resolve(t) is None


def test_issue_prunes_expired_tokens(tokens: StreamTokens, clock: FakeClock) -> None:
    for _ in range(10):
        tokens.issue("1")
    clock.now += 601
    tokens.issue("2")
    assert len(tokens) == 1


def test_clear(tokens: StreamTokens) -> None:
    t = tokens.issue("1")
    tokens.clear()
    assert tokens.resolve(t) is None


# -- handler -------------------------------------------------------------------


async def test_full_get_is_proxied_with_the_header(
    proxy_url: str, tokens: StreamTokens, tandem: FakeTandem
) -> None:
    t = tokens.issue("1")
    async with aiohttp.ClientSession() as s, s.get(proxy_url, params={"t": t}) as resp:
        assert resp.status == 200
        assert resp.headers["Content-Type"] == "audio/mp4"
        assert resp.headers["Content-Length"] == str(len(AUDIO_BYTES))
        assert resp.headers["Accept-Ranges"] == "bytes"
        assert await resp.read() == AUDIO_BYTES
    upstream = [r for r in tandem.requests if r.path == "/api/files/audiobook/1"][-1]
    assert upstream.headers["Authorization"] == f"Bearer {API_KEY}"
    assert "t" not in upstream.query


async def test_range_is_forwarded_both_ways(
    proxy_url: str, tokens: StreamTokens, tandem: FakeTandem
) -> None:
    t = tokens.issue("1")
    async with (
        aiohttp.ClientSession() as s,
        s.get(proxy_url, params={"t": t}, headers={"Range": "bytes=100-199"}) as resp,
    ):
        assert resp.status == 206
        assert resp.headers["Content-Range"] == f"bytes 100-199/{len(AUDIO_BYTES)}"
        assert resp.headers["Content-Length"] == "100"
        assert await resp.read() == AUDIO_BYTES[100:200]
    upstream = [r for r in tandem.requests if r.path == "/api/files/audiobook/1"][-1]
    assert upstream.headers["Range"] == "bytes=100-199"


async def test_open_ended_range(proxy_url: str, tokens: StreamTokens) -> None:
    t = tokens.issue("1")
    async with (
        aiohttp.ClientSession() as s,
        s.get(proxy_url, params={"t": t}, headers={"Range": "bytes=16000-"}) as resp,
    ):
        assert resp.status == 206
        assert await resp.read() == AUDIO_BYTES[16000:]


async def test_out_of_range_is_416(proxy_url: str, tokens: StreamTokens) -> None:
    t = tokens.issue("1")
    async with (
        aiohttp.ClientSession() as s,
        s.get(proxy_url, params={"t": t}, headers={"Range": "bytes=999999-"}) as resp,
    ):
        assert resp.status == 416


@pytest.mark.parametrize("query", [{}, {"t": ""}, {"t": "not-issued"}])
async def test_unknown_token_is_404_and_never_reaches_tandem(
    proxy_url: str, tandem: FakeTandem, query: dict[str, str]
) -> None:
    before = len(tandem.requests)
    async with aiohttp.ClientSession() as s, s.get(proxy_url, params=query) as resp:
        assert resp.status == 404
    assert len(tandem.requests) == before


async def test_non_get_is_refused(proxy_url: str, tokens: StreamTokens) -> None:
    t = tokens.issue("1")
    async with aiohttp.ClientSession() as s, s.post(proxy_url, params={"t": t}) as resp:
        assert resp.status == 405


async def test_upstream_auth_failure_is_502_without_the_key(
    proxy_url: str, tokens: StreamTokens, tandem: FakeTandem, caplog: pytest.LogCaptureFixture
) -> None:
    tandem.fail[("GET", "/api/files/audiobook/{audiobook_id}")] = 401
    t = tokens.issue("1")
    with caplog.at_level(logging.DEBUG):
        async with aiohttp.ClientSession() as s, s.get(proxy_url, params={"t": t}) as resp:
            assert resp.status == 502
            assert API_KEY not in await resp.text()
    ours = "\n".join(r.getMessage() for r in caplog.records if r.name == LOGGER.name)
    assert "401" in ours
    assert API_KEY not in caplog.text
    # The access log of whatever server hosts the route may show the URL; ours does not.
    assert t not in ours


async def test_upstream_404_is_404(proxy_url: str, tokens: StreamTokens) -> None:
    t = tokens.issue("999")
    async with aiohttp.ClientSession() as s, s.get(proxy_url, params={"t": t}) as resp:
        assert resp.status == 404


async def test_unreachable_tandem_is_502(
    http_session: aiohttp.ClientSession, tokens: StreamTokens
) -> None:
    client = TandemClient(http_session, "http://127.0.0.1:9", API_KEY)

    async def handler(request: web.Request) -> web.StreamResponse:
        return await proxy_audio(request, tokens=tokens, client=client, logger=LOGGER)

    app = web.Application()
    app.router.add_get("/stream", handler)
    server = TestServer(app)
    await server.start_server()
    try:
        t = tokens.issue("1")
        async with (
            aiohttp.ClientSession() as s,
            s.get(server.make_url("/stream"), params={"t": t}) as resp,
        ):
            assert resp.status == 502
    finally:
        await server.close()


async def test_the_body_is_streamed_in_chunks(
    tandem: FakeTandem,
    base_url: str,
    http_session: aiohttp.ClientSession,
    tokens: StreamTokens,
) -> None:
    # A small chunk size forces several writes; the result must still be byte-exact.
    tandem.books = [book(1)]
    client = TandemClient(http_session, base_url, API_KEY)

    async def handler(request: web.Request) -> web.StreamResponse:
        return await proxy_audio(
            request, tokens=tokens, client=client, logger=LOGGER, chunk_size=1000
        )

    app = web.Application()
    app.router.add_get("/stream", handler)
    server = TestServer(app)
    await server.start_server()
    try:
        t = tokens.issue("1")
        async with (
            aiohttp.ClientSession() as s,
            s.get(server.make_url("/stream"), params={"t": t}) as resp,
        ):
            assert await resp.read() == AUDIO_BYTES
    finally:
        await server.close()


@pytest.mark.parametrize(
    "error", [ConnectionError("Connection lost"), ConnectionResetError(104, "reset")]
)
async def test_a_reader_that_goes_away_is_not_an_error(
    tandem: FakeTandem,
    base_url: str,
    http_session: aiohttp.ClientSession,
    tokens: StreamTokens,
    monkeypatch: pytest.MonkeyPatch,
    error: Exception,
) -> None:
    # A pause or a seek closes ffmpeg's connection mid-body. Seen on a real Music
    # Assistant as a bare ``ConnectionError: Connection lost`` from the write, which
    # must end the request quietly instead of escaping as a logged traceback.
    tandem.books = [book(1)]
    client = TandemClient(http_session, base_url, API_KEY)
    escaped: list[BaseException] = []

    async def lost(self: web.StreamResponse, data: bytes) -> None:
        raise error

    monkeypatch.setattr(web.StreamResponse, "write", lost)

    async def handler(request: web.Request) -> web.StreamResponse:
        try:
            return await proxy_audio(request, tokens=tokens, client=client, logger=LOGGER)
        except BaseException as err:
            escaped.append(err)
            raise

    app = web.Application()
    app.router.add_get("/stream", handler)
    server = TestServer(app)
    await server.start_server()
    try:
        t = tokens.issue("1")
        async with (
            aiohttp.ClientSession() as s,
            s.get(server.make_url("/stream"), params={"t": t}) as resp,
        ):
            assert resp.status == 200
    finally:
        await server.close()
    assert escaped == []
