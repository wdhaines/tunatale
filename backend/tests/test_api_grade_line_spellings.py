"""The Grade plan's line spellings: a lesson line in the spelling its sentence card shows (tunatale-sdhu).

Seen 2026-12-03 on live Cebuano data: the Grade page's Say it rows read the
lesson's plain transcript ("si Mister Gamelo."), while the same line's sentence
card reads Wolff's marks ("Kiní si Místir Gamélo."). A sentence card keeps both
(``SentenceCard.text`` as shown, ``.spoken`` as the lesson said it), so the plan
maps each of the lesson's lines a card spells to that card's text, and the page
draws the line from it.
"""

from __future__ import annotations

import json

from app.models.syntactic_unit import SyntacticUnit
from app.srs.sentence_card import SentenceCard
from tests.test_api_grade_page import _install, _lesson, _plan
from tests.test_api_grade_page import _stub_lemmatizer as _stub_lemmatizer  # noqa: F401

_PLAIN = "Kini si Mister Gamelo."
_MARKED = "Kiní si Místir Gamélo."


def _sentence_row(db, text: str, spoken: str, *, lesson_id: str = "wolff-01b", line: int = 10, blank=None) -> None:
    card = SentenceCard(
        lesson_id=lesson_id,
        line_index=line,
        speaker="Ínting",
        text=text,
        spoken=spoken,
        english="This is Mr. Gamelo.",
        glosses=(),
        blank=blank,
    )
    db.add_collocation(card.unit(), language_code="no")


async def test_a_line_a_sentence_card_spells_is_mapped_to_the_cards_text(srs_db):
    db = _install(srs_db, _lesson(_PLAIN))
    _sentence_row(db, _MARKED, _PLAIN)
    _sentence_row(db, _MARKED, _PLAIN, blank=(0, 4))  # the line's blank: same text, one spelling
    assert (await _plan())["line_spellings"] == {_PLAIN: _MARKED}


async def test_a_line_no_card_spells_is_left_out(srs_db):
    _install(srs_db, _lesson(_PLAIN))
    assert (await _plan())["line_spellings"] == {}


async def test_a_card_for_another_lessons_line_is_left_out(srs_db):
    db = _install(srs_db, _lesson(_PLAIN))
    _sentence_row(db, "Kumústa ka Místir Gamélo?", "Kumusta ka Mister Gamelo?", line=11)
    assert (await _plan())["line_spellings"] == {}


async def test_a_line_two_cards_spell_differently_is_left_out(srs_db):
    """Two spellings: neither is the card's, so the page keeps the lesson's."""
    db = _install(srs_db, _lesson(_PLAIN))
    _sentence_row(db, _MARKED, _PLAIN)
    _sentence_row(db, "Kiní si Místir Gamelo.", _PLAIN, lesson_id="other-set", line=3)
    assert (await _plan())["line_spellings"] == {}


async def test_a_row_that_is_not_a_whole_card_is_passed_over(srs_db):
    """A bad row never breaks the page (``SentenceCard.from_json``): it spells nothing."""
    db = _install(srs_db, _lesson(_PLAIN))
    db.add_collocation(
        SyntacticUnit(
            text=_MARKED,
            translation="",
            word_count=4,
            difficulty=1,
            source="user",
            disambig_key="sent:broken:1",
            card_type="cloze",
            card_data=json.dumps({"spoken": _PLAIN, "text": _MARKED}),
        ),
        language_code="no",
    )
    assert (await _plan())["line_spellings"] == {}
