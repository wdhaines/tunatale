"""A drill opens with its first steps done for the learner (tunatale-h0q3.109).

Design and oracle rows T1-T9: ``.beads-tasks/briefs/design-drill-openings-2026-12.md``.
A story drill may say ``shown`` of its first steps for the learner, after the
model and its English (``shown_english``), and its note after them; the drill
then goes on from the next step. A word an English line is about is marked
``{may}`` and said in the key-phrase voice, joined to the English around it.
An unmarked word of the lesson's language in an English line is refused at
import. T1 and T3 are measured on a copy of the live DB; T9 is the frontend's.
"""

from __future__ import annotations

import copy
import tempfile
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf

from app.audio.cues import CueTiming, build_cue_manifest
from app.audio.pause_calculator import NaturalPauseCalculator
from app.audio.render_cost import record_takes, section_take
from app.audio.renderer import build_lesson_renderer
from app.audio.synth_plan import cut_marked_words, plan_section
from app.config import settings
from app.generation.english_lines import l2_words_in_english
from app.generation.section_builder import build_story_drill_section
from app.generation.story import build_lesson_from_story
from app.languages import get_language, get_phoneme_planner, get_preprocessor, get_slow_word, get_tts_locale
from app.models.lesson import Lesson, Phrase, Section, SectionType, lesson_outline, unmarked
from app.srs.database import SRSDatabase
from app.srs.drill_card import drill_card
from app.srs.lesson_card_mint import attach_lesson_card_audio, mint_lesson_cards
from app.storage.lesson_io import validate_story
from tests.test_lesson_take import NB_A, NB_B, _instrument_paths
from tests.test_synth_plan_parity import _rendered, _reported

_CEB = get_language("ceb")
_N = _CEB.tts_voice_map["narrator"]
_C = _CEB.tts_voice_map["male-1"]  # Charon, the drill's voice
_K = _CEB.tts_voice_map["female-1"]  # Kore, the key-phrase voice

NOTE_III = "Words like I and he move up to second place. Everyone else stays at the end."


def _ppd3(**more) -> dict:
    """PP-D Step III (l03p2b drill 1), cut to four steps: two shown, two for the learner."""
    drill = {
        "kind": "substitution",
        "speaker": "male-1",
        "instruction": "Say it with the new word.",
        "instruction_note": NOTE_III,
        "model": "Dunay amigo si Huwan.",
        "model_english": "John has a friend.",
        "shown": 2,
        "shown_english": "John has a friend.",
        "steps": [
            {"cue": "ako", "answer": "Duna akoy amigo."},
            {"cue": "si Perla", "answer": "Dunay amigo si Perla."},
            {"cue": "siya", "answer": "Duna siyay amigo."},
            {"cue": "si Lito", "answer": "Dunay amigo si Lito."},
        ],
    }
    drill.update(more)
    return {k: v for k, v in drill.items() if v is not None}


def _ppd7(**more) -> dict:
    """PP-D Step VII (l03p5 drill 1), a transformation: no model, one step shown."""
    drill = {
        "kind": "transformation",
        "speaker": "male-1",
        "instruction": "Make it negative.",
        "instruction_note": "The little words move up, right after the first word.",
        "shown": 1,
        "steps": [
            {"cue": "Duna ra ba koy kwarta.", "answer": "Wala ra ba koy kwarta."},
            {"cue": "Duna man diay kay dyip.", "answer": "Wala man diay kay dyip."},
            {"cue": "Duna pa kamoy balay.", "answer": "Wala pa kamoy balay."},
        ],
    }
    drill.update(more)
    return {k: v for k, v in drill.items() if v is not None}


def _story(*drills: dict) -> dict:
    return {"title": "Practice", "key_phrases": [], "scenes": [], "drills": copy.deepcopy(list(drills))}


def _drill_section(story: dict) -> Section:
    validate_story(story, _CEB)
    lesson = build_lesson_from_story(story, _CEB)
    return next(s for s in lesson.sections if s.section_type is SectionType.AFFIX_DRILL)


def _rows(section: Section) -> list[tuple[str, str, str, str]]:
    return [(p.role, p.language_code, p.text, p.voice_id) for p in section.phrases]


# --- T1 / T2: the phrases -----------------------------------------------------


