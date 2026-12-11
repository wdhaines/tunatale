"""Take-a-role: the learner plays one character of the dialogue (tunatale-h0q3.12).

Design and oracle: ``.beads-tasks/briefs/design-take-a-role-2026-12.md``. A story
that carries ``take_role`` gets one TAKE_ROLE section per (character, cue form),
after the dialogue sections. The character is read from each line's
``character``, never from its voice: line 8 below is Pedro speaking in Juan's
voice (male-1), which is how Wolff's lesson files borrow voices.

The fixture is Cebuano on purpose (finding 4 of the 11-13 brief): Cebuano is the
language whose natural lines carry a reading, so a take-a-role line planned
differently from its Natural Speed twin would be a different clip. The lines are
invented, never course text.
"""

from __future__ import annotations

import copy
import json

import pytest
from httpx import ASGITransport, AsyncClient

import app.api.srs as srs_mod
from app.audio.cues import CueTiming, build_cue_manifest
from app.audio.pause_calculator import NaturalPauseCalculator
from app.audio.synth_plan import plan_section
from app.generation.section_builder import SECTION_TITLES
from app.generation.story import build_lesson_from_story
from app.languages import get_language, get_phoneme_planner, get_preprocessor, get_slow_word, get_tts_locale
from app.main import app
from app.models.lesson import Lesson, Phrase, Section, SectionType
from app.srs.lemma_resolver import lesson_sentences
from app.storage.lesson_io import export_lesson, import_lesson, validate_story
from app.storage.store import ContentStore
from tests._helpers.api_app_state import _clean_app_state  # noqa: F401
from tests._helpers.lemmatizer import StubLemmatizer
from tests.test_affix_drill_section import _gaps, _wav

_CEB = get_language("ceb")
_NARRATOR = _CEB.tts_voice_map["narrator"]

# (scene, voice, character, text, translation), the design's oracle table.
_LINES = [
    ("A", "male-1", "Juan", "Maayong buntag.", "Good morning."),
    ("A", "female-1", "Maria", "Kumusta ka?", "How are you?"),
    ("A", "male-1", "Juan", "Maayo man.", "Fine."),
    ("A", "male-1", "Juan", "Asa ka paingon?", "Where are you going?"),
    ("A", "female-1", "Maria", "Sa merkado.", "To the market."),
    ("B", "female-1", "Maria", "Mopauli na ko.", "I'm going home now."),
    ("B", "male-1", "Juan", "Sige.", "Okay."),
    ("B", "male-1", "Pedro", "Salamat.", "Thanks."),
]
_LABELS = {"A": "At the door", "B": "Later"}
_INSTRUCTIONS = {
    "Juan": "Take Juan's part. Say his lines.",
    "Maria": "Take Maria's part. Say her lines.",
    "Pedro": "Take Pedro's part. Say his line.",
}
# What the narrator says for each character's name (tunatale-h0q3.92). Pedro's
# differs from his key, so a test can tell the authored name from the key.
_SPOKEN = {"Juan": "Juan", "Maria": "Maria", "Pedro": "Mister Pedro"}


def _story(*, take_role: bool = True, characters: bool = True) -> dict:
    scenes: list[dict] = []
    for scene, voice, character, text, translation in _LINES:
        if not scenes or scenes[-1]["label"] != _LABELS[scene]:
            scenes.append({"label": _LABELS[scene], "lines": []})
        line = {"speaker": voice, "text": text, "translation": translation}
        if characters:
            line["character"] = character
        scenes[-1]["lines"].append(line)
    story: dict = {
        "title": "At the door",
        "key_phrases": [{"phrase": "Maayong buntag.", "translation": "Good morning."}],
        "scenes": scenes,
    }
    if take_role:
        story["take_role"] = {"instructions": dict(_INSTRUCTIONS), "names": dict(_SPOKEN)}
    return story


def _lesson(story: dict | None = None) -> Lesson:
    return build_lesson_from_story(story if story is not None else _story(), _CEB)


def _role_sections(lesson: Lesson) -> list[Section]:
    return [s for s in lesson.sections if s.section_type is SectionType.TAKE_ROLE]


def _section(lesson: Lesson, role: str, *, english: bool, names: bool = False) -> Section:
    (found,) = [s for s in _role_sections(lesson) if s.role == role and s.english_cue is english and s.names is names]
    return found


