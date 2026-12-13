"""Reviews-today parity: both TT counters, fed Anki's own revlog, equal Anki's ``revToday``.

Anki charges ``review_today`` by the card's pre-answer queue (``Review | DayLearn``,
``answering/mod.rs::update_deck_stats_from_answer``). TT reconstructs that from the
revlog twice (Layer 108): ``db_counts.count_reviews_completed_today`` over ``tt_revlog``
(TT's badge and review budget) and ``OfflineWriter.count_reviews_today_for_deck`` over
Anki's ``revlog`` (the deck ``review_today`` TT writes at every sync). Each case answers
cards in real Anki, copies the rows Anki logged into both stores, and compares.

Anki answers at the wall clock, so these cases cannot place an answer near the 04:00
cutoff; the near-cutoff rows are pinned from source in ``test_srs_database.py``
(``TestReviewCountOnTheRowsTTWrites``). What these pin is the row shapes Anki really
writes, including one TT never writes itself: Set Due Date "0" on a new card under FSRS
leaves a review-queue card with ``ivl`` 0, so its next answer is a type-1 row with
``lastIvl`` 0, which Anki charges (PR #567 review F2). A preview in a filtered deck with
rescheduling off logs type 3 / factor 0 (Anki's ``is_cramming()``) and is charged to the
filtered deck, not the home deck; emptying the deck puts a DayLearn card back in DayLearn,
so the home answer after it is charged and the preview row is no predecessor (F3).
"""

from __future__ import annotations

import sqlite3
import time
from datetime import UTC, datetime

import pytest

from app.models.srs_item import Direction, RevlogRow
from app.models.syntactic_unit import SyntacticUnit
from app.plugins.anki_sync.sync_writer import OfflineWriter
from app.srs.anki_mirror.rollover import anki_today, local_today_rollover
from app.srs.database import SRSDatabase
from app.srs.fsrs import DEFAULT_FSRS5_PARAMS
from tests._helpers.localtz import local_timezone, timezone_with_local_hour
from tests.anki_oracle.harness_fixtures import run_oracle
from tests.anki_oracle.synthetic_collection import DEFAULT_DESIRED_RETENTION, SyntheticCollection

_CID = 50010
_NID = 5001


def _add_review_card(coll: SyntheticCollection) -> None:
    coll.add_card(
        id=_CID,
        note_id=_NID,
        ord=0,
        type=2,
        queue=2,
        due=0,
        ivl=10,
        reps=5,
        stability=10.0,
        difficulty=5.0,
        last_review_secs=int(time.time()) - 10 * 86400,
        desired_retention=DEFAULT_DESIRED_RETENTION,
    )


def _add_new_card(coll: SyntheticCollection) -> None:
    coll.add_card(id=_CID, note_id=_NID, ord=0, type=0, queue=0, due=1)


def _answers(*ratings: int) -> list[dict]:
    return [{"op": "answer_card", "card_id": _CID, "rating": r} for r in ratings]


_LIVE_STEPS = ([1.0, 10.0], [10.0])
_DAY_STEP = ([1.0, 1440.0], [10.0])  # Good on a new card always lands in DayLearn

# (id, (learn, relearn) steps, card setup, operations before reading, Anki's review_today)
CASES = [
    ("review-good", _LIVE_STEPS, _add_review_card, _answers(3), 1),
    ("lapse-then-intraday-relearn", _LIVE_STEPS, _add_review_card, _answers(1, 3), 1),
    ("new-card-learning-steps", _LIVE_STEPS, _add_new_card, _answers(3, 3), 0),
    ("day-learning-step-answered", _DAY_STEP, _add_new_card, _answers(3, 3), 1),
    (
        "set-due-date-zero-on-new-then-good",
        _LIVE_STEPS,
        _add_new_card,
        [{"op": "set_due_date", "card_ids": [_CID], "days": "0"}, *_answers(3)],
        1,
    ),
    (
        # tunatale-kjv0 control: a not-due card graded at home logs type 1 and charges revToday.
        "early-review-in-the-home-deck",
        _LIVE_STEPS,
        _add_review_card,
        [{"op": "set_due_date", "card_ids": [_CID], "days": "5"}, *_answers(3)],
        1,
    ),
    (
        "day-learning-previewed-then-answered-at-home",
        _DAY_STEP,
        _add_new_card,
        [
            *_answers(3),
            {"op": "build_filtered_deck", "search": f"cid:{_CID}", "reschedule": False},
            *_answers(3),
            {"op": "empty_filtered_deck", "deck_id": None},
            *_answers(3),
        ],
        1,
    ),
]