def test_t2_ppd_iii_opens_with_two_steps_done_and_goes_on_from_the_third():
    assert _rows(_drill_section(_story(_ppd3()))) == [
        ("narrator", "en", "Drill", _N),
        ("narrator", "en", "Say it with the new word.", _N),
        ("model", "ceb", "Dunay amigo si Huwan.", _C),
        ("opening", "en", "John has a friend.", _N),
        ("opening", "en", "Listen.", _N),
        ("shown_cue", "ceb", "ako", _C),
        ("shown_answer", "ceb", "Duna akoy amigo.", _C),
        ("opening", "en", "Next", _N),
        ("shown_cue", "ceb", "si Perla", _C),
        ("shown_answer", "ceb", "Dunay amigo si Perla.", _C),
        ("instruction_note", "en", NOTE_III, _N),
        ("opening", "en", "Now you.", _N),
        ("start_sentence", "ceb", "Dunay amigo si Perla.", _C),
        ("prompt", "ceb", "siya", _C),
        ("answer", "ceb", "Duna siyay amigo.", _C),
        ("prompt", "ceb", "si Lito", _C),
        ("answer", "ceb", "Dunay amigo si Lito.", _C),
    ]


def test_t2_a_transformation_has_no_model_and_no_english_for_it():
    assert _rows(_drill_section(_story(_ppd7())))[1:] == [
        ("narrator", "en", "Make it negative.", _N),
        ("opening", "en", "Listen.", _N),
        ("shown_cue", "ceb", "Duna ra ba koy kwarta.", _C),
        ("shown_answer", "ceb", "Wala ra ba koy kwarta.", _C),
        ("instruction_note", "en", "The little words move up, right after the first word.", _N),
        ("opening", "en", "Now you.", _N),
        ("prompt", "ceb", "Duna man diay kay dyip.", _C),
        ("answer", "ceb", "Wala man diay kay dyip.", _C),
        ("prompt", "ceb", "Duna pa kamoy balay.", _C),
        ("answer", "ceb", "Wala pa kamoy balay.", _C),
    ]


def test_t2_shown_with_no_note_goes_straight_to_now_you():
    rows = _rows(_drill_section(_story(_ppd3(instruction_note=None, shown=1))))
    assert [r[0] for r in rows[5:10]] == ["shown_cue", "shown_answer", "opening", "start_sentence", "prompt"]
    assert rows[7][2] == "Now you."


def test_the_sentence_said_again_is_the_last_shown_answer_not_the_model():
    """tunatale-3rhp: the steps are a chain, so the first cue changes the last answer heard."""
    rows = _rows(_drill_section(_story(_ppd3(shown=3))))
    said_again = [r[2] for r in rows if r[0] == "start_sentence"]
    assert said_again == ["Duna siyay amigo."]  # not "Dunay amigo si Huwan.", the model


def test_next_comes_between_the_shown_steps_and_nowhere_else():
    """tunatale-3rhp: 'it wasn't that clear that those are examples in a row' (day 20 shows three)."""
    rows = _rows(_drill_section(_story(_ppd3(shown=3), _ppd7())))
    at = [i for i, r in enumerate(rows) if r[2] == "Next"]
    assert [(rows[i - 1][0], rows[i][0], rows[i + 1][0]) for i in at] == [("shown_answer", "opening", "shown_cue")] * 2


def test_t1_a_drill_without_shown_builds_as_it_always_has():
    drill = _ppd3(shown=None, shown_english=None)
    assert _rows(_drill_section(_story(drill)))[1:5] == [
        ("narrator", "en", "Say it with the new word.", _N),
        ("instruction_note", "en", NOTE_III, _N),
        ("model", "ceb", "Dunay amigo si Huwan.", _C),
        ("prompt", "ceb", "ako", _C),
    ]


def test_t2_the_second_drill_of_a_lesson_opens_the_same_way():
    section = _drill_section(_story(_ppd7(), _ppd3()))
    narrators = [p.text for p in section.phrases if p.role == "narrator"]
    assert narrators == ["Drill", "Make it negative.", "Say it with the new word."]  # one a drill, as before


# --- T3: the same Cebuano clips ----------------------------------------------


def _l2_keys(section: Section) -> set:
    requests = plan_section(
        section,
        "ceb",
        preprocessor=get_preprocessor("ceb"),
        planner=get_phoneme_planner("ceb"),
        locale_for=get_tts_locale,
        slow_word=get_slow_word("ceb"),
        split_readings=True,
        ladders=True,
    )
    return {r.key for p, r in zip(section.phrases, requests, strict=True) if p.language_code == "ceb"}


