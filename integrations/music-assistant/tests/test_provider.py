"""Glue tests: the provider against a fake Tandem, real models, and a stub mass.

The models are the real music-assistant-models package. The server-side base class is
tests/ma_stub (Music Assistant is not on PyPI); see its docstring for what it mirrors.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator, Callable, Coroutine
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import aiohttp
import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer
from music_assistant_models.config_entries import ProviderConfig
from music_assistant_models.enums import (
    ContentType,
    MediaType,
    ProviderFeature,
    ProviderType,
    StreamType,
)
from music_assistant_models.errors import LoginFailed, MediaNotFoundError, SetupFailedError
from music_assistant_models.media_items import Audiobook, MediaItemCollection
from music_assistant_models.provider import ProviderManifest

from fake_tandem import API_KEY, AUDIO_BYTES, FakeTandem, book, position
from tandem import provider as provider_module
from tandem import setup
from tandem.constants import CONF_API_KEY, CONF_URL, CONF_USERNAME
from tandem.provider import RESET_GRACE_S, TandemProvider

PACKAGE = Path(__file__).parent.parent / "tandem"
STREAM_BASE = "http://198.51.100.5:8097"
INSTANCE = "tandem--test1"


class FakeStreams:
    base_url = STREAM_BASE

    def __init__(self) -> None:
        self.routes: dict[str, Callable[..., Any]] = {}

    def register_dynamic_route(
        self, path: str, handler: Callable[..., Any], method: str = "*"
    ) -> Callable[[], None]:
        if path in self.routes:
            raise RuntimeError(f"Route {path} already registered.")
        self.routes[path] = handler
        return lambda: self.routes.pop(path, None)


class FakeAudiobooks:
    """``mass.music.audiobooks``: just the library the stub's sync_library fills."""

    def __init__(self) -> None:
        self.library: dict[str, Audiobook] = {}  # provider item id -> library item

    async def add_item_to_library(self, item: Audiobook) -> Audiobook:
        library_item = Audiobook.from_dict(item.to_dict())
        library_item.item_id = str(len(self.library) + 100)
        library_item.provider = "library"
        self.library[item.item_id] = library_item
        return library_item


class FakeMusic:
    """``mass.music``: the playlog calls, with the real signatures (v2.10.14).

    Like the real controller, a call without ``provider_instance_id`` is forwarded to the
    owning provider's ``on_played`` (the real one does it in a task; here it is awaited,
    so a test sees the write it causes). A call with it is not: that is how a provider
    reports its own account's progress without being told about it again.
    """

    def __init__(self, mass: FakeMass) -> None:
        self._mass = mass
        self.audiobooks = FakeAudiobooks()
        self.calls: list[tuple[str, str, dict[str, Any]]] = []
        self.fail_with: Exception | None = None
        # Provider item ids with a playlog row, as get_playlog_provider_item_ids returns
        # them. Playback through Music Assistant adds rows without any call seen here.
        self.playlog: set[str] = set()

    async def get_playlog_provider_item_ids(
        self, provider_instance_id: str, limit: int = 0, userid: str | None = None
    ) -> list[tuple[MediaType, str]]:
        assert provider_instance_id == INSTANCE
        if self.fail_with is not None:
            raise self.fail_with
        return [(MediaType.AUDIOBOOK, item_id) for item_id in sorted(self.playlog)]

    async def get_library_item_by_prov_id(
        self, media_type: MediaType, item_id: str, provider_instance_id_or_domain: str
    ) -> Audiobook | None:
        assert media_type == MediaType.AUDIOBOOK
        assert provider_instance_id_or_domain == INSTANCE
        return self.audiobooks.library.get(item_id)

    async def mark_item_played(
        self,
        media_item: Audiobook,
        fully_played: bool = True,
        seconds_played: int | None = None,
        is_playing: bool = False,
        userid: str | None = None,
        queue_id: str | None = None,
        user_initiated: bool = True,
        skip_artist_ids: list[str] | None = None,
        playback_speed: float | None = None,
        provider_instance_id: str | None = None,
    ) -> None:
        if self.fail_with is not None:
            raise self.fail_with
        self.calls.append(
            (
                "played",
                self._prov_item_id(media_item),
                {
                    "fully_played": fully_played,
                    "seconds_played": seconds_played,
                    "user_initiated": user_initiated,
                    "provider_instance_id": provider_instance_id,
                },
            )
        )
        self.playlog.add(self._prov_item_id(media_item))
        if not provider_instance_id:
            await self._forward(media_item, fully_played, seconds_played or 0, is_playing)

    async def mark_item_unplayed(
        self,
        media_item: Audiobook,
        userid: str | None = None,
        provider_instance_id: str | None = None,
    ) -> None:
        if self.fail_with is not None:
            raise self.fail_with
        self.calls.append(
            (
                "unplayed",
                self._prov_item_id(media_item),
                {"provider_instance_id": provider_instance_id},
            )
        )
        self.playlog.discard(self._prov_item_id(media_item))
        if not provider_instance_id:
            await self._forward(media_item, False, 0, False)

    @staticmethod
    def _prov_item_id(media_item: Audiobook) -> str:
        (mapping,) = media_item.provider_mappings
        return mapping.item_id

    async def _forward(
        self, media_item: Audiobook, fully_played: bool, position: int, is_playing: bool
    ) -> None:
        for mapping in media_item.provider_mappings:
            prov = self._mass.providers.get(mapping.provider_instance)
            if prov is not None:
                await prov.on_played(
                    media_type=media_item.media_type,
                    prov_item_id=mapping.item_id,
                    fully_played=fully_played,
                    position=position,
                    media_item=media_item,
                    is_playing=is_playing,
                )


