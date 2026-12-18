"""Drill instructions in the learner's language (tunatale-h0q3.16).

Design and oracle table: .beads-tasks/briefs/design-h0q3.16-cebuano-instructions-2026-12.md § 6.
The narrator's three drill lines and the take-a-role line are said in English in
the first three lessons that say them, in both languages in the next, and in
Cebuano alone after that. A lesson file opts in; nothing else changes.
"""

from __future__ import annotations

import json

import pytest
from httpx import ASGITransport, AsyncClient

from app.audio.cues import CueTiming, build_cue_manifest
from app.audio.pause_calculator import NaturalPauseCalculator
from app.generation.drill_instructions import english_line, instruction_lines, switch_instructions
from app.generation.publishing import CurriculumDayTarget
from app.generation.story import build_lesson_from_story
from app.languages import _CONFIGS, get_drill_instructions_path, get_language
from app.main import app
from app.models.curriculum import Curriculum, CurriculumDay
from app.models.lesson import Lesson, Phrase, Section, SectionType
from app.storage.lesson_io import validate_story
from app.storage.store import ContentStore
from tests._helpers.api_app_state import _clean_app_state  # noqa: F401

_CEB = get_language("ceb")
_NARRATOR = _CEB.tts_voice_map["narrator"]
_KORE = _CEB.tts_voice_map["female-1"]
_CURRICULUM = "c1"

NEW_WORD = ("Gamita ang bag-ong pulong.", "Say it with the new word.")
ANSWER = ("Tubaga ang pangutana.", "Answer the question.")
TRUE_FALSE = ("Paminaw. Husto ba o dili husto?", "Listen to each sentence. Is it true or false?")
# The note that replaced "A short word like ko goes right after dili.", which names two Cebuano
# words in English and is refused at import since tunatale-h0q3.109.
HINT = "Words like I and this go right before the verb. Anything else comes right after it."


def _substitution(**more) -> dict:
    return {
        "kind": "substitution",
        "speaker": "male-1",
        "model": "Nia siya dinhi.",
        "steps": [{"cue": "si Huwan", "answer": "Nia si Huwan dinhi."}],
        **more,
    }


def _question(**more) -> dict:
    return {
        "kind": "question_answer",
        "speaker": "male-2",
        "answer_speaker": "male-1",
        "steps": [{"cue": "Nia ba siya?", "answer": "Nia siya."}],
        **more,
    }


def _true_false(**more) -> dict:
    steps = [{"cue": "Nia siya.", "answer": "Husto."}]
    return {"kind": "true_false", "speaker": "male-2", "steps": steps, **more}


def _transformation(instruction: str, **more) -> dict:
    steps = [{"cue": "Akoa ni.", "answer": "Ako ning."}]
    return {"kind": "transformation", "speaker": "male-1", "instruction": instruction, "steps": steps, **more}


def _story(*drills: dict, opted: bool = True, take_role: bool = False) -> dict:
    story: dict = {"title": "Practice", "key_phrases": [], "scenes": [], "drills": list(drills)}
    if opted:
        story["instructions_l2"] = True
    if take_role:
        story["key_phrases"] = [{"phrase": "Maayo.", "translation": "Good."}]
        story["scenes"] = [
            {
                "label": "At the door",
                "lines": [
                    {"speaker": "female-2", "character": "Perla", "text": "Maayo.", "translation": "Good."},
                    {"speaker": "male-1", "character": "Driver", "text": "Asa ka?", "translation": "Where to?"},
                ],
            }
        ]
        story["take_role"] = {
            "instructions": {
                "Perla": "Take Perla's part. Say her lines.",
                "Driver": "Take the driver's part. Say his line.",
            },
            "names": {"Perla": "Perla", "Driver": "the driver"},
        }
        if opted:
            story["take_role"]["instructions_l2"] = {"Perla": "Ikaw si Perla.", "Driver": "Ikaw ang drayber."}
    return story


@pytest.fixture
def store():
    with ContentStore(":memory:") as s:
        s.save_curriculum(
            _CURRICULUM,
            Curriculum(
                id=_CURRICULUM,
                topic="Wolff",
                language_code="ceb",
                cefr_level="A1",
                days=[
                    CurriculumDay(day=d, title=f"Day {d}", focus="", collocations=[], learning_objective="")
                    for d in range(1, 9)
                ],
            ),
        )
        yield s