def test_t3_a_shown_step_is_the_clip_the_same_step_is_today():
    shown = _l2_keys(_drill_section(_story(_ppd3(), _ppd7())))
    today = _l2_keys(_drill_section(_story(_ppd3(shown=None, shown_english=None), _ppd7(shown=None))))
    assert shown == today
    assert len(today) == 15  # control: model + 4 steps x 2, and 3 steps x 2; the comparison is not of empties


# --- T4: the cue items --------------------------------------------------------


def _refs(section: Section) -> list[int | None]:
    timing = [CueTiming(0, i, i * 1000, i * 1000 + 500) for i in range(len(section.phrases))]
    lesson = Lesson(title="t", language_code="ceb", sections=[section])
    return [cue.ref.get("target_index") for cue in build_cue_manifest(lesson, timing, rate=1000)]


def test_t4_the_opening_is_one_item_and_the_start_sentence_opens_the_next():
    """Back during the learner's first cue lands on the start sentence, a second Back on the
    drill's start (owner 2026-12-21, tunatale-3rhp): 55 s back answered nothing."""
    assert _refs(_drill_section(_story(_ppd3()))) == [None, *[0] * 11, 1, 2, 2, 3, 3]


def test_t4_a_transformation_opening_is_one_item_too():
    assert _refs(_drill_section(_story(_ppd7()))) == [None, *[0] * 6, 1, 1, 2, 2]


def test_t4_the_second_drill_starts_its_own_opening_item():
    refs = _refs(_drill_section(_story(_ppd7(), _ppd3())))
    assert refs[11:] == [*[3] * 11, 4, 5, 5, 6, 6]


# --- T5: the pauses -----------------------------------------------------------


def _pause(role: str, code: str, seconds: float, following: float | None = None) -> int:
    return NaturalPauseCalculator().get_phrase_pause(
        seconds, 3, SectionType.AFFIX_DRILL, code, role=role, next_duration_s=following
    )


@pytest.mark.parametrize(
    ("role", "code", "seconds", "expected"),
    [
        ("narrator", "en", 1.6, 500),
        ("opening", "en", 0.6, 500),
        # tunatale-3rhp (owner 12-20: the worked steps "go by really fast"): a shown cue gets
        # the think room a prompt gets, a shown answer its repeat room and then that room.
        ("shown_cue", "ceb", 1.6, 2000),
        ("shown_answer", "ceb", 1.6, 3600),
        ("shown_answer", "ceb", 0.4, 3000),  # the repeat room is at least 1 s
        ("start_sentence", "ceb", 1.6, 1600),  # room to say it back, no think room: the cue is next
        ("instruction_note", "en", 3.0, 500),
        # controls: the learner's own cue still waits for the answer
        ("prompt", "ceb", 1.6, 2000),
        ("model", "ceb", 1.6, 1600),
    ],
)
def test_t5_pauses(role, code, seconds, expected):
    assert _pause(role, code, seconds) == expected


def test_a_shown_cue_waits_as_long_as_the_learners_own_cue_would():
    assert _pause("shown_cue", "ceb", 0.5, 1.9) == _pause("prompt", "ceb", 0.5, 1.9) == 3900


# Writes the section through the delivery encoder, a real ffmpeg (see test_t7 below).
@pytest.mark.ffmpeg
async def test_the_render_paces_a_shown_cue_by_the_answer_after_it(tmp_path, monkeypatch):
    """The calculator knows the answer's length only if the renderer hands it over."""
    paced: dict[str, bool] = {}
    real = NaturalPauseCalculator.get_phrase_pause

    def spy(self, *args, role="", next_duration_s=None, **kwargs):
        paced[role] = next_duration_s is not None
        return real(self, *args, role=role, next_duration_s=next_duration_s, **kwargs)

    class _TTS:
        async def synthesize(self, text, voice_id, output_path, **_):
            output_path.write_bytes(_tone(1.0))

        async def list_voices(self, language_code=None):
            return []

    monkeypatch.setattr(NaturalPauseCalculator, "get_phrase_pause", spy)
    renderer = build_lesson_renderer(_TTS(), ["ceb"], settings)
    await renderer.render_section(_drill_section(_story(_ppd3())), tmp_path / "s.wav", 0, "ceb")
    assert {role for role, by_next in paced.items() if by_next} == {"shown_cue", "prompt"}
    assert {"shown_answer", "start_sentence", "opening"} <= set(paced)


