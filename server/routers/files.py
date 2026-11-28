"""
File serving router: download ebooks, audiobooks, and sync maps.
Supports range requests for audio streaming.
"""

import os
from pathlib import Path
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import FileResponse, StreamingResponse
import jwt
from jwt import PyJWTError as JWTError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from config import settings

from database import get_db
from models.user import User
from models.book import EBook, AudioBook, BookPair
from models.sync_map import SyncMap, SyncPoint
from schemas import SyncMapResponse, SyncMapWordsResponse, SyncPointWordsResponse
from routers.auth import authenticate_api_key, get_current_user, is_api_key, session_is_live
from utils import safe_join

router = APIRouter(prefix="/api/files", tags=["files"])


def _decode_or_401(token: str) -> dict:
    try:
        return jwt.decode(token, settings.jwt_secret_key, algorithms=[settings.jwt_algorithm])
    except JWTError:
        raise HTTPException(status_code=401, detail="Invalid token")


async def _load_active_user(db: AsyncSession, payload: dict) -> User:
    user_id: Optional[str] = payload.get("sub")
    if user_id is None:
        raise HTTPException(status_code=401, detail="Invalid token")
    result = await db.execute(select(User).where(User.id == int(user_id)))
    user = result.scalar_one_or_none()
    if user is None or not user.is_active:
        raise HTTPException(status_code=401, detail="Invalid token")
    return user


async def _resolve_media_user(
    request: Request,
    db: AsyncSession,
    token_query: Optional[str],
    resource_type: str,
    resource_id: str,
) -> User:
    """Shared auth resolver for media endpoints: accepts a full access token
    via the Authorization header (never exposed in a URL/log), or a token
    scoped to this exact resource via ?token= (required for consumers that
    can't send a header, e.g. img tags, the Cast SDK's media URL)."""
    auth_header = request.headers.get("authorization", "") if request else ""

    if auth_header.lower().startswith("bearer "):
        bearer = auth_header[7:]
        if is_api_key(bearer):
            # Issue #966. The same resolver `get_current_user` uses, so a key's
            # kill switches, its forced-reset refusal and its route allow-list
            # are the same here as everywhere else. Header only: a key in
            # `?token=` falls through to the media-token decode below and is
            # refused as an undecodable token.
            return await authenticate_api_key(request, db, bearer)
        payload = _decode_or_401(bearer)
        if payload.get("type") != "access":
            raise HTTPException(status_code=401, detail="Invalid token")
    elif token_query:
        payload = _decode_or_401(token_query)
        if (
            payload.get("type") != "media"
            or payload.get("resource_type") != resource_type
            or payload.get("resource_id") != resource_id
        ):
            raise HTTPException(status_code=401, detail="Invalid or mismatched media token")
    else:
        raise HTTPException(status_code=401, detail="Not authenticated")

    user = await _load_active_user(db, payload)
    # Both token types, not just media (issue #206). Logout, self password-change
    # and admin reset all bump `token_version` precisely so an already-issued
    # token stops working; guarding this compare behind `type == "media"` meant a
    # leaked 24h access token kept streaming covers and audio after the user had
    # logged out — on the two endpoints most worth having for bulk download, and
    # nowhere else in the API, because every other route goes through
    # `get_current_user`, which has always compared it.
    if payload.get("ver", 0) != user.token_version:
        raise HTTPException(status_code=401, detail="Invalid token")
    # And the same for the session the token names (issue #250): a per-device
    # logout does not bump `token_version`, so `ver` alone would let a
    # signed-out device go on streaming covers and audio here — the identical
    # hole issue #206 closed on these two endpoints, reopened from the other
    # side. A token with no `sid` predates sessions and is judged on `ver` only.
    session_jti = payload.get("sid")
    if session_jti is not None and not await session_is_live(db, session_jti, user.id):
        raise HTTPException(status_code=401, detail="Invalid token")
    # This resolver bypasses `get_current_user` entirely, so the forced-reset gate
    # has to be repeated here or a temporary credential could still stream the
    # whole library (issue #209). No media route is on the allow-list, so there is
    # nothing to check the path against — the flag alone refuses.
    #
    # After the version compare, not before: a token that is already dead should
    # answer 401 like it does on every other route, rather than a 403 telling the
    # client to go and reset a password its session can no longer reach.
    if user.must_reset_password:
        raise HTTPException(status_code=403, detail="password_reset_required")
    return user