def _lesson(store: ContentStore, day: int, story: dict) -> Lesson:
    """*story* built and switched for *day*, as a writer of that day's lesson does."""
    validate_story(story, _CEB)
    lesson = build_lesson_from_story(story, _CEB)
    switch_instructions(lesson, _CEB, _CURRICULUM, day, store=store)
    return lesson


def _save(store: ContentStore, day: int, story: dict, tag: str = "") -> Lesson:
    lesson = _lesson(store, day, story)
    store.save_lesson(f"l{day}{tag}", _CURRICULUM, day, lesson)
    return lesson


def _section(lesson: Lesson, kind: SectionType = SectionType.AFFIX_DRILL) -> Section:
    return next(s for s in lesson.sections if s.section_type is kind)


def _narration(section: Section) -> list[tuple[str, str, str, str]]:
    """Every line that is not a form, a prompt or an answer, after the title."""
    roles = ("narrator", "instruction_english", "instruction_note")
    return [(p.role, p.language_code, p.text, p.voice_id) for p in section.phrases[1:] if p.role in roles]


def _en(text: str, role: str = "narrator") -> tuple[str, str, str, str]:
    return (role, "en", text, _NARRATOR)


def _ceb(text: str) -> tuple[str, str, str, str]:
    return ("narrator", "ceb", text, _KORE)


# --- the table ----------------------------------------------------------------


def test_the_lines_and_their_sources():
    lines = instruction_lines(_CEB)
    assert {key: (line.text, line.english) for key, line in lines.items()} == {
        "new_word": NEW_WORD,
        "answer": ANSWER,
        "true_false": TRUE_FALSE,
    }
    data = json.loads(get_drill_instructions_path("ceb").read_text(encoding="utf-8"))
    assert set(data["lines"]) == {"new_word", "answer", "true_false", "take_role"}
    assert all(line["sources"] for line in data["lines"].values())


@pytest.mark.parametrize("code", ["no", "sl", "tl"])
def test_i12_a_language_with_no_table_refuses_an_opted_in_story(code):
    assert get_drill_instructions_path(code) is None
    language = get_language(code)
    story = _story(_question())
    with pytest.raises(ValueError, match=f"instructions_l2: {language.name} has no drill instructions"):
        validate_story(story, language)


# --- I6: which lines count ----------------------------------------------------


@pytest.mark.parametrize(
    ("text", "key"),
    [
        ("Say it with the new word.", "new_word"),
        ("Say it with the new word or words; the y joins the last of them (gud + y = guy).", "new_word"),
        ("Say it with the new words: ang after a verb, y after a word like kini or siya.", "new_word"),
        ("Say it with the new place word; the first word changes with it.", None),
        ("Change the sentence.", None),
        ("Answer the question.", "answer"),
        ("True or false?", "true_false"),
        ("Listen to each sentence. Is it true or false?", "true_false"),
        ("Listen and repeat.", None),
        ("Say it with wala.", None),
        ("Take Perla's part. Say her lines.", "take_role"),
        ("Take the part of the man on the street. Say his line.", "take_role"),
        ("Take a Role", None),
    ],
)
def test_i6_older_combined_lines_count(text, key):
    assert english_line(text, instruction_lines(_CEB)) == key


# --- I2, I3: the stage --------------------------------------------------------

_OLD = _story(_substitution(instruction="Say it with the new word; the y joins the last."), opted=False)


@pytest.mark.parametrize("earlier", [0, 1, 2])
def test_i2_fewer_than_three_english_lessons_stay_english(store, earlier):
    for day in range(1, earlier + 1):
        _save(store, day, _OLD)
    lesson = _lesson(store, 4, _story(_substitution()))
    assert _narration(_section(lesson)) == [_en(NEW_WORD[1])]
    assert lesson.generation_metadata["instructions"] == {}


def test_i2_three_english_lessons_then_both_then_cebuano_alone(store):
    for day in (1, 2, 3):
        _save(store, day, _OLD)
    both = _save(store, 4, _story(_substitution()))
    alone = _save(store, 5, _story(_substitution()))
    assert _narration(_section(both)) == [_ceb(NEW_WORD[0]), _en(NEW_WORD[1], "instruction_english")]
    assert _narration(_section(alone)) == [_ceb(NEW_WORD[0])]
    for lesson in (both, alone):
        assert lesson.generation_metadata["instructions"] == {NEW_WORD[0]: NEW_WORD[1]}