# Each phrase as the design's oracle writes it: Ln a line, En its English cue,
# "label A" a scene label, with the role's suffix.
_NAMES = {
    **{text: f"L{n}" for n, (_, _, _, text, _) in enumerate(_LINES, 1)},
    **{translation: f"E{n}" for n, (*_, translation) in enumerate(_LINES, 1)},
    **{label: f"label {key}" for key, label in _LABELS.items()},
}
_SUFFIX = {"prompt": " p", "answer": " a", "answer_next": " an", "context": " c", "narrator": ""}


def _track(section: Section) -> list[str]:
    """The section after its title and instruction, in the oracle's notation."""
    title, instruction, *rest = section.phrases
    assert (title.text, title.role, title.language_code) == ("Take a Role", "narrator", "en")
    assert (instruction.text, instruction.role, instruction.voice_id) == (
        _INSTRUCTIONS[section.role],
        "narrator",
        _NARRATOR,
    )
    out = []
    for p in rest:
        if p.role == "next":
            assert (p.text, p.voice_id, p.language_code) == ("Next", _NARRATOR, "en")
            out.append("next")
            continue
        name = _NAMES[p.text]
        suffix = _SUFFIX[p.role]
        out.append(f"{name}{suffix}" if name.startswith("label") else f"{name}{suffix.strip()}")
    return out


# --- D1: the sections ---------------------------------------------------------


def test_d1_n1_twelve_take_role_sections_follow_the_dialogue_in_rotation_order():
    """Per character: Cebuano, Cebuano with names, English, English with names (h0q3.92 N1)."""
    lesson = _lesson()
    types = [s.section_type for s in lesson.sections]
    last_dialogue = types.index(SectionType.SLOW_EN_TRANSLATED)
    assert types[last_dialogue + 1 :] == [SectionType.TAKE_ROLE] * 12
    assert [(s.role, s.english_cue, s.names) for s in _role_sections(lesson)] == [
        (character, english, names)
        for character in ("Juan", "Maria", "Pedro")
        for english in (False, True)
        for names in (False, True)
    ]
    assert SECTION_TITLES[SectionType.TAKE_ROLE] == "Take a Role"


def test_a_tie_in_line_count_goes_to_the_character_who_speaks_first():
    story = _story()
    # Drop Juan's line 4: Juan and Maria both have 3 lines; Juan speaks first.
    del story["scenes"][0]["lines"][3]
    order = list(dict.fromkeys(s.role for s in _role_sections(_lesson(story))))
    assert order == ["Juan", "Maria", "Pedro"]
    # And Maria first when she opens the dialogue.
    story["scenes"][0]["lines"].insert(0, story["scenes"][0]["lines"].pop(1))
    order = list(dict.fromkeys(s.role for s in _role_sections(_lesson(story))))
    assert order == ["Maria", "Juan", "Pedro"]


# --- D2-D6: the tracks --------------------------------------------------------


def test_d2_juans_cebuano_cues_are_chosen_by_character_not_voice():
    """Voice-based selection would make L7 an answer_next and L8 (Pedro, in Juan's voice) an answer."""
    assert _track(_section(_lesson(), "Juan", english=False)) == [
        "label A",
        "E1p",
        "L1a",
        "L2p",
        "L3a",
        "next",
        "L4a",
        "L5c",
        "label B",
        "L6p",
        "L7a",
        "L8c",
    ]


def test_d3_marias_cebuano_cues():
    assert _track(_section(_lesson(), "Maria", english=False)) == [
        "label A",
        "L1p",
        "L2a",
        "L3c",
        "L4p",
        "L5a",
        "label B",
        "E6p",
        "L6a",
        "L7c",
        "L8c",
    ]


def test_d4_a_scene_the_character_never_speaks_in_is_left_out():
    assert _track(_section(_lesson(), "Pedro", english=False)) == ["label B", "L6c", "L7p", "L8a"]


def test_d5_juans_english_cues():
    assert _track(_section(_lesson(), "Juan", english=True)) == [
        "label A",
        "E1p",
        "L1a",
        "L2c",
        "E3p",
        "L3a",
        "E4p",
        "L4a",
        "L5c",
        "label B",
        "L6c",
        "E7p",
        "L7a",
        "L8c",
    ]


def test_d6_pedros_english_cues():
    assert _track(_section(_lesson(), "Pedro", english=True)) == ["label B", "L6c", "L7c", "E8p", "L8a"]


