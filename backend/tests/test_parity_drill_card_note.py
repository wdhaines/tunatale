"""A rotated drill note as Anki itself reads it (tunatale-5i1p.5, oracle P1).

TT mints a drill card with its own create path, Anki reviews the card, TT pulls
the review and rotates the note to the next step with its own rotation phase.
Then Anki is asked, through the pinned engine:

- Check Database passes, and the card row is byte-identical to what Anki's own
  review left: the rotation wrote the note only. (The oracle grades a throwaway
  copy of the file, so the review is carried into the collection as a sync from
  the phone would carry it: the card row Anki produced, written in place.) Control: the same note cut to
  11 fields is reported ("Fixed"), so a clean check is not a check that cannot
  fail.
- The front shows the new step (the sentence before, ``+ cue``) and hides its
  answer; the back shows the answer.

Measured once by hand on 2026-11-13 (``briefs/tool-rotating-card-probe-2026-11.py``,
case 1); this keeps it measured through TT's own code.

P1 and P2 read Anki's sub-day encoding, so they run at local noon: a 10-minute step
answered in the ten minutes before 04:00 is logged in days (tunatale-w4i1, red at
03:52 and 03:56 UTC on 2026-12-05). P3 puts a step across the rollover on purpose.
"""

from __future__ import annotations

import re
import shutil
import sqlite3

import pytest
from httpx import ASGITransport, AsyncClient

from app.main import app
from app.models.srs_item import Direction, RevlogRow, SRSState
from app.plugins.anki_sync.add_sentence_notetype import add_sentence_notetype
from app.plugins.anki_sync.sync import AnkiSync, OfflineReader, OfflineWriter
from app.srs.database import SRSDatabase
from app.srs.lesson_card_mint import mint_lesson_cards
from tests._helpers.anki_sync_create_new import FakeReader
from tests._helpers.api_app_state import _clean_app_state  # noqa: F401
from tests._helpers.col_crt import col_crt_of, local_col_crt
from tests._helpers.localtz import local_timezone, timezone_with_local_hour
from tests.anki_oracle.harness_fixtures import run_oracle
from tests.anki_oracle.synthetic_collection import SyntheticCollection
from tests.test_drill_card import SUBSTITUTION

LANG = "no"
NOW_MS = 1790000000000
CARDS = {"set": "test-01", "items": [{"kind": "drill", "drill": 1, "role": "male-1"}]}


def _connect(path) -> sqlite3.Connection:
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    return conn


@pytest.fixture
def noon():
    """Local noon: no learning step of these tests reaches Anki's 04:00 cutoff."""
    with local_timezone(timezone_with_local_hour(12)):
        yield


def _carry(path, reviewed: dict, revlog: list[dict], card_id: int) -> None:
    """The oracle grades a throwaway copy, so carry its card row and new revlog rows into the
    file as a phone's sync would."""
    with _connect(path) as conn:
        cols = ", ".join(f"{k} = ?" for k in reviewed)
        conn.execute(
            f"UPDATE cards SET {cols}, mod = mod + 1, usn = -1 WHERE id = ?",  # noqa: S608 - column names are the oracle's
            (*reviewed.values(), card_id),
        )
        conn.executemany(
            "INSERT OR IGNORE INTO revlog (id, cid, usn, ease, ivl, lastIvl, factor, time, type) "
            "VALUES (:id, :cid, -1, :ease, :ivl, :lastIvl, :factor, :time, :type)",
            revlog,
        )