class FakeMass:
    def __init__(self, session: aiohttp.ClientSession) -> None:
        self.http_session = session
        self.streams = FakeStreams()
        self.music = FakeMusic(self)
        self.providers: dict[str, Any] = {}
        self.tasks: list[asyncio.Task[Any]] = []

    def create_task(
        self,
        target: Coroutine[Any, Any, Any],
        *args: Any,
        task_id: str | None = None,
        abort_existing: bool = False,
        eager_start: bool = True,
        log_exceptions: bool = True,
        **kwargs: Any,
    ) -> asyncio.Task[Any]:
        task = asyncio.ensure_future(target)
        self.tasks.append(task)
        return task


def manifest() -> ProviderManifest:
    return ProviderManifest.from_json((PACKAGE / "manifest.json").read_text())


def config(url: str, key: str = API_KEY) -> ProviderConfig:
    return ProviderConfig(
        type=ProviderType.MUSIC,
        domain="tandem",
        instance_id=INSTANCE,
        values={},
        setup_data={CONF_URL: url, CONF_API_KEY: key, CONF_USERNAME: "reader"},
    )


@pytest.fixture
def mass(http_session: aiohttp.ClientSession) -> FakeMass:
    return FakeMass(http_session)


@pytest.fixture
async def provider(
    mass: FakeMass, base_url: str, tandem: FakeTandem
) -> AsyncIterator[TandemProvider]:
    tandem.books = [book(1), book(2, format="mp3", filename="two.mp3", cover_path=None)]
    tandem.pair_ids = {1: 10}
    tandem.chapters = {1: [{"id": 0, "start_time": 0.0, "end_time": 60.0, "title": "One"}]}
    tandem.covers = {"audiobook_1.jpg": b"\xff\xd8cover"}
    prov = await setup(mass, manifest(), config(base_url))
    await prov.handle_async_init()
    mass.providers[INSTANCE] = prov
    try:
        yield prov
    finally:
        await prov.unload()


@pytest.fixture
async def stream_server(mass: FakeMass, provider: TandemProvider) -> AsyncIterator[TestServer]:
    """Music Assistant's stream server, reduced to the dynamic routes."""

    async def catch_all(request: web.Request) -> web.StreamResponse:
        handler = mass.streams.routes.get(request.path)
        if handler is None:
            return web.Response(status=404)
        return await handler(request)

    app = web.Application()
    app.router.add_route("*", "/{tail:.*}", catch_all)
    server = TestServer(app)
    await server.start_server()
    try:
        yield server
    finally:
        await server.close()


# -- manifest and setup --------------------------------------------------------


