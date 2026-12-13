"""Day-level dues are read by date and anchored on col.crt's LOCAL date (tunatale-pvqn, Layer 109).

An interday (re)learning card (Anki queue 3) and a review card (queue 2) are due on a
DAY: Anki gathers them when ``due <= today``. TT stores that day as a representative
instant, 04:00 UTC on the due date. Three defects, confirmed against Anki 26.9.5 in
27 UTC offsets x 2 col.crt shapes (``.beads-tasks/briefs/findings-pvqn-interday-day-footing-2026-12-12.md``):

- D1: the Layer 79 budget count decided "interday" from the span ``due_at - last_review``,
  which a 1-day step answered the evening before (span < 1 day) or a 10-minute step
  that crossed 04:00 (span < 0) never reaches. Anki charges both.
- D2: the Grade page compared a day-level learning due as an instant, so east of UTC+3
  a card due today was not gradable until 04:00 UTC.
- D3: the due was anchored on crt's UTC date while today is counted from its local
  date, so from UTC+5 eastward (modern crt) a day-level due landed a day early.

The fix: one day-level witness (the direction's latest non-preview answer has a
positive ``interval``, Anki's own ``maybe_as_days`` decision, shared with Layer 108),
the local-date anchor in both helpers, by-date readers, a day-level due from the step
writer, and a queue-3 push. The Anki-side rows are
``test_parity_day_level_dues.py``.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta

import pytest

from app.api.srs_grade import _grade_class, _Window
from app.models.srs_item import Direction, DirectionState, RevlogRow, SRSState
from app.models.syntactic_unit import SyntacticUnit
from app.srs.anki_mirror.protobuf_wire import (
    anki_today_col_day,
    col_day_for_review_due_at,
    review_due_at_for_col_day,
)
from app.srs.anki_mirror.queue_engine import _learning_ripe
from app.srs.fsrs import _due_at_after_step, secs_until_rollover
from tests._helpers.localtz import local_timezone

_LIVE_CRT = 1388836800  # 2014-01-04 12:00 UTC, every live deck's col.crt


def _rep(day: date) -> datetime:
    """The day-level representative instant: 04:00 UTC on *day*."""
    return datetime.combine(day, time(4, 0), tzinfo=UTC)


# --- D3: the anchor ---------------------------------------------------------------------


class TestAnchorOnCrtLocalDate:
    def test_modern_crt_east_of_utc5_lands_on_the_local_date(self):
        """O5. A crt Anki writes today (04:00 local) at UTC+7 is the previous UTC date."""
        with local_timezone("Etc/GMT-7"):
            crt = int(datetime(2024, 1, 1, 4, 0).astimezone().timestamp())
            assert datetime.fromtimestamp(crt, UTC).date() == date(2023, 12, 31)  # control: the dates differ
            assert review_due_at_for_col_day(crt, 10) == _rep(date(2024, 1, 11))
            assert col_day_for_review_due_at(crt, _rep(date(2024, 1, 11))) == 10

    def test_anchor_and_today_count_from_the_same_date(self):
        """A card due today (col_day == anki today) is represented on today's local Anki date."""
        with local_timezone("Etc/GMT-9"):
            crt = int(datetime(2024, 1, 1, 4, 0).astimezone().timestamp())
            now = datetime(2026, 6, 10, 3, 0, tzinfo=UTC)  # 12:00 local, June 10
            today = anki_today_col_day(crt, now)
            assert review_due_at_for_col_day(crt, today).date() == date(2026, 6, 10)

    @pytest.mark.parametrize("zone", ["America/New_York", "UTC", "Europe/Ljubljana", "Asia/Manila"])
    def test_live_crt_is_byte_identical(self, zone):
        """O4. The live crt has the same date in UTC and locally from UTC-12 to UTC+11: no row moves."""
        with local_timezone(zone):
            for col_day in (0, 4523, 4700):
                old = datetime.combine(
                    datetime.fromtimestamp(_LIVE_CRT, UTC).date() + timedelta(days=col_day), time(4, 0), tzinfo=UTC
                )
                assert review_due_at_for_col_day(_LIVE_CRT, col_day) == old
                assert col_day_for_review_due_at(_LIVE_CRT, old) == col_day


# --- D1: the budget count, on the shared witness ------------------------------------------

_TODAY = date(2026, 6, 10)


def _unit(text: str) -> SyntacticUnit:
    return SyntacticUnit(text=text, translation="x", word_count=1, difficulty=1, source="t")


