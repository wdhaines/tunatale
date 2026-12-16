"""A live fix to a lesson's cards goes through its stored card list, or it is refused (tunatale-lb8r).

A lesson's course cards are rebuilt from the lesson's STORED card list
(``generation_metadata.story.cards``) at every Grade Save and import
(``mint_lesson_cards`` -> ``_update_lesson_rows``). A fix written to the rows
alone is silently undone by the next one: it happened on 2026-12-01 (sdc0, the
word by word) and 2026-12-10 (h0q3.62, the scene opener). So
``update_sentence_card`` refuses a course row, and ``replace_card_list`` is the
one way to change one: it replaces the stored list in place and rewrites the
rows from it.
"""

from __future__ import annotations

import copy
from dataclasses import replace

import pytest

from app.common.guid import compute_guid
from app.models.lesson import Lesson
from app.srs.database import SRSDatabase
from app.srs.lesson_card_mint import mint_lesson_cards, replace_card_list
from app.srs.sentence_card import SentenceCard, blank_span
from app.storage.store import ContentStore
from tests.test_lesson_card_list import _cards

LANG = "no"
LINE1 = "sent:test-01:1"


def _row(db: SRSDatabase, key: str) -> dict:
    with db._get_conn() as conn:
        return dict(conn.execute("SELECT * FROM collocations WHERE disambig_key = ?", (key,)).fetchone())


def _picture(db: SRSDatabase, key: str) -> str:
    return SentenceCard.from_json(_row(db, key)["card_data"]).picture


def _repictured(cards: dict, picture: str) -> dict:
    out = copy.deepcopy(cards)
    next(i for i in out["items"] if i.get("line") == 1)["picture"] = picture
    return out


def _install() -> tuple[ContentStore, SRSDatabase]:
    store = ContentStore(":memory:")
    store.save_lesson(
        "lesson-1",
        "curriculum-1",
        1,
        Lesson(title="D", language_code=LANG, generation_metadata={"story": {"cards": _cards()}}),
    )
    db = SRSDatabase(":memory:")
    mint_lesson_cards(db, LANG, store.get_lesson("lesson-1").generation_metadata["story"])
    return store, db


def _grade_save(store: ContentStore, db: SRSDatabase) -> None:
    """What a Grade Save does to the cards: re-mint from the stored list."""
    mint_lesson_cards(db, LANG, store.get_lesson("lesson-1").generation_metadata["story"])


class TestDirectEditOfACourseRow:
    def test_is_refused_and_writes_nothing(self):
        _, db = _install()
        before = _row(db, LINE1)
        card = SentenceCard.from_json(before["card_data"])

        with pytest.raises(ValueError, match="replace_card_list"):
            db.update_sentence_card(before["guid"], SentenceCard(**{**card.__dict__, "picture": "door2.svg"}))

        assert _row(db, LINE1) == before

    def test_a_row_no_card_list_owns_still_takes_it(self):
        """The control: a learner's own sentence card has no list to undo the edit."""
        db = SRSDatabase(":memory:")
        card = SentenceCard.from_json(_cards_row_json())
        unit = card.unit()
        db.add_collocation(unit, LANG)
        guid = compute_guid(unit.text, LANG, unit.disambig_key)

        db.update_sentence_card(guid, SentenceCard(**{**card.__dict__, "picture": "door2.svg"}))

        assert SentenceCard.from_json(db.get_collocation_by_guid(guid).syntactic_unit.card_data).picture == "door2.svg"
        assert "card_data" in db.get_dirty_fields(guid).split(",")


def _cards_row_json() -> str:
    """Line 1's card as a row holds it, minted into a scratch deck."""
    db = SRSDatabase(":memory:")
    mint_lesson_cards(db, LANG, {"cards": _cards()})
    return _row(db, LINE1)["card_data"]


class TestReplaceCardList:
    def test_the_fix_survives_the_next_grade_save(self):
        store, db = _install()
        guid = _row(db, LINE1)["guid"]

        held = replace_card_list(store, db, "lesson-1", _repictured(_cards(), "door2.svg"))
        _grade_save(store, db)

        assert held == set()
        assert _picture(db, LINE1) == "door2.svg"
        assert _row(db, LINE1)["guid"] == guid

    def test_the_stored_lesson_is_the_same_row_with_the_new_list(self):
        store, db = _install()
        [before] = store.get_lesson_days("curriculum-1")

        replace_card_list(store, db, "lesson-1", _repictured(_cards(), "door2.svg"))

        assert store.get_lesson_days("curriculum-1") == [before]
        assert store.get_lesson("lesson-1").generation_metadata["story"]["cards"] == _repictured(_cards(), "door2.svg")

    def test_control_a_rows_only_fix_is_undone_by_the_grade_save(self):
        """The trap the guard closes: write the rows and not the list, and the next Grade Save reverts it."""
        store, db = _install()
        row = _row(db, LINE1)
        card = SentenceCard.from_json(row["card_data"])
        fixed = SentenceCard(**{**card.__dict__, "picture": "door2.svg"})
        db.rewrite_lesson_rows([(row["id"], fixed.unit(), False)], {})
        assert _picture(db, LINE1) == "door2.svg"

        _grade_save(store, db)

        assert _picture(db, LINE1) == "door.svg"

    def test_an_absent_lesson_is_refused(self):
        store, db = _install()

        with pytest.raises(LookupError, match="lesson-2"):
            replace_card_list(store, db, "lesson-2", _cards())

    def test_a_lesson_without_a_stored_list_is_refused(self):
        store, db = _install()
        store.save_lesson("lesson-2", "curriculum-1", 2, Lesson(title="E", language_code=LANG, generation_metadata={}))

        with pytest.raises(ValueError, match="no stored card list"):
            replace_card_list(store, db, "lesson-2", _cards())

    def test_a_list_of_another_set_is_refused_and_nothing_written(self):
        store, db = _install()
        other = {**_repictured(_cards(), "door2.svg"), "set": "test-02"}

        with pytest.raises(ValueError, match="test-02"):
            replace_card_list(store, db, "lesson-1", other)

        assert store.get_lesson("lesson-1").generation_metadata["story"]["cards"] == _cards()
        assert _picture(db, LINE1) == "door.svg"