async def get_user_for_cover(
    filename: str,
    request: Request,
    db: AsyncSession = Depends(get_db, scope="function"),
    token_query: Optional[str] = Query(None, alias="token"),
) -> User:
    """Auth dependency for cover serving: accepts a full access token via
    header, or a media token scoped to this exact filename via ?token=."""
    return await _resolve_media_user(request, db, token_query, "cover", filename)


async def get_user_for_audiobook(
    audiobook_id: int,
    request: Request,
    db: AsyncSession = Depends(get_db, scope="function"),
    token_query: Optional[str] = Query(None, alias="token"),
) -> User:
    """Auth dependency for audio streaming: accepts a full access token via
    header, or a media token scoped to this exact audiobook_id via ?token=."""
    return await _resolve_media_user(request, db, token_query, "audiobook", str(audiobook_id))

# MIME type mapping
MIME_TYPES = {
    ".epub": "application/epub+zip",
    ".pdf": "application/pdf",
    ".mp3": "audio/mpeg",
    ".m4a": "audio/mp4",
    ".m4b": "audio/mp4",
    ".flac": "audio/flac",
    ".ogg": "audio/ogg",
    ".wav": "audio/wav",
    ".aac": "audio/aac",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".webp": "image/webp",
}


@router.get("/ebook/{ebook_id}")
async def download_ebook(
    ebook_id: int,
    db: AsyncSession = Depends(get_db, scope="function"),
    _: User = Depends(get_current_user),
):
    """Download an ebook file."""
    result = await db.execute(select(EBook).where(EBook.id == ebook_id))
    ebook = result.scalar_one_or_none()
    if not ebook:
        raise HTTPException(status_code=404, detail="EBook not found")

    if not os.path.isfile(ebook.file_path):
        raise HTTPException(status_code=404, detail="EBook file not found on disk")

    ext = Path(ebook.filename).suffix.lower()
    media_type = MIME_TYPES.get(ext, "application/octet-stream")

    return FileResponse(
        path=ebook.file_path,
        filename=ebook.filename,
        media_type=media_type,
    )

@router.get("/covers/{filename}")
async def get_cover(
    filename: str,
    _: User = Depends(get_user_for_cover),
):
    """Serve a cover image by filename. Requires auth via header or ?token= query param."""
    file_path = safe_join(settings.covers_dir, filename)

    if not file_path.is_file():
        raise HTTPException(status_code=404, detail="Cover not found")

    ext = file_path.suffix.lower()
    media_type = MIME_TYPES.get(ext, "image/jpeg")

    return FileResponse(
        path=file_path,
        media_type=media_type,
    )


@router.get("/audiobook/{audiobook_id}")
async def download_audiobook(
    audiobook_id: int,
    request: Request,
    db: AsyncSession = Depends(get_db, scope="function"),
    _: User = Depends(get_user_for_audiobook),
):
    """
    Download or stream an audiobook file.
    Supports HTTP Range requests for seeking/streaming.
    """
    result = await db.execute(select(AudioBook).where(AudioBook.id == audiobook_id))
    audiobook = result.scalar_one_or_none()
    if not audiobook:
        raise HTTPException(status_code=404, detail="AudioBook not found")

    if not os.path.isfile(audiobook.file_path):
        raise HTTPException(status_code=404, detail="AudioBook file not found on disk")

    file_path = audiobook.file_path
    file_size = os.path.getsize(file_path)
    ext = Path(audiobook.filename).suffix.lower()
    media_type = MIME_TYPES.get(ext, "application/octet-stream")

    # Handle range requests for audio streaming
    range_header = request.headers.get("range")
    if range_header:
        return _range_response(file_path, file_size, media_type, range_header)

    # Don't set `filename=` — that adds Content-Disposition: attachment, which makes the
    # Cast receiver's HTML5 <audio> element refuse to play (it tries to download instead).
    # Cast streaming is the only consumer of this endpoint; downloads happen via direct file
    # access on the device for offline playback.
    return FileResponse(
        path=file_path,
        media_type=media_type,
        headers={
            "Accept-Ranges": "bytes",
            "Content-Disposition": "inline",
        },
    )