def test_next_marks_every_later_line_of_a_turn_and_only_on_cebuano_cue_tracks():
    """Owner 2026-12-08/09 (tunatale-h0q3.96): the narrator says 'Next' before each later
    line of a learner's multi-line turn. English-cue tracks already prompt each line with
    its English, so they get none; no track makes an answer_next any more."""
    story = _story()
    # Juan's turn in scene A grows to three lines: L3, L4 and a new one.
    story["scenes"][0]["lines"].insert(
        4, {"speaker": "male-1", "character": "Juan", "text": "Dali na.", "translation": "Come on."}
    )
    lesson = _lesson(story)
    for names in (False, True):
        roles = [p.role for p in _section(lesson, "Juan", english=False, names=names).phrases]
        texts = [p.text for p in _section(lesson, "Juan", english=False, names=names).phrases]
        at = texts.index("Maayo man.")
        assert texts[at : at + 5] == ["Maayo man.", "Next", "Asa ka paingon?", "Next", "Dali na."]
        assert roles[at : at + 5] == ["answer", "next", "answer", "next", "answer"]
    for section in _role_sections(lesson):
        assert "answer_next" not in [p.role for p in section.phrases]
        if section.english_cue:
            assert "next" not in [p.role for p in section.phrases]


# --- D7: the same take --------------------------------------------------------


def _plan(section: Section) -> list:
    return plan_section(
        section,
        "ceb",
        preprocessor=get_preprocessor("ceb"),
        planner=get_phoneme_planner("ceb"),
        locale_for=get_tts_locale,
        slow_word=get_slow_word("ceb"),
    )


def test_d7_every_take_role_phrase_is_planned_as_its_natural_or_english_before_twin():
    lesson = _lesson()
    by_type = {s.section_type: s for s in lesson.sections}
    natural = by_type[SectionType.NATURAL_SPEED]
    english_before = by_type[SectionType.EN_TRANSLATED]
    twins = {(p.text, p.language_code): r for p, r in zip(natural.phrases[1:], _plan(natural)[1:], strict=True)}
    english = {
        p.text: r
        for p, r in zip(english_before.phrases[1:], _plan(english_before)[1:], strict=True)
        if p.language_code == "en" and p.text in _NAMES and _NAMES[p.text].startswith("E")
    }
    checked = 0
    for section in [s for s in _role_sections(lesson) if not s.names]:
        for phrase, request in list(zip(section.phrases, _plan(section), strict=True))[2:]:
            if phrase.role == "next":
                continue
            name = _NAMES[phrase.text]
            expected = english[phrase.text] if name.startswith("E") else twins[(phrase.text, phrase.language_code)]
            assert request == expected, (section.role, section.english_cue, name)
            assert phrase.voice_id == expected.voice_id
            checked += 1
    assert checked == 11 + 14 + 11 + 13 + 4 + 5  # +1 each: Juan L1 and Maria L6 open a scene

    # Control: the same line said as a drill phrase is a DIFFERENT request, so
    # the comparison above can tell a natural line from another kind of phrase.
    line4 = next(p for p in natural.phrases if p.text == "Asa ka paingon?")
    drill = Section(SectionType.AFFIX_DRILL, [Phrase(**{**line4.__dict__, "role": "model"})])
    assert _plan(drill)[0] != twins[("Asa ka paingon?", "ceb")]


# --- D8: the pauses -----------------------------------------------------------


def _pause(role: str, own: float, nxt: float | None = None, code: str = "ceb") -> int:
    return NaturalPauseCalculator().get_phrase_pause(
        audio_duration_s=own,
        word_count=1,
        section_type=SectionType.TAKE_ROLE,
        language_code=code,
        role=role,
        next_duration_s=nxt,
    )


def test_d8_the_pauses():
    assert _pause("context", 0.4) == 500
    assert _pause("context", 3.0) == 500
    assert _pause("answer_next", 0.6, 1.5) == 4500
    assert _pause("answer_next", 2.4, 1.0) == 5400
    assert _pause("answer", 0.4) == 1000
    assert _pause("answer", 2.4) == 2400
    assert _pause("prompt", 0.9, 1.2) == 3200
    assert _pause("prompt", 0.9, 1.2, code="en") == 3200
    assert _pause("next", 0.4, 1.5, code="en") == 3500
    assert _pause("narrator", 2.0, code="en") == 500