def _tt_count(rows: list[dict]) -> int:
    db = SRSDatabase(":memory:")
    db.add_collocation(
        SyntacticUnit(text="kort", translation="card", word_count=1, difficulty=1, source="t"),
        language_code="no",
    )
    with db._get_conn() as conn:
        coll_id = conn.execute("SELECT id FROM collocations").fetchone()[0]
    for r in rows:
        db.append_revlog(
            RevlogRow(
                id=r["id"],
                collocation_id=coll_id,
                direction=Direction.RECOGNITION,
                button_chosen=r["ease"],
                interval=r["ivl"],
                last_interval=r["lastIvl"],
                factor=r["factor"],
                taken_millis=r["time"],
                review_kind=r["type"],
                anki_card_id=r["cid"],
            )
        )
    return db.count_reviews_completed_today(anki_today())


def _anki_side_count(rows: list[dict]) -> int:
    conn = sqlite3.connect(":memory:")
    conn.execute(
        "CREATE TABLE revlog (id INTEGER, cid INTEGER, usn INTEGER, ease INTEGER, "
        "ivl INTEGER, lastIvl INTEGER, factor INTEGER, time INTEGER, type INTEGER)"
    )
    conn.execute("CREATE TABLE cards (id INTEGER, did INTEGER)")
    conn.execute("INSERT INTO cards VALUES (?, 1)", (_CID,))
    for r in rows:
        conn.execute(
            "INSERT INTO revlog VALUES (?, ?, -1, ?, ?, ?, ?, ?, ?)",
            (r["id"], r["cid"], r["ease"], r["ivl"], r["lastIvl"], r["factor"], r["time"], r["type"]),
        )
    today_4am_ms = int(local_today_rollover(datetime.now(UTC)).timestamp() * 1000)
    return OfflineWriter(conn).count_reviews_today_for_deck(1, today_4am_ms)


@pytest.mark.oracle
@pytest.mark.parametrize(("steps", "setup", "ops", "expected"), [c[1:] for c in CASES], ids=[c[0] for c in CASES])
def test_both_counters_match_ankis_review_today(synthetic_collection: SyntheticCollection, steps, setup, ops, expected):
    # Pinned to local 01:xx: within 10 minutes before 04:00 the 10m step reaches the
    # cutoff and becomes InDays, which moves Anki's own count for the live-step cases
    # (PR #568 review G2). The TZ is inherited by the oracle subprocess.
    with local_timezone(timezone_with_local_hour(1)):
        coll = synthetic_collection
        coll.enable_fsrs(weights=DEFAULT_FSRS5_PARAMS.weights, retention=DEFAULT_DESIRED_RETENTION)
        coll.set_learning_steps(learn_steps=steps[0], relearn_steps=steps[1])
        coll.add_note(id=_NID, guid="g-review-today", fields=["front", "back"])
        setup(coll)
        coll.save()

        raw = run_oracle(
            coll.path,
            [*ops, {"op": "get_revlog", "card_id": _CID}, {"op": "deck_today", "deck_id": 1}],
        ).raw()
        n = len(ops)
        for i in range(n):
            assert "error" not in raw[f"{ops[i]['op']}_{i}"], raw[f"{ops[i]['op']}_{i}"]
        rows = raw[f"get_revlog_{n}"]
        deck = raw[f"deck_today_{n + 1}"]
        day, anki_count = deck["rev_today"]
        assert day == deck["today"], f"Anki's revToday is stamped for another day: {deck}"
        assert anki_count == expected, f"Anki's own review_today moved: {deck}, rows {rows}"

        shape = [(r["type"], r["ivl"], r["lastIvl"]) for r in rows]
        assert _tt_count(rows) == anki_count, f"TT count_reviews_completed_today vs Anki; rows {shape}"
        assert _anki_side_count(rows) == anki_count, f"OfflineWriter.count_reviews_today_for_deck vs Anki; rows {shape}"