def _seed(
    db,
    text: str,
    *,
    due_at: datetime,
    answers: list[tuple[datetime, int, int]],
    state: SRSState = SRSState.LEARNING,
) -> int:
    """A (re)learning direction with *answers* = [(when, interval, review_kind)] in tt_revlog."""
    db.add_collocation(_unit(text), language_code="no")
    item = db.get_collocation(text)
    last = answers[-1][0] if answers else None
    db.update_direction(
        item.guid,
        Direction.RECOGNITION,
        DirectionState(direction=Direction.RECOGNITION, state=state, due_at=due_at, last_review=last, left=1001),
    )
    cid = db.list_collocations(search=text, limit=1)[0][0][0]
    for when, interval, kind in answers:
        db.append_revlog(
            RevlogRow(
                id=int(when.timestamp() * 1000),
                collocation_id=cid,
                direction=Direction.RECOGNITION,
                button_chosen=3,
                interval=interval,
                last_interval=0 if kind == 0 else 5,
                factor=0 if kind in (0, 3) else 2500,
                taken_millis=1500,
                review_kind=kind,
            )
        )
    return cid


class TestBudgetCountReadsTheWitness:
    def test_one_day_step_answered_last_evening_is_charged(self, srs_db):
        """Card A: span under a day (the old test missed it)."""
        due = _rep(_TODAY)
        _seed(srs_db, "a", due_at=due, answers=[(due - timedelta(hours=10), 1, 0)])
        assert srs_db.count_interday_learning_due(_TODAY) == 1

    def test_ten_minute_step_that_crossed_the_cutoff_is_charged(self, srs_db):
        """Card E: answered after the representative instant, so the span is negative."""
        due = _rep(_TODAY)
        _seed(srs_db, "e", due_at=due, answers=[(due + timedelta(hours=3, minutes=55), 1, 0)])
        assert srs_db.count_interday_learning_due(_TODAY) == 1

    def test_a_relearning_day_step_is_charged(self, srs_db):
        due = _rep(_TODAY)
        _seed(srs_db, "r", due_at=due, answers=[(due - timedelta(hours=10), 1, 2)], state=SRSState.RELEARNING)
        assert srs_db.count_interday_learning_due(_TODAY) == 1

    def test_overdue_is_charged(self, srs_db):
        due = _rep(_TODAY - timedelta(days=2))
        _seed(srs_db, "o", due_at=due, answers=[(due - timedelta(days=1), 1, 0)])
        assert srs_db.count_interday_learning_due(_TODAY) == 1

    def test_due_tomorrow_is_not_charged(self, srs_db):
        """Card B, whatever the wall clock: tomorrow's date is not on or before today."""
        due = _rep(_TODAY + timedelta(days=1))
        _seed(srs_db, "b", due_at=due, answers=[(due - timedelta(hours=5), 1, 0)])
        assert srs_db.count_interday_learning_due(_TODAY) == 0

    def test_intraday_step_is_not_charged(self, srs_db):
        due = _rep(_TODAY) + timedelta(hours=8)
        _seed(srs_db, "i", due_at=due, answers=[(due - timedelta(minutes=10), -600, 0)])
        assert srs_db.count_interday_learning_due(_TODAY) == 0

    def test_a_later_intraday_answer_replaces_the_day_level_one(self, srs_db):
        due = _rep(_TODAY) + timedelta(hours=8)
        _seed(
            srs_db,
            "later",
            due_at=due,
            answers=[(due - timedelta(days=1), 1, 0), (due - timedelta(minutes=10), -600, 2)],
        )
        assert srs_db.count_interday_learning_due(_TODAY) == 0

    def test_a_preview_answer_is_not_the_witness(self, srs_db):
        """A preview (type 3, factor 0) leaves the card where it was: the answer before it decides."""
        due = _rep(_TODAY)
        _seed(
            srs_db,
            "prev",
            due_at=due,
            answers=[(due - timedelta(hours=10), 1, 0), (due - timedelta(hours=9), -600, 3)],
        )
        assert srs_db.count_interday_learning_due(_TODAY) == 1

    def test_no_answer_is_not_charged(self, srs_db):
        """Listen-first promote_to_learning rows: Anki keeps them at queue 0."""
        _seed(srs_db, "promoted", due_at=_rep(_TODAY), answers=[])
        assert srs_db.count_interday_learning_due(_TODAY) == 0

    def test_review_state_is_not_charged(self, srs_db):
        due = _rep(_TODAY)
        _seed(srs_db, "rev", due_at=due, answers=[(due - timedelta(days=5), 5, 1)], state=SRSState.REVIEW)
        assert srs_db.count_interday_learning_due(_TODAY) == 0

    def test_day_level_directions_names_only_the_day_level_rows(self, srs_db):
        due = _rep(_TODAY)
        a = _seed(srs_db, "dl_a", due_at=due, answers=[(due - timedelta(hours=10), 1, 0)])
        i = _seed(srs_db, "dl_i", due_at=due, answers=[(due - timedelta(minutes=10), -600, 0)])
        keys = srs_db.day_level_directions([a, i])
        assert keys == {(a, Direction.RECOGNITION)}
        assert srs_db.day_level_directions([]) == set()