def _range_response(
    file_path: str, file_size: int, media_type: str, range_header: str
) -> StreamingResponse:
    """Create a 206 Partial Content response for range requests."""
    try:
        range_spec = range_header.replace("bytes=", "")
        start_str, end_str = range_spec.split("-")
        start = int(start_str) if start_str else 0
        end = int(end_str) if end_str else file_size - 1
    except (ValueError, IndexError):
        raise HTTPException(status_code=416, detail="Invalid range header")

    if start >= file_size or end >= file_size:
        raise HTTPException(status_code=416, detail="Range out of bounds")

    chunk_size = end - start + 1

    def iterfile():
        with open(file_path, "rb") as f:
            f.seek(start)
            remaining = chunk_size
            while remaining > 0:
                read_size = min(8192, remaining)
                data = f.read(read_size)
                if not data:
                    break
                remaining -= len(data)
                yield data

    return StreamingResponse(
        iterfile(),
        status_code=206,
        media_type=media_type,
        headers={
            "Content-Range": f"bytes {start}-{end}/{file_size}",
            "Content-Length": str(chunk_size),
            "Accept-Ranges": "bytes",
        },
    )


@router.get("/syncmap/{pair_id}", response_model=SyncMapResponse)
async def download_sync_map(
    pair_id: int,
    db: AsyncSession = Depends(get_db, scope="function"),
    _: User = Depends(get_current_user),
):
    """Download the sync map for a book pair (sentence-to-timestamp mapping)."""
    result = await db.execute(
        select(SyncMap)
        .options(selectinload(SyncMap.sync_points))
        .where(SyncMap.book_pair_id == pair_id)
    )
    sync_map = result.scalar_one_or_none()

    if not sync_map:
        raise HTTPException(
            status_code=404,
            detail="Sync map not found. Has transcription been completed for this pair?",
        )

    return sync_map


@router.get("/syncmap/{pair_id}/words", response_model=SyncMapWordsResponse)
async def download_sync_map_words(
    pair_id: int,
    db: AsyncSession = Depends(get_db, scope="function"),
    _: User = Depends(get_current_user),
):
    """Per-token audio start times for a pair's sync map (issue #835).

    Only sentences that have them are listed — an interpolated sentence, or a
    map built from a transcript without word timing, has none — so a client
    that gets an empty list simply has no word-level data for this pair. Kept
    apart from the map endpoint so that response does not grow.
    """
    sync_map = (await db.execute(
        select(SyncMap.id, SyncMap.version).where(SyncMap.book_pair_id == pair_id)
    )).one_or_none()
    if not sync_map:
        raise HTTPException(
            status_code=404,
            detail="Sync map not found. Has transcription been completed for this pair?",
        )

    rows = (await db.execute(
        select(
            SyncPoint.epub_chapter, SyncPoint.epub_sentence_index, SyncPoint.word_starts
        )
        .where(SyncPoint.sync_map_id == sync_map.id, SyncPoint.word_starts.is_not(None))
        .order_by(SyncPoint.epub_chapter, SyncPoint.epub_sentence_index)
    )).all()

    return SyncMapWordsResponse(
        sync_map_id=sync_map.id,
        version=sync_map.version,
        points=[
            SyncPointWordsResponse(
                epub_chapter=chapter,
                epub_sentence_index=sentence,
                word_starts=[int(x) for x in starts.split(",") if x],
            )
            for chapter, sentence, starts in rows
        ],
    )
