"""An interday learning step's due day comes from the unfuzzed step (tunatale-ggk1, Layer 107).

Anki 26.08.1's ``apply_learning_state`` (rslib/src/scheduler/answering/learning.rs)
converts the step with ``maybe_as_days(secs_until_rollover)`` BEFORE any fuzz: a step
that reaches the next cutoff becomes ``InDays((secs - until) // 86400 + 1)`` and the
due is ``today + days``; the learning fuzz is added only on the ``InSecs`` branch.

TT fuzzed every step and read the day off the fuzzed instant, so an answer whose step
lands within the fuzz (at most 5 minutes) before a 04:00 cutoff was due a day late.
It reddened the anki-gates pre-rollover pass about one run in twelve. The oracle
counterpart is ``test_parity_revlog_interval.py::test_interday_step_near_the_cutoff_matches_anki``.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from app.models.srs_item import Direction, DirectionState, Rating, SRSItem
from app.models.syntactic_unit import SyntacticUnit
from app.srs.anki_mirror.protobuf_wire import anki_today_col_day, review_due_at_for_col_day
from app.srs.fsrs import _learning_step_fuzz_seconds, schedule, secs_until_rollover
from tests._helpers.localtz import local_timezone

_CARD_ID = 20010  # its seed draws a 284 s fuzz (reps 0), so it crosses a cutoff 2-3 min away


def _new_item() -> SRSItem:
    unit = SyntacticUnit(text="t", translation="t", word_count=1, difficulty=1, source="t")
    return SRSItem(
        syntactic_unit=unit,
        directions={
            Direction.RECOGNITION: DirectionState(
                direction=Direction.RECOGNITION, due_at=datetime(2026, 1, 1, tzinfo=UTC), anki_card_id=_CARD_ID
            )
        },
        guid="g-ggk1",
        anki_note_id=2001,
    )


def test_interday_step_landing_just_before_the_cutoff_keeps_ankis_day() -> None:
    with local_timezone("Etc/GMT-7"):
        col_crt = int(datetime(2024, 1, 1, 4, 0).astimezone().timestamp())
        # 01:56 local (the first CI hit): a 3000-min step lands at 03:56 local, 4 min before 04:00.
        now = datetime(2026, 12, 12, 18, 56, tzinfo=UTC)
        step_secs = 3000 * 60
        until = secs_until_rollover(now)
        assert 0 < until + 2 * 86400 - step_secs < _learning_step_fuzz_seconds(_CARD_ID, 0, step_secs) - step_secs

        item = schedule(_new_item(), Rating.GOOD, now=now, col_crt=col_crt, learn_steps=[1.0, 3000.0])

        due = item.directions[Direction.RECOGNITION].due_at
        anki_day = anki_today_col_day(col_crt, now) + (step_secs - until) // 86400 + 1
        assert anki_today_col_day(col_crt, due) == anki_day
        # Layer 109: stored as the day-level representative of that day, not the instant.
        assert due == review_due_at_for_col_day(col_crt, anki_day)


def test_intraday_step_still_carries_ankis_fuzz() -> None:
    with local_timezone("Etc/GMT-7"):
        now = datetime(2026, 12, 12, 18, 56, tzinfo=UTC)
        item = schedule(_new_item(), Rating.GOOD, now=now, learn_steps=[1.0, 60.0])

        assert item.directions[Direction.RECOGNITION].due_at == now + timedelta(
            seconds=_learning_step_fuzz_seconds(_CARD_ID, 0, 3600)
        )