# --- T6: the drill card -------------------------------------------------------

_NO_DRILL = {
    "kind": "substitution",
    "speaker": "male-1",
    "model": "Han er her.",
    "shown": 1,
    "steps": [
        {"cue": "hun", "answer": "Hun er her."},
        {"cue": "der", "answer": "Hun er der."},
        {"cue": "de", "answer": "De er der."},
    ],
}


def test_t6_a_drill_card_has_every_step_and_finds_each_clip_the_shown_one_too(tmp_path, language_no):
    cache, media = tmp_path / "cache", tmp_path / "media"
    cache.mkdir()
    media.mkdir()
    section = build_story_drill_section(
        [_NO_DRILL], [], {"male-1": NB_A, "female-1": NB_B}, narrator_voice="en-US-JennyNeural", l2_code="no"
    )
    assert [p.role for p in section.phrases][4:6] == ["shown_cue", "shown_answer"]  # the step IS shown
    lesson = Lesson(title="Drills", language_code="no", sections=[section])
    for (text, voice, enunciated), path in _instrument_paths(lesson, cache).items():
        if not enunciated:
            path.write_bytes(f"{text}|{voice}".encode())
    db = SRSDatabase(":memory:")
    items = [{"kind": "drill", "drill": 1, "role": "male-1"}]
    minted = mint_lesson_cards(db, "no", {"cards": {"set": "test-01", "items": items}, "drills": [_NO_DRILL]})

    attach_lesson_card_audio(db, minted, lesson, language_no.tts_voice_map, cache_dir=cache, media_dir=media)

    cid, card = minted[0]
    drill = drill_card(card.unit)
    assert [s.cue for s in drill.steps] == ["hun", "der", "de"]
    kinds = drill.media_kinds()
    assert len(kinds) == 7  # model + 3 cues + 3 answers
    for kind, text in kinds:
        name = db.get_media_filename(cid, kind)
        assert name is not None, kind
        assert (media / name).read_bytes() == f"{text}|{NB_A}".encode()
    assert section_take(lesson, "Hun er her.", SectionType.AFFIX_DRILL, cache_dir=cache) is not None


# --- T7: a marked word --------------------------------------------------------

NOTE_MAY = "Words like I and he move up to second place, except after {may}."
NOTE_ANG = "If the new words say who it is, they end in a y sound. If not, {ang} comes next."


def _marked_section(*texts: str) -> Section:
    phrases = [Phrase(text="Drill", voice_id=_N, language_code="en", role="narrator")]
    phrases += [Phrase(text=t, voice_id=_N, language_code="en", role="instruction_note") for t in texts]
    phrases.append(Phrase(text="Nia siya.", voice_id=_C, language_code="ceb", role="model"))
    return Section(SectionType.AFFIX_DRILL, phrases)


def test_t7_a_marked_line_is_cut_into_its_english_and_its_word():
    cut, owners = cut_marked_words(_marked_section(NOTE_MAY, NOTE_ANG), "ceb", _K)
    assert [(p.language_code, p.text, p.voice_id, p.role) for p in cut.phrases] == [
        ("en", "Drill", _N, "narrator"),
        ("en", "Words like I and he move up to second place, except after", _N, "instruction_note"),
        ("ceb", "may", _K, "instruction_note"),
        ("en", "If the new words say who it is, they end in a y sound. If not,", _N, "instruction_note"),
        ("ceb", "ang", _K, "instruction_note"),
        ("en", "comes next.", _N, "instruction_note"),
        ("ceb", "Nia siya.", _C, "model"),
    ]
    assert owners == [0, 1, 1, 2, 2, 2, 3]


def test_t7_a_section_with_no_mark_is_left_as_it_is():
    section = _marked_section(NOTE_III)
    cut, owners = cut_marked_words(section, "ceb", None)
    assert cut is section and owners == [0, 1, 2]


def test_t7_a_mark_with_no_voice_to_say_it_is_refused():
    with pytest.raises(ValueError, match="no voice"):
        cut_marked_words(_marked_section(NOTE_MAY), "ceb", None)


