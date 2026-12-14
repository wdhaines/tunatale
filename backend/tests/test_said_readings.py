"""A lesson line read from the spelling its story gives for how it is SAID (tunatale-h0q3.99).

A story may carry, beside a Cebuano line, a ``said`` form: the same words, one for
one, in Wolff's phonemic spelling. The voice is then told the line's reading from
that spelling (Cebu as Sibú, not "Kebu"; siya with its stress) rather than from the
modern letters. Without a ``said`` form, every request is what it was, byte for
byte: other curricula, other languages, and Wolff lessons not yet converted.

Fixtures are Wolff's DICTIONARY forms or invented (his course is all rights
reserved; course-derived spellings stay in lesson data, out of this public repo).
"""

from __future__ import annotations

import pytest

from app.audio.synth_plan import plan_section, said_words
from app.languages import get_phoneme_planner, get_preprocessor, get_slow_word, get_tts_locale
from app.models.lesson import Phrase, Section, SectionType, story_said

_VOICE = "ceb-PH-CharonGemini"
_LINE = "Tua siya didtos Cebu."
_SAID = {_LINE: "túqa siyá dídtus sibú"}


def _plan(section: Section, code: str = "ceb", said: dict[str, str] | None = None):
    return plan_section(
        section,
        code,
        preprocessor=get_preprocessor(code),
        planner=get_phoneme_planner(code),
        locale_for=get_tts_locale,
        slow_word=get_slow_word(code),
        said=said,
    )


def _section(kind: SectionType, *phrases: Phrase) -> Section:
    return Section(section_type=kind, phrases=list(phrases))


def _phrase(text: str, code: str = "ceb", **kw) -> Phrase:
    return Phrase(text=text, voice_id=_VOICE, language_code=code, role="male-1", **kw)


# --- story_said: the spoken text -> its said form, over every part a lesson speaks ---


def test_story_said_collects_lines_key_phrases_and_drill_parts() -> None:
    story = {
        "key_phrases": [{"phrase": "Maayong buntag.", "said": "maqáyung búntag"}, {"phrase": "Oo."}],
        "scenes": [{"lines": [{"text": _LINE, "said": _SAID[_LINE]}, {"text": "Salamat."}]}],
        "drills": [
            {
                "model": "Nia siya.",
                "model_said": "níqa siyá",
                "steps": [
                    {"cue": "si Juan", "cue_said": "si huwán", "answer": "Nia si Juan.", "answer_said": "níqa si huwán"}
                ],
            }
        ],
    }
    assert story_said(story) == {
        "Maayong buntag.": "maqáyung búntag",
        _LINE: _SAID[_LINE],
        "Nia siya.": "níqa siyá",
        "si Juan": "si huwán",
        "Nia si Juan.": "níqa si huwán",
    }


def test_story_said_leaves_out_a_text_said_two_ways() -> None:
    story = {
        "key_phrases": [{"phrase": "Na.", "said": "na"}],
        "scenes": [{"lines": [{"text": "Na.", "said": "naq"}, {"text": _LINE, "said": _SAID[_LINE]}]}],
    }
    assert story_said(story) == {_LINE: _SAID[_LINE]}


def test_story_said_of_a_story_with_none_is_empty() -> None:
    assert story_said({}) == {}
    assert story_said({"scenes": [{"lines": [{"text": _LINE}]}], "drills": [{"steps": [{"cue": "x"}]}]}) == {}


# --- said_words: the lesson's word -> its said form, for a phrase no line names ---


def test_said_words_aligns_each_line_word_for_word() -> None:
    assert said_words(_SAID) == {"tua": "túqa", "siya": "siyá", "didtos": "dídtus", "cebu": "sibú"}


def test_said_words_drops_a_word_said_two_ways_and_a_line_that_does_not_align() -> None:
    said = {"Na siya.": "naq siyá", "Na ko.": "na ku", "Dia siya diri": "díqa siyá"}
    assert said_words(said) == {"siya": "siyá", "ko": "ku"}


# --- plan_section with a said form, one row per path a Cebuano phrase can take ---


