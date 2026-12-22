"""A course exercise as a rotating card (tunatale-h0q3.45): the ``choice`` kind, authored in ``story["exercises"]``.

Design and oracle: ``.beads-tasks/briefs/design-h0q3.45-exercise-cards-2026-12.md``
§ S1, § S4 and § Oracle (rows U1-U6, V1, M1-M3, L1, G1, A1-A2, C1 here).

An exercise is a list of its own, never ``drills``: the drills are voiced into
the lesson, counted and drawn on the Drill tab, and an exercise reaches none of
them. A card-list item ``{"kind": "exercise", "exercise": n, "role": r}`` names
one by its 1-based place and mints one rotating card keyed
``sent:<set>:ex-<n>``. A ``choice`` step's ``answer`` marks what the card
hides with ``[brackets]``; nothing is derived from the cue.

Invented sentences only: the course text never enters the public repo.
"""

from __future__ import annotations

import base64
import copy
import json

import httpx
import pytest
import respx
from httpx import ASGITransport, AsyncClient

from app.audio.exercise_card_audio import exercise_lesson, price_exercises, synthesize_exercises
from app.generation.pattern_gate import _sentence_cards_saying
from app.generation.story import StoryGenerationError, build_lesson_from_story
from app.languages import get_language
from app.models.lesson import Lesson, SectionType, lesson_outline, lesson_story
from app.models.srs_item import Direction
from app.srs.database import SRSDatabase
from app.srs.drill_card import DrillCard, drill_card, drill_cards, is_drill_key
from app.srs.function_words import cloze_answers
from app.srs.lesson_card_mint import attach_lesson_card_audio, lesson_card_rows, mint_lesson_cards
from app.srs.lesson_cards import lesson_cards
from app.storage.lesson_io import validate_story
from tests._helpers.api_app_state import _clean_app_state  # noqa: F401
from tests.test_drill_card import DRILLS
from tests.test_gemini_tts import SYNTHESIS_URL, _svc

PROD = Direction.PRODUCTION

CHOICE = {
    "kind": "choice",
    "title": "Test 1 · exercise IV",
    "grammar": "1 A 2",
    "choices": ["her", "der", "hjemme"],
    "picture": "test_p21.png",
    "steps": [
        {
            "item": 1,
            "answer": "[Han] er [her] nå.",
            "answer_written": "[Hán] er [hér] nå.",
            "also": "der",
            "who": "C → A",
            "english": "He is here now.",
        },
        {"item": 2, "answer": "Hun er [der].", "english": "She is there."},
        {"item": 3, "cue": "Er han hjemme?", "answer": "[Nei.]", "english": "No."},
    ],
}
#: Wolff's 2-VI is a transformation exercise: an exercise of an existing kind.
TRANSFORM = {
    "kind": "transformation",
    "title": "Test 1 · exercise VI",
    "instruction": "Ask where.",
    "steps": [
        {"cue": "Han er der.", "answer": "Hvor er han?"},
        {"cue": "Hun er her.", "answer": "Hvor er hun?"},
    ],
}
EXERCISES = [CHOICE, TRANSFORM]


def _story(*, drills: bool = True) -> dict:
    """A practice lesson with two drills and two exercises, all four in its card list."""
    items = [
        {"kind": "drill", "drill": 1, "role": "male-1"},
        {"kind": "drill", "drill": 2, "role": "female-1"},
        {"kind": "exercise", "exercise": 1, "role": "female-1"},
        {"kind": "exercise", "exercise": 2, "role": "male-1"},
    ]
    story = {
        "title": "Practice",
        "drills": copy.deepcopy(DRILLS[:2]),
        "exercises": copy.deepcopy(EXERCISES),
        "cards": {"set": "test-01", "items": items},
    }
    if not drills:
        del story["drills"]
        story["cards"]["items"] = items[2:]
    return story


def _choice(steps: list[dict] | None = None, **fields) -> DrillCard:
    exercise = {**copy.deepcopy(CHOICE), **fields}
    if steps is not None:
        exercise["steps"] = steps
    (card,) = drill_cards("test-01", 1, exercise, exercise=True)
    return card


def _keys(db: SRSDatabase) -> list[str]:
    with db._get_conn() as conn:
        return [r["disambig_key"] for r in conn.execute("SELECT disambig_key FROM collocations ORDER BY id")]


# --------------------------------------------------------------------------
# U1: every stored drill row serialises byte for byte as before
# --------------------------------------------------------------------------