def test_d8_the_assembler_sizes_the_next_cue_by_the_clip_after_it(tmp_path):
    """The seam: the narrator's 'Next' is paced by the learner's next line only if the assembler reads it."""
    section = _section(_lesson(), "Juan", english=False)
    # title, instruction, label A, E1p, L1a, L2p, L3a, next, L4a, L5c, label B, L6p, L7a, L8c
    durations = [300, 1200, 700, 900, 600, 800, 600, 400, 1500, 900, 400, 1000, 600, 700]
    files = [_wav(tmp_path / f"{i}.wav", ms) for i, ms in enumerate(durations)]
    assert _gaps(section, files) == [
        500,  # title
        500,  # instruction
        500,  # label A, narration: L1 opens the scene, so its English prompts it
        2600,  # E1, the prompt: 2000 + L1's 600
        1000,  # L1, the learner's: own 600, floor 1 s
        2600,  # L2, Maria's, prompts L3: 2000 + 600
        1000,  # L3, answer: room to say it again, floor 1 s
        3500,  # next: 2000 + L4's 1500
        1500,  # L4, answer: its own length
        500,  # L5, context
        500,  # label B, narration
        2600,  # L6 prompts L7: 2000 + 600
        1000,  # L7, answer: floor
        500,  # L8, context
    ]


# --- D9, D10: the cue items ---------------------------------------------------


def _cue_refs(lesson: Lesson, section: Section) -> list[dict]:
    timing = [
        CueTiming(section_index=0, phrase_index=i, start_frame=i * 1000, end_frame=i * 1000 + 500)
        for i in range(len(section.phrases))
    ]
    only = Lesson(title=lesson.title, language_code=lesson.language_code, sections=[section])
    return [cue.ref for cue in build_cue_manifest(only, timing, rate=1000)]


def _item(n: int) -> dict:
    return {"kind": "drill", "target_index": n}


_NARRATION = {"kind": "narration"}


def test_d9_cue_items_juan_cebuano():
    lesson = _lesson()
    assert _cue_refs(lesson, _section(lesson, "Juan", english=False)) == [
        _NARRATION,  # title
        _NARRATION,  # instruction
        _NARRATION,  # label A: L1 opens the scene, so its English prompts it
        _item(0),  # E1p
        _item(0),  # L1a
        _item(1),  # L2p
        _item(1),  # L3a
        _item(1),  # next, inside the learner's turn
        _item(1),  # L4a
        _item(2),  # L5c
        _NARRATION,  # label B
        _item(3),  # L6p
        _item(3),  # L7a
        _item(4),  # L8c
    ]


def test_d10_cue_items_juan_english():
    lesson = _lesson()
    assert _cue_refs(lesson, _section(lesson, "Juan", english=True)) == [
        _NARRATION,  # title
        _NARRATION,  # instruction
        _NARRATION,  # label A
        _item(0),  # E1p
        _item(0),  # L1a
        _item(1),  # L2c
        _item(2),  # E3p
        _item(2),  # L3a
        _item(3),  # E4p
        _item(3),  # L4a
        _item(4),  # L5c
        _NARRATION,  # label B
        _item(5),  # L6c
        _item(6),  # E7p
        _item(6),  # L7a
        _item(7),  # L8c
    ]


# --- N2-N8: speaker names (tunatale-h0q3.92, design-take-role-names-2026-12.md) --


def _named(section: Section) -> list[str]:
    """A names track after its title and instruction: N<character> for a name, the rest as _track writes it."""
    spoken = {v: k for k, v in _SPOKEN.items()}
    out = []
    for p in section.phrases[2:]:
        if p.role == "next":
            assert (p.text, p.voice_id, p.language_code) == ("Next", _NARRATOR, "en")
            out.append("next")
        elif p.role in ("name", "your_turn"):
            assert (p.voice_id, p.language_code) == (_NARRATOR, "en")
            out.append(f"N{spoken[p.text]}" + (" t" if p.role == "your_turn" else ""))
        else:
            name, suffix = _NAMES[p.text], _SUFFIX[p.role]
            out.append(f"{name}{suffix}" if name.startswith("label") else f"{name}{suffix.strip()}")
    return out


def test_n2_juans_cebuano_track_with_names():
    assert _named(_section(_lesson(), "Juan", english=False, names=True)) == [
        "label A",
        "NJuan",
        "E1p",
        "L1a",
        "NMaria",
        "L2c",
        "NJuan t",
        "L3a",
        "next",
        "L4a",
        "NMaria",
        "L5c",
        "label B",
        "NMaria",
        "L6c",
        "NJuan t",
        "L7a",
        "NPedro",
        "L8c",
    ]


