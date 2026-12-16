"""A lone English word is as loud as the lesson's other English, and has room to be caught (tunatale-rm9p).

Measured 2026-12-16 on the live Cebuano deck's assembled audio (every lesson's
latest Translated section, 854 English lines in 28 lessons): voiced RMS (20 ms
frames above -50 dBFS) has a median of -19.8 dBFS, and only 4 lines sit more
than 3 dB under it, every one with under 1.5 s of voice. The two worst are
Perla's (Cora's) "Yes." at -31.0 and "O.K." at -26.5 on day 17, the lines the
owner could not catch. Integrated LUFS cannot gate a clip that short, which is
why the per-voice gains (anchored on lines of 1.5 s or more) never saw them.
Those two clips, and Emma's "Who, me?", are also the only ones Azure did not
pad to its usual 1.872 s: 0.70, 0.74 and 0.82 s, against 1.87 for Emma's "Yes.".
"""

from __future__ import annotations

from pathlib import Path
from unittest.mock import AsyncMock

import numpy as np
import pytest
import soundfile as sf

from app.audio.pause_calculator import NaturalPauseCalculator
from app.audio.preprocessing.base import TextPreprocessor
from app.audio.renderer import LessonRenderer
from app.languages import get_language, get_tts_voice_gain_db, known_language_codes
from app.models.lesson import Phrase, Section, SectionType

RATE = 24000
CORA = "en-US-CoraMultilingualNeural"
PLAIN_EN = "en-US-UnmeasuredTestNeural"  # no gain entry: 0 dB, so a clip passes untouched
KORE = "ceb-PH-KoreGemini"


