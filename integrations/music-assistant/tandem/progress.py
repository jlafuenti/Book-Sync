"""What position write to send to Tandem, and when.

No Music Assistant imports: this is the provider's write-back policy as a small pure
state machine, tested on its own. The rules follow docs/position-sync-contract.md,
"Headless clients (Music Assistant)":

- The first write of a play session claims ``source: "audiobook"``; heartbeats and
  pause/stop writes leave ``source`` out. A play session starts when Music Assistant
  asks for stream details (someone pressed play, a queue started the book, or a
  transfer to another player re-requested them).
- ``fully_played`` also sends ``is_completed: true``, unless the position is far short
  of the duration: a player that disconnects badly can report fully played early.
- Position 0 without ``fully_played`` is Music Assistant's "mark as unplayed" (and a
  heartbeat before the resume seek landed). A key cannot delete a position, so only
  ``is_completed: false`` is sent and the stored position is left where it is.
- There is no timer here: Music Assistant reports every 30 s and on pause/stop/skip.

The other direction, Tandem's positions into Music Assistant's playlog, is read here
too (:func:`positions_by_audiobook`); it never produces a write.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from .mapping import parse_utc

# A fully_played report this far (seconds) short of the end is not believed. Music
# Assistant's own report interval; the Audiobookshelf provider uses the same guard.
BOGUS_FULLY_PLAYED_MARGIN_S = 30

# Seconds of continuous listening between two history entries (Tandem's web player
# uses the same half hour).
HISTORY_INTERVAL_S = 30 * 60


@dataclass(frozen=True)
class PositionWrite:
    """One write to ``PUT /api/sync/position/audiobook/{id}``."""

    audio_position_ms: int | None
    is_completed: bool | None
    claim_source: bool
    log_history: bool = False

    def body(self, captured_at: datetime, device_id: str, device_name: str) -> dict[str, Any]:
        """The JSON body. ``captured_at`` is when the position was sampled."""
        if captured_at.tzinfo is None:
            captured_at = captured_at.replace(tzinfo=UTC)
        body: dict[str, Any] = {}
        if self.claim_source:
            body["source"] = "audiobook"
        if self.audio_position_ms is not None:
            body["audio_position_ms"] = self.audio_position_ms
        if self.is_completed is not None:
            body["is_completed"] = self.is_completed
        if self.log_history:
            body["append_to_log"] = True
        body["captured_at"] = captured_at.astimezone(UTC).isoformat()
        body["device_id"] = device_id
        body["device_name"] = device_name
        return body


class ProgressTracker:
    """Per provider instance: which books have an unused play-session claim."""

    def __init__(
        self, device_id: str, device_name: str, clock: Callable[[], float] = time.monotonic
    ) -> None:
        self.device_id = device_id
        self.device_name = device_name
        self._claims: set[str] = set()
        self._clock = clock
        self._logged_at: dict[str, float] = {}

    def start_session(self, item_id: str) -> None:
        """A play session started for this book (stream details were requested)."""
        self._claims.add(item_id)

    def end_session(self, item_id: str) -> None:
        """Forget an unused claim (e.g. the stream could not be opened)."""
        self._claims.discard(item_id)

    def decide(
        self,
        item_id: str,
        *,
        position_s: int | float | None,
        fully_played: bool,
        duration_s: int | float | None,
        is_playing: bool = True,
    ) -> PositionWrite | None:
        """The write for one ``on_played`` report, or None to send nothing.

        A write that moves the position consumes the book's claim, whether or not the
        server then accepts it; a skipped report or an is_completed-only write does not.

        A position write also asks for a history entry (``append_to_log``) when it is the
        first of a play session, when playback is no longer running (pause, stop, end of
        the book), and every half hour of listening in between: the cadence Tandem's own
        players use, so the book's position history shows where Music Assistant started
        and stopped without an entry per heartbeat.
        """
        position = max(int(position_s or 0), 0)
        duration = max(int(duration_s or 0), 0)

        if fully_played and duration and position < duration - BOGUS_FULLY_PLAYED_MARGIN_S:
            return None

        if position == 0:
            # "Marked unplayed", or a report before the resume seek: never move to 0.
            return PositionWrite(
                audio_position_ms=None,
                is_completed=bool(fully_played),
                claim_source=False,
            )

        claim = item_id in self._claims
        self._claims.discard(item_id)
        now = self._clock()
        logged_at = self._logged_at.get(item_id)
        log = (
            claim
            or fully_played
            or not is_playing
            or logged_at is None
            or now - logged_at >= HISTORY_INTERVAL_S
        )
        if log:
            self._logged_at[item_id] = now
        return PositionWrite(
            audio_position_ms=position * 1000,
            is_completed=True if fully_played else None,
            claim_source=claim,
            log_history=log,
        )


def resume_from_position(
    record: dict[str, Any] | None,
) -> tuple[bool, int, datetime | None] | None:
    """A Tandem position record as Music Assistant's ``(fully_played, ms, timestamp)``.

    None when there is no record (Tandem's 204). The timestamp is aware UTC, since
    Music Assistant compares it with its own aware playlog time; ``captured_at`` is
    preferred, ``updated_at`` stands in for a record that has none.
    """
    if record is None:
        return None
    position = record.get("audio_position_ms")
    ms = (
        int(position)
        if isinstance(position, (int, float)) and not isinstance(position, bool)
        else 0
    )
    stamp = parse_utc(record.get("captured_at")) or parse_utc(record.get("updated_at"))
    return bool(record.get("is_completed", False)), max(ms, 0), stamp


@dataclass(frozen=True)
class ImportedPosition:
    """One audiobook's Tandem position, as Music Assistant's playlog holds it."""

    fully_played: bool
    seconds: int
    stamp: datetime | None


def positions_by_audiobook(rows: Iterable[dict[str, Any]]) -> dict[str, ImportedPosition]:
    """``GET /api/sync/positions`` rows keyed by audiobook id, for the playlog import.

    A pair row names its audiobook in ``audiobook_id``, as an audiobook row does. When a
    book has both (its own row predates the pairing), the pair's wins: reads do not fold,
    and the pair's record is the one every device writes to. Ebook rows, and rows with
    no audio position, are left out.
    """
    found: dict[str, tuple[bool, ImportedPosition]] = {}
    for row in rows:
        ident = row.get("audiobook_id")
        position = row.get("audio_position_ms")
        if not isinstance(ident, int) or isinstance(ident, bool) or ident <= 0:
            continue
        if not isinstance(position, int) or isinstance(position, bool) or position < 0:
            continue
        is_pair = row.get("scope") == "pair"
        item_id = str(ident)
        if item_id in found and found[item_id][0] and not is_pair:
            continue
        found[item_id] = (
            is_pair,
            ImportedPosition(
                fully_played=bool(row.get("is_completed", False)),
                seconds=position // 1000,
                stamp=parse_utc(row.get("captured_at")) or parse_utc(row.get("updated_at")),
            ),
        )
    return {item_id: entry for item_id, (_, entry) in found.items()}