def test_t7_the_word_is_the_clip_a_one_word_drill_step_in_kore_is():
    """What the design priced as already cached: 'may' said as a one-word step in the key-phrase voice."""
    cut, _ = cut_marked_words(_marked_section(NOTE_MAY), "ceb", _K)
    step = Section(SectionType.AFFIX_DRILL, [Phrase(text="may", voice_id=_K, language_code="ceb", role="model")])
    assert _l2_keys(step) <= _l2_keys(cut)


def test_t7_screens_get_the_line_without_its_braces():
    assert unmarked(NOTE_ANG) == "If the new words say who it is, they end in a y sound. If not, ang comes next."
    assert unmarked("Make it positive, with {may}.") == "Make it positive, with may."
    story = _story(_ppd7(instruction="Make it positive, with {may}.", instruction_note=NOTE_MAY))
    lesson = build_lesson_from_story(story, _CEB)
    assert lesson_outline(lesson)["drills"] == [
        {"kind": "transformation", "model": "", "instruction": "Make it positive, with may.", "steps": 2}
    ]


def _tone(seconds: float, rate: int = 24000) -> bytes:
    """A clip with a voice in the middle and 0.3 s of silence each side, as a vendor's take has."""
    pad = np.zeros(int(0.3 * rate), dtype="float32")
    voice = (0.3 * np.sin(np.arange(int(seconds * rate)) * 0.05)).astype("float32")
    path = Path(tempfile.mkstemp(suffix=".wav")[1])
    sf.write(path, np.concatenate([pad, voice, pad]), rate)
    return path.read_bytes()


# Writes the section through the delivery encoder, a real ffmpeg; CI's hostile-hour job has none
# and deselects -m ffmpeg (pyproject.toml markers), as test_renderer.py does.
@pytest.mark.ffmpeg
async def test_t7_the_pieces_are_said_as_one_line_with_no_pause_inside(tmp_path):
    """Three clips, one cue: its text has no braces, and its length is the three said back to back."""
    asked: list[tuple[str, str]] = []
    seconds = {
        "Words like I and he move up to second place, except after": 2.0,
        "may": 0.4,
        "If the new words say who it is, they end in a y sound. If not,": 3.0,
        "ang": 0.3,
        "comes next.": 0.8,
    }

    class _TTS:
        async def synthesize(self, text, voice_id, output_path, **_):
            asked.append((text, voice_id))
            output_path.write_bytes(_tone(seconds.get(text, 1.0)))

        async def list_voices(self, language_code=None):
            return []

    section = _marked_section(NOTE_MAY, NOTE_ANG)
    renderer = build_lesson_renderer(_TTS(), ["ceb"], settings)
    frames, rate = await renderer.render_section(section, tmp_path / "s.wav", 0, "ceb")

    english = [t for t in seconds if t not in ("may", "ang")]
    assert sorted(asked) == sorted(
        [*((t, _N) for t in english), ("may", _K), ("ang", _K), ("Drill", _N), ("Nia siya.", _C)]
    )
    assert [i for i, _, _ in frames] == [0, 1, 2, 3]  # one cue a line
    lengths = [round((end - start) / rate * 1000) for i, start, end in frames if i in (1, 2)]
    # Each piece keeps 20 ms before its voice and 100 ms after (renderer._trim_edges), and the
    # pieces are joined with nothing more: 2.4 s + 2 x 0.12 s, and 4.1 s + 3 x 0.12 s.
    assert lengths == [pytest.approx(2640, abs=30), pytest.approx(4460, abs=30)]
    timing = [CueTiming(0, i, start, end) for i, start, end in frames]
    lesson = Lesson(title="A lesson", language_code="ceb", sections=[section], narrator_voice=_N)
    texts = [c.text for c in build_cue_manifest(lesson, timing, rate) if c.role == "instruction_note"]
    assert texts == [unmarked(NOTE_MAY), unmarked(NOTE_ANG)]


async def test_t7_the_report_prices_the_pieces_the_renderer_sends():
    section = _marked_section(NOTE_MAY, NOTE_ANG)
    lesson = Lesson(title="A lesson", language_code="ceb", sections=[section], narrator_voice=_N)
    rendered, reported = await _rendered(lesson), _reported(lesson)
    assert rendered == reported
    texts = {r[0] for r in rendered}
    assert {"may", "ang", "comes next."} <= texts
    assert not any("{" in t for t in texts)


