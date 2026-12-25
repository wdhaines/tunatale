"""Take a Role on a story lesson (tunatale-frl5.4; design-exercise-library-2026-12-22.md § S4, rows D1-D5).

The story is Norwegian and invented: nothing here is one language's. D6, the Role tab,
is ``frontend/tests/take-a-role.spec.ts``, driven by the real import.
"""

from __future__ import annotations

import json

import pytest

from app.audio.synth_plan import plan_section
from app.generation.drill_instructions import switch_instructions
from app.generation.story import build_lesson_from_story, build_story_prompts
from app.generation.story_pattern import add_day_drill
from app.generation.story_role import ROLE_BLOCK, add_role
from app.languages import get_language, get_phoneme_planner, get_preprocessor, get_slow_word, get_tts_locale
from app.models.curriculum import Curriculum, CurriculumDay
from app.models.lesson import Lesson, SectionType, lesson_outline
from app.models.strategy import ContentStrategy
from app.storage.lesson_io import export_lesson
from app.storage.plan_io import export_plan, import_plan, validate_plan_days
from app.storage.store import ContentStore
from tests.test_grammar_lesson import _WAKE, _story_lesson
from tests.test_take_a_role import _lesson as _wolff_shaped_lesson

_NO = get_language("no")
_VOICES = {"Kari": "female-1", "Ola": "male-1", "Per": "male-2", "Liv": "female-2", "Nils": "male-1"}


def _line(n: int, character: str) -> dict:
    return {
        "speaker": _VOICES[character],
        "character": character,
        "text": f"Linje nummer {n}.",
        "translation": f"Line number {n}.",
    }


_NARRATION = {"speaker": "narration", "text": "De gikk hjem.", "translation": "They walked home."}


def _story(sizes: tuple[int, ...] = (8, 8, 8, 8, 8), cast: tuple[str, ...] = ("Kari", "Ola")) -> dict:
    """Scenes of *sizes* spoken lines, the *cast* taking turns, each scene opened by a narration line."""
    n = 0
    scenes = []
    for i, size in enumerate(sizes, 1):
        lines = [dict(_NARRATION)]
        for _ in range(size):
            lines.append(_line(n + 1, cast[n % len(cast)]))
            n += 1
        scenes.append({"label": f"Scene {i}", "lines": lines})
    return {
        "title": "En tur til byen",
        "key_phrases": [{"phrase": "Ha det bra.", "translation": "Goodbye."}],
        "scenes": scenes,
    }


def _spoken(story: dict) -> list[dict]:
    return [line for scene in story["scenes"] for line in scene["lines"] if line["speaker"] != "narration"]


def _with_role(story: dict) -> Lesson:
    lesson = build_lesson_from_story(story, _NO)
    add_role(lesson, _NO)
    return lesson


def _roles(lesson: Lesson) -> list:
    return [s for s in lesson.sections if s.section_type is SectionType.TAKE_ROLE]


def _played(lesson: Lesson) -> list[str]:
    """The Norwegian lines the first role track says, in order."""
    return [p.text for p in _roles(lesson)[0].phrases if p.language_code == "no"]


# --- D1: which scenes ---------------------------------------------------------


def test_d1_neighbouring_scenes_up_to_forty_lines_without_their_narration():
    lesson = _with_role(_story((10, 10, 10, 10, 10)))
    assert lesson.generation_metadata["practice"] == {
        "type": "take_role",
        "characters": ["Kari", "Ola"],
        "scenes": ["Scene 1", "Scene 2", "Scene 3", "Scene 4"],
    }
    assert _played(lesson) == [f"Linje nummer {n}." for n in range(1, 41)]
    # Control: the dialogue itself still tells the narration.
    natural = next(s for s in lesson.sections if s.section_type is SectionType.NATURAL_SPEED)
    assert _NARRATION["text"] in [p.text for p in natural.phrases]


def test_the_longest_run_wins_and_the_earliest_on_a_tie():
    # 30+12 is too long and 4+30 = 34 beats 12+12 = 24.
    assert _with_role(_story((4, 30, 12, 12))).generation_metadata["practice"]["scenes"] == ["Scene 1", "Scene 2"]
    assert _with_role(_story((20, 21, 20))).generation_metadata["practice"]["scenes"] == ["Scene 2"]
    assert _with_role(_story((16, 30, 30))).generation_metadata["practice"]["scenes"] == ["Scene 2"]


