"""A reviewed sentence card deleted in Anki, then a full sync (tunatale-x6xn, Layer 111).

Owner decision 2026-12-06: a sentence card the learner deleted in Anki (cloze edited
out of Text, Tools > Empty Cards) is honoured. Its TT row goes, the line's other
rows and cards stay, and Text is left as the learner made it. A card that is merely
MISSING (no type-0 grave: a wipe) keeps the put-back, which used to lose ``reps`` and
``lapses`` (F1) or invent a review row (F2).

Oracle O1-O6, H1-H4: ``.beads-tasks/briefs/findings-f25c-sentence-card-delete-2026-12.md``.
Shape: the real ``run_full_sync`` on the in-memory collection carrying the real
"TT Sentence" notetype, crt at local 04:00, phone answers with a non-zero ms part
and ``lrt = id // 1000`` (the fixture's crt at 19:00 local moved the due date a day).
"""

from __future__ import annotations

import json
import logging
import re
import time
from dataclasses import replace
from datetime import datetime

import pytest
from httpx import ASGITransport, AsyncClient

from app.common.guid import compute_guid
from app.main import app
from app.models.srs_item import Direction, SRSState
from app.plugins.anki_sync.sync import AnkiSync, OfflineReader, OfflineWriter, run_full_sync
from app.srs.anki_mirror.protobuf_wire import anki_today_col_day
from app.srs.database import SRSDatabase
from tests._helpers.api_app_state import _clean_app_state  # noqa: F401
from tests.test_anki_sentence_note_sync import BA, DECK, NAA, WHOLE, _card_of, _conn, _row_id

HONOURED = "SENTENCE_CARD_DELETE_HONOURED"
# Norwegian, as the drill cards' full-sync test: a full sync releases the language's UI-label
# cards, and the synthetic collection's reader cannot read Cebuano's without an L2 scorer.
LANG = "no"


def _add(db: SRSDatabase, card) -> str:
    unit = card.unit()
    assert db.add_collocation(unit, LANG)
    return compute_guid(unit.text, LANG, unit.disambig_key)


@pytest.fixture
def no_tts(monkeypatch):
    import app.audio.cloze_tts as cloze_tts_mod

    async def _boom(text, voice=None):
        raise AssertionError(f"sentence card mint synthesized {text!r}")

    monkeypatch.setattr(cloze_tts_mod, "generate_tts_audio", _boom)


async def _full_sync(db: SRSDatabase, anki, tmp_path) -> None:
    sync = AnkiSync(
        db=db,
        _reader=OfflineReader(anki, DECK, language_code=LANG),
        _writer=OfflineWriter(anki),
        # main() passes the collection's crt; without it the push measures a review's
        # elapsed days by UTC date, one day long from 00:00 to 01:00 UTC.
        _anki_col_crt=anki.execute("SELECT crt FROM col").fetchone()[0],
        language_code=LANG,
    )
    await run_full_sync(
        sync, anki, db, deck_name=DECK, model_name="Slovene Vocabulary", sync_log_path=tmp_path / "sync.log"
    )


async def _line(tmp_path) -> tuple[SRSDatabase, object, dict[str, str]]:
    """One line (NAA, BA, WHOLE) plus eight other lines, minted by a full sync.

    The other lines keep one lost card under the 25% orphan threshold."""
    db = SRSDatabase(":memory:")
    guids = {"naa": _add(db, NAA), "ba": _add(db, BA), "whole": _add(db, WHOLE)}
    for k in range(10, 18):
        _add(db, replace(WHOLE, line_index=k, text=f"Linya {k}.", spoken=f"Linya {k}.", cue=None))
    anki = _conn()
    anki.execute("ALTER TABLE decks ADD COLUMN kind BLOB")  # real Anki's decks has it
    anki.execute("UPDATE col SET crt = ?", (int(datetime(2024, 1, 1, 4, 0).timestamp()),))  # local 04:00
    anki.commit()
    await _full_sync(db, anki, tmp_path)
    return db, anki, guids


async def _grade_in_tt(db: SRSDatabase, guid: str, ratings: list[str]) -> None:
    app.state.srs_db = db
    cid = _row_id(db, guid)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        for rating in ratings:
            r = await c.post(
                f"/api/srs/items/{cid}/direction/production/feedback",
                json={"rating": rating},
                headers={"X-TT-Language": LANG},
            )
            assert r.status_code == 200, r.text