def test_manifest_parses_with_the_real_model() -> None:
    m = manifest()
    assert m.type == ProviderType.MUSIC
    assert m.domain == "tandem"
    assert m.name == "Tandem"
    assert m.multi_instance is True
    assert m.requirements == []


def test_the_package_imports_without_music_assistant_internals() -> None:
    # client/mapping/progress/proxy must not import music_assistant (CI tests them alone)
    for name in ("client.py", "mapping.py", "progress.py", "proxy.py", "constants.py"):
        text = (PACKAGE / name).read_text()
        assert "music_assistant" not in text.replace("music_assistant_models", ""), name


async def test_setup_returns_the_provider(provider: TandemProvider, mass: FakeMass) -> None:
    assert isinstance(provider, TandemProvider)
    assert provider.supported_features == {
        ProviderFeature.LIBRARY_AUDIOBOOKS,
        ProviderFeature.BROWSE,
    }
    assert provider.is_streaming_provider is False
    assert provider.instance_name_postfix == "reader"
    assert provider.stream_route in mass.streams.routes


async def test_a_refused_key_is_login_failed(mass: FakeMass, base_url: str) -> None:
    prov = await setup(mass, manifest(), config(base_url, key="tandem_" + "y" * 24))
    with pytest.raises(LoginFailed) as exc:
        await prov.handle_async_init()
    assert "tandem_" not in str(exc.value)
    assert mass.streams.routes == {}


async def test_a_bad_url_is_setup_failed(mass: FakeMass) -> None:
    prov = await setup(mass, manifest(), config("ftp://tandem.example.com"))
    with pytest.raises(SetupFailedError):
        await prov.handle_async_init()


async def test_an_unreachable_server_is_setup_failed(mass: FakeMass) -> None:
    prov = await setup(mass, manifest(), config("http://127.0.0.1:9"))
    with pytest.raises(SetupFailedError) as exc:
        await prov.handle_async_init()
    assert API_KEY not in str(exc.value)


async def test_unload_drops_the_route(provider: TandemProvider, mass: FakeMass) -> None:
    await provider.unload()
    assert mass.streams.routes == {}
    assert provider.unloaded is True


# -- library -------------------------------------------------------------------


async def test_library_maps_audiobooks(provider: TandemProvider) -> None:
    books = [b async for b in provider.get_library_audiobooks()]
    assert [b.item_id for b in books] == ["1", "2"]
    first = books[0]
    assert isinstance(first, Audiobook)
    assert first.name == "Axis Test 1"
    assert first.provider == INSTANCE
    assert list(first.authors) == ["Herman Melville"]
    assert list(first.narrators) == ["A. Reader"]
    assert first.duration == 3600
    assert first.publisher == "Public Domain Press"
    assert first.metadata.description == "A scrivener prefers not to."
    assert list(first.metadata.languages) == ["en"]
    assert first.metadata.genres == {"Fiction", "Classics"}
    assert first.metadata.release_date == datetime(1853, 1, 1, tzinfo=UTC)
    assert list(first.metadata.collections) == [MediaItemCollection(title="Axis", sequence=2.0)]
    assert first.date_added == datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)
    (mapping,) = first.provider_mappings
    assert mapping.provider_domain == "tandem"
    assert mapping.provider_instance == INSTANCE
    assert mapping.audio_format.content_type == ContentType.M4B
    (image,) = first.metadata.images
    assert image.path == "audiobook_1.jpg"
    assert image.remotely_accessible is False
    assert image.provider == INSTANCE
    assert [(c.name, c.start, c.end) for c in first.metadata.chapters] == [("One", 0.0, 60.0)]
    assert books[1].metadata.images == []
    (mapping2,) = books[1].provider_mappings
    assert mapping2.audio_format.content_type == ContentType.MP3
    # serialises with the real models (what MA stores)
    assert first.to_dict()["name"] == "Axis Test 1"


async def test_chapters_are_cached_until_the_file_changes(
    provider: TandemProvider, tandem: FakeTandem
) -> None:
    def chapter_calls() -> int:
        return len([r for r in tandem.requests if r.path.endswith("/chapters")])

    [b async for b in provider.get_library_audiobooks()]
    first = chapter_calls()
    assert first == 2
    [b async for b in provider.get_library_audiobooks()]
    assert chapter_calls() == first
    tandem.books[0]["file_size"] += 1
    [b async for b in provider.get_library_audiobooks()]
    assert chapter_calls() == first + 1