def test_n8_a_learner_line_that_opens_a_scene_is_cued_by_its_english_in_every_cebuano_track():
    """Owner 2026-12-08: the first line had no cue. Where the learner's line opens
    a scene, its English prompts it even with English Off; nowhere else."""
    assert _named(_section(_lesson(), "Maria", english=False, names=True)) == [
        "label A",
        "NJuan",
        "L1c",
        "NMaria t",
        "L2a",
        "NJuan",
        "L3c",
        "L4c",
        "NMaria t",
        "L5a",
        "label B",
        "NMaria",
        "E6p",
        "L6a",
        "NJuan",
        "L7c",
        "NPedro",
        "L8c",
    ]


def test_n3_pedros_cebuano_track_with_names_says_his_authored_name():
    assert _named(_section(_lesson(), "Pedro", english=False, names=True)) == [
        "label B",
        "NMaria",
        "L6c",
        "NJuan",
        "L7c",
        "NPedro t",
        "L8a",
    ]


def test_n4_juans_english_track_with_names():
    assert _named(_section(_lesson(), "Juan", english=True, names=True)) == [
        "label A",
        "NJuan",
        "E1p",
        "L1a",
        "NMaria",
        "L2c",
        "NJuan",
        "E3p",
        "L3a",
        "E4p",
        "L4a",
        "NMaria",
        "L5c",
        "label B",
        "NMaria",
        "L6c",
        "NJuan",
        "E7p",
        "L7a",
        "NPedro",
        "L8c",
    ]


def test_n2_a_plain_track_is_unchanged_by_the_names_tracks_beside_it():
    lesson = _lesson()
    for character in _SPOKEN:
        for english in (False, True):
            plain = _section(lesson, character, english=english)
            assert not any(p.role in ("name", "your_turn") for p in plain.phrases)


def test_n5_the_pauses_around_a_name():
    assert _pause("your_turn", 0.4, 1.5, code="en") == 3500
    assert _pause("name", 0.4, 1.5, code="en") == 500
    assert _pause("context", 2.0, 0.4) == 500


def test_n5_the_assembler_waits_after_the_learners_name_not_after_the_cue(tmp_path):
    section = _section(_lesson(), "Pedro", english=False, names=True)
    # title, instruction, label B, NMaria, L6c, NJuan, L7c, NPedro t, L8a
    durations = [300, 1200, 400, 300, 1000, 300, 600, 400, 1500]
    files = [_wav(tmp_path / f"{i}.wav", ms) for i, ms in enumerate(durations)]
    # NPedro t: 2000 + L8's 1500; the cue line L7 before it, only the base 500.
    assert _gaps(section, files) == [500, 500, 500, 500, 500, 500, 500, 3500, 1500]


def test_n6_cue_items_juan_cebuano_with_names():
    lesson = _lesson()
    assert _cue_refs(lesson, _section(lesson, "Juan", english=False, names=True)) == [
        _NARRATION,  # title
        _NARRATION,  # instruction
        _NARRATION,  # label A
        _item(0),  # NJuan: after narration, opens; a NAME, as L1 opens the scene
        _item(0),  # E1p
        _item(0),  # L1a
        _item(1),  # NMaria
        _item(1),  # L2c, after a name
        _item(1),  # NJuan t, stays with the cue
        _item(1),  # L3a
        _item(1),  # next
        _item(1),  # L4a
        _item(2),  # NMaria
        _item(2),  # L5c
        _NARRATION,  # label B
        _item(3),  # NMaria
        _item(3),  # L6c
        _item(3),  # NJuan t
        _item(3),  # L7a
        _item(4),  # NPedro
        _item(4),  # L8c
    ]


def test_n6_cue_items_juan_english_with_names():
    lesson = _lesson()
    assert _cue_refs(lesson, _section(lesson, "Juan", english=True, names=True)) == [
        _NARRATION,  # title
        _NARRATION,  # instruction
        _NARRATION,  # label A
        _item(0),  # NJuan
        _item(0),  # E1p, after a name
        _item(0),  # L1a
        _item(1),  # NMaria
        _item(1),  # L2c
        _item(2),  # NJuan
        _item(2),  # E3p
        _item(2),  # L3a
        _item(3),  # E4p
        _item(3),  # L4a
        _item(4),  # NMaria
        _item(4),  # L5c
        _NARRATION,  # label B
        _item(5),  # NMaria
        _item(5),  # L6c
        _item(6),  # NJuan
        _item(6),  # E7p
        _item(6),  # L7a
        _item(7),  # NPedro
        _item(7),  # L8c
    ]