def _answer_on_phone(anki, card_id: int) -> None:
    """Graduated, then one review, on the phone: ids with a ms part, lrt = the last answer's second."""
    base = int(time.time() * 1000) - 3_600_000 + 417
    # The card is due 10 days after the ANSWER's Anki day, so ivl 10 holds: from 04:00 to
    # 05:00 local the answer an hour back was on yesterday's Anki day (CI, 2026-12-14).
    answered = datetime.fromtimestamp(base / 1000).astimezone()
    today = anki_today_col_day(anki.execute("SELECT crt FROM col").fetchone()[0], answered)
    anki.execute(
        "INSERT INTO revlog (id, cid, usn, ease, ivl, lastIvl, factor, time, type) "
        "VALUES (?, ?, -1, 3, 2, -600, 0, 4000, 0)",
        (base - 2 * 86_400_000, card_id),
    )
    anki.execute(
        "INSERT INTO revlog (id, cid, usn, ease, ivl, lastIvl, factor, time, type) "
        "VALUES (?, ?, -1, 3, 10, 2, 0, 4000, 1)",
        (base, card_id),
    )
    anki.execute(
        "UPDATE cards SET type = 2, queue = 2, due = ?, ivl = 10, reps = 2, mod = ?, usn = -1, data = ? WHERE id = ?",
        (today + 10, base // 1000, json.dumps({"s": 10.0, "d": 5.0, "lrt": base // 1000}), card_id),
    )
    anki.commit()


def _synced_clean(anki) -> None:
    """What AnkiWeb leaves after a sync: nothing dirty on the Anki side."""
    for table in ("cards", "notes", "revlog", "graves"):
        anki.execute(f"UPDATE {table} SET usn = 5 WHERE usn = -1")
    anki.commit()


def _lose_card(anki, card_id: int, *, grave: bool) -> None:
    if grave:
        anki.execute("INSERT OR REPLACE INTO graves (oid, type, usn) VALUES (?, 0, 5)", (card_id,))
    anki.execute("DELETE FROM cards WHERE id = ?", (card_id,))
    anki.commit()


def _edit_cloze_out(anki, note_id: int, number: int) -> str:
    """The learner's hand route in Anki: drop cloze *number* from Text (Empty Cards then graves its card)."""
    flds = anki.execute("SELECT flds FROM notes WHERE id = ?", (note_id,)).fetchone()[0].split("\x1f")
    edited = re.sub(rf"\{{\{{c{number}::(.*?)(::.*?)?\}}\}}", r"\1", flds[0])
    assert edited != flds[0], "the cloze was in Text"
    flds[0] = edited
    anki.execute(
        "UPDATE notes SET flds = ?, sfld = ?, mod = ?, usn = -1 WHERE id = ?",
        ("\x1f".join(flds), edited, int(time.time()), note_id),
    )
    anki.commit()
    return edited


def _card(anki, card_id: int):
    return anki.execute("SELECT * FROM cards WHERE id = ?", (card_id,)).fetchone()


def _schedule(anki, card_id: int) -> tuple:
    row = _card(anki, card_id)
    data = json.loads(row["data"] or "{}")
    return (row["type"], row["queue"], row["due"], row["ivl"], data.get("s"), data.get("d"))


def _ds(db, guid):
    return db.get_collocation_by_guid(guid).directions[Direction.PRODUCTION]


def _revlog_ids(anki, card_id: int) -> list[int]:
    return [r[0] for r in anki.execute("SELECT id FROM revlog WHERE cid = ? ORDER BY id", (card_id,))]


def _tt_revlog(db, guid) -> list[tuple]:
    with db._get_conn() as conn:
        return [
            tuple(r)
            for r in conn.execute(
                "SELECT id, button_chosen, review_kind FROM tt_revlog WHERE collocation_id = ? ORDER BY id",
                (_row_id(db, guid),),
            )
        ]


def _anki_dump(anki) -> dict[str, list[tuple]]:
    return {t: [tuple(r) for r in anki.execute(f"SELECT * FROM {t} ORDER BY id")] for t in ("cards", "notes", "revlog")}


def _texts(anki, note_id: int) -> str:
    return anki.execute("SELECT flds FROM notes WHERE id = ?", (note_id,)).fetchone()[0].split("\x1f")[0]


def _graded_in_tt_twice():
    async def setup(db, anki, guid):
        await _grade_in_tt(db, guid, ["good", "good"])

    return setup


def _answered_on_phone_twice():
    async def setup(db, anki, guid):
        _answer_on_phone(anki, _card_of(db, guid))

    return setup


SETUPS = {"graded_in_tt": _graded_in_tt_twice(), "answered_on_phone": _answered_on_phone_twice()}


async def _reviewed_then_lost(tmp_path, setup, *, grave: bool = False):
    db, anki, g = await _line(tmp_path)
    await setup(db, anki, g["ba"])
    await _full_sync(db, anki, tmp_path)
    _synced_clean(anki)
    card_id = _card_of(db, g["ba"])
    return db, anki, g, card_id


class TestPutBackKeepsTheCounts:
    """O1-O4: a card missing WITHOUT a grave is put back, with its counts and no invented review."""

    async def test_o1_graded_in_tt_the_put_back_card_keeps_reps(self, tmp_path, no_tts):
        db, anki, g, card_id = await _reviewed_then_lost(tmp_path, SETUPS["graded_in_tt"])
        assert (_card(anki, card_id)["reps"], _ds(db, g["ba"]).reps) == (2, 2), "precondition"

        _lose_card(anki, card_id, grave=False)
        await _full_sync(db, anki, tmp_path)

        assert _card(anki, card_id)["reps"] == 2
        assert _ds(db, g["ba"]).reps == 2

    async def test_o1_a_lapse_graded_in_tt_keeps_lapses(self, tmp_path, no_tts):
        db, anki, g = await _line(tmp_path)
        await _grade_in_tt(db, g["ba"], ["good", "good", "again", "good"])
        await _full_sync(db, anki, tmp_path)
        _synced_clean(anki)
        card_id = _card_of(db, g["ba"])
        before = (_card(anki, card_id)["reps"], _card(anki, card_id)["lapses"])
        assert before == (4, 1) and (_ds(db, g["ba"]).reps, _ds(db, g["ba"]).lapses) == before, "precondition"

        _lose_card(anki, card_id, grave=False)
        await _full_sync(db, anki, tmp_path)

        assert (_card(anki, card_id)["reps"], _card(anki, card_id)["lapses"]) == (4, 1)
        assert (_ds(db, g["ba"]).reps, _ds(db, g["ba"]).lapses) == (4, 1)

    async def test_o2_answered_on_the_phone_no_review_is_invented(self, tmp_path, no_tts):
        db, anki, g, card_id = await _reviewed_then_lost(tmp_path, SETUPS["answered_on_phone"])
        anki_rows, tt_rows = _revlog_ids(anki, card_id), _tt_revlog(db, g["ba"])
        assert len(anki_rows) == 2 and len(tt_rows) == 2, "precondition"

        _lose_card(anki, card_id, grave=False)
        await _full_sync(db, anki, tmp_path)

        assert _revlog_ids(anki, card_id) == anki_rows
        assert _tt_revlog(db, g["ba"]) == tt_rows
        assert _card(anki, card_id)["reps"] == 2

    async def test_o3_lost_twice_the_card_keeps_its_schedule(self, tmp_path, no_tts):
        db, anki, g, card_id = await _reviewed_then_lost(tmp_path, SETUPS["graded_in_tt"])
        due = _ds(db, g["ba"]).due_at
        _lose_card(anki, card_id, grave=False)
        await _full_sync(db, anki, tmp_path)
        _synced_clean(anki)

        _lose_card(anki, card_id, grave=False)
        await _full_sync(db, anki, tmp_path)

        ds = _ds(db, g["ba"])
        assert (ds.state, ds.due_at) == (SRSState.REVIEW, due)
        assert _card(anki, card_id)["type"] == 2

    @pytest.mark.parametrize("setup", list(SETUPS))
    async def test_o4_the_put_back_restores_the_schedule_and_is_a_fixed_point(self, setup, tmp_path, no_tts):
        db, anki, g, card_id = await _reviewed_then_lost(tmp_path, SETUPS[setup])
        schedule = _schedule(anki, card_id)

        _lose_card(anki, card_id, grave=False)
        await _full_sync(db, anki, tmp_path)

        assert _card_of(db, g["ba"]) == card_id
        assert _schedule(anki, card_id) == schedule
        ds = _ds(db, g["ba"])
        assert (ds.dirty_fsrs, db.get_dirty_fields(g["ba"])) == (False, "")
        dump = _anki_dump(anki)
        await _full_sync(db, anki, tmp_path)
        assert _anki_dump(anki) == dump

    async def test_o5_control_no_delete_the_second_sync_writes_nothing(self, tmp_path, no_tts):
        db, anki, g, card_id = await _reviewed_then_lost(tmp_path, SETUPS["answered_on_phone"])
        await _full_sync(db, anki, tmp_path)
        dump = _anki_dump(anki)

        await _full_sync(db, anki, tmp_path)

        assert _anki_dump(anki) == dump


class TestADeleteInAnkiIsHonoured:
    """H1-H4: missing AND graved (type 0) on a sentence row means the learner deleted it."""

    async def test_h1_a_reviewed_blank_edited_out_and_emptied_is_gone_from_tt(self, tmp_path, no_tts, caplog):
        db, anki, g, card_id = await _reviewed_then_lost(tmp_path, SETUPS["answered_on_phone"])
        note_id = db.get_collocation_by_guid(g["ba"]).anki_note_id
        ba_row = _row_id(db, g["ba"])
        others = {k: _card_of(db, g[k]) for k in ("naa", "whole")}
        schedules = {k: _schedule(anki, c) for k, c in others.items()}
        assert _card(anki, card_id)["ord"] == 2, "BA is cloze 3"
        text = _edit_cloze_out(anki, note_id, 3)
        _lose_card(anki, card_id, grave=True)

        with caplog.at_level(logging.WARNING):
            await _full_sync(db, anki, tmp_path)

        assert db.get_collocation_by_guid(g["ba"]) is None
        assert {k: _card_of(db, g[k]) for k in ("naa", "whole")} == others, "the siblings' rows stay linked"
        assert {k: _schedule(anki, c) for k, c in others.items()} == schedules
        assert _texts(anki, note_id) == text, "the learner's Text is not rewritten"
        assert _card(anki, card_id) is None
        assert {r[0] for r in anki.execute("SELECT ord FROM cards WHERE nid = ?", (note_id,))} == {0, 1}
        [line] = [r for r in caplog.records if HONOURED in r.getMessage()]
        assert line.levelno == logging.WARNING
        assert line.getMessage().startswith(f"{HONOURED} key=sent:wolff-1:4 cid={card_id} collocation={ba_row} ")

    async def test_h2_the_whole_line_card_graved_leaves_the_blanks(self, tmp_path, no_tts):
        db, anki, g = await _line(tmp_path)
        whole_card = _card_of(db, g["whole"])
        assert _card(anki, whole_card)["ord"] == 0, "precondition: the whole line is cloze 1"
        blanks = {k: _card_of(db, g[k]) for k in ("naa", "ba")}
        _synced_clean(anki)
        cards = {k: tuple(_card(anki, c)) for k, c in blanks.items()}

        _lose_card(anki, whole_card, grave=True)
        await _full_sync(db, anki, tmp_path)

        assert db.get_collocation_by_guid(g["whole"]) is None
        assert {k: _card_of(db, g[k]) for k in ("naa", "ba")} == blanks
        assert {k: tuple(_card(anki, c)) for k, c in blanks.items()} == cards
        assert _card(anki, whole_card) is None

    async def test_h3_a_blank_added_back_onto_the_graved_id_survives(self, tmp_path, no_tts, caplog):
        db, anki, g, card_id = await _reviewed_then_lost(tmp_path, SETUPS["answered_on_phone"])
        note_id = db.get_collocation_by_guid(g["ba"]).anki_note_id
        _edit_cloze_out(anki, note_id, 3)
        _lose_card(anki, card_id, grave=True)
        await _full_sync(db, anki, tmp_path)
        assert db.get_collocation_by_guid(g["ba"]) is None

        ba = _add(db, BA)
        await _full_sync(db, anki, tmp_path)
        assert _card_of(db, ba) == card_id, "precondition: the new blank's card took the graved id"
        assert (card_id, 0) in {tuple(r) for r in anki.execute("SELECT oid, type FROM graves")}, "grave still there"
        caplog.clear()

        with caplog.at_level(logging.WARNING):
            await _full_sync(db, anki, tmp_path)

        assert db.get_collocation_by_guid(ba) is not None
        assert _card_of(db, ba) == card_id and _card(anki, card_id) is not None
        assert HONOURED not in caplog.text

    async def test_h4_a_row_deleted_in_tt_deletes_nothing_else(self, tmp_path, no_tts, caplog):
        db, anki, g = await _line(tmp_path)
        ba_card = _card_of(db, g["ba"])
        db.delete_collocation(_row_id(db, g["ba"]))
        await _full_sync(db, anki, tmp_path)
        assert (ba_card, 0) in {tuple(r) for r in anki.execute("SELECT oid, type FROM graves")}, "TT's own grave"
        count = db.count_collocations()

        with caplog.at_level(logging.WARNING):
            await _full_sync(db, anki, tmp_path)

        assert db.count_collocations() == count
        assert HONOURED not in caplog.text


class TestTheRowDelete:
    """``delete_sentence_rows_for_card_graves`` on its own: the rows of a line share one text."""

    def test_a_violation_on_the_lines_text_goes_only_with_its_last_row(self):
        db = SRSDatabase(":memory:")
        naa, ba = _add(db, NAA), _add(db, BA)
        db.set_anki_ids(naa, 100, {Direction.PRODUCTION: 101})
        db.set_anki_ids(ba, 100, {Direction.PRODUCTION: 102})
        with db._get_conn() as conn:
            conn.execute(
                "INSERT INTO violations (collocation_text, day_number, violation_type) VALUES (?, 1, 'x')", (BA.text,)
            )
            conn.commit()

        def violations() -> int:
            with db._get_conn() as conn:
                return conn.execute("SELECT COUNT(*) FROM violations").fetchone()[0]

        ba_row = _row_id(db, ba)
        assert db.delete_sentence_rows_for_card_graves(deleted_card_ids={102, 999}) == [("sent:wolff-1:4", 102, ba_row)]
        assert db.get_collocation_by_guid(ba) is None and db.get_collocation_by_guid(naa) is not None
        assert violations() == 1, "NAA still carries the text"
        db.delete_sentence_rows_for_card_graves(deleted_card_ids={101})
        assert violations() == 0


class TestRestoreCardCounts:
    """``OfflineWriter.restore_card_counts``: raise to TT's counts, write nothing when there is nothing to raise."""

    async def test_raises_the_counts_and_marks_the_card_dirty(self, tmp_path, no_tts):
        db, anki, g = await _line(tmp_path)
        card_id = _card_of(db, g["ba"])
        _synced_clean(anki)
        col_mod = anki.execute("SELECT mod FROM col").fetchone()[0]

        OfflineWriter(anki).restore_card_counts(card_id, reps=3, lapses=1)

        row = _card(anki, card_id)
        assert (row["reps"], row["lapses"], row["usn"]) == (3, 1, -1)
        assert anki.execute("SELECT mod FROM col").fetchone()[0] > col_mod
        assert anki.execute("SELECT COUNT(*) FROM revlog WHERE cid = ?", (card_id,)).fetchone()[0] == 0

    async def test_never_lowers_a_count_and_leaves_an_equal_card_untouched(self, tmp_path, no_tts):
        db, anki, g = await _line(tmp_path)
        card_id = _card_of(db, g["ba"])
        anki.execute("UPDATE cards SET reps = 4, lapses = 2 WHERE id = ?", (card_id,))
        _synced_clean(anki)
        before = (tuple(_card(anki, card_id)), anki.execute("SELECT mod FROM col").fetchone()[0])

        OfflineWriter(anki).restore_card_counts(card_id, reps=2, lapses=2)

        assert (tuple(_card(anki, card_id)), anki.execute("SELECT mod FROM col").fetchone()[0]) == before