#: Measured from ``drill_card.py`` at 8ff9ab6a, before the exercise fields existed (the control).
STORED = [
    '{"drill": {"card_set": "test-01", "drill": 1, "kind": "substitution", "model": "Han er her.", "steps": [{"cue": "hun", "answer": "Hun er her.", "english": ""}, {"cue": "de", "answer": "De er her.", "english": ""}, {"cue": "der", "answer": "De er der.", "english": ""}, {"cue": "vi", "answer": "Vi er der.", "english": "We are there."}], "step": null}}',
    '{"drill": {"card_set": "test-01", "drill": 1, "kind": "transformation", "model": "", "steps": [{"cue": "Han er der.", "answer": "Hvor er han?", "english": ""}, {"cue": "Hun er her.", "answer": "Hvor er hun?", "english": ""}, {"cue": "De er hjemme.", "answer": "Hvor er de?", "english": ""}, {"cue": "Vi er ute.", "answer": "Hvor er vi?", "english": ""}], "step": null}}',
    '{"drill": {"card_set": "test-01", "drill": 1, "kind": "true_false", "model": "", "steps": [{"cue": "Oslo er i Norge.", "answer": "Ja.", "english": ""}, {"cue": "Bergen er i Sverige.", "answer": "Nei.", "english": ""}], "step": null}}',
    '{"drill": {"card_set": "test-01", "drill": 1, "kind": "question_answer", "model": "", "steps": [{"cue": "Hvor er han?", "answer": "Han er her.", "english": ""}, {"cue": "Hvor er hun?", "answer": "Hun er der.", "english": ""}, {"cue": "Hvem er det?", "answer": "Det er Per.", "english": ""}], "step": 0}}',
    '{"drill": {"card_set": "test-01", "drill": 1, "kind": "question_answer", "model": "", "steps": [{"cue": "Hvor er han?", "answer": "Han er her.", "english": ""}, {"cue": "Hvor er hun?", "answer": "Hun er der.", "english": ""}, {"cue": "Hvem er det?", "answer": "Det er Per.", "english": ""}], "step": 1}}',
    '{"drill": {"card_set": "test-01", "drill": 1, "kind": "question_answer", "model": "", "steps": [{"cue": "Hvor er han?", "answer": "Han er her.", "english": ""}, {"cue": "Hvor er hun?", "answer": "Hun er der.", "english": ""}, {"cue": "Hvem er det?", "answer": "Det er Per.", "english": ""}], "step": 2}}',
    '{"drill": {"card_set": "test-01", "drill": 1, "kind": "substitution", "model": "Han er her.", "steps": [{"cue": "hun", "answer": "Hun er her.", "english": "She is here.", "cue_written": "húñ", "answer_written": "Hun er hér."}], "step": null, "model_written": "Han er hér."}}',
]
WRITTEN = {
    "kind": "substitution",
    "model": "Han er her.",
    "model_written": "Han er hér.",
    "steps": [
        {
            "cue": "hun",
            "answer": "Hun er her.",
            "cue_written": "húñ",
            "answer_written": "Hun er hér.",
            "english": "She is here.",
        }
    ],
}


class TestStoredRowsHold:
    def test_u1_every_drill_fixture_serialises_as_before(self):
        made = [card.to_json() for drill in [*DRILLS, WRITTEN] for card in drill_cards("test-01", 1, drill)]
        assert made == STORED

    def test_u1_a_stored_row_reads_back_and_reserialises_unchanged(self):
        assert [DrillCard.from_json(raw).to_json() for raw in STORED] == STORED

    def test_an_exercise_round_trips_with_its_fields(self):
        card = _choice()
        again = DrillCard.from_json(card.to_json())
        assert again == card
        assert json.loads(card.to_json())["drill"]["choices"] == ["her", "der", "hjemme"]


# --------------------------------------------------------------------------
# U2-U4: what a step shows and says
# --------------------------------------------------------------------------


def _parts(view) -> list[tuple[str, bool]]:
    return [(p.text, p.hidden) for p in view.parts]


