"""Local stream proxy: ffmpeg reads a key-free URL, Tandem gets the key in a header.

No Music Assistant imports. ``provider.py`` registers :func:`proxy_audio` as a dynamic
route on Music Assistant's stream server and hands ffmpeg that route's URL.

Why a proxy rather than ffmpeg's ``-headers``: Music Assistant logs ffmpeg's arguments
(``helpers/ffmpeg.py``, "started with args") and only masks the ones that look like a
URL or a path, so a header argument would be written to the log verbatim. And Tandem
refuses a key in ``?token=``.

The stream server is reachable by the players on the network, so the route is not
open: each URL carries a random token that names one audiobook, stops working when
unused for ``ttl_s``, and is forgotten when the provider unloads. It is not the API
key and cannot reach anything else in Tandem.
"""

from __future__ import annotations

import logging
import secrets
import time
from collections.abc import Callable

import aiohttp
from aiohttp import web

from .client import TandemClient, TandemError

CHUNK_SIZE = 64 * 1024
# Long enough for a paused book to resume on the same URL; refreshed on every request.
TOKEN_TTL_S = 6 * 3600

# Upstream response headers that describe the bytes, and so must reach ffmpeg.
_FORWARDED = ("Content-Type", "Content-Length", "Content-Range", "Accept-Ranges")
# Upstream statuses passed through as they are; anything else is a 502.
_PASSED_ERRORS = (404, 416)


class StreamTokens:
    """Random, expiring tokens that each name one audiobook."""

    def __init__(self, ttl_s: float = TOKEN_TTL_S, clock: Callable[[], float] = time.monotonic):
        self._ttl = ttl_s
        self._clock = clock
        self._tokens: dict[str, tuple[str, float]] = {}

    def __len__(self) -> int:
        return len(self._tokens)

    def issue(self, audiobook_id: str) -> str:
        now = self._clock()
        self._tokens = {t: v for t, v in self._tokens.items() if v[1] > now}
        token = secrets.token_urlsafe(32)
        self._tokens[token] = (audiobook_id, now + self._ttl)
        return token

    def resolve(self, token: str | None) -> str | None:
        if not token:
            return None
        entry = self._tokens.get(token)
        if entry is None:
            return None
        now = self._clock()
        audiobook_id, expires = entry
        if expires <= now:
            del self._tokens[token]
            return None
        self._tokens[token] = (audiobook_id, now + self._ttl)
        return audiobook_id

    def clear(self) -> None:
        self._tokens.clear()


async def proxy_audio(
    request: web.Request,
    *,
    tokens: StreamTokens,
    client: TandemClient,
    logger: logging.Logger,
    chunk_size: int = CHUNK_SIZE,
) -> web.StreamResponse:
    """Serve one ffmpeg request by streaming ``GET /api/files/audiobook/{id}``.

    ``Range`` goes upstream as given; status and the byte-describing headers come
    back. The body is copied chunk by chunk, never buffered whole.
    """
    if request.method != "GET":
        return web.Response(status=405, headers={"Allow": "GET"})
    audiobook_id = tokens.resolve(request.query.get("t"))
    if audiobook_id is None:
        return web.Response(status=404)

    path = f"/api/files/audiobook/{audiobook_id}"
    response: web.StreamResponse | None = None
    try:
        async with client.open_audio(audiobook_id, request.headers.get("Range")) as upstream:
            if upstream.status not in (200, 206):
                logger.warning("Tandem GET %s answered HTTP %s", path, upstream.status)
                status = upstream.status if upstream.status in _PASSED_ERRORS else 502
                headers = {}
                if status == 416 and "Content-Range" in upstream.headers:
                    headers["Content-Range"] = upstream.headers["Content-Range"]
                return web.Response(status=status, headers=headers)
            response = web.StreamResponse(status=upstream.status)
            for name in _FORWARDED:
                if name in upstream.headers:
                    response.headers[name] = upstream.headers[name]
            await response.prepare(request)
            async for chunk in upstream.content.iter_chunked(chunk_size):
                await response.write(chunk)
            await response.write_eof()
            return response
    except (ConnectionError, aiohttp.ClientConnectionResetError):
        # ffmpeg went away (a pause, a seek, a stop): nothing to report. Music
        # Assistant's aiohttp raises a bare ConnectionError("Connection lost") here.
        logger.debug("Stream reader closed the connection for %s", path)
        return response if response is not None else web.Response(status=499)
    except (aiohttp.ClientError, TimeoutError, TandemError) as err:
        logger.warning("Tandem GET %s failed: %s", path, type(err).__name__)
        if response is None:
            return web.Response(status=502)
        # Headers are already sent; ending early makes ffmpeg reconnect with a Range.
        return response