async def test_get_audiobook(provider: TandemProvider) -> None:
    b = await provider.get_audiobook("1")
    assert b.item_id == "1"
    assert len(b.metadata.chapters) == 1


async def test_get_audiobook_unknown_is_media_not_found(provider: TandemProvider) -> None:
    with pytest.raises(MediaNotFoundError):
        await provider.get_audiobook("999")


async def test_resolve_image_returns_bytes(provider: TandemProvider, tandem: FakeTandem) -> None:
    assert await provider.resolve_image("audiobook_1.jpg") == b"\xff\xd8cover"
    req = [r for r in tandem.requests if r.path.startswith("/api/files/covers/")][-1]
    assert req.headers["Authorization"] == f"Bearer {API_KEY}"


async def test_resolve_image_missing(provider: TandemProvider) -> None:
    with pytest.raises(MediaNotFoundError):
        await provider.resolve_image("nope.jpg")


# -- resume --------------------------------------------------------------------


async def test_resume_of_a_paired_book_reads_the_pair(
    provider: TandemProvider, tandem: FakeTandem
) -> None:
    tandem.positions[("pair", 10)] = {
        "audio_position_ms": 125000,
        "is_completed": False,
        "captured_at": "2026-02-03T04:05:06",
    }
    tandem.positions[("audiobook", 1)] = {"audio_position_ms": 1}
    result = await provider.get_resume_position("1", MediaType.AUDIOBOOK)
    assert result == (False, 125000, datetime(2026, 2, 3, 4, 5, 6, tzinfo=UTC))
    assert result[2].tzinfo is not None  # MA compares with an aware playlog time


async def test_resume_of_an_unpaired_book_reads_its_own_scope(
    provider: TandemProvider, tandem: FakeTandem
) -> None:
    tandem.positions[("audiobook", 2)] = {"audio_position_ms": 7000, "is_completed": True}
    assert await provider.get_resume_position("2", MediaType.AUDIOBOOK) == (True, 7000, None)


async def test_no_tandem_position_falls_back_to_music_assistant(provider: TandemProvider) -> None:
    with pytest.raises(NotImplementedError):
        await provider.get_resume_position("2", MediaType.AUDIOBOOK)


async def test_resume_when_tandem_fails_falls_back(
    provider: TandemProvider, tandem: FakeTandem
) -> None:
    tandem.fail[("GET", "/api/sync/position/{scope}/{ident}")] = 500
    with pytest.raises(NotImplementedError):
        await provider.get_resume_position("2", MediaType.AUDIOBOOK)


async def test_resume_of_other_media_types(provider: TandemProvider) -> None:
    with pytest.raises(NotImplementedError):
        await provider.get_resume_position("1", MediaType.PODCAST_EPISODE)


async def test_a_book_paired_later_reads_the_pair(
    provider: TandemProvider, tandem: FakeTandem
) -> None:
    with pytest.raises(NotImplementedError):  # unpaired, no position yet
        await provider.get_resume_position("2", MediaType.AUDIOBOOK)
    tandem.pair_ids[2] = 20
    tandem.positions[("pair", 20)] = {"audio_position_ms": 3000}
    assert (await provider.get_resume_position("2", MediaType.AUDIOBOOK))[1] == 3000


# -- streaming -----------------------------------------------------------------


async def test_stream_details(provider: TandemProvider) -> None:
    sd = await provider.get_stream_details("1", MediaType.AUDIOBOOK)
    assert sd.provider == INSTANCE
    assert sd.item_id == "1"
    assert sd.media_type == MediaType.AUDIOBOOK
    assert sd.stream_type == StreamType.HTTP
    assert sd.audio_format.content_type == ContentType.M4B
    assert sd.duration == 3600
    assert sd.can_seek is True
    assert sd.allow_seek is True
    assert isinstance(sd.path, str)
    assert sd.path.startswith(f"{STREAM_BASE}/{INSTANCE}_tandem_audio?t=")
    assert API_KEY not in sd.path
    assert sd.extra_input_args == []
    assert API_KEY not in repr(sd)
    assert API_KEY not in str(sd.to_dict())