# --- T8: refused at import ----------------------------------------------------

# The live hints the new notes replace (design, "Old line, new line"), as they were said.
OLD_HINTS = {
    "Say it with the new word or words; the y joins the last of them (gud + y = guy).": "gud",
    "Say it with the new word; a short word like ako or siya moves up after the first word.": "ako",
    "Say it with the new word; a short word like ka comes before ba.": "ka",
    "Say it with the new word; after duna, naa or dinha the short word comes next, with y.": "duna",
    "Say it with wala.": "wala",
    "Say it with may.": "may",
    "Ask it with wala.": "wala",
    "Say it with the new word; og joins the word before it (siya + og = siyag).": "og",
    "Say it with the new word; a short word like ko goes right after dili.": "ko",
    "Say it with the new word; a short word like mi goes right after lang.": "lang",
    "Say it with the new word; a short word like siya goes between iya and gidala.": "siya",
    "Say it with the new word; a short word like siya goes before ibilin.": "siya",
    "Say it with the new word: ang after a verb, y after a name or a word like siya.": "ang",
    "Say it with the new word: ang after a verb, y after a word like kini or siya.": "ang",
}

# Every English line the new files say (l03p1..13, l03p2b): instruction, note, the model's English.
NEW_LINES = [
    "Say it with the new word.",
    "Make it negative.",
    "Make it positive, with {may}.",
    "Make the question negative.",
    "Make the question positive, with {may}.",
    "The new words go first, and the last one ends in a y sound. A new person goes at the end.",
    NOTE_III,
    "The word for you goes second. He and they go third. A name stays at the end.",
    "Words like I and he move up to second place, except after {may}.",
    "Words like I and he move up to second place, except after {may}. The new word can also be a thing.",
    "The little words move up, right after the first word.",
    "One word comes after {may}, and then the little words.",
    "Whoever it is goes right after the first word, and usually picks up a g sound.",
    "Words like I and this go right before the verb. Anything else comes right after it.",
    "Words like I and this go right before the verb, and end in an ng sound. Anything else comes after the verb.",
    NOTE_ANG,
    "Perla has a visitor.",
    "John has a child.",
    "John has a friend.",
    "Do you have a jeep?",
    "Pedro has a jeep.",
    "Perla has a house.",
    "Perla will rent a house here.",
    "Miss Wilby will not go to Carbon.",
    "Mrs. Abellana will just eat her supper here, okay?",
    "He brought Perla there.",
    "I'll just leave this friend of mine here.",
    "I will leave my friend.",
    "I brought my wife.",
]

_NAMES = frozenset({"Perla", "Huwan", "Pedro", "Wilby", "Abellana", "Carbon", "Lito", "Lina"})


@pytest.mark.parametrize(("line", "word"), sorted(OLD_HINTS.items()))
def test_t8_control_each_old_hint_is_refused_naming_its_word(line, word):
    assert word in l2_words_in_english(line, "ceb", names=_NAMES)


@pytest.mark.parametrize("line", NEW_LINES)
def test_t8_every_new_line_passes(line):
    assert l2_words_in_english(line, "ceb", names=_NAMES) == []


def test_t8_english_homographs_read_as_english_but_may_is_refused():
    assert l2_words_in_english("Go to it, say so, pay up, lay it down.", "ceb", names=frozenset()) == []
    assert l2_words_in_english("You may go.", "ceb", names=frozenset()) == ["may"]


def test_t8_a_name_is_a_name_only_where_the_lesson_names_it():
    assert l2_words_in_english("Lito has a friend.", "ceb", names=frozenset({"Lito"})) == []
    assert l2_words_in_english("Lito has a friend.", "ceb", names=frozenset()) == ["lito"]  # control


def test_t8_a_language_with_no_word_table_checks_nothing():
    assert l2_words_in_english("Say it with ako.", "en", names=frozenset()) == []


def _with(story: dict, **fields) -> dict:
    story["drills"][0].update(fields)
    return story