def _mine(db: SRSDatabase, card: SentenceCard, form: str, gloss: str) -> tuple[str, SentenceCard]:
    """A blank the learner adds on the Lesson page: ``source='user'``, in the line's sibling group."""
    mined = card.with_blank(blank_span(card.text, form), gloss)
    unit = replace(mined.unit(), source="user")
    assert db.add_collocation(unit, LANG)
    return compute_guid(unit.text, LANG, unit.disambig_key), mined


def _line3(db: SRSDatabase) -> SentenceCard:
    with db._get_conn() as conn:
        row = conn.execute(
            "SELECT card_data FROM collocations WHERE disambig_key LIKE 'sent:test-01:3:%' ORDER BY id"
        ).fetchone()
    return SentenceCard.from_json(row["card_data"])


def _by_guid(db: SRSDatabase, guid: str) -> dict:
    with db._get_conn() as conn:
        return dict(conn.execute("SELECT * FROM collocations WHERE guid = ?", (guid,)).fetchone())


class TestDirectEditOfAMinedRow:
    """tunatale-p3io: a mined blank on a listed line is rebuilt from the list at the next Grade Save
    (``_update_line`` rewrites every row of the line), so a direct edit of it is refused as a course row's is."""

    def test_on_a_listed_line_is_refused_and_writes_nothing(self):
        _, db = _install()
        guid, mined = _mine(db, _line3(db), "og", "and")
        before = _by_guid(db, guid)

        with pytest.raises(ValueError, match="replace_card_list"):
            db.update_sentence_card(guid, SentenceCard(**{**mined.__dict__, "picture": "fixed.svg"}))

        assert _by_guid(db, guid) == before
        assert "card_data" not in (before["dirty_fields"] or "").split(",")

    def test_control_the_grade_save_does_undo_such_an_edit(self):
        """Why it is refused: written to the row alone, the edit is reverted with nothing held."""
        store, db = _install()
        guid, mined = _mine(db, _line3(db), "og", "and")
        row_id = _by_guid(db, guid)["id"]
        db.rewrite_lesson_rows([(row_id, SentenceCard(**{**mined.__dict__, "picture": "fixed.svg"}).unit(), False)], {})

        _grade_save(store, db)

        assert SentenceCard.from_json(_by_guid(db, guid)["card_data"]).picture != "fixed.svg"

    def test_on_a_line_whose_list_cards_were_turned_off_is_refused(self):
        """Review F1: Grade turns the line's list cards off (a mark, its row deleted, as
        ``sentence_mining.apply_rows`` does), so no course row is left on it. ``_update_line``
        still rewrites the line from the list, so the mark refuses the edit as a course row does."""
        _, db = _install()
        guid, mined = _mine(db, _line3(db), "og", "and")
        with db._get_conn() as conn:
            course_keys = [
                r["disambig_key"]
                for r in conn.execute(
                    "SELECT disambig_key FROM collocations WHERE sibling_group = 'sent:test-01:3' AND source = 'course'"
                )
            ]
            conn.execute("DELETE FROM collocations WHERE sibling_group = 'sent:test-01:3' AND source = 'course'")
            conn.commit()
        assert len(course_keys) == 2
        for key in course_keys:
            db.add_sentence_card_mark(key)
        before = _by_guid(db, guid)

        with pytest.raises(ValueError, match="replace_card_list"):
            db.update_sentence_card(guid, SentenceCard(**{**mined.__dict__, "picture": "fixed.svg"}))

        assert _by_guid(db, guid) == before

    def test_control_on_an_unlisted_line_still_takes_the_edit(self):
        """No card list names the line (the shape of ceb 924 sent:affix-mo-mi:drill-1): nothing undoes it."""
        _, db = _install()
        unlisted = SentenceCard(**{**_line3(db).__dict__, "line_index": 9})
        guid, mined = _mine(db, unlisted, "og", "and")

        db.update_sentence_card(guid, SentenceCard(**{**mined.__dict__, "picture": "fixed.svg"}))

        assert SentenceCard.from_json(_by_guid(db, guid)["card_data"]).picture == "fixed.svg"
        assert "card_data" in db.get_dirty_fields(guid).split(",")
