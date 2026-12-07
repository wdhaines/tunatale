"""A drill card's back translates the prompt too, not only the answer (tunatale-h0q3.79).

Owner, 2026-11-30, on the live mo-/mi- card: "The back of the card should have a
translation for the prompt." Owner, 2026-12-06: the sentence before AND a short
gloss of the cue ("+ ganiha" -> "earlier today").

What carries it: a drill's ``model_english`` (the model sentence, step 1 of a
substitution drill), each step's ``cue_english`` (the cue's gloss, a
transformation's sentence to change, a question's English), and the previous
step's ``english`` (already authored). The view hands them out as
``before_english``, ``before_cue_english`` and ``cue_english``; the note's English
field shows them under the answer's English as Cebuano | English rows in
``.tt-glosses`` (no notetype change); the Grade payload carries them too.

English never reaches a FRONT field. A drill with none of it serialises and
renders byte for byte as before.

Invented Norwegian drills: the course text never enters the public repo.
"""

from __future__ import annotations

import json

from app.cards.sentence_notetype import FIELD_NAMES
from app.srs.drill_card import DrillCard, DrillStep, drill_cards
from app.srs.sentence_note import drill_note_fields

SUBSTITUTION = {
    "kind": "substitution",
    "model": "Han er her.",
    "model_english": "He is here.",
    "steps": [
        {"cue": "hun", "answer": "Hun er her.", "english": "She is here.", "cue_english": "she"},
        {"cue": "der", "answer": "Hun er der.", "english": "She is there.", "cue_english": "there"},
    ],
}
TRANSFORMATION = {
    "kind": "transformation",
    "steps": [
        {"cue": "Han er der.", "answer": "Hvor er han?", "english": "Where is he?", "cue_english": "He is there."},
        {"cue": "Hun er her.", "answer": "Hvor er hun?", "english": "Where is she?", "cue_english": "She is here."},
    ],
}
QUESTION_ANSWER = {
    "kind": "question_answer",
    "steps": [
        {"cue": "Hvor er han?", "answer": "Han er her.", "english": "He is here.", "cue_english": "Where is he?"}
    ],
}
#: The same substitution drill as authored before h0q3.79: no prompt English anywhere.
BARE = {
    "kind": "substitution",
    "model": "Han er her.",
    "steps": [{"cue": "hun", "answer": "Hun er her.", "english": "She is here."}],
}


def _card(drill: dict) -> DrillCard:
    return drill_cards("test-01", 1, drill)[0]


def _fields(view) -> dict[str, str]:
    return dict(zip(FIELD_NAMES, drill_note_fields(view, media={}, source="x"), strict=True))


class TestView:
    def test_step_one_of_a_substitution_drill_translates_the_model_and_glosses_the_cue(self):
        view = _card(SUBSTITUTION).view(0)
        assert (view.before, view.before_english, view.cue, view.cue_english) == (
            "Han er her.",
            "He is here.",
            "hun",
            "she",
        )
        assert view.before_cue_english is None

    def test_a_later_step_translates_the_previous_answer(self):
        view = _card(SUBSTITUTION).view(1)
        assert (view.before, view.before_english, view.cue_english) == ("Hun er her.", "She is here.", "there")

    def test_a_transformation_translates_its_worked_pair_and_the_sentence_to_change(self):
        view = _card(TRANSFORMATION).view(0)
        # step 0's worked pair is the last pair
        assert (view.before_cue, view.before_cue_english) == ("Hun er her.", "She is here.")
        assert (view.before, view.before_english) == ("Hvor er hun?", "Where is she?")
        assert (view.cue, view.cue_english) == ("Han er der.", "He is there.")

    def test_a_question_step_translates_its_question(self):
        view = drill_cards("test-01", 1, QUESTION_ANSWER)[0].view(0)
        assert (view.before, view.before_english, view.cue_english) == (None, None, "Where is he?")

    def test_a_drill_authored_without_it_has_none(self):
        view = _card(BARE).view(0)
        assert (view.before_english, view.cue_english) == ("", "")


class TestStored:
    def test_it_round_trips_through_card_data(self):
        card = _card(SUBSTITUTION)
        assert DrillCard.from_json(card.to_json()) == card
        assert card.model_english == "He is here."
        assert card.steps[0] == DrillStep("hun", "Hun er her.", "She is here.", cue_english="she")

    def test_a_drill_without_it_serialises_as_before(self):
        """No new key in a stored row that has none of it: the live rows stay byte for byte."""
        raw = json.loads(_card(BARE).to_json())["drill"]
        assert "model_english" not in raw
        assert "cue_english" not in raw["steps"][0]


class TestNoteBack:
    def test_the_back_shows_the_sentence_before_and_the_cue_gloss_under_the_answers_english(self):
        english = _fields(_card(SUBSTITUTION).view(0))["English"]
        assert english == (
            "She is here."
            '<div class="tt-glosses">'
            '<div class="tt-w">Han er her.</div><div class="tt-g">He is here.</div>'
            '<div class="tt-w">+ hun</div><div class="tt-g">she</div>'
            "</div>"
        )

    def test_a_transformation_back_shows_the_worked_pair_then_the_sentence_to_change(self):
        english = _fields(_card(TRANSFORMATION).view(1))["English"]
        assert english == (
            "Where is she?"
            '<div class="tt-glosses">'
            '<div class="tt-w">Han er der.</div><div class="tt-g">He is there.</div>'
            '<div class="tt-w">Hvor er han?</div><div class="tt-g">Where is he?</div>'
            '<div class="tt-w">Hun er her.</div><div class="tt-g">She is here.</div>'
            "</div>"
        )

    def test_a_part_with_no_english_has_no_row(self):
        drill = {**SUBSTITUTION, "model_english": ""}
        english = _fields(_card(drill).view(0))["English"]
        assert "Han er her." not in english
        assert '<div class="tt-w">+ hun</div><div class="tt-g">she</div>' in english

    def test_text_is_escaped(self):
        drill = {**SUBSTITUTION, "model_english": "He's <here>."}
        assert "He's &lt;here&gt;." in _fields(_card(drill).view(0))["English"]

    def test_no_english_reaches_a_front_field(self):
        fields = _fields(_card(SUBSTITUTION).view(0))
        front = fields["Text"] + fields["Cue"] + fields["CueSpeaker"] + fields["Speaker"]
        for english in ("He is here.", "she", "She is here."):
            assert english not in front

    def test_a_drill_without_it_renders_as_before(self):
        assert _fields(_card(BARE).view(0))["English"] == "She is here."
