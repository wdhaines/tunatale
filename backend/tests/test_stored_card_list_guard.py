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

import pytest

from app.common.guid import compute_guid
from app.models.lesson import Lesson
from app.srs.database import SRSDatabase
from app.srs.lesson_card_mint import mint_lesson_cards, replace_card_list
from app.srs.sentence_card import SentenceCard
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