def test_a_drill_step_is_read_from_its_said_form() -> None:
    (request,) = _plan(_section(SectionType.KEY_PHRASES, _phrase(_LINE)), said=_SAID)
    assert request.phonemes == {"tua": "ˈtu.ʔa", "siya": "si.ˈja", "didtos": "ˈdid.tos", "cebu": "sɛ.ˈbu"}


def test_a_natural_line_is_read_from_its_said_form_without_the_stress() -> None:
    (request,) = _plan(_section(SectionType.NATURAL_SPEED, _phrase(_LINE)), said=_SAID)
    assert request.phonemes == {"tua": "tu.ʔa", "siya": "si.ja", "didtos": "did.tos", "cebu": "sɛ.bu"}
    assert request.line is True


def test_an_enunciated_line_is_read_from_its_said_form_run_together() -> None:
    (request,) = _plan(_section(SectionType.SLOW_SPEED, _phrase(_LINE)), said=_SAID)
    assert request.phonemes is not None
    assert request.phonemes["cebu"] == "sɛbu"
    assert request.phonemes["tua"] == "tuʔa"


def test_a_chunk_is_read_from_its_words_said_form() -> None:
    chunk = _phrase("bu", source_word="Cebu", syllable_span=(1, 2))
    (request,) = _plan(_section(SectionType.KEY_PHRASES, chunk), said=_SAID)
    assert request.phonemes == {"bu": "ˈbu"}


def test_a_line_no_said_form_names_is_read_word_by_word_from_the_lesson() -> None:
    (request,) = _plan(_section(SectionType.KEY_PHRASES, _phrase("Tua sa Cebu.")), said=_SAID)
    assert request.phonemes is not None
    assert request.phonemes["cebu"] == "sɛ.ˈbu"  # from the lesson's word
    assert request.phonemes["sa"] == _plan(_section(SectionType.KEY_PHRASES, _phrase("sa")))[0].phonemes["sa"]


@pytest.mark.parametrize(
    "kind", [SectionType.KEY_PHRASES, SectionType.NATURAL_SPEED, SectionType.SLOW_SPEED, SectionType.TRANSLATED]
)
def test_without_a_said_form_every_request_is_unchanged(kind: SectionType) -> None:
    """The parity row: an empty map and no map plan the same requests as before."""
    section = _section(kind, _phrase(_LINE), _phrase("bu", source_word="Cebu", syllable_span=(1, 2)))
    assert _plan(section, said={}) == _plan(section) == _plan(section, said=None)
    # control: the map does change this section, so the comparison above can fail
    assert _plan(section, said=_SAID) != _plan(section)


@pytest.mark.parametrize(("code", "text"), [("no", "Jeg venter på flyplassen."), ("sl", "Dober dan! Prosim kavo.")])
def test_another_languages_section_ignores_a_said_map(code: str, text: str) -> None:
    section = _section(SectionType.KEY_PHRASES, Phrase(text=text, voice_id="x", language_code=code))
    assert _plan(section, code, said={text: "anything at all"}) == _plan(section, code)


def test_a_said_form_the_reader_cannot_read_falls_back_to_the_modern_word() -> None:
    (request,) = _plan(_section(SectionType.KEY_PHRASES, _phrase("Cebu")), said={"Cebu": "..."})
    assert request.phonemes == _plan(_section(SectionType.KEY_PHRASES, _phrase("Cebu")))[0].phonemes


# --- Every caller that plans a lesson's sections reads its story's said forms ---


def _ceb_lesson_with_said():
    """A Cebuano lesson built by the real section builders, its story carrying one said line."""
    from app.generation.section_builder import build_natural_speed_section
    from app.languages import get_language
    from app.models.lesson import Lesson

    language = get_language("ceb")
    voices, narrator = language.tts_voice_map, language.tts_voice_map["narrator"]
    scenes = [{"label": "A scene", "lines": [{"speaker": "male-1", "text": _LINE, "translation": "x"}]}]
    sections = [build_natural_speed_section(scenes, voices, narrator, "ceb")]
    story = {"scenes": scenes}
    story["scenes"][0]["lines"][0]["said"] = _SAID[_LINE]
    return Lesson(
        title="A lesson",
        language_code="ceb",
        sections=sections,
        narrator_voice=narrator,
        generation_metadata={"story": story},
    )


