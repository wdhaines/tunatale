"""Revlog ``ivl`` / ``lastIvl`` for (re)learning answers — Anki oracle parity (tunatale-ux66.6).

Anki 26.09.5 writes a learning answer's interval from the step it scheduled, never from
the card's due (``LearnState::interval_kind`` is ``InSecs(scheduled_secs)``,
rslib/src/scheduler/states/learning.rs), so the up-to-25% learning fuzz that
``apply_learning_state`` adds to ``card.due`` is not in the row. Both intervals then
pass through ``maybe_as_days(secs_until_rollover)`` (answering/revlog.rs): a step that
reaches the next 04:00 cutoff is written in days, ``(secs - until) // 86400 + 1``, and
a shorter one as negative seconds (states/interval_kind.rs). A Hard on the first step
is rounded to whole days once it passes a day (``maybe_round_in_days``,
states/steps.rs), and that rounded delay is also what schedules the card.

TT encoded this twice and both were wrong somewhere: ``fsrs.build_revlog_row`` (every
TT grade) wrote ``due_at - now``, the fuzzed delay in seconds even past a day; the sync
fallback ``_derive_revlog_shape`` had the unfuzzed step but no day conversion and no
day rounding. Measured 2026-12-12 before the change: [1m 10m] Again logged -74 for
Anki's -60, and a 1-day step logged -86684 for Anki's 1.

Each case answers a NEW card in real Anki, replays the same answers through
``schedule()`` + ``build_revlog_row``, and compares the rows. The sync fallback is read
on the final post-answer state (it only ever sees that), and for an answer left in
interday learning TT's due day is compared with Anki's ``cards.due``.

Every case runs twice: on the fixture's midnight-UTC ``col.crt`` and on a real
collection's 04:00-local one. The second caught the review branch too: TT's review
``due_at`` is a representative instant (04:00 UTC of the due date), and the encoder
floored the wall-clock gap to it, a day short for a real crt in every zone measured.
TT's answer replays at Anki's own answer time (the revlog id), so a step near the
cutoff meets the same ``secs_until_rollover`` on both sides.

Answers in one case land seconds apart, so a review answer in a case lands on the day
its card graduated. TT scheduled those a day short of Anki (8 days for 9) until it ported
Anki 26.08's ``minimum_review_fuzz_interval`` (tunatale-4vik, Layer 106); the
``graduate-then-*-same-day`` cases pin it.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import numpy as np
import pytest

from app.models.srs_item import Direction, DirectionState, Rating, SRSItem
from app.models.syntactic_unit import SyntacticUnit
from app.plugins.anki_sync.sync import _derive_revlog_shape
from app.srs.anki_mirror.protobuf_wire import col_day_for_review_due_at, review_due_at_for_col_day
from app.srs.anki_mirror.rollover import local_next_rollover
from app.srs.fsrs import DEFAULT_FSRS5_PARAMS, build_revlog_row, schedule
from tests.anki_oracle.harness_fixtures import run_oracle
from tests.anki_oracle.synthetic_collection import SyntheticCollection

_SHORT = (1.0, 10.0)
_RELEARN_SHORT = (10.0,)

# (id, learn_steps, relearn_steps, answers)
CASES = [
    ("again", _SHORT, _RELEARN_SHORT, [1]),
    ("hard-first-step-avg", _SHORT, _RELEARN_SHORT, [2]),
    ("good", _SHORT, _RELEARN_SHORT, [3]),
    ("again-again", _SHORT, _RELEARN_SHORT, [1, 1]),
    ("again-good", _SHORT, _RELEARN_SHORT, [1, 3]),
    ("good-hard-later-step", _SHORT, _RELEARN_SHORT, [3, 2]),
    ("good-again", _SHORT, _RELEARN_SHORT, [3, 1]),
    ("graduate", _SHORT, _RELEARN_SHORT, [3, 3]),
    ("easy", _SHORT, _RELEARN_SHORT, [4]),
    ("lapse", _SHORT, _RELEARN_SHORT, [3, 3, 1]),
    ("lapse-relearn-good", _SHORT, _RELEARN_SHORT, [3, 3, 1, 3]),
    ("lapse-relearn-hard-single-step", _SHORT, _RELEARN_SHORT, [3, 3, 1, 2]),
    ("interday-step", (1.0, 1440.0, 4320.0), _RELEARN_SHORT, [3]),
    ("interday-two-steps", (1.0, 1440.0, 4320.0), _RELEARN_SHORT, [3, 3]),
    ("interday-graduate", (1.0, 1440.0, 4320.0), _RELEARN_SHORT, [3, 3, 3]),
    ("interday-hard-first-avg-sub-day", (1.0, 1440.0), _RELEARN_SHORT, [2]),
    ("interday-hard-first-avg-rounded", (1.0, 4000.0), _RELEARN_SHORT, [2]),
    ("interday-good-unrounded", (1.0, 2200.0, 3000.0), _RELEARN_SHORT, [3, 3]),
    ("hard-single-step-rounded-up", (1440.0,), _RELEARN_SHORT, [2]),
    ("hard-single-step-capped", (2000.0,), _RELEARN_SHORT, [2]),
    ("hard-single-step-sub-day", (600.0,), _RELEARN_SHORT, [2]),
    ("relearn-interday", _SHORT, (1440.0,), [3, 3, 1]),
    ("relearn-interday-hard-rounded", _SHORT, (1440.0,), [3, 3, 1, 2]),
    ("relearn-interday-again", _SHORT, (1440.0,), [3, 3, 1, 1]),
    # After a Hard on the first step, the next lastIvl is the step itself
    # (current.rs: current_delay_secs), not the Hard delay (review F1).
    ("hard-then-good", _SHORT, _RELEARN_SHORT, [2, 3]),
    ("hard-then-again", _SHORT, _RELEARN_SHORT, [2, 1]),
    ("hard-then-hard", _SHORT, _RELEARN_SHORT, [2, 2]),
    ("relearn-hard-single-step-then-good", _SHORT, _RELEARN_SHORT, [3, 3, 1, 2, 3]),
    ("hard-single-step-then-good", (10.0,), _RELEARN_SHORT, [2, 3]),
    # Steps f32 cannot hold exactly: Anki's to_secs multiplies in f32 (review F3).
    ("f32-50s-again", (50 / 60, 10.0), _RELEARN_SHORT, [1]),
    ("f32-70s-good", (1.0, 70 / 60), _RELEARN_SHORT, [3]),
    ("f32-0.7min-again", (0.7, 10.0), _RELEARN_SHORT, [1]),
    # A review answered on the day the card graduated (tunatale-4vik).
    ("graduate-then-good-same-day", _SHORT, _RELEARN_SHORT, [3, 3, 3]),
    ("graduate-then-hard-same-day", _SHORT, _RELEARN_SHORT, [3, 3, 2]),
    ("graduate-then-easy-same-day", _SHORT, _RELEARN_SHORT, [3, 3, 4]),
]


def _f32_steps(steps: tuple) -> list[float]:
    """Steps as TT's cache holds them: the deck config's packed f32 values (queue_stats unpacks ``<f``)."""
    return [float(np.float32(m)) for m in steps]


def _replay_tt(
    card_id: int, note_id: int, learn: tuple, relearn: tuple, answers: list[int], col_crt: int, times_ms: list[int]
):
    unit = SyntacticUnit(text="t", translation="t", word_count=1, difficulty=1, source="t")
    item = SRSItem(
        syntactic_unit=unit,
        directions={
            Direction.RECOGNITION: DirectionState(
                direction=Direction.RECOGNITION, due_at=datetime.now(UTC), anki_card_id=card_id
            )
        },
        guid="g-ivl",
        anki_note_id=note_id,
    )
    rows = []
    for answer, answered_ms in zip(answers, times_ms, strict=True):
        # Answer at the instant Anki did, so a step near the 04:00 cutoff is measured
        # against the same secs_until_rollover on both sides.
        now = datetime.fromtimestamp(answered_ms / 1000, tz=UTC)
        prev = item.directions[Direction.RECOGNITION]
        item = schedule(
            item,
            Rating(answer),
            now=now,
            col_crt=col_crt,
            learn_steps=_f32_steps(learn),
            relearn_steps=_f32_steps(relearn),
        )
        row = build_revlog_row(
            1,
            Direction.RECOGNITION,
            prev,
            item.directions[Direction.RECOGNITION],
            Rating(answer),
            0,
            now=now,
            col_crt=col_crt,
            learn_steps=_f32_steps(learn),
            relearn_steps=_f32_steps(relearn),
        )
        rows.append((row.review_kind, row.interval, row.last_interval))
    return rows, item.directions[Direction.RECOGNITION]


@pytest.mark.oracle
@pytest.mark.parametrize("crt", ["fixture-crt", "local-0400-crt"])
@pytest.mark.parametrize(("learn", "relearn", "answers"), [c[1:] for c in CASES], ids=[c[0] for c in CASES])
def test_learning_revlog_interval_matches_anki(
    synthetic_collection: SyntheticCollection, learn: tuple, relearn: tuple, answers: list[int], crt: str
) -> None:
    coll = synthetic_collection
    if crt == "local-0400-crt":
        # A real collection's crt is 04:00 local. The fixture's midnight-UTC crt
        # sits on another local date west of UTC, which hid a review interval a
        # day short (TT's due_at is 04:00 UTC of the due date, and the encoder
        # floored the wall-clock gap to it).
        coll.col_crt = int(datetime(2024, 1, 1, 4, 0).astimezone().timestamp())
    coll.enable_fsrs(weights=DEFAULT_FSRS5_PARAMS.weights, retention=0.9)
    coll.set_learning_steps(learn_steps=learn, relearn_steps=relearn)
    card_id, note_id = 20010, 2001
    coll.add_note(id=note_id, guid="g-ivl", fields=["f", "b"])
    coll.add_card(id=card_id, note_id=note_id, ord=0, type=0, queue=0, due=1)
    coll.save()

    ops = [{"op": "answer_card", "card_id": card_id, "rating": a} for a in answers]
    ops += [{"op": "get_revlog", "card_id": card_id}, {"op": "get_card_row", "card_id": card_id}]
    raw = run_oracle(coll.path, ops).raw()
    revlog = sorted(raw[f"get_revlog_{len(answers)}"], key=lambda r: r["id"])
    anki_rows = [(r["type"], r["ivl"], r["lastIvl"]) for r in revlog]
    anki_card = raw[f"get_card_row_{len(answers) + 1}"]

    tt_rows, final = _replay_tt(card_id, note_id, learn, relearn, answers, coll.col_crt, [r["id"] for r in revlog])
    assert tt_rows == anki_rows, "build_revlog_row"

    # The sync fallback sees only the post-answer state. Its lastIvl for a prior
    # REVIEW comes from prior_stability (it has no prior due), so only the
    # learning-footing priors are compared there. A review answered on the day the
    # card graduated still carries the sticky prior_state='new', so the footing is
    # read off Anki's row type, not prior_state.
    fb_type, fb_ivl, fb_last = _derive_revlog_shape(final, _f32_steps(learn), _f32_steps(relearn), coll.col_crt)
    kind, ivl, last_ivl = anki_rows[-1]
    assert (fb_type, fb_ivl) == (kind, ivl), "_derive_revlog_shape"
    if kind != 1:
        assert fb_last == last_ivl, "_derive_revlog_shape lastIvl"

    if anki_card["queue"] == 3:  # interday (re)learning: due is a day number
        # A day-level due is the representative of its day (Layer 109), read by date.
        assert col_day_for_review_due_at(coll.col_crt, final.due_at) == anki_card["due"], "schedule() due day"
        assert final.due_at == review_due_at_for_col_day(coll.col_crt, anki_card["due"]), "day-level representative"


@pytest.mark.oracle
def test_interday_step_near_the_cutoff_matches_anki(synthetic_collection: SyntheticCollection) -> None:
    """A step chosen to land 2-3 min before a cutoff, inside card 20010's 284 s fuzz (tunatale-ggk1).

    Anki decides the day on the unfuzzed step (``maybe_as_days`` before fuzz,
    answering/learning.rs), so the fuzz may not push the card onto the next day. Steps
    are set from the real clock, so this case meets the window on every run instead of
    one CI run in twelve.
    """
    coll = synthetic_collection
    now = datetime.now(UTC)
    second_cutoff = local_next_rollover(local_next_rollover(now) + timedelta(seconds=1))
    minutes = int((second_cutoff - now).total_seconds() - 120) // 60
    assert 120 <= (second_cutoff - now).total_seconds() - minutes * 60 < 240 < 284
    coll.enable_fsrs(weights=DEFAULT_FSRS5_PARAMS.weights, retention=0.9)
    coll.set_learning_steps(learn_steps=(1.0, float(minutes)), relearn_steps=_RELEARN_SHORT)
    card_id, note_id = 20010, 2001
    coll.add_note(id=note_id, guid="g-ivl", fields=["f", "b"])
    coll.add_card(id=card_id, note_id=note_id, ord=0, type=0, queue=0, due=1)
    coll.save()

    raw = run_oracle(
        coll.path,
        [
            {"op": "answer_card", "card_id": card_id, "rating": 3},
            {"op": "get_revlog", "card_id": card_id},
            {"op": "get_card_row", "card_id": card_id},
        ],
    ).raw()
    anki_card = raw["get_card_row_2"]
    _, final = _replay_tt(
        card_id, note_id, (1.0, float(minutes)), _RELEARN_SHORT, [3], coll.col_crt, [raw["get_revlog_1"][0]["id"]]
    )

    assert anki_card["queue"] == 3
    # Layer 109: stored as the day-level representative of Anki's day, the encoding the pull
    # writes for the same card, so the push sends back queue 3 with this very col-day.
    assert final.due_at == review_due_at_for_col_day(coll.col_crt, anki_card["due"])
    assert col_day_for_review_due_at(coll.col_crt, final.due_at) == anki_card["due"]
