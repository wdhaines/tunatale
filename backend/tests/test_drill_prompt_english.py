"""A drill card's back translates the prompt too, not only the answer (tunatale-h0q3.79).

Owner, 2026-11-30, on the live mo-/mi- card: "The back of the card should have a
translation for the prompt." Owner, 2026-12-06: the sentence before AND a short
gloss of the cue ("+ ganiha" -> "earlier today").

What carries it: a drill's ``model_english`` (the model sentence, step 1 of a
substitution drill), each step's ``cue_english`` (the cue's gloss, a
transformation's sentence to change, a question's English), and the previous
step's ``english`` (already authored). The view hands them out as
``before_english``, ``before_cue_english`` and ``cue_english``; the note's Cue
puts each under its part (``.tt-pe``, layout A, tunatale-h0q3.105), as its Text
puts the answer's under the answer, shown on the
back and hidden on the front by the notetype's CSS; the Grade payload carries
them too.

No English is visible on a front. A drill with none of it serialises as before.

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
    """Layout A (owner's pick, tunatale-h0q3.105): each part's English sits under that part,
    inside its bubble, the answer's in the answer's bubble; no table. Each piece once."""

    def test_each_part_carries_its_english_under_it_in_the_cue(self):
        cue = _fields(_card(SUBSTITUTION).view(0))["Cue"]
        assert cue == (
            '<div class="tt-part"><div><div>Han er her.</div><div class="tt-pe">He is here.</div></div></div>'
            '<div class="tt-part tt-sub"><div><div>+ hun</div><div class="tt-pe">she</div></div></div>'
        )

    def test_the_answers_english_is_under_the_answer_in_its_bubble(self):
        """Owner, 2026-12-22: "Why is the English in one bubble and out of the other?"."""
        fields = _fields(_card(SUBSTITUTION).view(0))
        assert fields["Text"] == '{{c1::Hun er her.}}<div class="tt-pe">She is here.</div>'
        assert fields["English"] == ""

    def test_an_answers_english_is_escaped(self):
        drill = {**BARE, "steps": [{"cue": "hun", "answer": "Hun er her.", "english": "She's <here>."}]}
        assert _fields(_card(drill).view(0))["Text"].endswith('<div class="tt-pe">She\'s &lt;here&gt;.</div>')

    def test_each_piece_is_on_the_back_once(self):
        fields = _fields(_card(SUBSTITUTION).view(0))
        back = "".join(fields[name] for name in FIELD_NAMES if name != "Source")
        for piece in ("Han er her.", "He is here.", "+ hun", ">she<", "She is here."):
            assert back.count(piece) == 1, piece

    def test_a_transformation_gives_each_sentence_of_its_worked_pair_a_row(self):
        """Owner, 2026-12-25 (tunatale-fcoz): one row, one play button and one English per sentence."""
        cue = _fields(_card(TRANSFORMATION).view(1))["Cue"]
        assert cue == (
            '<div class="tt-part"><div><div>Han er der.</div><div class="tt-pe">He is there.</div></div></div>'
            '<div class="tt-part"><div><div>→ Hvor er han?</div><div class="tt-pe">Where is he?</div></div></div>'
            '<div class="tt-part tt-sub"><div><div>Hun er her. → ?</div>'
            '<div class="tt-pe">She is here.</div></div></div>'
        )

    def test_a_question_glosses_its_question(self):
        cue = _fields(_card(QUESTION_ANSWER).view(0))["Cue"]
        assert (
            cue == '<div class="tt-part"><div><div>Hvor er han?</div><div class="tt-pe">Where is he?</div></div></div>'
        )

    def test_a_part_with_no_english_has_none_under_it(self):
        drill = {**SUBSTITUTION, "model_english": ""}
        cue = _fields(_card(drill).view(0))["Cue"]
        assert '<div class="tt-part"><div><div>Han er her.</div></div></div>' in cue
        assert '<div class="tt-pe">she</div>' in cue

    def test_text_is_escaped(self):
        drill = {**SUBSTITUTION, "model_english": "He's <here>."}
        assert "He's &lt;here&gt;." in _fields(_card(drill).view(0))["Cue"]

    def test_english_in_a_front_field_is_only_ever_the_hidden_part_gloss(self):
        """Card fronts never show English: the only English a front field holds is
        a part's or the answer's ``.tt-pe``, which the notetype's CSS hides on the front."""
        import re

        from app.cards.sentence_notetype import CSS

        fields = _fields(_card(SUBSTITUTION).view(0))
        front = fields["Text"] + fields["Cue"] + fields["CueSpeaker"] + fields["Speaker"]
        visible = re.sub(r'<div class="tt-pe">.*?</div>', "", front)
        for english in ("He is here.", ">she<", "She is here."):
            assert english not in visible
        assert ".tt-front .tt-pe { display: none; }" in CSS

    def test_a_drill_without_it_has_no_part_english(self):
        fields = _fields(_card(BARE).view(0))
        assert fields["Text"].count("tt-pe") == 1  # the answer's own
        assert "tt-pe" not in fields["Cue"]