async def test_stream_details_unknown_book(provider: TandemProvider) -> None:
    with pytest.raises(MediaNotFoundError):
        await provider.get_stream_details("999", MediaType.AUDIOBOOK)


async def test_the_stream_url_is_served_by_the_proxy_route(
    provider: TandemProvider, stream_server: TestServer, tandem: FakeTandem
) -> None:
    sd = await provider.get_stream_details("1", MediaType.AUDIOBOOK)
    local = str(sd.path).replace(STREAM_BASE, str(stream_server.make_url("")).rstrip("/"))
    async with aiohttp.ClientSession() as s, s.get(local, headers={"Range": "bytes=0-99"}) as resp:
        assert resp.status == 206
        assert await resp.read() == AUDIO_BYTES[:100]
    upstream = [r for r in tandem.requests if r.path == "/api/files/audiobook/1"][-1]
    assert upstream.headers["Authorization"] == f"Bearer {API_KEY}"


# -- write-back ----------------------------------------------------------------


def _puts(tandem: FakeTandem) -> list[dict[str, Any]]:
    return [r.body for r in tandem.requests if r.method == "PUT"]


async def test_progress_claims_source_once_per_play(
    provider: TandemProvider, tandem: FakeTandem
) -> None:
    b = await provider.get_audiobook("1")
    await provider.get_stream_details("1", MediaType.AUDIOBOOK)
    await provider.on_played(MediaType.AUDIOBOOK, "1", False, 30, b, is_playing=True)
    await provider.on_played(MediaType.AUDIOBOOK, "1", False, 60, b, is_playing=False)
    first, second = _puts(tandem)
    assert first["source"] == "audiobook"
    assert first["audio_position_ms"] == 30000
    assert first["device_id"] == f"music-assistant:{INSTANCE}"
    assert first["device_name"] == "Music Assistant"
    assert datetime.fromisoformat(first["captured_at"]).tzinfo is not None
    assert "source" not in second
    assert second["audio_position_ms"] == 60000
    puts = [r for r in tandem.requests if r.method == "PUT"]
    assert {r.path for r in puts} == {"/api/sync/position/audiobook/1"}


async def test_progress_without_a_play_never_claims(
    provider: TandemProvider, tandem: FakeTandem
) -> None:
    b = await provider.get_audiobook("2")
    await provider.on_played(MediaType.AUDIOBOOK, "2", False, 30, b)
    assert "source" not in _puts(tandem)[0]


async def test_fully_played(provider: TandemProvider, tandem: FakeTandem) -> None:
    b = await provider.get_audiobook("2")
    await provider.on_played(MediaType.AUDIOBOOK, "2", True, 3600, b)
    assert _puts(tandem)[0]["is_completed"] is True


async def test_bogus_fully_played_is_not_sent(provider: TandemProvider, tandem: FakeTandem) -> None:
    b = await provider.get_audiobook("2")
    await provider.on_played(MediaType.AUDIOBOOK, "2", True, 100, b)
    assert _puts(tandem) == []


async def test_marked_unplayed(provider: TandemProvider, tandem: FakeTandem) -> None:
    b = await provider.get_audiobook("2")
    await provider.on_played(MediaType.AUDIOBOOK, "2", False, 0, b)
    (body,) = _puts(tandem)
    assert body["is_completed"] is False
    assert "audio_position_ms" not in body


async def test_409_is_logged_and_swallowed(
    provider: TandemProvider, tandem: FakeTandem, caplog: pytest.LogCaptureFixture
) -> None:
    b = await provider.get_audiobook("2")
    tandem.conflict_body = {"audio_position_ms": 999000, "is_completed": False}
    with caplog.at_level(logging.INFO):
        await provider.on_played(MediaType.AUDIOBOOK, "2", False, 30, b)
    assert "newer position" in caplog.text
    assert len(_puts(tandem)) == 1  # no retry


