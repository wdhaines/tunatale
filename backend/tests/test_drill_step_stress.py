"""A one-word lesson step names its stressed syllable when it is not the default (tunatale-h0q3.10 B3).

The owner's blind labels, 2026-12-06 (A3), on the two lesson voices, single words:

| | last-syllable words (kini kami sila) | next-to-last (dinhi buntag amigo) |
|---|---|---|
| the reading (IPA) | 1 / 12 | 10 / 12 |
| the syllable named in words | 9 / 12 | 6 / 12 |

The naming prompt is the lever for a stress the voice would not put there by
itself, and costs accuracy on the one it would (dinhi named DIN-hi came out
din-HI on 3 of 4 takes). The owner's call the same day: name the syllable only
when it is not the next-to-last. The card's word keeps its own rule (h0q3.39,
measured on the card voice): it names every stress but a next-to-last one on a
word ending in a glottal stop (B2).
"""

from __future__ import annotations

from pathlib import Path

import pytest

from app.audio import render_cost
from app.audio.gemini_tts import GeminiTTSService
from app.audio.pause_calculator import NaturalPauseCalculator
from app.audio.renderer import LessonRenderer
from app.audio.synth_plan import SynthRequest, plan_section, stress_spelling, word_readings
from app.languages import get_phoneme_planner, get_preprocessor, get_tts_locale
from app.models.lesson import Lesson, Phrase, Section, SectionType
from tests.test_renderer_progress import FakeTTS

_VOICE = "ceb-PH-CharonGemini"
_NARRATOR = "en-US-DavisMultilingualNeural"


def _requests(*phrases: Phrase, section_type: SectionType = SectionType.AFFIX_DRILL) -> list[SynthRequest]:
    section = Section(section_type=section_type, phrases=list(phrases))
    return plan_section(
        section,
        "ceb",
        preprocessor=get_preprocessor("ceb"),
        planner=get_phoneme_planner("ceb"),
        locale_for=get_tts_locale,
        slow_word=None,
    )


def _step(text: str, **kw) -> Phrase:
    return Phrase(text=text, voice_id=_VOICE, language_code="ceb", **kw)


# ── the rule ──────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("word", "spelling"),
    [
        ("kini", "ki-NI"),  # kiní
        ("sila", "si-LA"),  # silá
        ("simbahan", "sim-ba-HAN"),  # simbahán
        ("unya", "un-YA"),  # unyâ: last, and a final stop besides
        ("Kini?", "ki-NI"),  # the step's case and punctuation
    ],
)
@pytest.mark.parametrize("section_type", [SectionType.AFFIX_DRILL, SectionType.KEY_PHRASES])
def test_a_one_word_step_stressed_off_the_default_names_its_syllable(word, spelling, section_type):
    [request] = _requests(_step(word), section_type=section_type)
    assert request.stress_spelling == spelling
    assert request.phonemes  # the reading still rides along; the adapter decides which it sends


@pytest.mark.parametrize(
    "word",
    [
        "buntag",  # búntag
        "amigo",  # amígo
        "nako",  # nákò
        "dali",  # dáli and dalî: no stress known
        "ang",  # one syllable
    ],
)
def test_a_one_word_step_on_the_default_stress_or_none_keeps_its_reading(word):
    [request] = _requests(_step(word))
    assert request.stress_spelling is None


def test_a_step_of_several_words_names_nothing():
    """Nothing has measured a syllable named inside a phrase."""
    [request] = _requests(_step("kini sila"))
    assert request.stress_spelling is None
    assert request.phonemes == {"kini": "ki.ˈni", "sila": "si.ˈla"}


def test_a_build_up_piece_names_nothing():
    [request] = _requests(_step("ni", source_word="kini", syllable_span=(1, 2)))
    assert request.stress_spelling is None


@pytest.mark.parametrize("section_type", [SectionType.NATURAL_SPEED, SectionType.SLOW_SPEED])
def test_a_line_names_nothing(section_type):
    [request] = _requests(_step("Kini."), section_type=section_type)
    assert request.stress_spelling is None


def test_the_narrator_s_english_names_nothing():
    [request] = _requests(Phrase(text="Simbahan", voice_id=_NARRATOR, language_code="en"))
    assert request.stress_spelling is None