def test_i2_each_line_has_its_own_count(store):
    for day in (1, 2, 3):
        _save(store, day, _OLD)
    lesson = _lesson(store, 4, _story(_substitution(), _question(), _true_false()))
    assert _narration(_section(lesson)) == [
        _ceb(NEW_WORD[0]),
        _en(NEW_WORD[1], "instruction_english"),
        _en(ANSWER[1]),
        _en(TRUE_FALSE[1]),
    ]


def test_i3_making_the_both_day_again_gives_both_again(store):
    for day in (1, 2, 3):
        _save(store, day, _OLD)
    first = _save(store, 4, _story(_substitution()))
    _save(store, 5, _story(_substitution()))
    again = _lesson(store, 4, _story(_substitution()))
    assert again.sections == first.sections


def test_i3_a_superseded_lesson_and_a_later_day_count_for_nothing(store):
    for day in (1, 2, 3, 6):
        _save(store, day, _OLD)
    _save(store, 3, _story(_question(), opted=False), tag="-again")  # day 3 no longer says new_word
    lesson = _lesson(store, 4, _story(_substitution()))
    assert _narration(_section(lesson)) == [_en(NEW_WORD[1])]


def test_i4_the_second_drill_of_a_both_lesson_is_cebuano_alone(store):
    for day in (1, 2, 3):
        _save(store, day, _OLD)
    lesson = _lesson(store, 4, _story(_substitution(), _substitution()))
    assert _narration(_section(lesson)) == [
        _ceb(NEW_WORD[0]),
        _en(NEW_WORD[1], "instruction_english"),
        _ceb(NEW_WORD[0]),
    ]


# --- what a drill's line is ---------------------------------------------------


def _past(store: ContentStore) -> None:
    """Three lessons that say every drill line in English, one in both: Cebuano alone from day 5."""
    everything = (_substitution(instruction=NEW_WORD[1]), _question(), _true_false())
    for day in (1, 2, 3):
        _save(store, day, _story(*everything, opted=False, take_role=True))
    _save(store, 4, _story(*everything, take_role=True))


def test_change_the_sentence_is_retired_in_an_opted_in_lesson(store):
    _past(store)
    lesson = _lesson(store, 5, _story(_substitution(instruction="Change the sentence.")))
    assert _narration(_section(lesson)) == [_ceb(NEW_WORD[0])]


def test_a_transformation_may_say_a_table_line(store):
    _past(store)
    lesson = _lesson(store, 5, _story(_transformation("Say it with the new word.")))
    assert _narration(_section(lesson)) == [_ceb(NEW_WORD[0])]


def test_i11_a_one_off_line_stays_english(store):
    _past(store)
    story = _story(_transformation("Put the owner first."), _question(instruction_note=HINT))
    lesson = _lesson(store, 5, story)
    assert _narration(_section(lesson)) == [
        _en("Put the owner first."),
        _ceb(ANSWER[0]),
        _en(HINT, "instruction_note"),
    ]


def test_a_lesson_that_does_not_opt_in_is_left_alone(store):
    _past(store)
    story = _story(_substitution(), _question(), opted=False, take_role=True)
    lesson = _lesson(store, 5, story)
    assert lesson == build_lesson_from_story(story, _CEB)
    assert "instructions" not in lesson.generation_metadata


@pytest.mark.parametrize("day", [1, 4, 5])
@pytest.mark.parametrize("note", [{}, {"instruction_note": HINT}])
def test_i7_a_drill_opens_on_one_narrator_line_at_every_stage(store, day, note):
    _past(store)
    lesson = _lesson(store, day, _story(_substitution(**note), _question(**note)))
    section = _section(lesson)
    assert sum(p.role == "narrator" for p in section.phrases) == 1 + 2  # the title, then one per drill
    assert [p.text for p in section.phrases if p.role == "instruction_note"] == [HINT] * (2 if note else 0)


def test_the_hint_follows_the_instruction_without_opting_in():
    lesson = build_lesson_from_story(_story(_substitution(instruction_note=HINT), opted=False), _CEB)
    assert [(p.role, p.text) for p in _section(lesson).phrases[1:4]] == [
        ("narrator", "Change the sentence."),
        ("instruction_note", HINT),
        ("model", "Nia siya dinhi."),
    ]


# --- take a role --------------------------------------------------------------


def _openings(lesson: Lesson) -> list[list[tuple[str, str, str, str]]]:
    return [
        [(p.role, p.language_code, p.text, p.voice_id) for p in s.phrases[1:]][:-1][: _label_at(s) - 1]
        for s in lesson.sections
        if s.section_type is SectionType.TAKE_ROLE
    ]