def _clip(
    path: Path, *, lead_ms: int, voiced_ms: int, tail_ms: int, rms_db: float, peak_db: float | None = None
) -> Path:
    """A voiced stretch at *rms_db* between silences; *peak_db* adds one click that loud."""

    def frames(ms: int) -> int:
        return ms * RATE // 1000

    t = np.arange(frames(voiced_ms)) / RATE
    voiced = (10 ** (rms_db / 20) * np.sqrt(2) * np.sin(2 * np.pi * 300 * t)).astype("float32")
    if peak_db is not None:
        voiced[len(voiced) // 2] = 10 ** (peak_db / 20)
    samples = np.concatenate([np.zeros(frames(lead_ms)), voiced, np.zeros(frames(tail_ms))]).astype("float32")
    sf.write(str(path), samples.reshape(-1, 1), RATE, format="WAV", subtype="FLOAT")
    return path


def _voiced_rms_db(samples: np.ndarray) -> float:
    """The measurement above: RMS over the 20 ms frames above -50 dBFS."""
    n = RATE // 50
    f = samples[: len(samples) // n * n].reshape(-1, n).astype(np.float64)
    r = np.sqrt((f**2).mean(axis=1))
    v = r[20 * np.log10(r + 1e-12) > -50]
    return float(20 * np.log10(np.sqrt((v**2).mean())))


class _NoPre(TextPreprocessor):
    def preprocess(self, text, section_type):
        return text


def _assemble(section: Section, files: list[Path]) -> list[np.ndarray]:
    """Each phrase's clip as it lands in the section, then the silence after it."""
    renderer = LessonRenderer(
        tts=AsyncMock(), preprocessors={"ceb": _NoPre()}, pause_calculator=NaturalPauseCalculator()
    )
    parts, _ = renderer._assemble_section_parts(section, files, NaturalPauseCalculator())
    return [p.samples[:, 0] for p in parts]


def _translated(*phrases: Phrase) -> Section:
    return Section(section_type=SectionType.TRANSLATED, phrases=list(phrases))


CEB_LINE = Phrase(text="Oo.", voice_id=KORE, language_code="ceb", role="female-5")


def _yes(voice: str = CORA) -> Phrase:
    return Phrase(text="Yes.", voice_id=voice, language_code="en", role="narrator")


class TestALoneQuietWord:
    def test_is_lifted_to_the_lessons_english_level(self, tmp_path):
        """(a) Cora's "Yes." as day 17 has it: -31.0 dBFS over 200 ms of voice in a 0.70 s clip."""
        ceb = _clip(tmp_path / "c.wav", lead_ms=100, voiced_ms=600, tail_ms=300, rms_db=-20.0)
        yes = _clip(
            tmp_path / "y.wav",
            lead_ms=160,
            voiced_ms=200,
            tail_ms=340,
            rms_db=-31.0 - get_tts_voice_gain_db("en", CORA),
        )

        clip = _assemble(_translated(CEB_LINE, _yes()), [ceb, yes])[2]

        assert abs(_voiced_rms_db(clip) - -20.0) <= 1.0  # X = 1 dB of the target; the lesson median is -19.8
        assert 20 * np.log10(np.abs(clip).max()) <= -1.0

    def test_gets_the_room_a_padded_clip_has(self, tmp_path):
        """A 0.70 s clip runs to Azure's usual 1.872 s; the voice stays where it was, silence after it."""
        yes = _clip(tmp_path / "y.wav", lead_ms=160, voiced_ms=200, tail_ms=340, rms_db=-20.0)

        clip, gap = _assemble(_translated(_yes(PLAIN_EN)), [yes])[:2]

        assert len(clip) == round(1.872 * RATE)
        assert not clip[round(0.7 * RATE) :].any()
        assert len(gap) == round(0.5 * RATE)

    def test_a_loud_click_caps_the_lift(self, tmp_path):
        yes = _clip(tmp_path / "y.wav", lead_ms=160, voiced_ms=200, tail_ms=1512, rms_db=-31.0, peak_db=-6.0)

        clip = _assemble(_translated(_yes(PLAIN_EN)), [yes])[0]

        assert 20 * np.log10(np.abs(clip).max()) == pytest.approx(-1.0, abs=0.01)
        assert _voiced_rms_db(clip) < -20.0


class TestWhatIsLeftAlone:
    def test_an_english_line_at_level_and_length_is_bit_identical(self, tmp_path):
        """(b)"""
        path = _clip(tmp_path / "y.wav", lead_ms=140, voiced_ms=460, tail_ms=1272, rms_db=-20.1)

        clip = _assemble(_translated(_yes(PLAIN_EN)), [path])[0]

        assert np.array_equal(clip, sf.read(str(path), dtype="float32")[0])

    def test_a_word_a_little_under_is_not_touched(self, tmp_path):
        """Inside 3 dB of the target: "She has four children." sits at -22.8 and is not one of the four."""
        path = _clip(tmp_path / "y.wav", lead_ms=140, voiced_ms=460, tail_ms=1272, rms_db=-22.8)

        clip = _assemble(_translated(_yes(PLAIN_EN)), [path])[0]

        assert np.array_equal(clip, sf.read(str(path), dtype="float32")[0])

    def test_a_long_quiet_line_is_the_voice_gains_job(self, tmp_path):
        """1.5 s of voice or more is what the per-voice gains were measured on."""
        path = _clip(tmp_path / "y.wav", lead_ms=140, voiced_ms=1600, tail_ms=300, rms_db=-27.0)

        clip = _assemble(_translated(_yes(PLAIN_EN)), [path])[0]

        assert np.array_equal(clip, sf.read(str(path), dtype="float32")[0])

    def test_a_cebuano_word_is_not_touched(self, tmp_path):
        path = _clip(tmp_path / "c.wav", lead_ms=100, voiced_ms=200, tail_ms=300, rms_db=-31.0)
        line = Phrase(text="Oo.", voice_id="ceb-PH-UnmeasuredGemini", language_code="ceb", role="female-5")

        clip = _assemble(_translated(line), [path])[0]

        assert np.array_equal(clip, sf.read(str(path), dtype="float32")[0])

    def test_the_drill_keeps_its_own_cut(self, tmp_path):
        """The affix drill trims every clip to its voice on purpose; padding it would undo that."""
        path = _clip(tmp_path / "y.wav", lead_ms=160, voiced_ms=200, tail_ms=340, rms_db=-20.0)
        section = Section(section_type=SectionType.AFFIX_DRILL, phrases=[_yes(PLAIN_EN)])

        clip = _assemble(section, [path])[0]

        assert len(clip) < round(0.7 * RATE)

    def test_a_section_with_no_short_quiet_english_assembles_as_before(self, tmp_path):
        """(c) The guard: clips at level and length, concatenated with the pauses as they always were."""
        ceb = _clip(tmp_path / "c.wav", lead_ms=100, voiced_ms=1500, tail_ms=300, rms_db=-20.0)
        en = _clip(tmp_path / "e.wav", lead_ms=140, voiced_ms=900, tail_ms=832, rms_db=-19.5)
        line = Phrase(text="Asa man?", voice_id="ceb-PH-UnmeasuredGemini", language_code="ceb", role="female-5")

        parts = _assemble(_translated(line, _yes(PLAIN_EN)), [ceb, en])

        assert np.array_equal(parts[0], sf.read(str(ceb), dtype="float32")[0])
        assert np.array_equal(parts[2], sf.read(str(en), dtype="float32")[0])
        assert [len(p) for p in parts[1::2]] == [round(0.5 * RATE)] * 2


def test_every_cast_english_voice_has_a_gain_entry():
    """(d) A voice cast for a character's English is measured before it ships (Cora's entry: tunatale-tegj.24)."""
    missing = sorted(
        f"{code}:{role}={voice}"
        for code in known_language_codes()
        for role, voice in get_language(code).tts_en_voice_map.items()
        if voice not in get_language("en").tts_voice_gain_db
    )
    assert missing == []


def test_take_a_role_keeps_the_clip_length_its_turns_are_paced_by(tmp_path):
    path = _clip(tmp_path / "y.wav", lead_ms=160, voiced_ms=200, tail_ms=340, rms_db=-20.0)
    section = Section(section_type=SectionType.TAKE_ROLE, phrases=[_yes(PLAIN_EN)])

    clip = _assemble(section, [path])[0]

    assert len(clip) == round(0.7 * RATE)