def test_n7_a_names_track_is_its_plain_twins_clips_plus_the_names():
    lesson = _lesson()
    narrator_requests: list = []
    for section in [s for s in _role_sections(lesson) if s.names]:
        twin = _section(lesson, section.role, english=section.english_cue)
        plain = {(p.text, p.language_code): r for p, r in zip(twin.phrases, _plan(twin), strict=True)}
        for phrase, request in zip(section.phrases, _plan(section), strict=True):
            if phrase.role in ("name", "your_turn"):
                assert phrase.voice_id == _NARRATOR
                if request not in narrator_requests:
                    narrator_requests.append(request)
            else:
                assert request == plain[(phrase.text, phrase.language_code)], (section.role, phrase.text)
    assert len(narrator_requests) == 3  # one clip per character's name


# --- D11: export --------------------------------------------------------------


@pytest.fixture
def store():
    with ContentStore(":memory:") as s:
        yield s


def test_d11_export_after_import_is_byte_exact(store):
    file = {"curriculum_id": "c1", "day": 1, "story": _story()}
    lesson_id, _ = import_lesson(store, copy.deepcopy(file), _CEB)
    exported = export_lesson(store, lesson_id)
    assert json.dumps(exported["story"], ensure_ascii=False) == json.dumps(file["story"], ensure_ascii=False)


def test_the_take_role_fields_survive_the_stored_form():
    lesson = _lesson()
    again = Lesson.from_json(lesson.to_json())
    assert [(s.section_type, s.role, s.english_cue) for s in again.sections] == [
        (s.section_type, s.role, s.english_cue) for s in lesson.sections
    ]
    assert again == lesson


# --- V1-V7: validation --------------------------------------------------------


def _with(edit) -> dict:
    story = _story()
    edit(story)
    return story


def _line(story: dict, scene: int, line: int) -> dict:
    return story["scenes"][scene]["lines"][line]


@pytest.mark.parametrize(
    ("story", "message"),
    [
        # V1
        (_with(lambda s: _line(s, 0, 2).pop("character")), r"scenes\[0\]\.lines\[2\] is missing .*'character'"),
        # V2
        (_with(lambda s: _line(s, 1, 0).update(character="")), r"scenes\[1\]\.lines\[0\]\.character"),
        (_with(lambda s: _line(s, 1, 0).update(character=7)), r"scenes\[1\]\.lines\[0\]\.character"),
        (
            _story(take_role=False) | {"scenes": _with(lambda s: _line(s, 0, 0).update(character=" "))["scenes"]},
            r"scenes\[0\]\.lines\[0\]\.character",
        ),
        # V3
        (_with(lambda s: s["take_role"]["instructions"].pop("Pedro")), r"take_role\.instructions.*Pedro"),
        # V4
        (
            _with(lambda s: s["take_role"]["instructions"].update(Rosa="Take Rosa's part.")),
            r"take_role\.instructions\.Rosa",
        ),
        # V5
        (_with(lambda s: s["take_role"]["instructions"].update(Juan="")), r"take_role\.instructions\.Juan"),
        (_with(lambda s: s["take_role"]["instructions"].update(Juan=3)), r"take_role\.instructions\.Juan"),
        # V6
        (_with(lambda s: s.update(take_role=["Juan"])), r"take_role must be an object"),
        (_with(lambda s: s.update(take_role={})), r"take_role\.instructions must be an object"),
        (_with(lambda s: s.update(take_role={"instructions": ["x"]})), r"take_role\.instructions must be an object"),
        # V7
        (
            _with(lambda s: s.update(scenes=[])),
            r"take_role needs scenes",
        ),
        # NV1-NV4: the spoken names (tunatale-h0q3.92)
        (_with(lambda s: s["take_role"].pop("names")), r"take_role\.names must be an object"),
        (_with(lambda s: s["take_role"]["names"].pop("Pedro")), r"take_role\.names.*Pedro"),
        (_with(lambda s: s["take_role"]["names"].update(Rosa="Rosa")), r"take_role\.names\.Rosa"),
        (_with(lambda s: s["take_role"]["names"].update(Juan="")), r"take_role\.names\.Juan"),
        (_with(lambda s: s["take_role"]["names"].update(Juan=3)), r"take_role\.names\.Juan"),
    ],
)
def test_v_malformed_take_role_stories_are_refused_by_path(story, message):
    with pytest.raises(ValueError, match=message):
        validate_story(story, language=_CEB)