# --- D2: the Grade page -------------------------------------------------------------------


def _window(today: date, now: datetime) -> _Window:
    start = _rep(today)
    return _Window(today, start, start + timedelta(days=1), datetime.combine(today, time.max).isoformat(), now)


def _learning(due_at: datetime) -> DirectionState:
    return DirectionState(direction=Direction.RECOGNITION, state=SRSState.LEARNING, due_at=due_at, reps=2)


class TestGradeClassByDate:
    def test_day_level_due_today_is_gradable_before_0400_utc(self):
        """UTC+7 at 07:30 local, June 10 (00:30 UTC): Anki serves it; the instant had not passed."""
        rec = _learning(_rep(_TODAY))
        window = _window(_TODAY, datetime(2026, 6, 10, 0, 30, tzinfo=UTC))
        assert _grade_class(rec, window, day_level=True) == ("learning", None)

    def test_day_level_due_tomorrow_is_not_ripe_at_2330_new_york(self):
        """00:30 EDT June 11 is still Anki's June 10, but already past tomorrow's 04:00 UTC instant."""
        rec = _learning(_rep(_TODAY + timedelta(days=1)))
        window = _window(_TODAY, datetime(2026, 6, 11, 4, 30, tzinfo=UTC))  # 00:30 EDT, still Anki's June 10
        assert _grade_class(rec, window, day_level=True) == (None, "not_ripe")

    def test_an_intraday_step_still_reads_the_instant(self):
        rec = _learning(datetime(2026, 6, 10, 12, 0, tzinfo=UTC))
        assert _grade_class(rec, _window(_TODAY, datetime(2026, 6, 10, 11, 59, tzinfo=UTC))) == (None, "not_ripe")
        assert _grade_class(rec, _window(_TODAY, datetime(2026, 6, 10, 12, 0, tzinfo=UTC))) == ("learning", None)


# --- the queue's learning split -----------------------------------------------------------


class TestLearningRipe:
    def test_day_level_reads_the_date_not_the_cutoff(self):
        ds = _learning(_rep(_TODAY))
        cutoff = datetime(2026, 6, 10, 0, 30, tzinfo=UTC)  # before the representative instant
        assert _learning_ripe(ds, cutoff, _TODAY, day_level=True) is True
        assert _learning_ripe(ds, cutoff, _TODAY, day_level=False) is False  # control: the instant says no

    def test_day_level_due_tomorrow_is_not_ripe_past_its_instant(self):
        ds = _learning(_rep(_TODAY + timedelta(days=1)))
        cutoff = datetime(2026, 6, 11, 4, 30, tzinfo=UTC)
        assert _learning_ripe(ds, cutoff, _TODAY, day_level=True) is False
        assert _learning_ripe(ds, cutoff, _TODAY, day_level=False) is True  # control

    def test_no_due_is_ripe(self):
        ds = DirectionState(direction=Direction.RECOGNITION, state=SRSState.LEARNING, due_at=None)
        assert _learning_ripe(ds, datetime(2026, 6, 10, tzinfo=UTC), _TODAY, day_level=True) is True


# --- the step writer ----------------------------------------------------------------------


class TestStepWriterStoresTheDay:
    def test_a_step_reaching_the_cutoff_is_due_on_its_day(self):
        """03:55 local New York: a 10-minute step crosses 04:00 and is due on today's new Anki day."""
        with local_timezone("America/New_York"):
            now = datetime(2026, 6, 10, 7, 55, tzinfo=UTC)
            assert secs_until_rollover(now) == 300
            prev = DirectionState(direction=Direction.RECOGNITION, state=SRSState.LEARNING, due_at=now, anki_card_id=1)
            due = _due_at_after_step(now, prev, 10, _LIVE_CRT)
            assert due == review_due_at_for_col_day(_LIVE_CRT, anki_today_col_day(_LIVE_CRT, now) + 1)
            assert due == _rep(date(2026, 6, 10))

    def test_a_multi_day_step_counts_whole_days_past_the_cutoff(self):
        with local_timezone("America/New_York"):
            now = datetime(2026, 6, 10, 16, 0, tzinfo=UTC)  # noon EDT
            prev = DirectionState(direction=Direction.RECOGNITION, state=SRSState.LEARNING, due_at=now, anki_card_id=1)
            due = _due_at_after_step(now, prev, 3 * 1440, _LIVE_CRT)
            assert due == _rep(date(2026, 6, 13))

    def test_no_collection_keeps_the_instant(self):
        with local_timezone("America/New_York"):
            now = datetime(2026, 6, 10, 7, 55, tzinfo=UTC)
            prev = DirectionState(direction=Direction.RECOGNITION, state=SRSState.LEARNING, due_at=now, anki_card_id=1)
            assert _due_at_after_step(now, prev, 10, None) == now + timedelta(minutes=10)