@pytest.mark.oracle
async def test_p1_a_reviewed_drill_note_rotated_by_tt_is_one_anki_keeps(
    synthetic_collection: SyntheticCollection, tmp_path, noon
) -> None:
    synthetic_collection.learn_steps = (1.0, 10.0)  # the live decks' steps: Good on a new card is a learning answer
    synthetic_collection.save()
    deck = synthetic_collection.deck_name
    db = SRSDatabase(":memory:")
    [(cid, _card)] = mint_lesson_cards(db, LANG, {"cards": CARDS, "drills": [SUBSTITUTION]})
    with _connect(synthetic_collection.path) as conn:
        assert add_sentence_notetype(conn, now_ms=NOW_MS) == "created"
        await AnkiSync(
            _anki_col_crt=local_col_crt(), db=db, _reader=FakeReader(), _writer=OfflineWriter(conn), language_code=LANG
        ).sync_create_new(deck_name=deck, model_name="unused")
    card_id = db.get_collocation_by_id(cid)[1].directions[Direction.PRODUCTION].anki_card_id

    raw = run_oracle(
        synthetic_collection.path,
        [
            {"op": "answer_card", "card_id": card_id, "rating": 3},  # Good on a new card: learning
            {"op": "answer_card", "card_id": card_id, "rating": 4},  # Easy: it graduates
            {"op": "get_card_row", "card_id": card_id},
            {"op": "get_revlog", "card_id": card_id},
        ],
    ).raw()
    reviewed, revlog = raw["get_card_row_2"], sorted(raw["get_revlog_3"], key=lambda r: r["id"])
    assert reviewed["reps"] == 2
    # Anki's own sign convention, which the step count reads (5i1p.10): the learning
    # answer is negative seconds, the one that left the card in review positive days.
    assert [r["ivl"] < 0 for r in revlog] == [True, False], revlog
    _carry(synthetic_collection.path, reviewed, revlog, card_id)

    with _connect(synthetic_collection.path) as conn:
        sync = AnkiSync(
            _anki_col_crt=col_crt_of(conn),
            db=db,
            _reader=OfflineReader(conn, deck, language_code=LANG),
            _writer=OfflineWriter(conn),
            language_code=LANG,
        )
        sync.sync_pull()
        assert db.get_collocation_by_id(cid)[1].directions[Direction.PRODUCTION].reps == 2
        assert db.count_steps_passed(cid) == 1
        assert sync.rotate_drill_notes() == 1
        [nid] = [r[0] for r in conn.execute("SELECT id FROM notes")]

    # the control, on a copy: a note with a field missing IS reported
    bad = tmp_path / "bad.anki2"
    shutil.copy(synthetic_collection.path, bad)
    with _connect(bad) as conn:
        flds = conn.execute("SELECT flds FROM notes WHERE id = ?", (nid,)).fetchone()[0]
        conn.execute("UPDATE notes SET flds = ? WHERE id = ?", ("\x1f".join(flds.split("\x1f")[:11]), nid))
    control = run_oracle(bad, [{"op": "check_database"}]).raw()["check_database_0"]
    assert not control["ok"] and "Fixed" in control["report"], control["report"]

    raw = run_oracle(
        synthetic_collection.path,
        [{"op": "check_database"}, {"op": "get_card_row", "card_id": card_id}, {"op": "render_cards"}],
    ).raw()

    assert raw["check_database_0"]["ok"], raw["check_database_0"]["report"]
    assert raw["get_card_row_1"] == reviewed, "the rotation wrote the note only"
    [card] = raw["render_cards_2"].values()
    front = re.sub(r'data-cloze="[^"]*"', "", card["question"])
    assert "Hun er her." in front and "+ de" in front  # step 1: step 0's answer, then the cue
    assert "De er her." not in front
    assert "De er her." in card["answer"]