def test_a_valid_take_role_story_validates():
    validate_story(_story(), language=_CEB)
    validate_story(_story(take_role=False), language=_CEB)
    validate_story(_story(take_role=False, characters=False), language=_CEB)


# --- G2, G3, G5: what does not change -----------------------------------------


def test_g2_a_lesson_without_take_role_serialises_without_the_new_fields():
    data = json.loads(_lesson(_story(take_role=False)).to_json())
    for section in data["sections"]:
        assert set(section) == {"section_type", "phrases"}


def test_g3_characters_without_take_role_build_mains_sections():
    with_characters = _lesson(_story(take_role=False))
    without = _lesson(_story(take_role=False, characters=False))
    assert with_characters.sections == without.sections
    assert SectionType.TAKE_ROLE not in {s.section_type for s in with_characters.sections}


def test_g5_authored_drills_stay_one_drill_section_after_the_take_role_sections():
    story = _story()
    story["drills"] = [{"kind": "question_answer", "steps": [{"cue": "Kumusta ka?", "answer": "Maayo man."}]}]
    types = [s.section_type for s in _lesson(story).sections]
    assert types.count(SectionType.AFFIX_DRILL) == 1
    assert types[-1] is SectionType.AFFIX_DRILL
    assert types[-7:-1] == [SectionType.TAKE_ROLE] * 6


# --- G4: the differential -----------------------------------------------------


def test_g4_lemma_inputs_and_metadata_are_the_same_with_and_without_take_role():
    on, off = _lesson(), _lesson(_story(take_role=False))
    assert set(lesson_sentences(on)) == set(lesson_sentences(off))
    meta_on = {k: v for k, v in on.generation_metadata.items() if k != "story"}
    meta_off = {k: v for k, v in off.generation_metadata.items() if k != "story"}
    assert meta_on == meta_off
    assert [s for s in on.sections if s.section_type is not SectionType.TAKE_ROLE] == off.sections


@pytest.fixture
def _stub_lemmatizer(monkeypatch):
    monkeypatch.setattr(srs_mod, "get_lemmatizer", lambda code: StubLemmatizer())


async def _content(lesson: Lesson, srs_db, path: str) -> dict:
    store = ContentStore(":memory:")
    store.save_lesson("lesson-1", "curriculum-1", 1, lesson)
    app.state.srs_db = srs_db
    app.state.content_store = store
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        r = await c.get(path)
    assert r.status_code == 200, r.text
    return r.json()


@pytest.mark.parametrize(
    "path",
    [
        "/api/srs/content/lesson-1/grade-plan",
        "/api/srs/content/lesson-1/transcript",
        "/api/srs/content/lesson-1/sentence-lines",
    ],
)
async def test_g4_what_the_learner_reads_is_the_same_with_and_without_take_role(_stub_lemmatizer, srs_db, path):
    on = await _content(_lesson(), srs_db, path)
    off = await _content(_lesson(_story(take_role=False)), srs_db, path)
    assert on == off


# --- D12: what reaches the player ---------------------------------------------


class _Renderer:
    """Writes the section files a render leaves and no take (none is read here)."""

    async def render(self, lesson, output_path, section_paths=None, *, on_progress=None):
        for path in section_paths or []:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"sec")
        return []


def _manifest_fields(sections: list[dict]) -> list[tuple]:
    return [(s["section_type"], s.get("role"), s.get("english_cue"), s.get("names")) for s in sections]


_EXPECTED_MANIFEST = [
    *[(t, None, None, None) for t in ("key_phrases", "natural_speed", "slow_speed", "translated")],
    *[(t, None, None, None) for t in ("slow_translated", "en_translated", "slow_en_translated")],
    *[
        ("take_role", character, english, names)
        for character in ("Juan", "Maria", "Pedro")
        for english in (False, True)
        for names in (False, True)
    ],
]


