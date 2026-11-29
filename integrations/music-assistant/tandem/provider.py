"""The Music Assistant provider for Tandem: thin glue over client/mapping/progress/proxy.

Lists Tandem's audiobooks, streams them through a local proxy (so the API key stays in
a header), resumes at Tandem's position and reports progress back. Tandem's positions are
also copied into Music Assistant's playlog after each library sync and every few minutes,
so books started elsewhere show as in progress. Only the public API is used, with one
per-user API key (docs/api.md, "API keys").
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncGenerator, Callable
from contextlib import suppress
from datetime import UTC, datetime
from typing import TYPE_CHECKING

from aiohttp import web
from music_assistant.models.music_provider import MusicProvider
from music_assistant_models.enums import (
    ContentType,
    ImageType,
    MediaType,
    ProviderFeature,
    StreamType,
)
from music_assistant_models.errors import LoginFailed, MediaNotFoundError, SetupFailedError
from music_assistant_models.media_items import (
    Audiobook,
    AudioFormat,
    MediaItemChapter,
    MediaItemCollection,
    MediaItemImage,
    ProviderMapping,
    UniqueList,
)
from music_assistant_models.streamdetails import StreamDetails

from .client import (
    TandemAuthError,
    TandemClient,
    TandemError,
    TandemNotFoundError,
    normalize_base_url,
)
from .constants import CONF_API_KEY, CONF_URL, CONF_USERNAME, DEVICE_ID_PREFIX, DEVICE_NAME
from .mapping import BookFields, ChapterFields, parse_book, parse_chapters
from .progress import (
    ImportedPosition,
    ProgressTracker,
    positions_by_audiobook,
    resume_from_position,
)
from .proxy import StreamTokens, proxy_audio
from .setup_flow import AUTH_FAILED

if TYPE_CHECKING:
    from music_assistant_models.media_items import MediaItemType

# BROWSE needs no code: MusicProvider.browse lists the library's audiobooks by itself.
SUPPORTED_FEATURES = {ProviderFeature.LIBRARY_AUDIOBOOKS, ProviderFeature.BROWSE}

# How often (seconds) Tandem's positions are copied into Music Assistant's playlog,
# besides after every library sync. One paged request; Music Assistant is only called for
# a book whose position changed.
POSITIONS_REFRESH_S = 300

# A book Music Assistant reported playing this recently (seconds) is not cleared just
# because Tandem has no position for it: the first write may not have landed yet.
RESET_GRACE_S = 120


def content_type_for(file_format: str | None) -> ContentType:
    """Music Assistant's content type for a Tandem file extension."""
    if not file_format:
        return ContentType.UNKNOWN
    return ContentType.try_parse(file_format)