def _label_at(section: Section) -> int:
    return next(i for i, p in enumerate(section.phrases) if p.text == "At the door")


def test_take_a_role_says_both_on_every_track_then_cebuano_alone(store):
    for day in (1, 2, 3):
        _save(store, day, _story(opted=False, take_role=True))
    perla, driver = "Take Perla's part. Say her lines.", "Take the driver's part. Say his line."
    english = _lesson(store, 2, _story(take_role=True))
    both = _save(store, 4, _story(take_role=True))
    alone = _lesson(store, 5, _story(take_role=True))

    assert _openings(english) == [[_en(perla)]] * 4 + [[_en(driver)]] * 4
    assert (
        _openings(both)
        == [[_ceb("Ikaw si Perla."), _en(perla, "instruction_english")]] * 4
        + [[_ceb("Ikaw ang drayber."), _en(driver, "instruction_english")]] * 4
    )
    assert _openings(alone) == [[_ceb("Ikaw si Perla.")]] * 4 + [[_ceb("Ikaw ang drayber.")]] * 4
    assert alone.generation_metadata["instructions"] == {"Ikaw si Perla.": perla, "Ikaw ang drayber.": driver}


# --- I8: the cue items --------------------------------------------------------


def _refs(section: Section) -> list[int | None]:
    timing = [CueTiming(0, i, i * 1000, i * 1000 + 500) for i in range(len(section.phrases))]
    lesson = Lesson(title="t", language_code="ceb", sections=[section])
    refs = [cue.ref for cue in build_cue_manifest(lesson, timing, rate=1000)]
    assert all(ref["kind"] == ("drill" if "target_index" in ref else "narration") for ref in refs)
    return [ref.get("target_index") for ref in refs]


def _phrases(*rows: tuple[str, str]) -> Section:
    phrases = [Phrase(text=role, voice_id="v", language_code=code, role=role) for role, code in rows]
    return Section(SectionType.AFFIX_DRILL, phrases)


_TITLE = ("narrator", "en")
_SAID = ("narrator", "ceb")
_ENGLISH = ("instruction_english", "en")
_NOTE = ("instruction_note", "en")
_MODEL, _PROMPT, _ANSWER = ("model", "ceb"), ("prompt", "ceb"), ("answer", "ceb")


def test_i8_an_instruction_and_what_follows_it_are_one_block():
    section = _phrases(_TITLE, _SAID, _ENGLISH, _NOTE, _MODEL, _PROMPT, _ANSWER, _SAID, _PROMPT, _ANSWER)
    assert _refs(section) == [None, 0, 0, 0, 0, 1, 1, None, 2, 2]


def test_i8_a_block_before_a_prompt_is_narration_whole():
    section = _phrases(_TITLE, _SAID, _ENGLISH, _NOTE, _PROMPT, _ANSWER, _SAID, _NOTE, _MODEL, _PROMPT, _ANSWER)
    assert _refs(section) == [None, None, None, None, 0, 0, 1, 1, 1, 2, 2]


def test_i8_an_english_instruction_with_a_hint_is_the_same_block():
    section = _phrases(_TITLE, ("narrator", "en"), _NOTE, _MODEL, _PROMPT, _ANSWER)
    assert _refs(section) == [None, 0, 0, 0, 1, 1]


def test_i8_a_take_a_role_opening_is_narration():
    phrases = _phrases(_TITLE, _SAID, _ENGLISH, _TITLE, _PROMPT, _ANSWER).phrases
    assert _refs(Section(SectionType.TAKE_ROLE, phrases)) == [None, None, None, None, 0, 0]


# --- I9: the pauses -----------------------------------------------------------


def _pause(role: str, code: str, seconds: float, kind: SectionType = SectionType.AFFIX_DRILL) -> int:
    return NaturalPauseCalculator().get_phrase_pause(seconds, 3, kind, code, role=role)


@pytest.mark.parametrize(
    ("role", "code", "seconds", "expected"),
    [
        ("narrator", "ceb", 1.6, 500),
        ("instruction_english", "en", 1.6, 500),
        ("instruction_note", "en", 3.0, 500),
        ("model", "ceb", 1.6, 1600),
        ("model", "ceb", 0.4, 1000),
    ],
)
def test_i9_the_pause_after_an_instruction_is_half_a_second(role, code, seconds, expected):
    assert _pause(role, code, seconds) == expected