async def test_write_errors_are_logged_without_the_key(
    provider: TandemProvider, tandem: FakeTandem, caplog: pytest.LogCaptureFixture
) -> None:
    b = await provider.get_audiobook("2")
    tandem.fail[("PUT", "/api/sync/position/{scope}/{ident}")] = 500
    with caplog.at_level(logging.DEBUG):
        await provider.on_played(MediaType.AUDIOBOOK, "2", False, 30, b)
    assert "500" in caplog.text
    assert API_KEY not in caplog.text


async def test_write_never_raises_on_unexpected_errors(provider: TandemProvider) -> None:
    async def boom(*args: Any, **kwargs: Any) -> None:
        raise RuntimeError("unexpected")

    provider._client.put_audiobook_position = boom  # type: ignore[method-assign]
    await provider.on_played(MediaType.AUDIOBOOK, "2", False, 30, None)  # type: ignore[arg-type]


async def test_non_audiobooks_are_ignored(provider: TandemProvider, tandem: FakeTandem) -> None:
    await provider.on_played(MediaType.PODCAST, "2", False, 30, None)  # type: ignore[arg-type]
    assert _puts(tandem) == []


async def test_a_write_updates_the_pair_cache(provider: TandemProvider, tandem: FakeTandem) -> None:
    b = await provider.get_audiobook("2")
    tandem.pair_ids[2] = 20
    await provider.on_played(MediaType.AUDIOBOOK, "2", False, 30, b)
    assert provider._pair_ids["2"] == 20


# -- importing Tandem's positions into Music Assistant's playlog -----------------


def _marks(mass: FakeMass) -> list[tuple[str, str, dict[str, Any]]]:
    return mass.music.calls


async def _synced(provider: TandemProvider) -> None:
    await provider.sync_library(MediaType.AUDIOBOOK)


async def test_sync_imports_positions_into_the_playlog(
    provider: TandemProvider, mass: FakeMass, tandem: FakeTandem
) -> None:
    # Book 1 is paired: its position is the pair's row, which names the audiobook.
    tandem.positions[("pair", 10)] = position(
        "pair", 10, audiobook_id=1, ebook_id=5, audio_position_ms=125400
    )
    tandem.positions[("audiobook", 2)] = position(
        "audiobook", 2, audio_position_ms=3600000, is_completed=True
    )
    await _synced(provider)
    assert set(mass.music.audiobooks.library) == {"1", "2"}
    assert sorted(_marks(mass)) == [
        (
            "played",
            "1",
            {
                "fully_played": False,
                "seconds_played": 125,
                "user_initiated": False,
                "provider_instance_id": INSTANCE,
            },
        ),
        (
            "played",
            "2",
            {
                "fully_played": True,
                "seconds_played": 3600,
                "user_initiated": False,
                "provider_instance_id": INSTANCE,
            },
        ),
    ]


async def test_an_import_never_writes_back(
    provider: TandemProvider, mass: FakeMass, tandem: FakeTandem
) -> None:
    tandem.positions[("audiobook", 2)] = position("audiobook", 2, audio_position_ms=30000)
    tandem.positions[("pair", 10)] = position("pair", 10, audiobook_id=1, audio_position_ms=0)
    await _synced(provider)
    assert len(_marks(mass)) == 2
    assert [r for r in tandem.requests if r.method != "GET"] == []


async def test_the_pair_row_wins_over_a_stale_standalone_row(
    provider: TandemProvider, mass: FakeMass, tandem: FakeTandem
) -> None:
    # Written before the book was paired; reads do not fold, the pair is the live one.
    tandem.positions[("pair", 10)] = position("pair", 10, audiobook_id=1, audio_position_ms=90000)
    tandem.positions[("audiobook", 1)] = position("audiobook", 1, audio_position_ms=5000)
    await _synced(provider)
    ((kind, item_id, args),) = _marks(mass)
    assert (kind, item_id, args["seconds_played"]) == ("played", "1", 90)


async def test_rows_without_an_audio_position_are_skipped(
    provider: TandemProvider, mass: FakeMass, tandem: FakeTandem
) -> None:
    tandem.positions[("pair", 10)] = position(
        "pair", 10, audiobook_id=1, audio_position_ms=None, is_completed=True
    )
    tandem.positions[("ebook", 5)] = position("ebook", 5, audio_position_ms=None)
    tandem.positions[("audiobook", 99)] = position("audiobook", 99)  # not in MA's library
    await _synced(provider)
    assert _marks(mass) == []