@pytest.mark.ffmpeg
async def test_render_and_the_cost_report_both_read_the_said_forms(tmp_path) -> None:
    """``render()`` reads the lesson's said forms, and the report prices the same requests.

    The report and the renderer each derive the map from the lesson; if either
    left it out, a re-render would send hints the report had not priced.
    """
    from app.audio.renderer import build_lesson_renderer
    from app.config import settings
    from tests.test_renderer import _make_wav_bytes
    from tests.test_synth_plan_parity import _reported

    lesson = _ceb_lesson_with_said()
    sent: set[tuple] = set()
    audio = _make_wav_bytes()

    class _Recorder:
        async def synthesize(self, text, voice_id, output_path, rate="+0%", phonemes=None, speak_locale=None,
                             enunciation=None, line=False, stressed=None, stress_spelling=None):  # fmt: skip
            if voice_id != lesson.narrator_voice and phonemes:
                sent.add((text, voice_id, rate, tuple(sorted(phonemes.items())), speak_locale, enunciation, line,
                          stressed, stress_spelling))  # fmt: skip
            output_path.write_bytes(audio)

        async def list_voices(self, language_code=None):
            return []

    renderer = build_lesson_renderer(_Recorder(), ["ceb"], settings)
    paths = [tmp_path / f"s{i}.wav" for i in range(len(lesson.sections))]
    await renderer.render(lesson, None, section_paths=paths)

    readings = {dict(r[3]).get("cebu") for r in sent if r[0] == _LINE}
    assert readings == {"sɛ.bu"}
    assert sent == {r[:9] for r in _reported(lesson) if r[3]}


@pytest.mark.ffmpeg
async def test_a_section_rebuild_reads_the_said_forms(tmp_path, monkeypatch) -> None:
    """``reassemble_lesson_audio`` re-renders a section through ``render_section``: the map goes with it."""
    from app.audio import render_service
    from app.storage.store import ContentStore
    from tests.test_reassemble_lesson import _build_test_lesson, _CountingTTS, _make_fake_renderer, _populate_store

    monkeypatch.setattr(render_service.settings, "audio_dir", tmp_path / "audio")
    lesson = _build_test_lesson()
    lesson.generation_metadata = {"story": {"key_phrases": [{"phrase": _LINE, "said": _SAID[_LINE]}]}}
    store = ContentStore(":memory:")
    audio_dir = tmp_path / "audio"
    _populate_store(store, lesson, audio_dir, [2.0, 5.0, 8.0, 5.0])
    inner = _make_fake_renderer()
    seen: list = []

    class _Spy:
        pause_calculator = inner.pause_calculator

        async def render(self, *a, **kw):
            return await inner.render(*a, **kw)

        async def render_section(self, *a, **kw):
            seen.append(kw.get("said"))
            return await inner.render_section(*a, **kw)

    await render_service.reassemble_lesson_audio(
        store=store, renderer=_Spy(), tts=_CountingTTS(), audio_dir=audio_dir, lesson_id=lesson.title, lesson=lesson
    )
    assert seen and all(s == _SAID for s in seen)


def test_said_words_drops_a_word_said_two_ways_inside_one_line() -> None:
    assert said_words({"Na siya na.": "naq siyá na"}) == {"siya": "siyá"}


def test_a_planner_asked_for_stress_in_lines_keeps_the_said_forms_stress() -> None:
    from app.audio.spelled_ipa import SpelledPhonemePlanner
    from app.plugins.languages.ceb.phoneme_plan import wolff_reading

    def planner(stress: bool) -> SpelledPhonemePlanner:
        return SpelledPhonemePlanner({}, {}, lambda w: [w], syllable_break=".", said_reading=wolff_reading,
                                     said_line_stress=stress)  # fmt: skip

    assert planner(True).plan_said_line_word("sibú") == "si.ˈbu"
    assert planner(False).plan_said_line_word("sibú") == "si.bu"
