"""Tandem JSON -> plain provider fields.

No Music Assistant imports: the glue in ``provider.py`` turns these dataclasses into
Music Assistant models, and everything here is tested on its own in CI. The mapping is
tolerant on purpose: a missing or malformed field becomes "unknown", never an
exception, because one odd row must not stop a library sync.

Multi-file audiobooks need no handling here. Tandem never imports them as audiobook
rows (``server/services/multi_file_audiobooks.py`` keeps them out of the scan and lists
them under Troubleshoot Library), so every row this API returns is one playable file.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from datetime import UTC, datetime

# The separators Tandem itself treats as joining several names in one field
# (server/services/tag_writer.py, `_drop_absorbed_co_authors`).
_NAME_SPLIT = re.compile(r"[,;&]")
_GENRE_SPLIT = re.compile(r"[,;]")


@dataclass(frozen=True)
class ChapterFields:
    position: int  # 1-based
    name: str
    start: float  # seconds
    end: float | None


@dataclass(frozen=True)
class BookFields:
    item_id: str
    title: str
    authors: list[str]
    narrators: list[str]
    series: list[tuple[str, float | None]]
    description: str | None
    publisher: str | None
    publish_year: int | None
    language: str | None
    genres: list[str]
    explicit: bool | None
    duration_s: int
    cover_filename: str | None
    file_format: str | None  # extension without the dot, lower case: "m4b", "mp3", ...
    added_at: datetime | None
    # Changes when the file does (a chapter edit rewrites it): keys the chapter cache.
    fingerprint: str


def split_names(value: object) -> list[str]:
    """Split a Tandem name field ("A, B & C") into names, keeping order, dropping repeats."""
    if not isinstance(value, str):
        return []
    seen: set[str] = set()
    names: list[str] = []
    for part in _NAME_SPLIT.split(value):
        name = part.strip()
        if name and name.casefold() not in seen:
            seen.add(name.casefold())
            names.append(name)
    return names


def _split_genres(value: object) -> list[str]:
    if not isinstance(value, str):
        return []
    out: list[str] = []
    for part in _GENRE_SPLIT.split(value):
        g = part.strip()
        if g and g not in out:
            out.append(g)
    return out


def _text(value: object) -> str | None:
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


def _int(value: object) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value)
    return None


def _float(value: object) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    return None


def cover_filename(cover_path: object) -> str | None:
    """The file name ``GET /api/files/covers/{filename}`` serves for a ``cover_path``.

    Tandem stores ``/api/files/covers/<name>[?...]``; the server resolves it the same
    way (``utils.resolve_cover_url``).
    """
    if not isinstance(cover_path, str) or not cover_path:
        return None
    name = os.path.basename(cover_path.split("?", 1)[0])
    if not name or name in (".", ".."):
        return None
    return name


def parse_utc(value: object) -> datetime | None:
    """An ISO timestamp from Tandem (naive means UTC) as an aware UTC datetime."""
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


# The name the resume code uses; same rule.
parse_captured_at = parse_utc


def _series(value: object) -> list[tuple[str, float | None]]:
    if not isinstance(value, list):
        return []
    out: list[tuple[str, float | None]] = []
    for entry in value:
        if not isinstance(entry, dict):
            continue
        name = _text(entry.get("name"))
        if name:
            out.append((name, _float(entry.get("index"))))
    return out


def parse_book(row: object) -> BookFields | None:
    """One ``AudioBookResponse`` row, or None when it has no usable id."""
    if not isinstance(row, dict):
        return None
    book_id = _int(row.get("id"))
    if book_id is None or book_id < 0:
        return None
    filename = _text(row.get("filename"))
    stem, ext = os.path.splitext(filename or "")
    title = _text(row.get("title")) or _text(stem) or f"Audiobook {book_id}"
    file_format = _text(row.get("format"))
    if file_format:
        file_format = file_format.lower().lstrip(".")
    elif ext:
        file_format = ext.lower().lstrip(".")
    explicit = row.get("is_explicit")
    duration = _int(row.get("duration_seconds")) or 0
    size = _int(row.get("file_size"))
    return BookFields(
        item_id=str(book_id),
        title=title,
        authors=split_names(row.get("author")),
        narrators=split_names(row.get("narrators")),
        series=_series(row.get("series_list")),
        description=_text(row.get("description")),
        publisher=_text(row.get("publisher")),
        publish_year=_int(row.get("publish_year")),
        language=_text(row.get("language")),
        genres=_split_genres(row.get("genres")),
        explicit=explicit if isinstance(explicit, bool) else None,
        duration_s=max(duration, 0),
        cover_filename=cover_filename(row.get("cover_path")),
        file_format=file_format or None,
        added_at=parse_utc(row.get("uploaded_at")),
        fingerprint=f"{size if size is not None else ''}:{duration}",
    )


def parse_chapters(rows: object) -> list[ChapterFields]:
    """``GET .../chapters`` rows (seconds) as 1-based chapters; bad rows are skipped."""
    if not isinstance(rows, list):
        return []
    out: list[ChapterFields] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        start = _float(row.get("start_time"))
        if start is None:
            continue
        end = _float(row.get("end_time"))
        position = len(out) + 1
        name = _text(row.get("title")) or f"Chapter {position}"
        out.append(ChapterFields(position=position, name=name, start=start, end=end))
    return out
