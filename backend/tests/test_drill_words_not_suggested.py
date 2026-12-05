"""A word a drill card already practises is not suggested as a new word (tunatale-5i1p.13).

Owner, 2026-12-04: the Grade page offered kana and tua as new words on Visiting
(Wolff 2, part 2) while drill cards #944 and #945 already practised both. The
suggestion read vocab cards only. Now ``card_free_lemmas``, the one set both the
Grade preview and the Save's commit read, holds the words a drill card asks for:
a choice card's blanks, a rotating drill's cue words. A question-and-answer
drill's cue is a question, not a word, and adds nothing.
"""

from __future__ import annotations

from dataclasses import replace

import pytest

import app.api.srs as srs_mod
from app.api.srs import card_free_lemmas
from app.srs.drill_card import DrillCard, DrillStep, drill_cards
from tests._helpers.lemmatizer import StubLemmatizer
from tests.test_api_grade_page import _install, _lesson, _plan


@pytest.fixture(autouse=True)
def _stub_lemmatizer(monkeypatch):
    monkeypatch.setattr(srs_mod, "get_lemmatizer", lambda code: StubLemmatizer())


def _substitution() -> DrillCard:
    return drill_cards(
        "other-01",
        1,
        {
            "kind": "substitution",
            "model": "Det er huset.",
            "steps": [
                {"cue": "hus, der", "answer": "Hus er der.", "cue_written": "hús, dér"},
                {"cue": "Katt", "answer": "Katt er der."},
            ],
        },
    )[0]


def _choice() -> DrillCard:
    return drill_cards(
        "other-01",
        1,
        {"kind": "choice", "choices": ["Hunden", "Boka"], "steps": [{"answer": "[Hund]en er [her]."}]},
        exercise=True,
    )[0]


def _question() -> list[DrillCard]:
    return drill_cards(
        "other-01", 2, {"kind": "question_answer", "steps": [{"cue": "Hvor er bil?", "answer": "Bilen er der."}]}
    )


class TestWords:
    def test_a_rotating_drill_practises_each_cue_word_as_spoken(self):
        assert _substitution().words() == {"hus", "der", "katt"}

    def test_a_choice_card_practises_its_blanks(self):
        assert _choice().words() == {"hund", "her"}

    def test_a_question_and_answer_step_practises_no_word(self):
        assert _question()[0].words() == set()

    def test_a_transformation_cue_is_split_the_same_way(self):
        card = DrillCard("s", 1, "transformation", "", (DrillStep(cue="gå, se", answer="x"),))
        assert card.words() == {"gå", "se"}


class TestCardFreeLemmas:
    def test_the_words_a_drill_card_practises_are_card_free(self, srs_db):
        srs_db.add_collocation(_substitution().unit(), language_code="no")
        srs_db.add_collocation(_choice().unit(), language_code="no")
        assert card_free_lemmas(srs_db, _lesson()) == {"hus", "der", "katt", "hund", "her"}

    def test_control_another_languages_drill_adds_nothing(self, srs_db):
        srs_db.add_collocation(_substitution().unit(), language_code="sl")
        assert card_free_lemmas(srs_db, _lesson()) == set()

    def test_control_a_sentence_card_and_an_unreadable_drill_row_add_nothing(self, srs_db):
        for key, data in [("sent:other-01:3", '{"drill": {"steps": []}}'), ("sent:other-01:drill-9", "not json")]:
            unit = replace(_substitution().unit(), disambig_key=key, text=key, card_data=data)
            srs_db.add_collocation(unit, language_code="no")
        assert card_free_lemmas(srs_db, _lesson()) == set()


class TestGradePlan:
    async def test_a_drilled_word_is_not_suggested_and_an_undrilled_one_still_is(self, srs_db):
        db = _install(srs_db)
        db.set_anki_state_cache("daily_new_cap", "20")
        db.add_collocation(_substitution().unit(), language_code="no")  # hus, katt
        db.add_collocation(_choice().unit(), language_code="no")  # hund
        for card in _question():  # bil: a question cue, still suggested
            db.add_collocation(card.unit(), language_code="no")

        words = {w["key"] for w in (await _plan())["suggestions"]["words"]}

        assert words == {"bil", "bok"}