class TestStepView:
    def test_u2_brackets_split_the_answer_into_hidden_and_shown_parts(self):
        card = _choice([{"answer": "[A] b [C] d."}])
        view = card.view(0)
        assert _parts(view) == [("A", True), (" b ", False), ("C", True), (" d.", False)]
        assert view.answer == "A b C d."
        assert dict(card.media_kinds())["drill_answer_0"] == "A b C d."

    def test_u3_a_bracket_may_end_inside_a_word(self):
        view = _choice([{"answer": "[Kádto]ng balay."}]).view(0)
        assert _parts(view) == [("Kádto", True), ("ng balay.", False)]
        assert view.answer == "Kádtong balay."

    def test_the_view_shows_the_written_spelling_and_the_clip_says_the_plain_one(self):
        card = _choice()
        view = card.view(0)
        assert _parts(view) == [("Hán", True), (" er ", False), ("hér", True), (" nå.", False)]
        assert view.answer == "Hán er hér nå."
        assert dict(card.media_kinds())["drill_answer_0"] == "Han er her nå."

    def test_the_view_carries_the_choices_also_who_where_and_picture(self):
        view = _choice().view(0)
        assert view.choices == ("her", "der", "hjemme")
        assert (view.also, view.who, view.picture) == ("der", "C → A", "test_p21.png")
        assert view.where == "Test 1 · exercise IV, item 1 · grammar 1 A 2"
        assert view.english == "He is here now."

    def test_where_without_an_item_or_grammar_is_the_title(self):
        view = _choice([{"answer": "[Ja.]"}], grammar="").view(0)
        assert view.where == "Test 1 · exercise IV"

    def test_u4_a_question_step_lists_its_cue_clip_a_fill_in_lists_none(self):
        card = _choice()
        kinds = card.media_kinds()
        assert [k for k, _ in kinds] == ["drill_answer_0", "drill_answer_1", "drill_cue_2", "drill_answer_2"]
        assert ("drill_cue_2", "Er han hjemme?") in kinds
        question, fill_in = card.view(2), card.view(0)
        assert (question.cue, question.cue_media) == ("Er han hjemme?", "drill_cue_2")
        assert (fill_in.cue, fill_in.cue_media) == ("", None)

    def test_r5_only_a_choice_card_strips_brackets_from_its_clip_text(self):
        """Review R5 (tunatale-h0q3.86): a drill's answer is voiced as written, brackets and all, so the
        clip looked up is the one the lesson voiced and the text the view shows."""
        (card,) = drill_cards("test-01", 1, {**TRANSFORM, "steps": [{"cue": "Han er der.", "answer": "[a] b"}]})
        assert dict(card.media_kinds())["drill_answer_0"] == "[a] b" == card.view(0).answer
        assert dict(_choice([{"answer": "[a] b"}]).media_kinds())["drill_answer_0"] == "a b"  # the control

    def test_a_question_hides_its_whole_answer(self):
        view = _choice().view(2)
        assert _parts(view) == [("Nei.", True)]

    def test_a_drill_view_has_no_exercise_parts(self):
        """The control: an ordinary drill's view carries none of the new fields."""
        (card,) = drill_cards("test-01", 1, DRILLS[0])
        view = card.view(0)
        assert (view.parts, view.choices, view.also, view.who, view.where, view.picture) == ((), (), "", "", "", "")


# --------------------------------------------------------------------------
# U5: the rotation is the drill card's
# --------------------------------------------------------------------------


class TestRotation:
    def test_u5_passed_steps_wrap_round(self):
        assert [_choice().view(p).step for p in range(5)] == [0, 1, 2, 0, 1]

    def test_the_key_is_ex_and_a_drill_key(self):
        card = _choice()
        assert card.key == "sent:test-01:ex-1"
        assert is_drill_key(card.key)
        assert drill_card(card.unit()) == card

    def test_the_key_family_is_whole(self):
        assert not is_drill_key("sent:test-01:ex-0")
        assert not is_drill_key("sent:test-01:ex-1:2")  # an exercise is never one card per step
        assert not is_drill_key("sent:test-01:ex-")
        assert is_drill_key("sent:test-01:drill-4:2")  # the control: the drill family is untouched

    def test_a_transformation_exercise_is_keyed_ex_and_rotates_as_a_drill(self):
        (card,) = drill_cards("test-01", 2, TRANSFORM, exercise=True)
        (twin,) = drill_cards("test-01", 2, TRANSFORM)
        assert card.key == "sent:test-01:ex-2"
        assert card.view(1).before_cue == twin.view(1).before_cue == "Han er der."
        assert card.view(0).where == "Test 1 · exercise VI"


# --------------------------------------------------------------------------
# U6: the row's text and cloze
# --------------------------------------------------------------------------


class TestRow:
    def test_u6_the_cloze_holds_only_the_bracketed_words(self):
        verb = _choice([{"answer": "Siya [mokaon] diri."}]).unit()
        subject = _choice([{"answer": "[Siya] mokaon diri."}]).unit()
        assert verb.text == subject.text == "Siya mokaon diri."
        assert cloze_answers(verb.source_sentence) == ["mokaon"]
        assert cloze_answers(subject.source_sentence) == ["Siya"]
        assert verb.source_sentence == "Siya {{c1::mokaon}} diri."

    def test_every_blank_of_a_step_is_cloze_one(self):
        unit = _choice().unit()
        assert unit.source_sentence == "{{c1::Han}} er {{c1::her}} nå."
        assert unit.text == "Han er her nå."

    def test_a_drill_rows_cloze_is_still_the_whole_text(self):
        """The control: the drill row's cloze is unchanged."""
        (card,) = drill_cards("test-01", 1, DRILLS[0])
        assert card.unit().source_sentence == "{{c1::Han er her.}}"