@pytest.mark.parametrize(
    ("story", "message"),
    [
        (
            _with(_story(_ppd3()), instruction_note="A short word like ako moves up."),
            r"drills\[0\]\.instruction_note says 'ako' unmarked",
        ),
        (_with(_story(_ppd7()), instruction="Say it with may."), r"drills\[0\]\.instruction says 'may' unmarked.*can"),
        (
            _with(_story(_ppd3()), shown_english="Huwan has a friend, ako."),
            r"drills\[0\]\.shown_english says 'ako' unmarked",
        ),
        (
            _with(_story(_ppd3()), instruction_note="Not {may} or {ang}."),
            r"instruction_note marks 2 words: one at most",
        ),
        (_with(_story(_ppd3()), instruction_note="Say {wala na}."), r"instruction_note marks 'wala na': one word"),
        (_with(_story(_ppd3()), instruction_note="Say {may."), r"instruction_note has a brace with no pair"),
        (_with(_story(_ppd3()), shown=0), r"drills\[0\]\.shown must be a whole number from 1 to 3"),
        (_with(_story(_ppd3()), shown=4), r"drills\[0\]\.shown must be a whole number from 1 to 3"),
        (_with(_story(_ppd3()), shown=True), r"drills\[0\]\.shown must be a whole number"),
        (_with(_story(_ppd3()), shown="2"), r"drills\[0\]\.shown must be a whole number"),
        (_with(_story(_ppd3()), shown_english=""), r"drills\[0\]\.shown_english must be a non-empty string"),
        (
            _with(_story(_ppd3(shown=None)), shown_english="John has a friend."),
            r"drills\[0\]\.shown_english needs shown",
        ),
        (_with(_story(_ppd7()), shown_english="I have money."), r"drills\[0\]\.shown_english.*substitution"),
    ],
)
def test_t8_refusals_name_what_is_wrong(story, message):
    with pytest.raises(ValueError, match=message):
        validate_story(story, _CEB)


def test_t8_a_name_in_the_drills_own_lines_passes_the_door():
    story = _with(_story(_ppd3()), shown_english="Lito has a friend.")
    validate_story(story, _CEB)  # 'si Lito' is in its steps


def test_t8_the_door_checks_only_with_a_language():
    validate_story(_with(_story(_ppd3()), instruction_note="A short word like ako moves up."))


def test_t8_marked_lines_pass_the_door():
    story = _story(_ppd7(instruction="Make it positive, with {may}.", instruction_note=NOTE_MAY), _ppd3())
    validate_story(story, _CEB)


def test_a_language_with_no_key_phrase_voice_has_no_one_to_say_its_instructions():
    from app.generation.drill_instructions import instruction_voice
    from app.models.language import Language

    voiceless = Language(code="xx", name="Nowhere", native_name="", script="latin", tts_voice_map={"male-1": "v"})
    assert voiceless.key_phrase_voice is None
    with pytest.raises(ValueError, match="Nowhere has no key-phrase voice"):
        instruction_voice(voiceless)
    assert instruction_voice(_CEB) == _K  # control: Cebuano's is Kore


# --- a marked word is no card's take -----------------------------------------


@pytest.mark.parametrize("recorded", [True, False])
def test_a_marked_word_is_not_the_take_of_a_step_that_says_the_same_word(tmp_path, recorded):
    """l03p3's note says {may} in Kore before the learner's cue 'may' in Charon: the card's 'may' is Charon's.

    A card asks for a cue's take with no voice, and the first take of its text answers
    (``section_take``); a marked word, a piece of an English line, must not be one.
    """
    drill = {
        "kind": "substitution",
        "speaker": "male-1",
        "model": "Han er her.",
        "instruction_note": "The word moves after {ikke}.",
        "steps": [{"cue": "ikke", "answer": "Han er ikke her."}],
    }
    section = build_story_drill_section([drill], [], {"male-1": NB_A}, narrator_voice="en-US-JennyNeural", l2_code="no")
    lesson = Lesson(title="Drills", language_code="no", sections=[section])
    for (text, voice, enunciated), path in _instrument_paths(lesson, tmp_path).items():
        if not enunciated:
            path.write_bytes(f"{text}|{voice}".encode())
    assert any(v != NB_A and t == "ikke" for t, v, _ in _instrument_paths(lesson, tmp_path))  # the piece IS a clip
    if recorded:
        record_takes(lesson, cache_dir=tmp_path)
    take = section_take(lesson, "ikke", SectionType.AFFIX_DRILL, cache_dir=tmp_path)
    assert take is not None and take.read_bytes() == f"ikke|{NB_A}".encode()