def test_a_named_step_is_its_own_request():
    """One clip per key: the same word named and unnamed are two clips."""
    named = SynthRequest("kini", _VOICE, "+0%", phonemes={"kini": "ki.ˈni"}, stress_spelling="ki-NI")
    assert named.key != SynthRequest("kini", _VOICE, "+0%", phonemes={"kini": "ki.ˈni"}).key


# ── the shared function: the card's rule ─────────────────────────────────────


def test_the_card_rule_names_a_next_to_last_stress_on_an_open_word():
    """h0q3.39 measured naming on the card voice for every stress; only B2's case gives way."""
    assert stress_spelling("amigo", "ceb", word_readings("amigo", get_phoneme_planner("ceb"))) == "a-MI-go"
    assert stress_spelling("nako", "ceb", word_readings("nako", get_phoneme_planner("ceb"))) is None


def test_a_language_with_no_readings_names_nothing():
    assert stress_spelling("hotell", "no", None) is None


# ── through the renderer and the cost report ─────────────────────────────────


class _SpellingRecordingTTS(FakeTTS):
    def __init__(self) -> None:
        super().__init__()
        self.spellings: dict[str, str | None] = {}

    async def synthesize(self, text, voice_id, output_path, rate="+0%", stress_spelling=None, **kwargs) -> None:
        self.spellings[text] = stress_spelling
        await super().synthesize(text, voice_id, output_path, rate=rate, **kwargs)


async def test_the_renderer_hands_the_named_syllable_to_the_voice(tmp_path):
    tts = _SpellingRecordingTTS()
    lesson = Lesson(
        title="Drill",
        language_code="ceb",
        sections=[Section(section_type=SectionType.AFFIX_DRILL, phrases=[_step("kini"), _step("buntag")])],
    )
    renderer = LessonRenderer(
        tts=tts,
        preprocessors={"ceb": get_preprocessor("ceb")},
        phoneme_planners={"ceb": get_phoneme_planner("ceb")},
        pause_calculator=NaturalPauseCalculator(),
        delivery_codec="wav",
    )
    await renderer.render(lesson, Path(tmp_path) / "out.wav", on_progress=None)
    assert tts.spellings["kini"] == "ki-NI"
    assert tts.spellings["buntag"] is None


def test_the_cost_report_addresses_the_file_the_adapter_writes(tmp_path):
    """The adapter sends the named syllable in place of the reading and keys its file so."""
    gemini = GeminiTTSService(cache_dir=tmp_path)
    [request] = _requests(_step("kini"))
    value = (
        request.text,
        request.voice_id,
        request.rate,
        request.phonemes,
        request.speak_locale,
        request.enunciation,
        request.line,
        request.stressed,
        request.stress_spelling,
        None,
    )
    assert render_cost.gemini_cache_path(gemini, value) == gemini._cache_path(
        "kini", _VOICE, "+0%", None, False, "ki-NI"
    )


def test_a_named_step_is_priced_as_its_own_clip(tmp_path):
    lesson = Lesson(
        title="Drill",
        language_code="ceb",
        sections=[Section(section_type=SectionType.AFFIX_DRILL, phrases=[_step("kini")])],
    )
    cost = render_cost.price_lessons(
        [lesson],
        language_code="ceb",
        preprocessor=get_preprocessor("ceb"),
        planner=get_phoneme_planner("ceb"),
        target_locale=get_tts_locale("ceb"),
        syllabify_fn=None,
        slicer_enabled=False,
        parent_rate="+0%",
        slow_word_fn=None,
        cache_dir=tmp_path,
    )
    assert cost.gemini_misses == 1
    gemini = GeminiTTSService(cache_dir=tmp_path)
    path = gemini._cache_path("kini", _VOICE, "+0%", None, False, "ki-NI")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x")
    again = render_cost.price_lessons(
        [lesson],
        language_code="ceb",
        preprocessor=get_preprocessor("ceb"),
        planner=get_phoneme_planner("ceb"),
        target_locale=get_tts_locale("ceb"),
        syllabify_fn=None,
        slicer_enabled=False,
        parent_rate="+0%",
        slow_word_fn=None,
        cache_dir=tmp_path,
    )
    assert again.gemini_hits == 1