def test_the_tracks_are_the_ones_a_wolff_lesson_has():
    """Per character, the cue in the language and in English, each without and with names."""
    lesson = _with_role(_story())
    assert [(s.role, s.english_cue, s.names) for s in _roles(lesson)] == [
        (who, english, names) for who in ("Kari", "Ola") for english in (False, True) for names in (False, True)
    ]
    assert lesson.sections[-8:] == _roles(lesson)  # after the dialogue
    opening = _roles(lesson)[0].phrases[1]
    assert (opening.text, opening.language_code) == ("Take Kari's part.", "en")
    named = _roles(lesson)[1]
    assert {p.text for p in named.phrases if p.role in ("name", "your_turn")} == {"Kari", "Ola"}


def test_a_character_with_a_few_lines_is_heard_and_not_offered():
    story = _story((9, 9))
    for n in (4, 11):
        _spoken(story)[n].update(speaker="male-2", character="Per")
    lesson = _with_role(story)
    assert lesson.generation_metadata["practice"]["characters"] == ["Kari", "Ola"]
    assert {s.role for s in _roles(lesson)} == {"Kari", "Ola"}
    assert len(_played(lesson)) == 18
    # Control: the same two lines among eight of Per's own are enough to be offered.
    more = _story((9, 9), cast=("Kari", "Ola", "Per"))
    assert {s.role for s in _roles(_with_role(more))} == {"Kari", "Ola", "Per"}


# --- D2: no new clip ------------------------------------------------------------


@pytest.mark.parametrize("code", ["no", "ceb"])
def test_d2_every_line_is_a_request_the_natural_section_already_makes(code):
    """Cebuano too: it is the language whose lines carry a reading, so a different plan would be a new clip."""
    language = get_language(code)
    story = _story()
    if code == "ceb":
        for line in _spoken(story):
            line["text"] = line["text"].replace("Linje nummer", "Moadto ko sa merkado")
    lesson = build_lesson_from_story(story, language)
    add_role(lesson, language)

    def requests(section) -> list:
        planned = plan_section(
            section,
            code,
            preprocessor=get_preprocessor(code),
            planner=get_phoneme_planner(code),
            locale_for=get_tts_locale,
            slow_word=get_slow_word(code),
        )
        return [r for p, r in zip(section.phrases, planned, strict=True) if p.language_code == code]

    natural = requests(next(s for s in lesson.sections if s.section_type is SectionType.NATURAL_SPEED))
    asked = [r for section in _roles(lesson) for r in requests(section)]
    assert len(asked) == 8 * 40
    assert [r for r in asked if r not in natural] == []


# --- D3: the prompt -------------------------------------------------------------


def _day(n: int = 1, **fields) -> CurriculumDay:
    return CurriculumDay(
        day=n,
        title="A trip",
        focus="Going to town",
        collocations=["til byen"],
        learning_objective="Say where you go",
        story_guidance="Kari and Ola take the bus",
        **fields,
    )


def _prompt(day: CurriculumDay, code: str = "no", strategy=ContentStrategy.WIDER, **kwargs):
    return build_story_prompts(day, get_language(code), strategy, "A1", **kwargs, owner=True)


@pytest.mark.parametrize("strategy", [ContentStrategy.WIDER, ContentStrategy.DEEPER])
def test_d3_a_role_adds_its_block_and_changes_nothing_else(strategy):
    """That a prompt with no role is the recorded one, byte for byte, is test_story_pattern's fingerprint test."""
    plain, asked = _prompt(_day(), strategy=strategy), _prompt(_day(practice="take_role"), strategy=strategy)
    assert ROLE_BLOCK not in plain.user_prompt
    assert '"character"' not in plain.user_prompt + plain.system_prompt
    assert asked.user_prompt.count(ROLE_BLOCK) == 1
    assert asked.user_prompt.replace(ROLE_BLOCK, "") == plain.user_prompt
    assert asked.system_prompt == plain.system_prompt


def test_a_day_that_ends_on_a_role_is_not_asked_for_a_verb_pattern():
    assert "Verb Pattern for This Lesson" in _planned_prompt(_day())
    asked = _planned_prompt(_day(practice="take_role"))
    assert "Verb Pattern for This Lesson" not in asked
    assert ROLE_BLOCK in asked


def _planned_prompt(day: CurriculumDay) -> str:
    store = ContentStore(":memory:")
    store.save_curriculum("trip", _curriculum([day], "ceb"))
    return _prompt(day, "ceb", content_store=store, curriculum_id="trip").user_prompt


# --- D4: a story whose names cannot be trusted ------------------------------------