# --------------------------------------------------------------------------
# V1: validation, by path
# --------------------------------------------------------------------------


def _refused(story: dict, language=None) -> str:
    with pytest.raises(ValueError) as e:
        validate_story(story, language)
    return str(e.value)


def _step(story: dict, **fields) -> dict:
    story["exercises"][0]["steps"][0].update(fields)
    return story


def _answer(story: dict, answer: str) -> dict:
    """Step 1's answer, with no written spelling to disagree with it."""
    step = story["exercises"][0]["steps"][0]
    step.pop("answer_written")
    step["answer"] = answer
    return story


_BLANKS = "exercises[0].steps[0].answer must mark each blank"


def _drill_step(story: dict, **fields) -> dict:
    """Step 1 of the drill-kind exercise (Wolff's 2-VI is a transformation)."""
    story["exercises"][1]["steps"][0].update(fields)
    return story


class TestValidate:
    def test_the_story_is_accepted(self, language_no):
        validate_story(_story(), language_no)

    def test_r4_a_story_of_exercises_alone_is_refused_as_the_builder_refuses_it(self, language_no):
        """Review R4 (tunatale-h0q3.86): it would build a lesson with no section, so it is not a lesson.
        The validator and ``build_lesson_from_story`` agree: neither takes it."""
        story = _story(drills=False)
        assert "exercises alone" in _refused(story)
        with pytest.raises(StoryGenerationError):
            build_lesson_from_story(story, language_no)

    def test_r4_the_control_exercises_beside_one_drill_are_accepted_and_build(self, language_no):
        story = _story()
        story["drills"] = story["drills"][:1]
        story["cards"]["items"] = [i for i in story["cards"]["items"] if i.get("drill") != 2]
        validate_story(story)
        assert build_lesson_from_story(story, language_no).sections

    @pytest.mark.parametrize(
        ("change", "message"),
        [
            (lambda s: _answer(s, "Han er her nå."), _BLANKS),
            (lambda s: _answer(s, "[Han er her nå."), _BLANKS),
            (lambda s: _answer(s, "Han] er [her nå."), _BLANKS),
            (lambda s: _answer(s, "[Han [er]] her."), _BLANKS),
            (lambda s: _answer(s, "[] er her."), _BLANKS),
            # Review R2 (tunatale-h0q3.86): an empty pair forgiven by a later bracket, a blank of spaces.
            (lambda s: _answer(s, "[] er [her]."), _BLANKS),
            (lambda s: _answer(s, "[ ] er her."), _BLANKS),
            (lambda s: _answer(s, "Han er [  ]."), _BLANKS),
            # Nits: the written spelling hides the same parts; the picture is a plain file name.
            (
                lambda s: _step(s, answer_written="Hán [er] hér [nå]."),
                "exercises[0].steps[0].answer_written must hide the same parts as answer",
            ),
            (lambda s: s["exercises"][0].update(picture="a/b.png"), "exercises[0].picture must be a plain file name"),
            (lambda s: s["exercises"][0].update(picture="a b.png"), "exercises[0].picture must be a plain file name"),
            (lambda s: s["exercises"][0].update(picture="a#b.png"), "exercises[0].picture must be a plain file name"),
            (lambda s: s["exercises"][0].update(picture="a?b.png"), "exercises[0].picture must be a plain file name"),
            # Review R3: a drill-kind exercise gets the same text checks as a choice exercise.
            (lambda s: _drill_step(s, answer="Hvor :: er han?"), "exercises[1].steps[0].answer must not hold"),
            (lambda s: _drill_step(s, cue="Han {{er}} der."), "exercises[1].steps[0].cue must not hold"),
            (lambda s: _drill_step(s, english="x }} y"), "exercises[1].steps[0].english must not hold"),
            (lambda s: _drill_step(s, also=5), "exercises[1].steps[0].also must be a non-empty string"),
            (lambda s: _drill_step(s, who=["A"]), "exercises[1].steps[0].who must be a non-empty string"),
            (lambda s: _drill_step(s, item=0), "exercises[1].steps[0].item must be a positive integer"),
            (lambda s: _drill_step(s, item="1"), "exercises[1].steps[0].item must be a positive integer"),
            (lambda s: _drill_step(s, item=True), "exercises[1].steps[0].item must be a positive integer"),
            (lambda s: s["exercises"][1].update(instruction="Ask :: where."), "exercises[1].instruction must not hold"),
            (lambda s: s["exercises"][1].update(title="VI {{x}}"), "exercises[1].title must not hold"),
            (lambda s: s["exercises"][0].update(grammar="1 :: A"), "exercises[0].grammar must not hold"),
            (
                lambda s: _step(s, answer_written="[Hán] er hér nå."),
                "answer_written must have as many [blanks] as answer (2)",
            ),
            (lambda s: _step(s, english="He {{is}} here."), "exercises[0].steps[0].english must not hold"),
            (lambda s: _step(s, also="d::er"), "exercises[0].steps[0].also must not hold"),
            (lambda s: _answer(s, "[Han] er }}[her]."), "exercises[0].steps[0].answer must not hold"),
            (lambda s: _step(s, cue=""), "exercises[0].steps[0].cue must be a non-empty string"),
            (lambda s: _step(s, item=0), "exercises[0].steps[0].item"),
            (lambda s: s["exercises"][0].update(choices=[]), "exercises[0].choices"),
            (lambda s: s["exercises"][0].update(choices=["her", "{{c1::der}}"]), "exercises[0].choices"),
            (lambda s: s["exercises"][0].pop("choices"), "exercises[0].choices"),
            (lambda s: s["exercises"][0].pop("title"), "exercises[0].title"),
            (lambda s: s["exercises"][0].update(picture=3), "exercises[0].picture"),
            (lambda s: s["exercises"][0].update(steps=[]), "exercises[0].steps"),
            (lambda s: s["exercises"][0].update(steps=["x"]), "exercises[0].steps[0] must be an object"),
            (lambda s: s["exercises"].append("x"), "exercises[2] must be an object"),
            (lambda s: s["exercises"][0].update(kind="question_answer"), "exercises[0].kind"),
            (lambda s: s["exercises"][1].pop("instruction"), "exercises[1]"),
            (lambda s: s.update(exercises={}), "exercises must be a list"),
            (
                lambda s: s["cards"]["items"].append({"kind": "exercise", "exercise": 3, "role": "male-1"}),
                "cards.items[4].exercise",
            ),
            (
                lambda s: s["cards"]["items"].append({"kind": "exercise", "exercise": 1, "role": "male-1"}),
                "cards.items[4].exercise",
            ),
            (
                lambda s: s["cards"]["items"].append({"kind": "exercise", "exercise": True, "role": "male-1"}),
                "cards.items[4].exercise",
            ),
            (lambda s: s["cards"]["items"][2].pop("role"), "cards.items[2].role"),
        ],
    )
    def test_v1_each_refusal_names_its_path(self, change, message):
        story = _story()
        change(story)
        assert message in _refused(story)

    def test_v1_the_control_each_valid_twin_is_accepted(self):
        """The fields the refusals break, each set validly: the refusal is the change, not the field."""
        story = _story()
        _step(story, cue="Hvor er han?", cue_written="Hvór er han?", item=4, also="der", who="A → B", english="x")
        story["exercises"][0]["steps"][1]["answer"] = "[Kádto]ng balay."
        story["exercises"][0]["picture"] = "wolff_p21-a.png"
        _drill_step(story, also="der", who="A → B", item=6, english="Where is he?")
        validate_story(story)

    def test_an_unknown_role_is_refused_when_the_language_is_given(self, language_no):
        story = _story()
        story["cards"]["items"][2]["role"] = "nobody"
        assert "cards.items[2].role" in _refused(story, language_no)

    def test_the_kind_message_names_exercise(self):
        story = _story()
        story["cards"]["items"][0]["kind"] = "lesson"
        assert "'exercise'" in _refused(story)