class TandemProvider(MusicProvider):
    """One Tandem account's audiobooks."""

    _client: TandemClient
    _tokens: StreamTokens
    _progress: ProgressTracker
    _unregister_route: Callable[[], None] | None = None
    _username: str | None = None
    _positions_task: asyncio.Task[None] | None = None

    @property
    def is_streaming_provider(self) -> bool:
        """Not a streaming catalogue: the library is this account's own, as with ABS."""
        return False

    @property
    def instance_name_postfix(self) -> str | None:
        """Tell several Tandem instances apart by account ("Tandem [reader]")."""
        name = self._username or self.get_setup_value(CONF_USERNAME)
        return str(name) if name else None

    @property
    def stream_route(self) -> str:
        return f"/{self.instance_id}_tandem_audio"

    # -- lifecycle -------------------------------------------------------------

    async def handle_async_init(self) -> None:
        """Check the key against Tandem and register the stream proxy route."""
        try:
            base_url = normalize_base_url(self.get_setup_value(CONF_URL))
            self._client = TandemClient(
                self.mass.http_session, base_url, str(self.get_setup_value(CONF_API_KEY) or "")
            )
        except ValueError as err:
            raise SetupFailedError(str(err)) from None
        try:
            me = await self._client.get_me()
        except TandemAuthError:
            raise LoginFailed(AUTH_FAILED) from None
        except TandemError as err:
            raise SetupFailedError(f"Could not reach Tandem: {err}") from None
        username = me.get("username")
        self._username = username if isinstance(username, str) else None
        self._books: dict[str, BookFields] = {}
        self._pair_ids: dict[str, int | None] = {}
        self._chapters: dict[str, tuple[str, list[ChapterFields]]] = {}
        self._tokens = StreamTokens()
        self._progress = ProgressTracker(
            device_id=f"{DEVICE_ID_PREFIX}{self.instance_id}", device_name=DEVICE_NAME
        )
        # What the playlog import last gave Music Assistant, per audiobook, and when
        # Music Assistant last reported playing each book (see _import_positions).
        self._imported: dict[str, tuple[bool, int]] = {}
        self._reported_at: dict[str, datetime] = {}
        self._import_lock = asyncio.Lock()
        self._positions_failing = False
        self._unregister_route = self.mass.streams.register_dynamic_route(
            self.stream_route, self._handle_stream_request
        )
        self._positions_task = self.mass.create_task(self._refresh_positions_loop())

    async def unload(self, is_removed: bool = False) -> None:
        """Stop the position refresh, drop the stream route and every stream token."""
        if self._positions_task is not None:
            self._positions_task.cancel()
            with suppress(asyncio.CancelledError):
                await self._positions_task
            self._positions_task = None
        if self._unregister_route is not None:
            self._unregister_route()
            self._unregister_route = None
        if hasattr(self, "_tokens"):
            self._tokens.clear()
        await super().unload(is_removed)

    # -- library ---------------------------------------------------------------

    async def sync_library(self, media_type: MediaType) -> None:
        """Music Assistant's library sync, then Tandem's positions into its playlog."""
        await super().sync_library(media_type)
        if media_type == MediaType.AUDIOBOOK:
            await self._import_positions()

    async def get_library_audiobooks(self) -> AsyncGenerator[Audiobook]:
        """Every Tandem audiobook, with chapters (cached until the file changes)."""
        async for row in self._client.iter_audiobooks():
            fields = parse_book(row)
            if fields is None:
                continue
            self._books[fields.item_id] = fields
            yield self._to_audiobook(fields, await self._get_chapters(fields))

    async def get_audiobook(self, prov_audiobook_id: str) -> Audiobook:
        """One audiobook by its Tandem id."""
        fields = await self._fetch_book(prov_audiobook_id)
        return self._to_audiobook(fields, await self._get_chapters(fields))

    async def resolve_image(self, path: str) -> str | bytes:
        """A cover's bytes, fetched with the key in the header (never in a URL)."""
        try:
            return await self._client.get_cover(path)
        except (TandemError, ValueError) as err:
            raise MediaNotFoundError(f"Tandem cover not available: {err}") from None

    # -- playback --------------------------------------------------------------

    async def get_resume_position(
        self, item_id: str, media_type: MediaType
    ) -> tuple[bool, int, datetime | None]:
        """Tandem's position: the pair's record for a paired book, else the book's own.

        Raises NotImplementedError when Tandem has none (or cannot be reached), which is
        the base class's "no information" signal: Music Assistant then uses its own
        playlog, which for a book never played anywhere is the start.
        """
        if media_type != MediaType.AUDIOBOOK:
            raise NotImplementedError
        try:
            await self._fetch_book(item_id)  # refreshes pair_id: books get paired later
            pair_id = self._pair_ids.get(item_id)
            if pair_id is not None:
                record = await self._client.get_position("pair", pair_id)
            else:
                record = await self._client.get_position("audiobook", item_id)
        except (TandemError, MediaNotFoundError) as err:
            self.logger.warning(
                "Could not read the Tandem position of audiobook %s: %s", item_id, err
            )
            raise NotImplementedError from None
        resume = resume_from_position(record)
        if resume is None:
            raise NotImplementedError
        return resume

    async def get_stream_details(self, item_id: str, media_type: MediaType) -> StreamDetails:
        """A seekable HTTP stream through the local proxy route."""
        if media_type != MediaType.AUDIOBOOK:
            raise MediaNotFoundError(f"Tandem has no {media_type.value} {item_id}")
        fields = await self._fetch_book(item_id)
        token = self._tokens.issue(fields.item_id)
        # A play session starts here: its first position write claims the format.
        self._progress.start_session(fields.item_id)
        content_type = content_type_for(fields.file_format)
        return StreamDetails(
            provider=self.instance_id,
            item_id=fields.item_id,
            audio_format=AudioFormat(content_type=content_type),
            media_type=MediaType.AUDIOBOOK,
            stream_type=StreamType.HTTP,
            duration=fields.duration_s or None,
            path=f"{self.mass.streams.base_url}{self.stream_route}?t={token}",
            can_seek=True,
            allow_seek=True,
        )

    async def on_played(
        self,
        media_type: MediaType,
        prov_item_id: str,
        fully_played: bool,
        position: int,
        media_item: MediaItemType,
        is_playing: bool = False,
    ) -> None:
        """Write the position back to Tandem. Never raises into the queue controller."""
        if media_type != MediaType.AUDIOBOOK:
            return
        sampled_at = datetime.now(UTC)
        # Music Assistant's own record of this book is now at least this new.
        self._reported_at[prov_item_id] = sampled_at
        try:
            duration = getattr(media_item, "duration", None)
            if not duration and (known := self._books.get(prov_item_id)):
                duration = known.duration_s
            write = self._progress.decide(
                prov_item_id,
                position_s=position,
                fully_played=fully_played,
                duration_s=duration,
                is_playing=is_playing,
            )
            if write is None:
                self.logger.debug(
                    "Ignoring a fully-played report far from the end of %s", prov_item_id
                )
                return
            body = write.body(sampled_at, self._progress.device_id, self._progress.device_name)
            result = await self._client.put_audiobook_position(prov_item_id, body)
        except TandemError as err:
            self.logger.warning(
                "Could not save the position of audiobook %s: %s", prov_item_id, err
            )
            return
        except Exception as err:  # noqa: BLE001 - must never break MA's queue handling
            self.logger.warning(
                "Could not save the position of audiobook %s: %s", prov_item_id, type(err).__name__
            )
            return
        if not result.accepted:
            self.logger.info(
                "Tandem has a newer position for audiobook %s; leaving it in place", prov_item_id
            )
            return
        pair_id = result.position.get("book_pair_id")
        if isinstance(pair_id, int):
            self._pair_ids[prov_item_id] = pair_id

    # -- positions into Music Assistant's playlog -------------------------------

    async def _refresh_positions_loop(self) -> None:
        while True:
            await asyncio.sleep(POSITIONS_REFRESH_S)
            await self._import_positions()

    async def _import_positions(self) -> None:
        """Copy Tandem's positions into Music Assistant's playlog. Never raises.

        This is what puts a book started on another device in Music Assistant's "In
        progress" row. It only ever reads from Tandem: the playlog calls pass
        ``provider_instance_id``, which is what stops Music Assistant forwarding them to
        ``on_played`` (it would otherwise write them straight back).

        Music Assistant is called only for a book whose position changed since the last
        import, and not when it has reported playing the book more recently than Tandem's
        record was taken: that report is in its playlog already, and is usually where
        Tandem's record came from.

        A book with a playlog entry but no position in Tandem was reset there (a reset
        deletes the record), so it is marked unplayed. Music Assistant's own playlog says
        which books those are, which also covers books played through it rather than
        imported, and survives a restart.
        """
        if self._import_lock.locked():
            return  # a sync and the timer met; one import is enough
        async with self._import_lock:
            try:
                entries = positions_by_audiobook(
                    [row async for row in self._client.iter_positions()]
                )
            except TandemError as err:
                level = logging.DEBUG if self._positions_failing else logging.WARNING
                self._positions_failing = True
                self.logger.log(level, "Could not read the Tandem positions: %s", err)
                return
            except Exception as err:  # noqa: BLE001 - must never break a sync or the timer
                self._positions_failing = True
                self.logger.warning("Could not read the Tandem positions: %s", type(err).__name__)
                return
            self._positions_failing = False
            for item_id, entry in entries.items():
                await self._import_position(item_id, entry)
            for item_id in await self._playlog_item_ids() | set(self._imported):
                if item_id not in entries:
                    await self._clear_position(item_id)

    async def _playlog_item_ids(self) -> set[str]:
        """The audiobooks of this instance that Music Assistant's playlog has a row for."""
        try:
            rows = await self.mass.music.get_playlog_provider_item_ids(
                provider_instance_id=self.instance_id
            )
        except Exception as err:  # noqa: BLE001 - must never break a sync or the timer
            self.logger.warning("Could not read the playlog: %s", type(err).__name__)
            return set()
        return {item_id for media_type, item_id in rows if media_type == MediaType.AUDIOBOOK}

    async def _clear_position(self, item_id: str) -> None:
        """Mark unplayed a book whose position Tandem no longer has (it was reset)."""
        reported = self._reported_at.get(item_id)
        if reported is not None and (datetime.now(UTC) - reported).total_seconds() < RESET_GRACE_S:
            return  # just played here: Tandem may not have the first write yet
        await self._import_position(item_id, None, force=True)

    async def _import_position(
        self, item_id: str, entry: ImportedPosition | None, *, force: bool = False
    ) -> None:
        """One book's playlog update; None clears what an earlier import put there."""
        value = (entry.fully_played, entry.seconds) if entry is not None else None
        if not force and self._imported.get(item_id) == value:
            return
        reported = self._reported_at.get(item_id)
        if (
            entry is not None
            and reported is not None
            and (entry.stamp is None or entry.stamp <= reported)
        ):
            return
        try:
            library_item = await self.mass.music.get_library_item_by_prov_id(
                media_type=MediaType.AUDIOBOOK,
                item_id=item_id,
                provider_instance_id_or_domain=self.instance_id,
            )
            if library_item is None:
                if entry is None:
                    self._imported.pop(item_id, None)
                return  # not in Music Assistant's library (yet): the next import retries
            if entry is None or (entry.seconds == 0 and not entry.fully_played):
                await self.mass.music.mark_item_unplayed(
                    library_item, provider_instance_id=self.instance_id
                )
            else:
                await self.mass.music.mark_item_played(
                    library_item,
                    fully_played=entry.fully_played,
                    seconds_played=entry.seconds,
                    user_initiated=False,
                    provider_instance_id=self.instance_id,
                )
        except Exception as err:  # noqa: BLE001 - one book must not stop the others
            self.logger.warning(
                "Could not update the playlog for audiobook %s: %s", item_id, type(err).__name__
            )
            return
        if value is None:
            self._imported.pop(item_id, None)
        else:
            self._imported[item_id] = value

    # -- helpers ---------------------------------------------------------------

    async def _handle_stream_request(self, request: web.Request) -> web.StreamResponse:
        return await proxy_audio(
            request, tokens=self._tokens, client=self._client, logger=self.logger
        )

    async def _fetch_book(self, item_id: str) -> BookFields:
        try:
            detail = await self._client.get_audiobook(item_id)
        except TandemNotFoundError:
            raise MediaNotFoundError(f"Tandem audiobook {item_id} not found") from None
        except TandemError as err:
            raise MediaNotFoundError(f"Tandem audiobook {item_id} unavailable: {err}") from None
        fields = parse_book(detail)
        if fields is None:
            raise MediaNotFoundError(f"Tandem audiobook {item_id} not found")
        pair_id = detail.get("pair_id")
        self._pair_ids[fields.item_id] = pair_id if isinstance(pair_id, int) else None
        self._books[fields.item_id] = fields
        return fields

    async def _get_chapters(self, fields: BookFields) -> list[ChapterFields]:
        cached = self._chapters.get(fields.item_id)
        if cached is not None and cached[0] == fields.fingerprint:
            return cached[1]
        try:
            chapters = parse_chapters(await self._client.get_chapters(fields.item_id))
        except TandemError as err:
            self.logger.debug("No chapters for audiobook %s: %s", fields.item_id, err)
            return []
        self._chapters[fields.item_id] = (fields.fingerprint, chapters)
        return chapters

    def _to_audiobook(self, fields: BookFields, chapters: list[ChapterFields]) -> Audiobook:
        content_type = content_type_for(fields.file_format)
        book = Audiobook(
            item_id=fields.item_id,
            provider=self.instance_id,
            name=fields.title,
            duration=fields.duration_s,
            publisher=fields.publisher,
            provider_mappings={
                ProviderMapping(
                    item_id=fields.item_id,
                    provider_domain=self.domain,
                    provider_instance=self.instance_id,
                    audio_format=AudioFormat(content_type=content_type),
                )
            },
        )
        # Plain strings: this provider declares no author/narrator artist types.
        book.authors = UniqueList(fields.authors)
        book.narrators = UniqueList(fields.narrators)
        meta = book.metadata
        meta.description = fields.description
        meta.languages = UniqueList([fields.language] if fields.language else [])
        if fields.publish_year and 1 <= fields.publish_year <= 9999:
            meta.release_date = datetime(fields.publish_year, 1, 1, tzinfo=UTC)
        meta.collections = UniqueList(
            MediaItemCollection(title=name, sequence=index) for name, index in fields.series
        )
        meta.genres = set(fields.genres)
        meta.explicit = fields.explicit
        meta.images = UniqueList(
            [
                MediaItemImage(
                    type=ImageType.THUMB,
                    path=fields.cover_filename,
                    provider=self.instance_id,
                    remotely_accessible=False,
                )
            ]
            if fields.cover_filename
            else []
        )
        meta.chapters = [
            MediaItemChapter(position=c.position, name=c.name, start=c.start, end=c.end)
            for c in chapters
        ]
        book.date_added = fields.added_at
        return book


__all__ = ["SUPPORTED_FEATURES", "TandemProvider", "content_type_for"]
