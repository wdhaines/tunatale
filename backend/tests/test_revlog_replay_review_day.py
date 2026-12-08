"""A revlog replay grades each row at its own instant, whatever day the sync runs (tunatale-8yy2).

``schedule()`` used to stamp ``last_review_dt`` as midnight UTC of ``review_date``
whenever ``review_date`` was not ``anki_today()``. ``rebuild_from_revlog`` passes
the exact row instant as ``now`` but a ``review_date`` from an earlier day, so a
replay on a later study day graded the row at 00:00 UTC, which is 19:00 local the
evening before in America/New_York. ``_grade_elapsed_days`` measures to the next
rollover after that instant, which is the review day's own 04:00 instead of the
next day's, so elapsed came out ONE DAY SHORT. That only happens for a review
made between 04:00 and 19:00 local that is replayed on a later study day. The sync
detector then flagged 72 of 90 cards on 2026-12-01 as recompute divergences.

Every test pins ``America/New_York``: the review row has to sit between 04:00 and
19:00 local, or the old code gets it right by luck and the test passes without
proving anything.
"""

from __future__ import annotations

import logging
from datetime import UTC, date, datetime, time, timedelta

import pytest

from app.models.srs_item import Direction, DirectionState, Rating, SRSState
from app.plugins.anki_sync.sync import AnkiSync
from app.srs.anki_mirror.queue_stats import resolve_fsrs_params
from app.srs.anki_mirror.rollover import local_today_rollover
from app.srs.database import SRSDatabase
from app.srs.fsrs import (
    _forgetting_curve,
    _next_difficulty,
    _next_stability_recall,
    _quantize_difficulty,
    _quantize_stability,
)
from tests._helpers.anki_sync_pull import FakeReader, FakeWriter, _add_banka, _make_tt_db
from tests._helpers.localtz import local_timezone
from tests.conftest import make_card_record, make_note_record

_CARD_ID = 90020
_COL_CRT = 1704067200  # 2024-01-01 00:00 UTC; anki_today_col_day ignores crt's time of day
_ZONE = "America/New_York"


@pytest.fixture(autouse=True)
def _new_york():
    with local_timezone(_ZONE):
        yield


def _stored(last_review: datetime, s: float = 1.6135, d: float = 8.539) -> DirectionState:
    return DirectionState(
        direction=Direction.RECOGNITION,
        due_at=last_review + timedelta(days=2),
        stability=s,
        difficulty=d,
        reps=5,
        lapses=0,
        state=SRSState.REVIEW,
        last_review=last_review,
        last_review_time_ms=int(last_review.timestamp() * 1000),
        anki_card_id=_CARD_ID,
        last_synced_at=last_review.isoformat(),
    )


def _expected_recall(stored: DirectionState, t: int, rating: Rating, params) -> float:
    """TT's recall formula at integer elapsed ``t``, independent of schedule()'s timing."""
    r = _forgetting_curve(t, stored.stability, -params.decay)
    return _quantize_stability(_next_stability_recall(stored.difficulty, stored.stability, r, rating, params.weights))


def _replay_one(
    db: SRSDatabase, stored: DirectionState, review_at: datetime, rating: Rating, col_crt: int | None = _COL_CRT
) -> DirectionState:
    guid = _add_banka(db)
    coll_id = db.get_collocation_id_by_guid(guid)
    db._conn.execute(
        """INSERT INTO tt_revlog (id, collocation_id, direction, button_chosen, interval,
                                  last_interval, factor, taken_millis, review_kind, anki_card_id)
           VALUES (?, ?, ?, ?, 10, 4, 2500, 4000, 1, ?)""",
        (int(review_at.timestamp() * 1000), coll_id, Direction.RECOGNITION.value, rating.value, _CARD_ID),
    )
    db._conn.commit()
    return db.rebuild_from_revlog(
        coll_id,
        Direction.RECOGNITION,
        params=resolve_fsrs_params(db)[0],
        col_crt=col_crt,
        anki_card_id=_CARD_ID,
        starting_state=stored,
        since_id=0,
    )


def test_daytime_review_replayed_on_a_later_day_uses_the_full_elapsed():
    """O1: cid 273's row from the 12-01 sync. Easy at 16:40 local on 11-30, 4 study days after its last review.

    Next rollover after the review is 12-01 04:00 local; minus 11-26 14:32 local = 4d13h, so t=4.
    The midnight-UTC stamp (11-29 19:00 local) measured to 11-30 04:00: 3d13h, t=3.
    """
    db = _make_tt_db()
    params = resolve_fsrs_params(db)[0]
    stored = _stored(datetime(2026, 11, 26, 19, 32, 8, tzinfo=UTC))
    review_at = datetime(2026, 11, 30, 21, 40, 58, 110000, tzinfo=UTC)

    got = _replay_one(db, stored, review_at, Rating.EASY)

    right, short = _expected_recall(stored, 4, Rating.EASY, params), _expected_recall(stored, 3, Rating.EASY, params)
    assert right != short, "the oracle must tell t=4 from t=3"
    assert got.stability == right
    assert got.last_review == review_at


