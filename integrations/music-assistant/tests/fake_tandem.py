"""A small in-process stand-in for the Tandem API, for the provider's tests.

It serves only the routes an API key may reach (docs/api.md, "API keys"), checks the
bearer header the way the real server does, and records every request so a test can
assert on what was sent. Fixtures are synthetic.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from aiohttp import web

# Low-entropy on purpose: a test value, not a secret, and nothing a scanner should flag.
API_KEY = "tandem_" + "x" * 24

AUDIO_BYTES = bytes(range(256)) * 64  # 16 KiB of deterministic "audio"


def book(book_id: int, **overrides: Any) -> dict[str, Any]:
    """One `AudioBookResponse`-shaped row with every field the provider reads."""
    row: dict[str, Any] = {
        "id": book_id,
        "title": f"Axis Test {book_id}",
        "author": "Herman Melville",
        "filename": f"axis-test-{book_id}.m4b",
        "file_size": 1000 + book_id,
        "format": "m4b",
        "series_list": [{"name": "Axis", "index": 2.0}],
        "uploaded_at": "2026-01-02T03:04:05",
        "description": "A scrivener prefers not to.",
        "publisher": "Public Domain Press",
        "publish_year": 1853,
        "language": "en",
        "genres": "Fiction, Classics",
        "narrators": "A. Reader",
        "is_explicit": False,
        "cover_path": f"/api/files/covers/audiobook_{book_id}.jpg",
        "duration_seconds": 3600,
    }
    row.update(overrides)
    return row


def position(scope: str, ident: int, **overrides: Any) -> dict[str, Any]:
    """One `PositionResponse`-shaped row, as `GET /api/sync/positions` lists it.

    A pair row carries its pair's ``audiobook_id`` too, as the real server's does; pass
    ``audiobook_id`` for it (and ``ebook_id`` for an ebook row).
    """
    row: dict[str, Any] = {
        "scope": scope,
        "book_pair_id": ident if scope == "pair" else None,
        "ebook_id": ident if scope == "ebook" else None,
        "audiobook_id": ident if scope == "audiobook" else None,
        "source": "audiobook",
        "anchor_revision": 1,
        "audio_position_ms": 60000,
        "is_completed": False,
        "captured_at": "2026-02-03T04:05:06Z",
        "updated_at": "2026-02-03T04:05:07Z",
        "device_id": "phone-1",
        "device_name": "Phone",
        "hints": [],
    }
    row.update(overrides)
    return row


@dataclass
class Recorded:
    method: str
    path: str
    query: dict[str, str]
    headers: dict[str, str]
    body: Any = None


@dataclass
class FakeTandem:
    books: list[dict[str, Any]] = field(default_factory=list)
    pair_ids: dict[int, int] = field(default_factory=dict)
    chapters: dict[int, list[dict[str, Any]]] = field(default_factory=dict)
    positions: dict[tuple[str, int], dict[str, Any]] = field(default_factory=dict)
    covers: dict[str, bytes] = field(default_factory=dict)
    # (method, route-path) -> status to answer instead of the normal response
    fail: dict[tuple[str, str], int] = field(default_factory=dict)
    # a PUT answered 409 with this body, when set
    conflict_body: dict[str, Any] | None = None
    requests: list[Recorded] = field(default_factory=list)
    # report this `total` on list pages instead of the real count
    total_override: int | None = None
    username: str = "reader"

    def app(self) -> web.Application:
        app = web.Application(middlewares=[self._middleware])
        app.router.add_get("/api/auth/me", self._me)
        app.router.add_get("/api/library/audiobooks", self._list)
        app.router.add_get("/api/library/audiobooks/{book_id}", self._detail)
        app.router.add_get("/api/library/audiobooks/{book_id}/chapters", self._chapters)
        app.router.add_get("/api/sync/positions", self._list_positions)
        app.router.add_get("/api/sync/position/{scope}/{ident}", self._get_position)
        app.router.add_put("/api/sync/position/{scope}/{ident}", self._put_position)
        app.router.add_get("/api/files/covers/{filename}", self._cover)
        app.router.add_get("/api/files/audiobook/{audiobook_id}", self._audio)
        return app

    # -- plumbing ------------------------------------------------------------

    @web.middleware
    async def _middleware(self, request: web.Request, handler: Any) -> web.StreamResponse:
        body = None
        if request.method == "PUT":
            body = await request.json()
        self.requests.append(
            Recorded(
                method=request.method,
                path=request.path,
                query=dict(request.query),
                headers=dict(request.headers),
                body=body,
            )
        )
        if request.headers.get("Authorization") != f"Bearer {API_KEY}":
            return web.json_response({"detail": "Not authenticated"}, status=401)
        route = (
            request.match_info.route.resource.canonical if request.match_info.route.resource else ""
        )
        if (status := self.fail.get((request.method, route))) is not None:
            return web.json_response({"detail": "forced"}, status=status)
        return await handler(request)

    def _find(self, book_id: int) -> dict[str, Any] | None:
        return next((b for b in self.books if b["id"] == book_id), None)

    # -- routes --------------------------------------------------------------

    async def _me(self, request: web.Request) -> web.Response:
        return web.json_response({"id": 7, "username": self.username, "role": "user"})

    async def _list(self, request: web.Request) -> web.Response:
        page = int(request.query.get("page", "1"))
        limit = int(request.query.get("limit", "100"))
        start = (page - 1) * limit
        items = self.books[start : start + limit]
        return web.json_response(
            {
                "items": items,
                "total": self.total_override
                if self.total_override is not None
                else len(self.books),
                "page": page,
                "limit": limit,
            }
        )

    async def _detail(self, request: web.Request) -> web.Response:
        book_id = int(request.match_info["book_id"])
        row = self._find(book_id)
        if row is None:
            return web.json_response({"detail": "Audiobook not found"}, status=404)
        pair_id = self.pair_ids.get(book_id)
        return web.json_response(
            {**row, "pair_id": pair_id, "pair_status": "synced" if pair_id else None}
        )

    async def _chapters(self, request: web.Request) -> web.Response:
        book_id = int(request.match_info["book_id"])
        if self._find(book_id) is None:
            return web.json_response({"detail": "Audiobook not found"}, status=404)
        return web.json_response(self.chapters.get(book_id, []))

    async def _list_positions(self, request: web.Request) -> web.Response:
        page = int(request.query.get("page", "1"))
        limit = int(request.query.get("limit", "100"))
        rows = list(self.positions.values())
        start = (page - 1) * limit
        return web.json_response(
            {
                "items": rows[start : start + limit],
                "total": self.total_override if self.total_override is not None else len(rows),
                "page": page,
                "limit": limit,
            }
        )

    async def _get_position(self, request: web.Request) -> web.Response:
        key = (request.match_info["scope"], int(request.match_info["ident"]))
        if key not in self.positions:
            return web.Response(status=204)
        return web.json_response(self.positions[key])

    async def _put_position(self, request: web.Request) -> web.Response:
        ident = int(request.match_info["ident"])
        if self.conflict_body is not None:
            return web.json_response(self.conflict_body, status=409)
        body = self.requests[-1].body
        pair_id = self.pair_ids.get(ident)
        scope, key_ident = ("pair", pair_id) if pair_id else ("audiobook", ident)
        stored = {
            "scope": scope,
            "book_pair_id": pair_id,
            # The real server fills a pair row's ids in from the pair (to_response_dict).
            "audiobook_id": ident,
            "source": body.get("source", "audiobook"),
            "anchor_revision": 1,
            "audio_position_ms": body.get("audio_position_ms"),
            "is_completed": bool(body.get("is_completed", False)),
            "captured_at": body.get("captured_at"),
            "updated_at": "2026-01-02T03:04:05",
            "hints": [],
        }
        self.positions[(scope, key_ident)] = stored
        return web.json_response(stored)

    async def _cover(self, request: web.Request) -> web.Response:
        name = request.match_info["filename"]
        if name not in self.covers:
            return web.json_response({"detail": "Cover not found"}, status=404)
        return web.Response(body=self.covers[name], content_type="image/jpeg")

    async def _audio(self, request: web.Request) -> web.StreamResponse:
        book_id = int(request.match_info["audiobook_id"])
        if self._find(book_id) is None:
            return web.json_response({"detail": "AudioBook not found"}, status=404)
        data = AUDIO_BYTES
        size = len(data)
        range_header = request.headers.get("Range")
        if not range_header:
            return web.Response(
                body=data,
                content_type="audio/mp4",
                headers={"Accept-Ranges": "bytes", "Content-Disposition": "inline"},
            )
        spec = range_header.replace("bytes=", "")
        start_s, end_s = spec.split("-")
        start = int(start_s) if start_s else 0
        end = int(end_s) if end_s else size - 1
        if start >= size or end >= size:
            return web.json_response({"detail": "Range out of bounds"}, status=416)
        chunk = data[start : end + 1]
        return web.Response(
            status=206,
            body=chunk,
            content_type="audio/mp4",
            headers={
                "Content-Range": f"bytes {start}-{end}/{size}",
                "Accept-Ranges": "bytes",
            },
        )
