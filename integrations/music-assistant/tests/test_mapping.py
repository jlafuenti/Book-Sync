"""Tandem JSON -> plain provider fields. No Music Assistant imports here."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from fake_tandem import book
from tandem.mapping import (
    BookFields,
    ChapterFields,
    cover_filename,
    parse_book,
    parse_captured_at,
    parse_chapters,
    split_names,
)


def test_every_field_is_mapped() -> None:
    fields = parse_book(book(5))
    assert fields == BookFields(
        item_id="5",
        title="Axis Test 5",
        authors=["Herman Melville"],
        narrators=["A. Reader"],
        series=[("Axis", 2.0)],
        description="A scrivener prefers not to.",
        publisher="Public Domain Press",
        publish_year=1853,
        language="en",
        genres=["Fiction", "Classics"],
        explicit=False,
        duration_s=3600,
        cover_filename="audiobook_5.jpg",
        file_format="m4b",
        added_at=datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC),
        fingerprint="1005:3600",
    )


@pytest.mark.parametrize(
    ("raw", "names"),
    [
        ("Herman Melville", ["Herman Melville"]),
        ("Jane Austen, Seth Grahame-Smith", ["Jane Austen", "Seth Grahame-Smith"]),
        ("A; B & C", ["A", "B", "C"]),
        ("  A ,, B  ", ["A", "B"]),
        ("A, a", ["A"]),
        ("", []),
        (None, []),
    ],
)
def test_split_names(raw: str | None, names: list[str]) -> None:
    assert split_names(raw) == names


def test_missing_optional_fields_are_tolerated() -> None:
    fields = parse_book({"id": 9, "title": "Bartleby"})
    assert fields is not None
    assert fields.authors == []
    assert fields.narrators == []
    assert fields.series == []
    assert fields.genres == []
    assert fields.duration_s == 0
    assert fields.cover_filename is None
    assert fields.file_format is None
    assert fields.added_at is None
    assert fields.publish_year is None


def test_null_fields_are_tolerated() -> None:
    fields = parse_book(
        book(
            3,
            author=None,
            narrators=None,
            series_list=None,
            genres=None,
            duration_seconds=None,
            cover_path=None,
            language=None,
            publish_year=None,
            uploaded_at=None,
        )
    )
    assert fields is not None
    assert fields.authors == []
    assert fields.duration_s == 0
    assert fields.cover_filename is None


@pytest.mark.parametrize("row", [{}, {"title": "No id"}, {"id": "x", "title": "Bad id"}, None, []])
def test_rows_without_a_usable_id_are_skipped(row: object) -> None:
    assert parse_book(row) is None  # type: ignore[arg-type]


def test_a_missing_title_falls_back_to_the_filename() -> None:
    fields = parse_book({"id": 2, "title": "", "filename": "bartleby.mp3"})
    assert fields is not None
    assert fields.title == "bartleby"


def test_format_falls_back_to_the_filename_extension() -> None:
    fields = parse_book({"id": 2, "title": "T", "filename": "bartleby.MP3"})
    assert fields is not None
    assert fields.file_format == "mp3"


@pytest.mark.parametrize(
    ("cover_path", "name"),
    [
        ("/api/files/covers/audiobook_1.jpg", "audiobook_1.jpg"),
        ("/api/files/covers/audiobook_1.jpg?v=3", "audiobook_1.jpg"),
        ("", None),
        (None, None),
        ("/api/files/covers/", None),
        ("/api/files/covers/..", None),
    ],
)
def test_cover_filename(cover_path: str | None, name: str | None) -> None:
    assert cover_filename(cover_path) == name


def test_series_without_index_and_bad_entries() -> None:
    fields = parse_book(
        book(1, series_list=[{"name": "Axis"}, {"name": ""}, "junk", {"name": "B", "index": 1.5}])
    )
    assert fields is not None
    assert fields.series == [("Axis", None), ("B", 1.5)]


def test_chapters() -> None:
    chapters = parse_chapters(
        [
            {"id": 0, "start_time": 0.0, "end_time": 61.5, "title": "Opening"},
            {"id": 1, "start_time": 61.5, "end_time": 120.0, "title": ""},
            {"id": 2, "start_time": "bad"},
            "junk",
        ]
    )
    assert chapters == [
        ChapterFields(position=1, name="Opening", start=0.0, end=61.5),
        ChapterFields(position=2, name="Chapter 2", start=61.5, end=120.0),
    ]


def test_chapters_from_a_non_list() -> None:
    assert parse_chapters(None) == []
    assert parse_chapters({"detail": "x"}) == []


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("2026-01-02T03:04:05", datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)),
        ("2026-01-02T03:04:05.250000", datetime(2026, 1, 2, 3, 4, 5, 250000, tzinfo=UTC)),
        ("2026-01-02T03:04:05+00:00", datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)),
        ("2026-01-02T04:04:05+01:00", datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)),
        (None, None),
        ("not a date", None),
    ],
)
def test_captured_at_is_aware_utc(raw: str | None, expected: datetime | None) -> None:
    # The server sends naive UTC; Music Assistant compares against aware datetimes.
    assert parse_captured_at(raw) == expected