# --------------------------------------------------------------------------
# M1-M3: the mint
# --------------------------------------------------------------------------


EXPECTED_KEYS = ["sent:test-01:drill-1", "sent:test-01:drill-2", "sent:test-01:ex-1", "sent:test-01:ex-2"]


class TestMint:
    def test_m1_drills_and_exercises_mint_in_list_order_and_once(self):
        db = SRSDatabase(":memory:")
        minted = mint_lesson_cards(db, "no", _story())
        assert [card.unit.disambig_key for _, card in minted] == EXPECTED_KEYS
        assert _keys(db) == EXPECTED_KEYS
        assert mint_lesson_cards(db, "no", _story()) == []

    def test_m1_the_exercise_row_is_a_production_cloze_of_the_first_step(self):
        db = SRSDatabase(":memory:")
        mint_lesson_cards(db, "no", _story())
        (_, item, _), *_ = db.list_sibling_rows("sent:test-01:ex-1")
        unit = item.syntactic_unit
        assert (unit.card_type, unit.text, unit.source_sentence) == (
            "cloze",
            "Han er her nå.",
            "{{c1::Han}} er {{c1::her}} nå.",
        )

    def test_m1_without_the_storys_exercises_an_exercise_item_is_an_error(self):
        story = _story()
        del story["exercises"]
        with pytest.raises(IndexError):
            lesson_cards(story)

    def test_m2_the_rows_to_voice_carry_the_exercises(self):
        db = SRSDatabase(":memory:")
        mint_lesson_cards(db, "no", _story())
        assert [card.unit.disambig_key for _, card in lesson_card_rows(db, _story())] == EXPECTED_KEYS

    def test_m3_a_corrected_exercise_keeps_its_row_and_guid_and_drops_stale_takes(self, tmp_path):
        db = SRSDatabase(":memory:")
        minted = dict((card.unit.disambig_key, cid) for cid, card in mint_lesson_cards(db, "no", _story()))
        cid = minted["sent:test-01:ex-1"]
        guid_before = db.get_collocation_by_id(cid)[1].guid
        for kind in ("drill_answer_0", "drill_answer_1"):
            db.add_media(
                collocation_id=cid,
                kind=kind,
                filename=f"{kind}.mp3",
                path=f"media/{kind}.mp3",
                anki_filename=f"{kind}.mp3",
                sha256="0" * 64,
                size_bytes=1,
            )
        story = _story()
        story["exercises"][0]["steps"][0]["answer"] = "[Han] er [der] nå."
        story["exercises"][0]["steps"][0]["answer_written"] = "[Hán] er [dér] nå."

        assert mint_lesson_cards(db, "no", story) == []

        (_, item, row) = db.list_sibling_rows("sent:test-01:ex-1")[0]
        assert (row, item.guid) == (cid, guid_before)
        assert item.syntactic_unit.text == "Han er der nå."
        assert drill_card(item.syntactic_unit).view(0).answer == "Hán er dér nå."
        assert not db.has_media_row(cid, "drill_answer_0")  # step 1 changed: its take is stale
        assert db.has_media_row(cid, "drill_answer_1")  # step 2 did not