def test_i9_take_a_role_too():
    assert _pause("narrator", "ceb", 1.6, SectionType.TAKE_ROLE) == 500


# --- I10: refusals ------------------------------------------------------------


def _edited(story: dict, edit) -> dict:
    edit(story)
    return story


@pytest.mark.parametrize(
    ("story", "message"),
    [
        (
            _story(_question(), _substitution(instruction="Say it with the new word; the y joins.")),
            r"drills\[1\]\.instruction.*instruction_note",
        ),
        (_story(_question(instruction="Answer the question with no.")), r"drills\[0\]\.instruction.*instruction_note"),
        (_story(_question(speaker="female-1")), r"drills\[0\].*the voice that says the instructions"),
        # No speaker and no dialogue: female-1 speaks by default.
        (_story({k: v for k, v in _true_false().items() if k != "speaker"}), r"drills\[0\].*the voice that says"),
        (_story(_question(instruction_note="")), r"drills\[0\]\.instruction_note must be a non-empty string"),
        (_edited(_story(_question()), lambda s: s.update(instructions_l2="yes")), "instructions_l2 must be true"),
        (
            _edited(_story(take_role=True), lambda s: s["take_role"].pop("instructions_l2")),
            r"take_role\.instructions_l2 must be an object",
        ),
        (
            _edited(_story(take_role=True), lambda s: s["take_role"]["instructions_l2"].pop("Driver")),
            r"take_role\.instructions_l2 has no entry for 'Driver'",
        ),
    ],
)
def test_i10_refusals_name_what_is_wrong(story, message):
    with pytest.raises(ValueError, match=message):
        validate_story(story, _CEB)


def test_the_combined_line_is_still_allowed_without_opting_in():
    validate_story(_OLD, _CEB)
    validate_story(_story(_question(speaker="female-1"), opted=False), _CEB)
    validate_story(_story(_question(speaker="female-1")))  # no language given: nothing to check it against


# --- the writers --------------------------------------------------------------


def test_publishing_a_day_switches_its_instructions(store):
    _past(store)
    lesson = build_lesson_from_story(_story(_question()), _CEB)
    target = CurriculumDayTarget(store, "ceb", _CURRICULUM, 5, pipeline=None, user_id=None)
    target.prepare(lesson, srs_db=None, lemmatizer=None)
    assert _narration(_section(lesson))[0] == _ceb(ANSWER[0])


def test_rebuilding_a_stored_day_switches_its_instructions(store):
    from scripts.rebuild_lessons_from_story import rebuild

    _past(store)
    stored = _save(store, 5, _story(_question()))
    rebuilt = rebuild(store, stored, 5, _CURRICULUM, _CEB, srs_db=None, owner=True)
    assert _narration(_section(rebuilt))[0] == _ceb(ANSWER[0])
    assert rebuilt.generation_metadata["instructions"] == {ANSWER[0]: ANSWER[1]}


# --- the audio route ----------------------------------------------------------


@pytest.mark.parametrize("instructions", [{ANSWER[0]: ANSWER[1]}, None])
async def test_the_audio_route_puts_the_english_beside_a_cebuano_instruction(instructions):
    store = ContentStore(":memory:")
    app.state.content_store = store
    metadata = {} if instructions is None else {"instructions": instructions}
    store.save_lesson("l1", "c1", 1, Lesson(title="T", language_code="ceb", generation_metadata=metadata))
    cue = {"index": 0, "section_type": "affix_drill"}
    cues = [
        {**cue, "role": "narrator", "language_code": "en", "text": "Drill"},
        {**cue, "role": "narrator", "language_code": "ceb", "text": ANSWER[0]},
        {**cue, "role": "answer", "language_code": "ceb", "text": ANSWER[0]},
    ]
    store.save_audio_file("full", "l1", None, cues_json=json.dumps(cues))
    store.save_audio_file("sec", "l1", None, section_type="affix_drill", section_index=0, cues_json=json.dumps(cues))
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        body = (await client.get("/api/audio/lesson/l1")).json()
    want = [None, ANSWER[1] if instructions else None, None]
    assert [c.get("english") for c in body["cues"]] == want
    assert [c.get("english") for c in body["sections"][0]["cues"]] == want


def test_only_cebuano_registers_a_table():
    assert [code for code in _CONFIGS if get_drill_instructions_path(code) is not None] == ["ceb"]