def _no_name(story):
    del _spoken(story)[6]["character"]


def _blank_name(story):
    _spoken(story)[6]["character"] = "  "


def _two_voices(story):
    _spoken(story)[6]["speaker"] = "female-2"


def _no_english(story):
    _spoken(story)[6]["translation"] = ""


@pytest.mark.parametrize("slip", [_no_name, _blank_name, _two_voices, _no_english])
def test_d4_a_line_that_breaks_the_cast_leaves_the_lesson_without_a_role(slip, caplog):
    story = _story()
    slip(story)
    lesson = _with_role(story)
    assert _roles(lesson) == []
    assert "practice" not in lesson.generation_metadata
    assert [s.section_type for s in lesson.sections][:2] == [SectionType.KEY_PHRASES, SectionType.NATURAL_SPEED]
    (line,) = [r.getMessage() for r in caplog.records if "PRACTICE_ROLE_REFUSED" in r.getMessage()]
    assert "En tur til byen" in line and "Linje nummer 7." in line


def test_d4_control_the_valid_twin_has_them(caplog):
    assert len(_roles(_with_role(_story()))) == 8
    assert "PRACTICE_ROLE_REFUSED" not in caplog.text


@pytest.mark.parametrize(
    "story",
    [
        _story((7, 7)),
        _story((41,)),
        _story((20,), cast=("Kari",)),
        _story((20,), cast=("Kari", "Ola", "Per", "Liv", "Nils")),
        _story((16,), cast=("Kari", "Ola", "Per", "Liv")),
        {**_story(), "scenes": []},
    ],
    ids=["too-short", "too-long", "one-character", "five-characters", "nobody-says-five", "no-dialogue"],
)
def test_a_story_that_does_not_suit_a_role_gets_none(story, caplog):
    assert _roles(_with_role(story)) == []
    assert "PRACTICE_ROLE_REFUSED" in caplog.text


def test_what_the_dialogue_leaves_out_the_role_does_too():
    """A line with no text and a scene with no label are in no dialogue section; neither refuses the rest."""
    story = _story()
    story["scenes"][1]["lines"].append({"speaker": "male-1", "text": "", "translation": ""})
    story["scenes"].append({"lines": [_line(99, "Kari")]})
    assert len(_played(_with_role(story))) == 40


def test_a_scene_that_is_all_narration_is_not_played_and_parts_nobody():
    story = _story((8, 8))
    story["scenes"].insert(1, {"label": "The walk", "lines": [dict(_NARRATION)]})
    lesson = _with_role(story)
    assert lesson.generation_metadata["practice"]["scenes"] == ["Scene 1", "Scene 2"]
    assert len(_played(lesson)) == 16


def test_a_name_with_a_stray_space_is_the_same_character():
    story = _story()
    _spoken(story)[6]["character"] = " Kari "
    assert _with_role(story).generation_metadata["practice"]["characters"] == ["Kari", "Ola"]


# --- D5 and the lessons that bring their own practice ------------------------------


def test_d5_a_lesson_with_an_authored_role_is_left_as_it_is():
    lesson = _wolff_shaped_lesson()
    before = lesson.to_json()
    add_role(lesson, get_language("ceb"))
    assert lesson.to_json() == before


@pytest.mark.parametrize(
    "own",
    [
        {"closing_drill": False},
        {"drills": [{"kind": "substitution", "model": "Jeg går.", "steps": [{"cue": "du", "answer": "Du går."}]}]},
    ],
    ids=["closing_drill", "drills"],
)
def test_a_story_that_brings_or_refuses_a_practice_gets_no_role(own, caplog):
    assert _roles(_with_role({**_story(), **own})) == []
    assert "PRACTICE_ROLE_REFUSED" not in caplog.text


def test_a_grammar_lesson_gets_no_role():
    lesson = build_lesson_from_story(_story(), _NO)
    lesson.kind = "grammar"
    add_role(lesson, _NO)
    assert _roles(lesson) == []


def test_adding_it_twice_adds_it_once():
    lesson = _with_role(_story())
    before = lesson.to_json()
    add_role(lesson, _NO)
    assert lesson.to_json() == before


# --- the day ---------------------------------------------------------------------


def _curriculum(days: list[CurriculumDay], code: str = "no") -> Curriculum:
    return Curriculum(id="trip", topic="A trip", language_code=code, cefr_level="A1", days=days)