# --------------------------------------------------------------------------
# L1: the lesson is the same with or without its exercises
# --------------------------------------------------------------------------


def _lesson_story_with_scene(exercises: bool) -> dict:
    story = {
        "title": "Practice",
        "key_phrases": [{"phrase": "Hei.", "translation": "Hi."}],
        "scenes": [{"label": "A", "lines": [{"speaker": "female-1", "text": "Hei!", "translation": "Hi!"}]}],
        "drills": copy.deepcopy(DRILLS[:2]),
    }
    if exercises:
        story["exercises"] = copy.deepcopy(EXERCISES)
    return story


class TestLessonUntouched:
    def test_l1_sections_and_outline_equal_the_same_lesson_without_exercises(self, language_no):
        with_ex = build_lesson_from_story(_lesson_story_with_scene(True), language_no)
        without = build_lesson_from_story(_lesson_story_with_scene(False), language_no)
        assert with_ex.sections == without.sections
        assert lesson_outline(with_ex) == lesson_outline(without)
        assert lesson_story(with_ex)["exercises"] == EXERCISES  # an export carries them back out
        said = {p.text for section in with_ex.sections for p in section.phrases}
        assert "Hun er her." in said  # the control: a drill's answer is in the lesson
        assert not said & {"Nei.", "Er han hjemme?", "Han er her nå."}  # an exercise's text is in none of it


# --------------------------------------------------------------------------
# G1: the pattern gate reads only the bracketed words
# --------------------------------------------------------------------------


class TestPatternGate:
    @pytest.fixture(autouse=True)
    def _gate(self, monkeypatch):
        from tests._helpers.pattern_gate import install_gate_lemmatizer

        install_gate_lemmatizer(monkeypatch)

    @staticmethod
    def _said(answer: str) -> set[int]:
        db = SRSDatabase(":memory:")
        story = _story(drills=False)
        story["exercises"][0]["steps"] = [{"answer": answer}]
        [(cid, _), _] = mint_lesson_cards(db, "ceb", story)
        return {feature for feature, ids in _sentence_cards_saying("ceb", db).items() if cid in ids}

    def test_g1_a_blank_on_the_subject_credits_no_verb_pattern(self):
        assert self._said("[Siya] molakaw ugma.") == set()

    def test_g1_the_control_a_blank_on_the_verb_counts(self):
        assert self._said("Siya [molakaw] ugma.") != set()


# --------------------------------------------------------------------------
# A1-A2: the review and Grade payloads
# --------------------------------------------------------------------------


def _client() -> AsyncClient:
    from app.main import app

    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


def _install(story: dict) -> SRSDatabase:
    from app.main import app
    from app.models.lesson import Section
    from app.storage.store import ContentStore

    lesson = Lesson(
        title="Practice",
        language_code="no",
        sections=[Section(SectionType.NATURAL_SPEED, [])],
        key_phrases=[],
        generation_metadata={"story": story},
    )
    db = SRSDatabase(":memory:")
    store = ContentStore(":memory:")
    store.save_lesson("lesson-1", "curriculum-1", 1, lesson)
    app.state.srs_db = db
    app.state.content_store = store
    return db


