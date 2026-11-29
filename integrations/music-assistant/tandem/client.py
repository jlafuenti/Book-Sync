"""HTTP client for the Tandem API, as reached with a per-user API key.

No Music Assistant imports: this module is tested on its own in CI.

The key travels only in the ``Authorization`` header. It is never put in a URL (Tandem
refuses a key in ``?token=``, and a URL ends up in logs), never in an exception message,
and never in ``repr``. Errors name the method, the path and the status, nothing else.
Every request has a timeout.
"""

from __future__ import annotations

import re
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote, urlsplit

import aiohttp

# Short calls: metadata, positions, covers. The chapters call runs ffprobe on the server,
# which is why the total is generous rather than tight.
REQUEST_TIMEOUT = aiohttp.ClientTimeout(total=30, sock_connect=10)
# The audio stream lasts as long as the listening does, so no total; a stalled read
# still ends it, and ffmpeg reconnects with a Range request.
STREAM_TIMEOUT = aiohttp.ClientTimeout(total=None, sock_connect=10, sock_read=60)

PAGE_SIZE = 100  # Tandem's default page size; its maximum is 500

_ID = re.compile(r"^[0-9]{1,18}$")
_COVER_NAME = re.compile(r"^[^/\\]+$")


class TandemError(Exception):
    """A Tandem request failed. The message names method, path and status only."""

    def __init__(self, method: str, path: str, status: int | None, reason: str | None = None):
        self.method = method
        self.path = path
        self.status = status
        if status is not None:
            message = f"Tandem {method} {path} answered HTTP {status}"
        else:
            message = f"Tandem {method} {path} failed: {reason or 'no response'}"
        super().__init__(message)


class TandemAuthError(TandemError):
    """401 or 403: the key is wrong, expired or revoked, or the account needs attention."""


class TandemNotFoundError(TandemError):
    """404, or an id that cannot name a Tandem row."""


class TandemConnectionError(TandemError):
    """No HTTP answer at all: DNS, refused connection, TLS, or a timeout."""


@dataclass(frozen=True)
class PositionWriteResult:
    """Outcome of a position write.

    ``accepted`` False is Tandem's 409: it holds a newer position, returned in
    ``position``. That is a normal outcome, not an error.
    """

    accepted: bool
    position: dict[str, Any]


def normalize_base_url(value: object) -> str:
    """The base URL as the client uses it: http(s), a host, no trailing slash.

    Userinfo, a query and a fragment are refused rather than silently dropped. The
    refused value is not repeated in the error, since userinfo can carry a password.
    """
    raw = str(value or "").strip()
    while raw.endswith("/"):
        raw = raw[:-1]
    if not raw:
        raise ValueError("The Tandem URL is empty.")
    parts = urlsplit(raw)
    if parts.scheme not in ("http", "https"):
        raise ValueError("The Tandem URL must start with http:// or https://.")
    if not parts.hostname:
        raise ValueError("The Tandem URL has no host name.")
    if parts.username is not None or parts.password is not None:
        raise ValueError("The Tandem URL must not contain a user name or password.")
    if parts.query or parts.fragment or "?" in raw or "#" in raw:
        raise ValueError("The Tandem URL must not contain a query or a fragment.")
    return raw


def _checked_id(method: str, path_template: str, ident: object) -> str:
    text = str(ident).strip()
    if not _ID.match(text):
        # Never let a malformed id become part of a path.
        raise TandemNotFoundError(method, path_template, None, "invalid id")
    return text