def _published(
    day: CurriculumDay, store: ContentStore, lesson: Lesson | None = None, code: str = "no", plan=None
) -> Lesson:
    lesson = lesson or build_lesson_from_story(_story(), _NO)
    add_day_drill(
        lesson,
        get_language(code),
        _curriculum(plan or [day], code),
        day.day,
        srs_db=None,
        lemmatizer=None,
        store=store,
        owner=True,
    )
    return lesson


def test_a_day_that_names_a_role_gets_one_where_the_rule_would_not():
    """The rule itself (``exercises.choose``) is test_choose_practice's: never two roles running."""
    store = ContentStore(":memory:")
    store.save_lesson("before", "trip", 1, _published(_day(practice="take_role"), store))
    plan = [_day(1), _day(2), _day(2, practice="take_role")]
    assert _roles(_published(plan[1], store, plan=[plan[0], plan[1]])) == []
    assert len(_roles(_published(plan[2], store, plan=[plan[0], plan[2]]))) == 8


def test_a_day_whose_lesson_has_a_role_keeps_it_when_it_is_made_again():
    store = ContentStore(":memory:")
    first = _published(_day(practice="take_role"), store)
    store.save_lesson("first", "trip", 1, first)
    again = _published(_day(), store)
    assert again.sections == first.sections
    store.save_curriculum("trip", _curriculum([_day()]))
    assert ROLE_BLOCK in _prompt(_day(), content_store=store, curriculum_id="trip").user_prompt
    # Another day of the plan holds no such lesson, and follows one.
    assert _roles(_published(_day(2), store, plan=[_day(1), _day(2)])) == []


def test_a_role_replaces_the_verb_drill_and_a_named_pattern_replaces_the_role():
    store = ContentStore(":memory:")
    wake = lambda: _story_lesson("An Evening Wake", _WAKE)  # noqa: E731
    drilled = _published(_day(), store, wake(), "ceb")
    assert "affix_drill" in drilled.generation_metadata
    role_day = _published(_day(practice="take_role"), store, wake(), "ceb")
    assert "affix_drill" not in role_day.generation_metadata
    both = _published(_day(practice="take_role", pattern="mo-mi"), store, wake(), "ceb")
    assert both.generation_metadata["affix_drill"]["pattern"] == "mo-mi"


def test_an_export_is_what_was_written_and_its_import_has_the_same_role():
    story = _story()
    store = ContentStore(":memory:")
    store.save_lesson("first", "trip", 1, _published(_day(practice="take_role"), store))
    exported = export_lesson(store, "first")["story"]
    assert exported == story
    again = _published(_day(practice="take_role"), store, build_lesson_from_story(exported, _NO))
    assert _roles(again) == _roles(store.get_lesson("first"))


def test_the_curriculum_row_reads_as_the_dialogue_it_is():
    outline = lesson_outline(_with_role(_story()))
    assert outline["parts"] == ["key_phrases", "dialogue"]
    assert outline["drills"] == []


def test_a_lesson_whose_instructions_switch_keeps_the_built_roles_line_in_english(srs_db):
    """An authored role brings its line in the language (``instructions_l2``); a built one has none to bring."""
    ceb = get_language("ceb")
    lesson = build_lesson_from_story({**_story(), "instructions_l2": True}, ceb)
    add_role(lesson, ceb)
    before = [s.phrases[1] for s in _roles(lesson)]
    switch_instructions(lesson, ceb, srs_db=srs_db)
    assert [s.phrases[1] for s in _roles(lesson)] == before


# --- the plan file ------------------------------------------------------------------


def test_the_plan_file_carries_the_choice_there_and_back():
    store = ContentStore(":memory:")
    cid, _ = import_plan(
        store,
        {
            "topic": "A trip",
            "language_code": "no",
            "cefr_level": "A1",
            "days": [_day(1).to_dict(), _day(2, practice="take_role").to_dict()],
        },
    )
    days = export_plan(store, cid)["days"]
    assert days[1]["practice"] == "take_role"
    # A plan that names none is stored as before, so an older build still reads it.
    assert "practice" not in days[0]
    assert "practice" not in json.loads(_curriculum([_day()]).to_json())["days"][0]
    assert [d.practice for d in store.get_curriculum(cid).days] == ["", "take_role"]


def test_a_practice_nobody_knows_is_refused():
    with pytest.raises(ValueError, match="practice must be one of"):
        _day(practice="karaoke")
    with pytest.raises(ValueError, match=r"days\[0\]\.practice must be one of"):
        validate_plan_days([{**_day().to_dict(), "practice": "karaoke"}])