async def _queue_drill(c: AsyncClient, cid: int) -> dict:
    queue = (await c.get("/api/srs/review-queue")).json()["queue"]
    return next(q for q in queue if q["id"] == cid)["drill"]


async def _listed_drill(c: AsyncClient, cid: int) -> dict:
    items = (await c.get("/api/srs/items", params={"limit": 200})).json()["items"]
    return next(i for i in items if i["id"] == cid)["drill"]


class TestReviewPayload:
    async def test_a1_the_payload_carries_the_step_parts_and_its_fields(self):
        db = _install(_story())
        cid = dict((c.unit.disambig_key, i) for i, c in mint_lesson_cards(db, "no", _story()))["sent:test-01:ex-1"]
        async with _client() as c:
            drill = await _queue_drill(c, cid)
        assert (drill["kind"], drill["step"], drill["of"]) == ("choice", 1, 3)
        assert drill["parts"] == [
            {"text": "Hán", "hidden": True},
            {"text": " er ", "hidden": False},
            {"text": "hér", "hidden": True},
            {"text": " nå.", "hidden": False},
        ]
        assert drill["choices"] == ["her", "der", "hjemme"]
        assert (drill["also"], drill["who"]) == ("der", "C → A")
        assert drill["where"] == "Test 1 · exercise IV, item 1 · grammar 1 A 2"
        assert drill["picture_url"] == "/api/srs/media/test_p21.png"
        assert (drill["cue"], drill["answer"]) == ("", "Hán er hér nå.")

    async def test_a1_a_drill_payload_carries_empty_exercise_fields(self):
        """The control: a drill's payload gains the fields empty, and nothing else moves."""
        db = _install(_story())
        cid = dict((c.unit.disambig_key, i) for i, c in mint_lesson_cards(db, "no", _story()))["sent:test-01:drill-1"]
        async with _client() as c:
            drill = await _queue_drill(c, cid)
        assert (
            drill["parts"],
            drill["choices"],
            drill["also"],
            drill["who"],
            drill["where"],
            drill["picture_url"],
        ) == (
            [],
            [],
            "",
            "",
            "",
            None,
        )
        assert (drill["kind"], drill["cue"], drill["before"]) == ("substitution", "hun", "Han er her.")

    @pytest.mark.usefixtures("local_noon")  # a 1m step reaches 04:00 from 03:59 local (band step, 1l26.15)
    async def test_a1_good_moves_to_the_next_step_and_again_keeps_it(self):
        db = _install(_story())
        cid = dict((c.unit.disambig_key, i) for i, c in mint_lesson_cards(db, "no", _story()))["sent:test-01:ex-1"]

        async def grade(rating: str) -> None:
            r = await c.post(f"/api/srs/items/{cid}/direction/production/feedback", json={"rating": rating})
            assert r.status_code == 200

        async with _client() as c:
            await grade("again")
            again = await _queue_drill(c, cid)
            await grade("easy")
            moved = await _listed_drill(c, cid)
        assert again["step"] == 1
        assert (moved["step"], moved["parts"]) == (
            2,
            [{"text": "Hun er ", "hidden": False}, {"text": "der", "hidden": True}, {"text": ".", "hidden": False}],
        )


class TestMintRoutes:
    async def test_m2_the_save_mints_the_exercises(self):
        db = _install(_story())
        async with _client() as c:
            resp = await c.post("/api/srs/content/lesson-1/grade", json={})
        assert resp.status_code == 200
        assert _keys(db) == EXPECTED_KEYS

    async def test_m2_a_studied_days_import_leaves_the_exercises_to_the_sync(self):
        """They wait, as its drills do: the sync's ``waiting_drills`` phase brings them (tunatale-h0q3.117)."""
        from app.srs.lesson_card_mint import drill_suggestions
        from tests.test_lesson_card_mint import TestImportMints

        db = TestImportMints._setup(None)
        db.record_listen("old-1")
        story = _story()
        story["key_phrases"] = [{"phrase": "Hei.", "translation": "Hi."}]
        async with _client() as c:
            resp = await c.post("/api/story/import", json={"curriculum_id": "c1", "day": 2, "story": story})
        assert resp.status_code == 201, resp.text
        assert _keys(db) == []
        assert [(card.unit.disambig_key, off) for card, off in drill_suggestions(db, story)] == [
            (key, False) for key in EXPECTED_KEYS
        ]