async def test_position_zero_is_marked_unplayed(
    provider: TandemProvider, mass: FakeMass, tandem: FakeTandem
) -> None:
    tandem.positions[("audiobook", 2)] = position("audiobook", 2, audio_position_ms=400)
    await _synced(provider)
    assert _marks(mass) == [("unplayed", "2", {"provider_instance_id": INSTANCE})]


async def test_only_changes_reach_music_assistant(
    provider: TandemProvider, mass: FakeMass, tandem: FakeTandem
) -> None:
    tandem.positions[("audiobook", 2)] = position("audiobook", 2, audio_position_ms=30000)
    await _synced(provider)
    await provider._import_positions()
    assert len(_marks(mass)) == 1
    tandem.positions[("audiobook", 2)] = position(
        "audiobook", 2, audio_position_ms=45000, captured_at="2026-02-04T00:00:00Z"
    )
    await provider._import_positions()
    assert [args["seconds_played"] for _, _, args in _marks(mass)] == [30, 45]


async def test_a_book_missing_from_the_library_is_imported_once_it_arrives(
    provider: TandemProvider, mass: FakeMass, tandem: FakeTandem
) -> None:
    tandem.positions[("audiobook", 2)] = position("audiobook", 2, audio_position_ms=30000)
    await provider._import_positions()  # before the first library sync
    assert _marks(mass) == []
    await _synced(provider)
    assert [item_id for _, item_id, _ in _marks(mass)] == ["2"]


async def test_a_position_removed_in_tandem_is_removed_from_the_playlog(
    provider: TandemProvider, mass: FakeMass, tandem: FakeTandem
) -> None:
    tandem.positions[("audiobook", 2)] = position("audiobook", 2, audio_position_ms=30000)
    await _synced(provider)
    del tandem.positions[("audiobook", 2)]  # reset in Tandem
    await provider._import_positions()
    await provider._import_positions()
    assert [(kind, item_id) for kind, item_id, _ in _marks(mass)] == [
        ("played", "2"),
        ("unplayed", "2"),
    ]


async def test_a_reset_in_tandem_clears_a_book_played_through_music_assistant(
    provider: TandemProvider, mass: FakeMass, tandem: FakeTandem
) -> None:
    # Seen on a real setup: a book played through Music Assistant (so never imported),
    # then reset in Tandem, stayed in the "In progress" row. Music Assistant's playlog,
    # not this provider's memory, says which books to clear, so it survives a restart.
    await _synced(provider)
    mass.music.playlog.add("2")
    await provider._import_positions()
    assert _marks(mass) == [("unplayed", "2", {"provider_instance_id": INSTANCE})]
    await provider._import_positions()
    assert len(_marks(mass)) == 1


async def test_a_book_just_played_is_not_cleared_before_its_first_write_lands(
    provider: TandemProvider, mass: FakeMass, tandem: FakeTandem
) -> None:
    # A new book's playlog row exists before Tandem has its first position (the write
    # can also fail). Tandem having none is only believed once the report has aged.
    await _synced(provider)
    b = await provider.get_audiobook("2")
    tandem.fail[("PUT", "/api/sync/position/{scope}/{ident}")] = 500
    await provider.on_played(MediaType.AUDIOBOOK, "2", False, 30, b, is_playing=True)
    mass.music.playlog.add("2")
    await provider._import_positions()
    assert _marks(mass) == []
    provider._reported_at["2"] -= timedelta(seconds=RESET_GRACE_S + 1)
    await provider._import_positions()
    assert _marks(mass) == [("unplayed", "2", {"provider_instance_id": INSTANCE})]


async def test_a_playlog_that_cannot_be_read_does_not_break_the_import(
    provider: TandemProvider, mass: FakeMass, tandem: FakeTandem
) -> None:
    await _synced(provider)
    mass.music.playlog.add("2")
    mass.music.fail_with = RuntimeError("database is locked")
    await provider._import_positions()  # must not raise
    mass.music.fail_with = None
    await provider._import_positions()
    assert [kind for kind, _, _ in _marks(mass)] == ["unplayed"]


