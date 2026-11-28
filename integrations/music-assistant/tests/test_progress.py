"""The write-back state machine: what to send to Tandem, and when."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from fake_tandem import position
from tandem.progress import (
    BOGUS_FULLY_PLAYED_MARGIN_S,
    HISTORY_INTERVAL_S,
    ImportedPosition,
    PositionWrite,
    ProgressTracker,
    positions_by_audiobook,
    resume_from_position,
)

T0 = datetime(2026, 3, 4, 5, 6, 7, tzinfo=UTC)


@pytest.fixture
def tracker() -> ProgressTracker:
    return ProgressTracker(device_id="music-assistant:tandem--abc", device_name="Music Assistant")


def test_first_write_after_play_claims_source(tracker: ProgressTracker) -> None:
    tracker.start_session("1")
    write = tracker.decide("1", position_s=42, fully_played=False, duration_s=3600)
    assert write == PositionWrite(
        audio_position_ms=42000, is_completed=None, claim_source=True, log_history=True
    )
    assert write.body(T0, tracker.device_id, tracker.device_name) == {
        "source": "audiobook",
        "audio_position_ms": 42000,
        "append_to_log": True,
        "captured_at": "2026-03-04T05:06:07+00:00",
        "device_id": "music-assistant:tandem--abc",
        "device_name": "Music Assistant",
    }


def test_later_heartbeats_omit_source(tracker: ProgressTracker) -> None:
    tracker.start_session("1")
    tracker.decide("1", position_s=30, fully_played=False, duration_s=3600)
    second = tracker.decide("1", position_s=60, fully_played=False, duration_s=3600)
    assert second is not None
    assert second.claim_source is False
    assert "source" not in second.body(T0, "d", "n")


def test_a_write_without_a_play_session_never_claims(tracker: ProgressTracker) -> None:
    write = tracker.decide("1", position_s=30, fully_played=False, duration_s=3600)
    assert write is not None
    assert write.claim_source is False


def test_claims_are_per_book(tracker: ProgressTracker) -> None:
    tracker.start_session("1")
    tracker.start_session("2")
    assert tracker.decide("1", position_s=9, fully_played=False, duration_s=99).claim_source
    assert tracker.decide("2", position_s=9, fully_played=False, duration_s=99).claim_source
    assert not tracker.decide("1", position_s=19, fully_played=False, duration_s=99).claim_source


def test_a_new_play_session_claims_again(tracker: ProgressTracker) -> None:
    # e.g. a transfer to another player re-requests stream details
    tracker.start_session("1")
    tracker.decide("1", position_s=30, fully_played=False, duration_s=3600)
    tracker.start_session("1")
    again = tracker.decide("1", position_s=31, fully_played=False, duration_s=3600)
    assert again.claim_source is True


def test_fully_played_sends_is_completed(tracker: ProgressTracker) -> None:
    tracker.start_session("1")
    write = tracker.decide("1", position_s=3590, fully_played=True, duration_s=3600)
    assert write == PositionWrite(
        audio_position_ms=3590000, is_completed=True, claim_source=True, log_history=True
    )
    assert write.body(T0, "d", "n")["is_completed"] is True


def test_a_bogus_fully_played_far_short_of_the_end_is_ignored(tracker: ProgressTracker) -> None:
    tracker.start_session("1")
    short = 3600 - BOGUS_FULLY_PLAYED_MARGIN_S - 1
    assert tracker.decide("1", position_s=short, fully_played=True, duration_s=3600) is None
    # ...and it did not use up the play's claim
    nxt = tracker.decide("1", position_s=short + 30, fully_played=False, duration_s=3600)
    assert nxt.claim_source is True


def test_fully_played_at_the_margin_is_accepted(tracker: ProgressTracker) -> None:
    pos = 3600 - BOGUS_FULLY_PLAYED_MARGIN_S
    write = tracker.decide("1", position_s=pos, fully_played=True, duration_s=3600)
    assert write is not None and write.is_completed is True


def test_fully_played_with_unknown_duration_is_trusted(tracker: ProgressTracker) -> None:
    write = tracker.decide("1", position_s=10, fully_played=True, duration_s=0)
    assert write is not None and write.is_completed is True


def test_marked_unplayed_sends_is_completed_false_only(tracker: ProgressTracker) -> None:
    write = tracker.decide("1", position_s=0, fully_played=False, duration_s=3600)
    assert write == PositionWrite(audio_position_ms=None, is_completed=False, claim_source=False)
    body = write.body(T0, "d", "n")
    assert body["is_completed"] is False
    assert "audio_position_ms" not in body
    assert "source" not in body


def test_a_zero_heartbeat_right_after_start_never_moves_the_position(
    tracker: ProgressTracker,
) -> None:
    tracker.start_session("1")
    write = tracker.decide("1", position_s=0, fully_played=False, duration_s=3600)
    assert write is not None
    assert write.audio_position_ms is None
    # the claim is kept for the first real position
    real = tracker.decide("1", position_s=30, fully_played=False, duration_s=3600)
    assert real.claim_source is True


def test_none_position_is_treated_as_zero(tracker: ProgressTracker) -> None:
    write = tracker.decide("1", position_s=None, fully_played=False, duration_s=3600)
    assert write is not None and write.audio_position_ms is None


def test_fully_played_at_zero_with_unknown_duration(tracker: ProgressTracker) -> None:
    write = tracker.decide("1", position_s=0, fully_played=True, duration_s=0)
    assert write is not None
    assert write.is_completed is True
    assert write.audio_position_ms is None


def test_end_session_drops_an_unused_claim(tracker: ProgressTracker) -> None:
    tracker.start_session("1")
    tracker.end_session("1")
    write = tracker.decide("1", position_s=30, fully_played=False, duration_s=3600)
    assert write.claim_source is False


def test_captured_at_is_serialised_as_utc_iso() -> None:
    naive_utc = datetime(2026, 3, 4, 5, 6, 7)
    body = PositionWrite(audio_position_ms=1, is_completed=None, claim_source=False).body(
        naive_utc, "d", "n"
    )
    assert body["captured_at"] == "2026-03-04T05:06:07+00:00"


# -- resume --------------------------------------------------------------------


def test_resume_from_a_record() -> None:
    rec = {"audio_position_ms": 125000, "is_completed": False, "captured_at": "2026-01-02T03:04:05"}
    assert resume_from_position(rec) == (False, 125000, datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC))


def test_resume_from_a_completed_record() -> None:
    rec = {
        "audio_position_ms": None,
        "is_completed": True,
        "captured_at": None,
        "updated_at": "2026-01-02T03:04:05",
    }
    # no capture time: fall back to updated_at so the comparison with MA's playlog works
    assert resume_from_position(rec) == (True, 0, datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC))


def test_resume_from_a_record_with_no_time() -> None:
    assert resume_from_position({"audio_position_ms": 5}) == (False, 5, None)


def test_resume_from_nothing_is_none() -> None:
    assert resume_from_position(None) is None


# -- reading Tandem's positions for Music Assistant's playlog --------------------


def test_positions_are_keyed_by_audiobook() -> None:
    rows = [
        position("pair", 10, audiobook_id=1, ebook_id=5, audio_position_ms=125900),
        position("audiobook", 2, audio_position_ms=7000, is_completed=True, captured_at=None),
    ]
    assert positions_by_audiobook(rows) == {
        "1": ImportedPosition(
            fully_played=False, seconds=125, stamp=datetime(2026, 2, 3, 4, 5, 6, tzinfo=UTC)
        ),
        # no captured_at: updated_at stands in, as for a resume
        "2": ImportedPosition(
            fully_played=True, seconds=7, stamp=datetime(2026, 2, 3, 4, 5, 7, tzinfo=UTC)
        ),
    }


@pytest.mark.parametrize("pair_first", [True, False])
def test_a_pair_row_beats_the_books_own_row(pair_first: bool) -> None:
    pair = position("pair", 10, audiobook_id=1, audio_position_ms=90000)
    own = position("audiobook", 1, audio_position_ms=5000)
    rows = [pair, own] if pair_first else [own, pair]
    assert positions_by_audiobook(rows)["1"].seconds == 90


@pytest.mark.parametrize(
    "row",
    [
        position("ebook", 5, audio_position_ms=1000),
        position("pair", 10, audiobook_id=None),
        position("pair", 10, audiobook_id=1, audio_position_ms=None, is_completed=True),
        position("audiobook", 1, audio_position_ms="12"),
        position("audiobook", 1, audio_position_ms=True),
        position("audiobook", 1, audio_position_ms=-5),
        position("audiobook", "1; drop"),
        {"scope": "audiobook"},
    ],
)
def test_rows_that_name_no_audio_position_are_skipped(row: dict) -> None:
    assert positions_by_audiobook([row]) == {}


# -- history entries -------------------------------------------------------------


class Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def timed(clock: Clock) -> ProgressTracker:
    return ProgressTracker(device_id="d", device_name="Music Assistant", clock=clock)


def _logs(write: PositionWrite | None) -> bool:
    assert write is not None
    return "append_to_log" in write.body(T0, "d", "Music Assistant")


def test_play_start_adds_a_history_entry(timed: ProgressTracker) -> None:
    timed.start_session("1")
    assert _logs(timed.decide("1", position_s=42, fully_played=False, duration_s=3600))


def test_a_playing_heartbeat_adds_none(timed: ProgressTracker, clock: Clock) -> None:
    timed.start_session("1")
    timed.decide("1", position_s=42, fully_played=False, duration_s=3600)
    clock.now += 30
    write = timed.decide("1", position_s=72, fully_played=False, duration_s=3600, is_playing=True)
    assert not _logs(write)


def test_a_pause_or_stop_adds_a_history_entry(timed: ProgressTracker, clock: Clock) -> None:
    timed.start_session("1")
    timed.decide("1", position_s=42, fully_played=False, duration_s=3600)
    clock.now += 30
    write = timed.decide("1", position_s=72, fully_played=False, duration_s=3600, is_playing=False)
    assert _logs(write)


def test_long_listening_adds_an_entry_every_half_hour(
    timed: ProgressTracker, clock: Clock
) -> None:
    timed.start_session("1")
    timed.decide("1", position_s=42, fully_played=False, duration_s=36000)
    clock.now += HISTORY_INTERVAL_S - 1
    early = timed.decide("1", position_s=1800, fully_played=False, duration_s=36000, is_playing=True)
    assert not _logs(early)
    clock.now += 1
    due = timed.decide("1", position_s=1801, fully_played=False, duration_s=36000, is_playing=True)
    assert _logs(due)
    clock.now += 30
    after = timed.decide("1", position_s=1831, fully_played=False, duration_s=36000, is_playing=True)
    assert not _logs(after)


def test_finishing_a_book_adds_a_history_entry(timed: ProgressTracker) -> None:
    write = timed.decide("1", position_s=3600, fully_played=True, duration_s=3600, is_playing=True)
    assert _logs(write)


def test_a_completion_only_write_never_logs(timed: ProgressTracker) -> None:
    write = timed.decide("1", position_s=0, fully_played=False, duration_s=3600, is_playing=False)
    assert not _logs(write)
