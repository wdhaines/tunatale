"""A generated line's speaker is a letter, never the TTS voice role (tunatale-h0q3.75).

Owner decisions: 2026-11-21 (option 4, a plain label per voice) and 2026-12-14 (letters
A / B / C; a narrator line shows no label).

A line no card list names takes its speaker from the scene line, which in a generated
story is the voice role (``female-1``, ``male-1``). The card shows a letter instead: each
voice of the lesson lettered in the order it first speaks, across all scenes, roles
compared lowercased (review N1). Narration is not a character and gets ``""``; the
notetype hides an empty ``tt-who`` and the back's cue fold falls back to "What the cue
means". The voice that SAYS the line is unchanged: ``ListLine.role`` keeps the role.
"""

from __future__ import annotations

from dataclasses import replace

from app.cards.sentence_notetype import AFMT
from app.models.lesson import Lesson
from app.srs import sentence_mining as mining
from app.srs.database import SRSDatabase
from app.srs.lesson_card_mint import update_unlisted_lines
from app.srs.sentence_card import sentence_card
from app.srs.sentence_lines import line_card, list_lines, sentence_lines

LANG = "no"
CID = "dag-1-ab12cd34"


def _story() -> dict:
    return {
        "title": "Hei",
        "scenes": [
            {
                "label": "On the street",
                "lines": [
                    {"speaker": "narration", "text": "Det er morgen.", "translation": "It is morning."},
                    {"speaker": "male-2", "text": "Hei!", "translation": "Hi!"},
                    {"speaker": "female-1", "text": "Hei, Per!", "translation": "Hi, Per!"},
                    {"speaker": "male-2", "text": "Hvordan går det?", "translation": "How are you?"},
                ],
            },
            {
                "label": "Later",
                "lines": [
                    {"speaker": "Male-1", "text": "Vi ses!", "translation": "See you!"},
                    {"speaker": "female-1", "text": "Ha det!", "translation": "Bye!"},
                    {"speaker": "MALE-2", "text": "Ha det bra!", "translation": "Goodbye!"},
                ],
            },
        ],
    }


def _lesson(story: dict | None = None) -> Lesson:
    return Lesson(title="Dag 1", language_code=LANG, generation_metadata={"story": story or _story()})


class TestLetters:
    def test_each_voice_is_lettered_in_the_order_it_first_speaks(self):
        lesson = _lesson()
        assert [line_card(lesson, pos, CID).speaker for pos in range(1, 8)] == ["", "A", "B", "A", "C", "B", "A"]

    def test_the_cue_carries_the_letter_of_the_line_before(self):
        lesson = _lesson()
        assert line_card(lesson, 3, CID).cue.speaker == "A"
        assert line_card(lesson, 6, CID).cue.speaker == "C"

    def test_a_narrator_cue_has_no_label(self):
        assert line_card(_lesson(), 2, CID).cue.speaker == ""

    def test_the_read_model_shows_the_letter(self):
        lines = sentence_lines(SRSDatabase(":memory:"), _lesson(), CID)
        assert [line.speaker for line in lines] == ["", "A", "B", "A", "C", "B", "A"]

    def test_the_voice_that_says_the_line_is_still_its_role(self):
        listed = list_lines(_lesson(), CID)
        assert (listed[(3, 0)].role, listed[(3, 0)].cue_role) == ("female-1", "male-2")
        assert (listed[(1, 0)].role, listed[(1, 0)].cue_role) == ("narration", "")

    def test_control_a_list_named_line_keeps_the_lists_name(self):
        """The list names a speaker (a person); only lines the list does not name are lettered."""
        from tests.test_lesson_card_list import _story as listed_story

        story = listed_story()
        lesson = _lesson(story)
        named = [line_card(lesson, pos, CID).speaker for pos in range(1, 4)]
        assert "female-1" not in named and "male-1" not in named
        assert any(s not in ("", "A", "B", "C") for s in named)


class TestExistingRowsAreRelabelled:
    def test_a_mined_row_holding_the_role_is_relabelled_by_the_unlisted_update(self):
        db = SRSDatabase(":memory:")
        lesson = _lesson()
        key = f"sent:{CID}:3"
        plan = mining.plan_line_edits(db, lesson, CID, [{"line_key": key, "on": [[0, 3]], "off": []}])
        mining.apply_rows(db, LANG, lesson, plan, {(key, (0, 3)): "hi"}, studied=True)
        ((_g, item, row_id),) = db.list_sibling_rows(f"sent:{CID}:3")
        # A row minted before this change: the role where the letter goes.
        old = sentence_card(item.syntactic_unit)
        stale = replace(old, speaker="female-1", cue=replace(old.cue, speaker="male-2"))
        with db._get_conn() as conn:
            conn.execute("UPDATE collocations SET card_data = ? WHERE id = ?", (stale.to_json(), row_id))
            conn.commit()

        assert update_unlisted_lines(db, lesson, CID) == set()

        ((_g, item, _r),) = db.list_sibling_rows(f"sent:{CID}:3")
        card = sentence_card(item.syntactic_unit)
        assert (card.speaker, card.cue.speaker, card.blank) == ("B", "A", old.blank)


class TestTemplate:
    def test_the_cue_fold_names_the_speaker_only_when_there_is_one(self):
        assert "{{#CueSpeaker}}What {{CueSpeaker}} said{{/CueSpeaker}}" in AFMT
        assert "{{^CueSpeaker}}What the cue means{{/CueSpeaker}}" in AFMT


class TestLegacyClozeText:
    """A sentence row on the built-in Cloze notetype (``SentenceCard.note_text``): no empty label either."""

    def test_a_narrator_line_and_cue_carry_no_label(self):
        card = line_card(_lesson(), 2, CID)  # "A", cued by the narrator
        text = replace(card, speaker="").note_text()
        assert '<span class="tt-who">' not in text
        assert text.endswith('<div class="tt-say">{{c1::Hei!}}</div>')

    def test_control_a_lettered_speaker_keeps_its_label(self):
        text = line_card(_lesson(), 3, CID).note_text()
        assert '<div class="tt-cue"><span class="tt-who">A</span> Hei!</div>' in text
        assert '<span class="tt-who">B:</span>' in text