async def test_music_assistants_newer_report_is_not_overwritten(
    provider: TandemProvider, mass: FakeMass, tandem: FakeTandem
) -> None:
    await _synced(provider)
    b = await provider.get_audiobook("2")
    tandem.conflict_body = {"audio_position_ms": 1000, "is_completed": False}
    await provider.on_played(MediaType.AUDIOBOOK, "2", False, 300, b)  # MA's playlog: 300 s
    tandem.positions[("audiobook", 2)] = position(
        "audiobook", 2, audio_position_ms=120000, captured_at="2026-01-01T00:00:00Z"
    )
    await provider._import_positions()
    assert _marks(mass) == []
    # ... but a position saved elsewhere after that report is.
    later = (datetime.now(UTC) + timedelta(minutes=1)).isoformat()
    tandem.positions[("audiobook", 2)] = position(
        "audiobook", 2, audio_position_ms=120000, captured_at=later
    )
    await provider._import_positions()
    assert [args["seconds_played"] for _, _, args in _marks(mass)] == [120]


async def test_the_providers_own_writes_are_not_imported_back(
    provider: TandemProvider, mass: FakeMass, tandem: FakeTandem
) -> None:
    await _synced(provider)
    b = await provider.get_audiobook("2")
    await provider.on_played(MediaType.AUDIOBOOK, "2", False, 300, b)
    assert ("audiobook", 2) in tandem.positions
    await provider._import_positions()
    assert _marks(mass) == []


async def test_an_unreachable_tandem_does_not_break_the_sync(
    provider: TandemProvider,
    mass: FakeMass,
    tandem: FakeTandem,
    base_url: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    tandem.fail[("GET", "/api/sync/positions")] = 401
    with caplog.at_level(logging.DEBUG):
        await _synced(provider)
    assert set(mass.music.audiobooks.library) == {"1", "2"}
    assert "401" in caplog.text
    assert API_KEY not in caplog.text
    assert base_url.split("//")[1] not in caplog.text
    warnings = [r for r in caplog.records if r.levelno >= logging.WARNING]
    assert len(warnings) == 1
    # Repeats while it stays down are quieter, and a recovery logs nothing at warning.
    caplog.clear()
    with caplog.at_level(logging.DEBUG):
        await provider._import_positions()
        del tandem.fail[("GET", "/api/sync/positions")]
        await provider._import_positions()
        tandem.fail[("GET", "/api/sync/positions")] = 500
        await provider._import_positions()
    levels = [r.levelno for r in caplog.records if "positions" in r.getMessage()]
    assert levels == [logging.DEBUG, logging.WARNING]


async def test_a_music_assistant_error_skips_the_item_only(
    provider: TandemProvider, mass: FakeMass, tandem: FakeTandem, caplog: pytest.LogCaptureFixture
) -> None:
    await _synced(provider)
    tandem.positions[("audiobook", 2)] = position("audiobook", 2, audio_position_ms=30000)
    mass.music.fail_with = RuntimeError("database is locked")
    with caplog.at_level(logging.DEBUG):
        await provider._import_positions()  # does not raise
    assert "RuntimeError" in caplog.text
    mass.music.fail_with = None
    await provider._import_positions()  # not cached as imported: tried again
    assert [item_id for _, item_id, _ in _marks(mass)] == ["2"]


async def test_positions_are_refreshed_periodically_until_unload(
    mass: FakeMass, base_url: str, tandem: FakeTandem, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(provider_module, "POSITIONS_REFRESH_S", 0.01)
    tandem.books = [book(2)]
    prov = await setup(mass, manifest(), config(base_url))
    await prov.handle_async_init()
    await prov.sync_library(MediaType.AUDIOBOOK)
    tandem.positions[("audiobook", 2)] = position("audiobook", 2, audio_position_ms=30000)
    for _ in range(200):
        if _marks(mass):
            break
        await asyncio.sleep(0.01)
    assert [item_id for _, item_id, _ in _marks(mass)] == ["2"]
    await prov.unload()
    assert all(t.done() for t in mass.tasks)
    listed = len([r for r in tandem.requests if r.path == "/api/sync/positions"])
    await asyncio.sleep(0.05)
    assert len([r for r in tandem.requests if r.path == "/api/sync/positions"]) == listed