@pytest.mark.oracle
def test_p2_the_step_count_reads_ankis_own_rows_for_a_missed_step(
    synthetic_collection: SyntheticCollection, noon
) -> None:
    """h0q3.73: what Anki's engine writes for a miss, its relearning and the passes around it.

    The rule rests on Anki's log telling a relearning's last answer (type 2) from a
    review's (type 1): both leave positive days. Anki's rows are counted as they are, so a
    change in either fails here. (Type 3, an early review, comes from a filtered deck or
    from TT's own Grade page, never from the home deck this answers in: ``test_drill_card_step``
    has those.)
    """
    synthetic_collection.learn_steps = (1.0, 10.0)
    synthetic_collection.relearn_steps = (10.0,)
    synthetic_collection.add_note(id=1001, guid="missed-step", fields=["front", "back"])
    card_id = 2001
    synthetic_collection.add_card(id=card_id, note_id=1001, ord=0, type=0, queue=0, due=1)
    synthetic_collection.save()
    db = SRSDatabase(":memory:")
    [(cid, _card)] = mint_lesson_cards(db, LANG, {"cards": CARDS, "drills": [SUBSTITUTION]})

    ratings = (4, 1, 3, 3)  # Easy graduates; Again; Good ends the relearning; Good, the next review
    raw = run_oracle(
        synthetic_collection.path,
        [
            *({"op": "answer_card", "card_id": card_id, "rating": r} for r in ratings),
            {"op": "get_revlog", "card_id": card_id},
        ],
    ).raw()
    log = sorted(raw["get_revlog_4"], key=lambda r: r["id"])

    assert [(r["type"], r["ease"], r["ivl"] > 0) for r in log] == [
        (0, 4, True),
        (1, 1, False),
        (2, 3, True),
        (1, 3, True),
    ], log
    passed = []
    for r in log:
        db.append_revlog(
            RevlogRow(
                id=r["id"],
                collocation_id=cid,
                direction=Direction.PRODUCTION,
                button_chosen=r["ease"],
                interval=r["ivl"],
                last_interval=r["lastIvl"],
                factor=r["factor"],
                taken_millis=r["time"],
                review_kind=r["type"],
                anki_card_id=card_id,
            )
        )
        passed.append(db.count_steps_passed(cid))
    assert passed == [1, 1, 1, 2]


@pytest.mark.oracle
async def test_p3_a_learning_step_past_the_rollover_does_not_move_the_drill(
    synthetic_collection: SyntheticCollection,
) -> None:
    """tunatale-w4i1: Anki logs a learning step that crosses its 04:00 cutoff in DAYS.

    At local 03:xx a 120-minute step always crosses. Anki writes the Good as type 0 with a
    positive ivl, the sign a graduation has, and keeps the card in (day) learning. TT pulls
    it: the card is learning, the drill has passed no step, and the note does not rotate.
    The graduating Good after it moves the drill once.
    """
    with local_timezone(timezone_with_local_hour(3)):
        synthetic_collection.learn_steps = (1.0, 120.0)
        synthetic_collection.save()
        deck = synthetic_collection.deck_name
        db = SRSDatabase(":memory:")
        [(cid, _card)] = mint_lesson_cards(db, LANG, {"cards": CARDS, "drills": [SUBSTITUTION]})
        with _connect(synthetic_collection.path) as conn:
            assert add_sentence_notetype(conn, now_ms=NOW_MS) == "created"
            await AnkiSync(
                _anki_col_crt=local_col_crt(),
                db=db,
                _reader=FakeReader(),
                _writer=OfflineWriter(conn),
                language_code=LANG,
            ).sync_create_new(deck_name=deck, model_name="unused")
        card_id = db.get_collocation_by_id(cid)[1].directions[Direction.PRODUCTION].anki_card_id

        def answer_good_and_pull() -> tuple[list[dict], int]:
            raw = run_oracle(
                synthetic_collection.path,
                [
                    {"op": "answer_card", "card_id": card_id, "rating": 3},
                    {"op": "get_card_row", "card_id": card_id},
                    {"op": "get_revlog", "card_id": card_id},
                ],
            ).raw()
            row, log = raw["get_card_row_1"], sorted(raw["get_revlog_2"], key=lambda r: r["id"])
            _carry(synthetic_collection.path, row, log, card_id)
            with _connect(synthetic_collection.path) as conn:
                sync = AnkiSync(
                    _anki_col_crt=col_crt_of(conn),
                    db=db,
                    _reader=OfflineReader(conn, deck, language_code=LANG),
                    _writer=OfflineWriter(conn),
                    language_code=LANG,
                )
                sync.sync_pull()
                return [(r["type"], r["ivl"] > 0) for r in log], sync.rotate_drill_notes(), row["queue"]

        log, rotated, queue = answer_good_and_pull()
        assert (log, queue) == ([(0, True)], 3), "Anki: a learning answer in days, the card in day learning"
        assert db.count_steps_passed(cid) == 0
        assert rotated == 0

        log, rotated, queue = answer_good_and_pull()
        assert (log, queue) == ([(0, True), (0, True)], 2), "Anki: the second Good graduates the card"
        assert db.count_steps_passed(cid) == 1
        assert rotated == 1