def test_evening_review_replayed_on_a_later_day_control():
    """O2b control: 21:00 local on 11-30 (02:00 UTC on 12-01) came out right before the fix too."""
    db = _make_tt_db()
    params = resolve_fsrs_params(db)[0]
    stored = _stored(datetime(2026, 11, 26, 19, 32, 8, tzinfo=UTC))
    review_at = datetime(2026, 12, 1, 2, 0, tzinfo=UTC)

    got = _replay_one(db, stored, review_at, Rating.GOOD)

    assert got.stability == _expected_recall(stored, 4, Rating.GOOD, params)


def test_evening_row_without_col_crt_schedules_from_its_study_day():
    """The replay passes the row's study day as review_date, not its UTC date (PR #535 review, F1).

    Only the col_crt-None due-date fallback reads review_date now. A 21:00 New York review
    (02:00 UTC on 12-01) belongs to study day 11-30, the day the live col_crt-None grade
    schedules from, so the replay schedules from it too: 11-30 + 5, not 12-01 + 5.
    """
    db = _make_tt_db()
    stored = _stored(datetime(2026, 11, 26, 19, 32, 8, tzinfo=UTC))
    review_at = datetime(2026, 12, 1, 2, 0, tzinfo=UTC)

    got = _replay_one(db, stored, review_at, Rating.GOOD, col_crt=None)

    assert got.due_at == datetime.combine(date(2026, 11, 30) + timedelta(days=5), time(0), tzinfo=UTC)


def test_review_replayed_on_its_own_day_control():
    """O2a control: a row from today's study day, replayed today, takes the live-grade branch."""
    db = _make_tt_db()
    params = resolve_fsrs_params(db)[0]
    rollover = local_today_rollover().astimezone(UTC)  # today's 04:00 local
    now = datetime.now(UTC)
    review_at = rollover + min(timedelta(seconds=60), (now - rollover) / 2)
    # Next rollover = rollover + 1 day; minus (rollover - 3d10h) = 4d10h -> t=4.
    stored = _stored(rollover - timedelta(days=3, hours=10))

    got = _replay_one(db, stored, review_at, Rating.GOOD)

    assert got.stability == _expected_recall(stored, 4, Rating.GOOD, params)


class _RevlogReader(FakeReader):
    def __init__(self, records, revlog_rows):
        super().__init__(records)
        self._revlog_rows = revlog_rows

    def get_revlog_for_card(self, card_id: int, after_ms: int = 0) -> list:
        return list(self._revlog_rows) if card_id == _CARD_ID else []


def test_sync_pull_flags_no_divergence_for_yesterdays_daytime_review(caplog):
    """O3: an Anki review made at 10:00 local on the previous study day, pulled today.

    Anki's stability is the recall formula at the true elapsed (t=4). Before the fix
    the detector replayed t=3 and logged one RECOMPUTE_DIVERGENCE; after it, none.
    """
    db = _make_tt_db()
    params = resolve_fsrs_params(db)[0]
    guid = _add_banka(db)
    yesterday_10 = (local_today_rollover() - timedelta(days=1)).replace(hour=10, minute=0, second=0, microsecond=0)
    review_at = yesterday_10.astimezone(UTC)
    # 4 days before, at 14:32 local: next rollover after review (today 04:00) minus it = 4d13.5h -> t=4.
    stored = _stored((yesterday_10 - timedelta(days=4)).replace(hour=14, minute=32).astimezone(UTC))
    db.update_direction(guid, Direction.RECOGNITION, stored)

    right = _expected_recall(stored, 4, Rating.GOOD, params)
    assert right != _expected_recall(stored, 3, Rating.GOOD, params)
    revlog = [
        {
            "id": int(review_at.timestamp() * 1000),
            "ease": 3,
            "ivl": 9,
            "lastIvl": 4,
            "factor": 2500,
            "time": 4200,
            "type": 1,
        }
    ]
    anki_d = _quantize_difficulty(_next_difficulty(stored.difficulty, Rating.GOOD, params.weights))
    card = make_card_record(anki_card_id=_CARD_ID, ord=0, reps=6, stability=right, difficulty=anki_d)
    records = [make_note_record(anki_guid=guid, cards=[card])]

    with caplog.at_level(logging.WARNING, logger="app.anki.sync"):
        report = AnkiSync(
            db=db, _reader=_RevlogReader(records, revlog), _writer=FakeWriter(), _anki_col_crt=_COL_CRT
        ).sync_pull()

    assert "RECOMPUTE_DIVERGENCE" not in caplog.text
    assert report.recompute_divergences == []