async def test_d12_the_render_manifest_names_each_take_role_sections_character_and_cue_form(tmp_path, monkeypatch):
    from app.api.models import RenderAudioResponse
    from app.audio import render_service

    monkeypatch.setattr(render_service.settings, "tts_cache_dir", tmp_path / "cache")
    store = ContentStore(":memory:")
    lesson = _lesson()
    store.save_lesson("l1", "c1", 1, lesson)
    rendered = await render_service.render_lesson_audio(
        store=store, renderer=_Renderer(), audio_dir=tmp_path / "audio", lesson_id="l1", lesson=lesson
    )
    assert _manifest_fields(rendered["sections"]) == _EXPECTED_MANIFEST
    # Through the response model too: no other section carries a role.
    validated = RenderAudioResponse.model_validate(rendered).model_dump()
    assert _manifest_fields(validated["sections"]) == _EXPECTED_MANIFEST

    app.state.content_store = store
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.get("/api/audio/lesson/l1")
    assert resp.status_code == 200, resp.text
    assert _manifest_fields(resp.json()["sections"]) == _EXPECTED_MANIFEST


async def test_d12_an_audio_row_the_lesson_no_longer_matches_carries_no_role():
    """Audio rendered from an older build of the lesson: the row's section is not the stored one's."""
    store = ContentStore(":memory:")
    store.save_lesson("l1", "c1", 1, _lesson())
    store.save_audio_file("full", "l1", None, cues_json="[]")
    store.save_audio_file("a", "l1", None, section_type="natural_speed", section_index=7, cues_json=None)
    store.save_audio_file("b", "l1", None, section_type="take_role", section_index=99, cues_json=None)
    app.state.content_store = store
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.get("/api/audio/lesson/l1")
    assert _manifest_fields(resp.json()["sections"]) == [
        ("natural_speed", None, None, None),
        ("take_role", None, None, None),
    ]


async def test_h0q392_the_role_rotation_skips_the_studies_from_before_take_role(tmp_path, monkeypatch):
    """A lesson given Take a Role in place keeps its id, and so its earlier studies (tunatale-h0q3.92).

    The owner's rule (2026-12-06) is that a lesson's first Role play is its biggest part, but the
    player rotated by the whole study count: Wolff 1 part 1 had 3 studies from before, which gave
    its 4th character. The in-place rebuild records those studies as ``take_role_offset``, and both
    audio payloads hand it to the player.
    """
    from dataclasses import replace

    from app.audio import render_service

    monkeypatch.setattr(render_service.settings, "tts_cache_dir", tmp_path / "cache")
    store = ContentStore(":memory:")
    base = _lesson()
    lesson = replace(base, generation_metadata={**base.generation_metadata, "take_role_offset": 3})
    store.save_lesson("l1", "c1", 1, lesson)
    rendered = await render_service.render_lesson_audio(
        store=store, renderer=_Renderer(), audio_dir=tmp_path / "audio", lesson_id="l1", lesson=lesson
    )
    assert rendered["role_rotation_offset"] == 3
    app.state.content_store = store
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.get("/api/audio/lesson/l1")
    assert resp.json()["role_rotation_offset"] == 3


async def test_h0q392_a_lesson_built_with_take_role_rotates_from_its_first_study():
    store = ContentStore(":memory:")
    store.save_lesson("l1", "c1", 1, _lesson())
    store.save_audio_file("full", "l1", None, cues_json="[]")
    app.state.content_store = store
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.get("/api/audio/lesson/l1")
    assert resp.json()["role_rotation_offset"] == 0


# --- the builder, for a story that never met the door check ---------------------


def test_a_line_with_no_character_is_refused_at_build_too():
    story = _story()
    del _line(story, 1, 1)["character"]
    with pytest.raises(ValueError, match="take_role needs a character on every line"):
        _lesson(story)


def test_a_line_with_no_translation_is_refused_at_build_too():
    """Natural Speed keeps a line with no translation that English Before drops: the tracks could not be paired."""
    story = _story()
    _line(story, 0, 1)["translation"] = ""
    with pytest.raises(ValueError, match="take_role needs every line whole: 8 lines, 7 translations, 7 characters"):
        _lesson(story)


def test_scenes_and_lines_the_dialogue_skips_are_skipped_by_take_role_too():
    story = _story()
    story["scenes"].append({"label": "", "lines": [{"speaker": "male-1", "text": "Oo.", "translation": "Yes."}]})
    story["scenes"][0]["lines"].append({"speaker": "", "text": "Oo.", "translation": "Yes.", "character": "Juan"})
    assert [(s.role, s.english_cue) for s in _role_sections(_lesson(story))] == [
        (s.role, s.english_cue) for s in _role_sections(_lesson())
    ]