@pytest.mark.oracle
@pytest.mark.parametrize(
    ("rating", "card_type", "steps_passed"),
    [("good", 2, 1), ("again", 1, None), ("hard", 1, None)],
)
async def test_p4_tt_grades_a_day_learning_new_card_as_learning(
    synthetic_collection: SyntheticCollection, rating: str, card_type: int, steps_passed: int | None
) -> None:
    """tunatale-da8b: a NEW card Anki left in day learning (queue 3, type 1) is LEARNING in TT.

    P3's first Good leaves the card at queue 3 with type 1, the learning type. TT pulls it,
    grades it itself, then pushes. Every grade is a learning answer: TT logs kind 0 and the
    row TT pushed reads as type 0 in Anki's log. Good graduates the card and the drill passes
    its step; Again and Hard keep it in steps, and Anki's card stays type 1 (learn). Read as
    relearning, TT logged kind 2, the drill passed nothing, and a grade in steps pushed type 3.
    """
    with local_timezone(timezone_with_local_hour(3)):
        synthetic_collection.learn_steps = (1.0, 120.0)
        synthetic_collection.save()
        deck = synthetic_collection.deck_name
        db = SRSDatabase(":memory:")
        app.state.srs_db = db
        [(cid, _card)] = mint_lesson_cards(db, LANG, {"cards": CARDS, "drills": [SUBSTITUTION]})
        with _connect(synthetic_collection.path) as conn:
            assert add_sentence_notetype(conn, now_ms=NOW_MS) == "created"
            await AnkiSync(
                _anki_col_crt=local_col_crt(),
                db=db,
                _reader=FakeReader(),
                _writer=OfflineWriter(conn),
                language_code=LANG,
            ).sync_create_new(deck_name=deck, model_name="unused")
        card_id = db.get_collocation_by_id(cid)[1].directions[Direction.PRODUCTION].anki_card_id

        raw = run_oracle(
            synthetic_collection.path,
            [
                {"op": "answer_card", "card_id": card_id, "rating": 3},
                {"op": "get_card_row", "card_id": card_id},
                {"op": "get_revlog", "card_id": card_id},
            ],
        ).raw()
        row, log = raw["get_card_row_1"], raw["get_revlog_2"]
        assert (row["queue"], row["type"]) == (3, 1), "Anki: a new card in day learning"
        _carry(synthetic_collection.path, row, log, card_id)
        with _connect(synthetic_collection.path) as conn:
            AnkiSync(
                _anki_col_crt=col_crt_of(conn),
                db=db,
                _reader=OfflineReader(conn, deck, language_code=LANG),
                _writer=OfflineWriter(conn),
                language_code=LANG,
            ).sync_pull()
        assert db.get_collocation_by_id(cid)[1].directions[Direction.PRODUCTION].state == SRSState.LEARNING

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            resp = await client.post(f"/api/srs/items/{cid}/direction/production/feedback", json={"rating": rating})
        assert resp.status_code == 200, resp.text
        with db._get_conn() as conn:
            kinds = [
                r[0]
                for r in conn.execute("SELECT review_kind FROM tt_revlog WHERE collocation_id = ? ORDER BY id", (cid,))
            ]
        assert kinds[-1] == 0, f"TT logged its {rating} as kind {kinds[-1]}"
        if steps_passed is not None:
            assert db.count_steps_passed(cid) == steps_passed

        with _connect(synthetic_collection.path) as conn:
            AnkiSync(
                db=db, _reader=FakeReader(), _writer=OfflineWriter(conn), _anki_col_crt=synthetic_collection.col_crt
            ).sync_push()
        raw = run_oracle(
            synthetic_collection.path,
            [{"op": "get_card_row", "card_id": card_id}, {"op": "get_revlog", "card_id": card_id}],
        ).raw()
        pushed = sorted(raw["get_revlog_1"], key=lambda r: r["id"])
        assert [r["type"] for r in pushed] == [0, 0], pushed
        assert raw["get_card_row_0"]["type"] == card_type, "Good graduates (review); Again and Hard stay learning"