class TandemClient:
    """The routes an API key may reach (docs/api.md, "API keys")."""

    def __init__(self, session: aiohttp.ClientSession, base_url: str, api_key: str) -> None:
        key = (api_key or "").strip()
        if not key:
            raise ValueError("The Tandem API key is empty.")
        self._session = session
        self._base = normalize_base_url(base_url)
        self._headers = {"Authorization": f"Bearer {key}", "Accept": "application/json"}

    def __repr__(self) -> str:
        return f"TandemClient(base_url={self._base!r})"

    @property
    def base_url(self) -> str:
        return self._base

    # -- plumbing ------------------------------------------------------------

    async def _request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, str] | None = None,
        json: dict[str, Any] | None = None,
        expect: tuple[int, ...] = (200,),
        want: str = "json",
    ) -> tuple[int, Any]:
        url = self._base + path
        try:
            async with self._session.request(
                method,
                url,
                params=params,
                json=json,
                headers=self._headers,
                timeout=REQUEST_TIMEOUT,
                allow_redirects=False,
            ) as resp:
                status = resp.status
                if status in expect:
                    if status == 204:
                        return status, None
                    if want == "bytes":
                        return status, await resp.read()
                    return status, await resp.json(content_type=None)
        except (aiohttp.ClientError, TimeoutError, ValueError) as err:
            # ValueError: a body that is not JSON. The exception's own text can carry
            # the URL, which is harmless, but never the header; still, report the type.
            raise TandemConnectionError(method, path, None, type(err).__name__) from None
        if status in (401, 403):
            raise TandemAuthError(method, path, status)
        if status == 404:
            raise TandemNotFoundError(method, path, status)
        raise TandemError(method, path, status)

    async def _iter_pages(self, path: str, page_size: int) -> AsyncIterator[dict[str, Any]]:
        """Every row of a paged list route (``items``/``total``, 1-based ``page``)."""
        page = 1
        while True:
            _, data = await self._request(
                "GET", path, params={"page": str(page), "limit": str(page_size)}
            )
            items = data.get("items") if isinstance(data, dict) else None
            if not items:
                return
            for item in items:
                if isinstance(item, dict):
                    yield item
            total = data.get("total")
            if not isinstance(total, int) or page * page_size >= total:
                return
            page += 1

    # -- account -------------------------------------------------------------

    async def get_me(self) -> dict[str, Any]:
        """``GET /api/auth/me``: who the key belongs to."""
        _, data = await self._request("GET", "/api/auth/me")
        return data if isinstance(data, dict) else {}

    # -- library -------------------------------------------------------------

    def iter_audiobooks(self, page_size: int = PAGE_SIZE) -> AsyncIterator[dict[str, Any]]:
        """Every audiobook row, walking ``GET /api/library/audiobooks`` page by page."""
        return self._iter_pages("/api/library/audiobooks", page_size)

    async def get_audiobook(self, audiobook_id: object) -> dict[str, Any]:
        """``GET /api/library/audiobooks/{id}``, which also carries ``pair_id``."""
        ident = _checked_id("GET", "/api/library/audiobooks/{id}", audiobook_id)
        _, data = await self._request("GET", f"/api/library/audiobooks/{ident}")
        return data if isinstance(data, dict) else {}

    async def get_chapters(self, audiobook_id: object) -> list[Any]:
        """``GET /api/library/audiobooks/{id}/chapters`` (ffprobe runs per call)."""
        ident = _checked_id("GET", "/api/library/audiobooks/{id}/chapters", audiobook_id)
        _, data = await self._request("GET", f"/api/library/audiobooks/{ident}/chapters")
        return data if isinstance(data, list) else []

    # -- positions -----------------------------------------------------------

    async def get_position(self, scope: str, ident: object) -> dict[str, Any] | None:
        """``GET /api/sync/position/{scope}/{ident}``; None on 204 (no position)."""
        if scope not in ("pair", "audiobook"):
            raise ValueError("scope must be 'pair' or 'audiobook'")
        checked = _checked_id("GET", "/api/sync/position/{scope}/{ident}", ident)
        _, data = await self._request(
            "GET", f"/api/sync/position/{scope}/{checked}", expect=(200, 204)
        )
        return data if isinstance(data, dict) else None

    def iter_positions(self, page_size: int = PAGE_SIZE) -> AsyncIterator[dict[str, Any]]:
        """Every position the user has, walking ``GET /api/sync/positions`` page by page.

        Rows of every scope come back. A pair row carries the pair's ``audiobook_id``
        (and ``ebook_id``) as well as ``book_pair_id``; an ebook row has no audiobook.
        """
        return self._iter_pages("/api/sync/positions", page_size)

    async def put_audiobook_position(
        self, audiobook_id: object, body: dict[str, Any]
    ) -> PositionWriteResult:
        """``PUT /api/sync/position/audiobook/{id}``; the server folds it onto a pair."""
        ident = _checked_id("PUT", "/api/sync/position/audiobook/{id}", audiobook_id)
        status, data = await self._request(
            "PUT",
            f"/api/sync/position/audiobook/{ident}",
            json=body,
            expect=(200, 409),
        )
        return PositionWriteResult(
            accepted=status == 200, position=data if isinstance(data, dict) else {}
        )

    # -- files ---------------------------------------------------------------

    async def get_cover(self, filename: str) -> bytes:
        """``GET /api/files/covers/{filename}`` as bytes."""
        name = str(filename or "")
        if not _COVER_NAME.match(name) or name in (".", ".."):
            raise ValueError("not a cover file name")
        _, data = await self._request(
            "GET", f"/api/files/covers/{quote(name, safe='')}", want="bytes"
        )
        return bytes(data)

    def open_audio(
        self, audiobook_id: object, range_header: str | None
    ) -> aiohttp.client._RequestContextManager:
        """Open ``GET /api/files/audiobook/{id}`` for streaming; use as ``async with``.

        The caller reads the status and headers itself (200, 206 and 416 are all
        meaningful to a proxy). ``Range`` is forwarded as given.
        """
        ident = _checked_id("GET", "/api/files/audiobook/{id}", audiobook_id)
        headers = dict(self._headers)
        headers["Accept"] = "*/*"
        if range_header:
            headers["Range"] = range_header
        return self._session.get(
            f"{self._base}/api/files/audiobook/{ident}",
            headers=headers,
            timeout=STREAM_TIMEOUT,
            allow_redirects=False,
            # The body is audio: never let aiohttp decode it.
            auto_decompress=False,
        )
