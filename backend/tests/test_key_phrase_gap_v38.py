"""Key Phrases on a 3.8 lesson leave the learner the room a 2.5 take of the same text did (tunatale-yi7g).

The Key Phrases repeat gap is the clip's own length (1:1). Measured 2026-12-16
on the live Cebuano deck (every lesson's latest cues): a 2.5 Key Phrases clip
lasts 913 ms + 93.4 ms a character (n=2151), a 3.8 one 815 ms + 52.7 ms
(n=395), so 372 of 395 3.8 clips were shorter than a 2.5 take of their text;
at 16-30 characters the median was 1896 ms against 3000. Natural Speed is not
faster on 3.8 at those lengths (2856 vs 2880 ms), so this is Key Phrases' own.
The owner, listening to day 17: "there isn't quite enough space to answer".
"""

from __future__ import annotations

from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from app.audio import gemini_tts, pause_calculator
from app.audio.model_pin import LEGACY_GEMINI_MODEL, pinned_model
from app.audio.pause_calculator import NaturalPauseCalculator
from app.audio.preprocessing.base import TextPreprocessor
from app.audio.renderer import LessonRenderer
from app.models.lesson import Phrase, Section, SectionType
from tests.test_renderer import _make_wav_bytes

_V38 = "gemini-3.8-flash-tts"
_KORE = "ceb-PH-KoreGemini"
_NARRATOR = "en-US-DavisMultilingualNeural"
PHRASE = "Asa man tong baay ni Misis Abellana?"  # day 17's first key phrase, 36 chars


def _legacy_gap_ms(text: str) -> int:
    """What a 2.5 Key Phrases take of *text* lasted: the measured onset plus 2.5's pace."""
    return 900 + int(len(text) / gemini_tts.CHARS_PER_SECOND * 1000)


def _kp(calc, seconds: float, text: str, lang: str = "ceb", *, v38: bool) -> int:
    return calc.get_phrase_pause(
        audio_duration_s=seconds,
        word_count=len(text.split()),
        section_type=SectionType.KEY_PHRASES,
        language_code=lang,
        text=text,
        v38=v38,
    )


@pytest.fixture
def calc():
    return NaturalPauseCalculator()


class TestTheCalculator:
    def test_a_v38_key_phrase_gets_no_less_than_a_legacy_take_of_its_text(self, calc):
        """(a) Day 17's first key phrase: 2568 ms on 3.8, 900 + 3272 for a 2.5 take."""
        assert _kp(calc, 2.568, PHRASE, v38=True) == _legacy_gap_ms(PHRASE) == 4172

    @pytest.mark.parametrize("text", ["ta", "salamat", "Maayong buntag", PHRASE, PHRASE + " " + PHRASE])
    def test_at_every_length(self, calc, text):
        assert _kp(calc, 0.4, text, v38=True) >= _legacy_gap_ms(text)

    def test_a_v38_clip_longer_than_that_keeps_its_own_length(self, calc):
        assert _kp(calc, 6.0, PHRASE, v38=True) == 6000

    def test_a_legacy_lesson_is_paced_by_its_clip_alone(self, calc):
        """(b) 2.5 and every other voice: 1:1, as before."""
        assert _kp(calc, 2.568, PHRASE, v38=False) == 2568

    def test_the_500_ms_floor_stays(self, calc):
        """(c)"""
        assert _kp(calc, 0.2, "ta", v38=False) == 500

    def test_the_narrators_english_keeps_the_base_pause(self, calc):
        assert _kp(calc, 2.0, "Where is Mrs. Abellana's house?", "en", v38=True) == 500

    def test_another_section_is_not_touched(self, calc):
        pause = calc.get_phrase_pause(
            audio_duration_s=1.0,
            word_count=3,
            section_type=SectionType.NATURAL_SPEED,
            language_code="ceb",
            text=PHRASE,
            v38=True,
        )
        assert pause == 500

    def test_the_pace_is_the_legacy_adapters(self):
        """One number: the 2.5 adapter's speaking rate is what the floor is built on."""
        assert pause_calculator._LEGACY_CHARS_PER_SECOND == gemini_tts.CHARS_PER_SECOND


# --- through the assembler: the lesson's pin decides --------------------------


class _NoPre(TextPreprocessor):
    def preprocess(self, text, section_type):
        return text


def _gaps(tmp_path: Path, model: str | None) -> list[int]:
    section = Section(
        section_type=SectionType.KEY_PHRASES,
        phrases=[
            Phrase(text=PHRASE, voice_id=_KORE, language_code="ceb"),
            Phrase(text="Where is Mrs. Abellana's house?", voice_id=_NARRATOR, language_code="en", role="narrator"),
            Phrase(text=PHRASE, voice_id=_KORE, language_code="ceb"),
        ],
    )
    durations = [2400, 2000, 2400]
    files = []
    for i, ms in enumerate(durations):
        path = tmp_path / f"{i}.wav"
        path.write_bytes(_make_wav_bytes(duration_ms=ms))
        files.append(path)
    renderer = LessonRenderer(
        tts=AsyncMock(), preprocessors={"ceb": _NoPre()}, pause_calculator=NaturalPauseCalculator()
    )

    def run():
        audio, cues = renderer._assemble_section_audio(section, files, NaturalPauseCalculator())
        ends = [*(start for _, start, _ in cues[1:]), len(audio.samples)]
        return [round((nxt - end) / audio.rate * 1000) for (_, _, end), nxt in zip(cues, ends, strict=True)]

    if model is None:
        return run()
    with pinned_model(model, "Day 17"):
        return run()


def test_a_lesson_pinned_to_38_gets_the_room(tmp_path):
    assert _gaps(tmp_path, _V38) == [4172, 500, 4172]


@pytest.mark.parametrize("model", [LEGACY_GEMINI_MODEL, None])
def test_a_legacy_or_unpinned_lesson_assembles_as_before(tmp_path, model):
    """(b) The guard: 2.5 lessons, and anything rendered outside a lesson, keep 1:1."""
    assert _gaps(tmp_path, model) == [2400, 500, 2400]


def test_the_pin_reaches_the_assembly_thread(tmp_path):
    """The render assembles in ``asyncio.to_thread``; the pin must cross into it, or nothing changes in a real render."""
    import asyncio

    async def go():
        with pinned_model(_V38, "Day 17"):
            return await asyncio.to_thread(_gaps, tmp_path, None)

    assert asyncio.run(go()) == [4172, 500, 4172]