class TestGradePlan:
    async def test_a2_the_row_is_listed_with_its_step_and_save_good_moves_it(self, srs_db):
        from tests.test_api_grade_page import _direction_row, _g, _grade, _install, _lesson, _plan, _review_by_id

        db = _install(srs_db, _lesson("Hei!", story=_story()))
        await _grade({})  # the first Save mints the list
        cid = db.list_sibling_rows("sent:test-01:ex-1")[0][2]
        _review_by_id(db, cid, PROD, due_in=0)

        row = next(c for c in (await _plan())["cards"] if c["item_id"] == cid)
        assert (row["kind"], row["text"], row["gloss"], row["line_key"]) == (
            "drill",
            "Hán er hér nå.",
            "He is here now.",
            None,
        )
        assert (row["drill"]["kind"], row["drill"]["step"], row["drill"]["choices"]) == (
            "choice",
            1,
            ["her", "der", "hjemme"],
        )

        body = await _grade({"card_grades": [_g(cid, "good", PROD)]})
        assert body["applied"] == 1
        assert _direction_row(db, cid, PROD)["reps"] == 6
        assert db.count_steps_passed(cid) == 1


# --------------------------------------------------------------------------
# S4 / C1: the clips, priced, then synthesized once
# --------------------------------------------------------------------------


def _exercise_cards() -> list:
    return [c for c in lesson_cards(_story()) if drill_card(c.unit).exercise]


class TestAudio:
    def test_the_exercise_section_says_each_clip_in_the_roles_voice(self, language_no):
        lc = _exercise_cards()[0]
        card = drill_card(lc.unit)
        voice = language_no.tts_voice_map[lc.role]
        lesson = exercise_lesson(card, "no", voice)
        (section,) = lesson.sections
        assert section.section_type is SectionType.AFFIX_DRILL
        assert [(p.text, p.voice_id) for p in section.phrases] == [(t, voice) for _, t in card.media_kinds()]

    def test_c1_the_price_counts_every_clip_as_new_against_an_empty_cache(self, tmp_path, language_no):
        lessons = [
            exercise_lesson(drill_card(c.unit), "no", language_no.tts_voice_map[c.role]) for c in _exercise_cards()
        ]
        estimate = price_exercises(lessons, "no", cache_dir=tmp_path)
        clips = sum(len(drill_card(c.unit).media_kinds()) for c in _exercise_cards())
        assert (estimate.new_clips, estimate.cached_clips) == (clips, 0)

    @respx.mock(assert_all_called=True)
    async def test_c1_go_synthesizes_once_and_attach_finds_every_clip(self, tmp_path, respx_mock):
        """C1: a second run sends nothing, and the mint's attach finds each clip in the cache (ceb: Gemini voices)."""
        audio = {"audioContent": base64.b64encode(b"ID3-clip").decode()}
        route = respx_mock.post(SYNTHESIS_URL).mock(return_value=httpx.Response(200, json=audio))
        cache, media = tmp_path / "cache", tmp_path / "media"
        media.mkdir()
        voices = get_language("ceb").tts_voice_map
        lessons = [exercise_lesson(drill_card(c.unit), "ceb", voices[c.role]) for c in _exercise_cards()]
        clips = sum(len(drill_card(c.unit).media_kinds()) for c in _exercise_cards())
        assert price_exercises(lessons, "ceb", cache_dir=cache).new_clips == clips

        first = await synthesize_exercises(lessons, "ceb", tts=_svc(cache_dir=cache), cache_dir=cache)
        sent = route.call_count
        second = await synthesize_exercises(lessons, "ceb", tts=_svc(cache_dir=cache), cache_dir=cache)

        assert (first, sent) == (clips, clips)
        assert (second, route.call_count) == (0, clips)
        assert price_exercises(lessons, "ceb", cache_dir=cache).new_clips == 0

        db = SRSDatabase(":memory:")
        story = _story()
        mint_lesson_cards(db, "ceb", story)
        empty = Lesson(title="Practice", language_code="ceb", sections=[])
        attach_lesson_card_audio(db, lesson_card_rows(db, story), empty, voices, cache_dir=cache, media_dir=media)
        for key in ("sent:test-01:ex-1", "sent:test-01:ex-2"):
            _, item, cid = db.list_sibling_rows(key)[0]
            wanted = {kind for kind, _ in drill_card(item.syntactic_unit).media_kinds()}
            assert wanted and all(db.has_media_row(cid, kind) for kind in wanted), key
        assert route.call_count == clips  # attaching synthesizes nothing

    def test_a_clip_missing_from_the_cache_is_logged_and_left_out(self, tmp_path, caplog):
        db = SRSDatabase(":memory:")
        story = _story(drills=False)
        mint_lesson_cards(db, "ceb", story)
        empty = Lesson(title="Practice", language_code="ceb", sections=[])
        voices = get_language("ceb").tts_voice_map
        attach_lesson_card_audio(db, lesson_card_rows(db, story), empty, voices, cache_dir=tmp_path, media_dir=tmp_path)
        cid = db.list_sibling_rows("sent:test-01:ex-1")[0][2]
        assert not db.has_media_row(cid, "drill_answer_0")
        assert "DRILL_CARD_NO_TAKE key=sent:test-01:ex-1" in caplog.text
