"""LessonRenderer integration tests — base + chunk planner (stage 2d)."""

import asyncio
import contextlib
import subprocess
import time
import wave
from io import BytesIO
from pathlib import Path
from unittest.mock import AsyncMock

import numpy as np
import pytest
import soundfile as sf

from app.audio.cues import Cue
from app.audio.pause_calculator import NaturalPauseCalculator
from app.audio.renderer import LessonRenderer
from app.languages import get_tts_voice_gain_db
from app.models.lesson import KeyPhraseInfo, Lesson, Phrase, Section, SectionType
from app.plugins.languages.sl.preprocessor import SlovenePreprocessor

# Shells out to a real ffmpeg binary. CI's two hostile-timezone jobs deselect
# these with -m "not ffmpeg" so they need no ffmpeg install; see
# pyproject.toml [tool.pytest.ini_options] markers.
pytestmark = pytest.mark.ffmpeg

# Shared test helpers
_PHRASE_RATE = 11025
_PHRASE_DURATION_MS = 200
_PHRASE_FRAMES = round(_PHRASE_DURATION_MS / 1000 * _PHRASE_RATE)


def _make_wav_bytes(duration_ms: int = 100, rate: int = 11025, marker: float = 0.0) -> bytes:
    """Generate minimal WAV bytes via soundfile.

    When *marker* is non-zero every sample equals *marker*, making it
    detectable in the concatenated buffer.  Default (0.0) is silent audio.
    """
    buf = BytesIO()
    frames = round(duration_ms / 1000 * rate)
    sf.write(buf, np.full((frames, 1), marker, dtype="float32"), rate, format="WAV", subtype="PCM_16")
    return buf.getvalue()


def _minimal_lesson() -> Lesson:
    return Lesson(
        title="Test",
        language_code="sl",
        sections=[
            Section(
                section_type=SectionType.NATURAL_SPEED,
                phrases=[
                    Phrase(text="dober dan", voice_id="sl-SI-PetraNeural", language_code="sl"),
                    Phrase(text="hvala", voice_id="sl-SI-PetraNeural", language_code="sl"),
                ],
            )
        ],
    )


def _make_renderer(mock_tts):
    return LessonRenderer(
        tts=mock_tts,
        preprocessors={"sl": SlovenePreprocessor()},
        pause_calculator=NaturalPauseCalculator(),
    )


class TestLessonRenderer:
    """Tests for LessonRenderer end-to-end rendering behaviour."""

    async def test_render_produces_output_file(self, tmp_path):
        """render() writes a file to the output path."""
        lesson = _minimal_lesson()
        fake_audio = _make_wav_bytes()

        mock_tts = AsyncMock()

        async def fake_synthesize(
            text,
            voice_id,
            output_path,
            rate="+0%",
            phonemes=None,
            speak_locale=None,
            enunciation=None,
            line=False,
            stressed=None,
            stress_spelling=None,
        ):
            output_path.write_bytes(fake_audio)

        mock_tts.synthesize = fake_synthesize

        rdr = _make_renderer(mock_tts)
        output = tmp_path / "lesson.wav"
        await rdr.render(lesson, output)

        assert output.exists()
        assert output.stat().st_size > 0

    async def test_render_raises_on_unconfigured_language(self, tmp_path):
        """render() raises when the lesson's language has no configured preprocessor,
        rather than silently substituting an arbitrary one (weakness #4, Phase 2a — the
        old ``.get(code, next(iter(...)))`` fallback masked a language mismatch)."""
        lesson = Lesson(
            title="Test",
            language_code="no",
            sections=[
                Section(
                    section_type=SectionType.NATURAL_SPEED,
                    phrases=[Phrase(text="hei", voice_id="nb-NO-PernilleNeural", language_code="no")],
                )
            ],
        )

        async def fake_synthesize(
            text,
            voice_id,
            output_path,
            rate="+0%",
            phonemes=None,
            speak_locale=None,
            enunciation=None,
            line=False,
            stressed=None,
            stress_spelling=None,
        ):
            output_path.write_bytes(_make_wav_bytes())

        mock_tts = AsyncMock()
        mock_tts.synthesize = fake_synthesize

        rdr = _make_renderer(mock_tts)  # preprocessors={"sl": ...} only — no "no"
        with pytest.raises(ValueError, match="preprocessor"):
            await rdr.render(lesson, tmp_path / "out.wav")

    async def test_render_produces_valid_wav(self, tmp_path):
        """render() output is a valid WAV file with audio frames."""
        lesson = _minimal_lesson()
        fake_audio = _make_wav_bytes(duration_ms=200)

        mock_tts = AsyncMock()

        async def fake_synthesize(
            text,
            voice_id,
            output_path,
            rate="+0%",
            phonemes=None,
            speak_locale=None,
            enunciation=None,
            line=False,
            stressed=None,
            stress_spelling=None,
        ):
            output_path.write_bytes(fake_audio)

        mock_tts.synthesize = fake_synthesize

        rdr = _make_renderer(mock_tts)
        output = tmp_path / "lesson.wav"
        await rdr.render(lesson, output)

        with wave.open(str(output), "rb") as wf:
            assert wf.getnframes() > 0
            assert wf.getnchannels() >= 1
            assert wf.getframerate() > 0

    async def test_render_opus_produces_compressed_ogg_output(self, tmp_path):
        """delivery_codec='opus' writes an Ogg-framed file far smaller than WAV."""
        lesson = _minimal_lesson()
        fake_audio = _make_wav_bytes(duration_ms=500)

        async def fake_synthesize(
            text,
            voice_id,
            output_path,
            rate="+0%",
            phonemes=None,
            speak_locale=None,
            enunciation=None,
            line=False,
            stressed=None,
            stress_spelling=None,
        ):
            output_path.write_bytes(fake_audio)

        mock_tts = AsyncMock()
        mock_tts.synthesize = fake_synthesize

        # WAV baseline for size comparison
        wav_rdr = LessonRenderer(
            tts=mock_tts,
            preprocessors={"sl": SlovenePreprocessor()},
            pause_calculator=NaturalPauseCalculator(),
        )
        wav_out = tmp_path / "lesson.wav"
        await wav_rdr.render(lesson, wav_out)

        opus_rdr = LessonRenderer(
            tts=mock_tts,
            preprocessors={"sl": SlovenePreprocessor()},
            pause_calculator=NaturalPauseCalculator(),
            delivery_codec="opus",
            delivery_bitrate="28k",
        )
        opus_out = tmp_path / "lesson.opus"
        await opus_rdr.render(lesson, opus_out)

        data = opus_out.read_bytes()
        assert data[:4] == b"OggS"
        assert len(data) < wav_out.stat().st_size

    async def test_render_opus_section_files_are_compressed(self, tmp_path):
        """Per-section files honour the delivery codec too."""
        lesson = _minimal_lesson()
        fake_audio = _make_wav_bytes(duration_ms=300)

        async def fake_synthesize(
            text,
            voice_id,
            output_path,
            rate="+0%",
            phonemes=None,
            speak_locale=None,
            enunciation=None,
            line=False,
            stressed=None,
            stress_spelling=None,
        ):
            output_path.write_bytes(fake_audio)

        mock_tts = AsyncMock()
        mock_tts.synthesize = fake_synthesize

        rdr = LessonRenderer(
            tts=mock_tts,
            preprocessors={"sl": SlovenePreprocessor()},
            pause_calculator=NaturalPauseCalculator(),
            delivery_codec="opus",
        )
        section_paths = [tmp_path / f"s{i}.opus" for i in range(len(lesson.sections))]
        await rdr.render(lesson, tmp_path / "full.opus", section_paths=section_paths)

        for sp in section_paths:
            assert sp.read_bytes()[:4] == b"OggS"

    async def test_render_calls_tts_for_each_phrase(self, tmp_path):
        """render() calls synthesize once per phrase plus once for the lesson title."""
        lesson = _minimal_lesson()
        fake_audio = _make_wav_bytes()

        synthesize_calls = []

        async def fake_synthesize(
            text,
            voice_id,
            output_path,
            rate="+0%",
            phonemes=None,
            speak_locale=None,
            enunciation=None,
            line=False,
            stressed=None,
            stress_spelling=None,
        ):
            synthesize_calls.append(text)
            output_path.write_bytes(fake_audio)

        mock_tts = AsyncMock()
        mock_tts.synthesize = fake_synthesize

        rdr = _make_renderer(mock_tts)
        await rdr.render(lesson, tmp_path / "out.wav")

        phrase_count = sum(len(s.phrases) for s in lesson.sections)
        assert len(synthesize_calls) == phrase_count + 1  # +1 for lesson title

    async def test_render_reuses_synthesis_across_sections(self, tmp_path):
        """A phrase appearing in multiple sections is synthesized once and reused.

        The translated (L2→EN) and en_translated (EN→L2) sections share the same
        L2 line and English translation audio; the renderer must not re-run TTS
        for identical (processed_text, voice, rate) inputs.
        """
        from app.generation.section_builder import (
            build_en_translated_section,
            build_translated_section,
        )

        scenes = [{"label": "Cafe", "lines": [{"speaker": "female-1", "text": "Dober dan", "translation": "Good day"}]}]
        voice_map = {"narrator": "en-US-GuyNeural", "female-1": "sl-SI-PetraNeural"}
        lesson = Lesson(
            title="T",
            language_code="sl",
            sections=[
                build_translated_section(scenes, voice_map, "en-US-GuyNeural", "sl"),
                build_en_translated_section(scenes, voice_map, "en-US-GuyNeural", "sl"),
            ],
        )

        calls: list[tuple[str, str, str]] = []

        async def fake_synthesize(
            text,
            voice_id,
            output_path,
            rate="+0%",
            phonemes=None,
            speak_locale=None,
            enunciation=None,
            line=False,
            stressed=None,
            stress_spelling=None,
        ):
            calls.append((text, voice_id, rate))
            output_path.write_bytes(_make_wav_bytes())

        mock_tts = AsyncMock()
        mock_tts.synthesize = fake_synthesize

        rdr = _make_renderer(mock_tts)
        await rdr.render(lesson, tmp_path / "out.wav")

        # Each unique (text, voice, rate) triple is synthesized exactly once.
        assert len(calls) == len(set(calls))
        # Dedup actually happened: fewer calls than the raw phrase count.
        total_phrases = sum(len(s.phrases) for s in lesson.sections)
        assert len(calls) < total_phrases + 1  # +1 title
        # The shared L2 line (only user of the female-1 voice) is synthesized once,
        # though it appears in both sections.
        assert sum(1 for (_t, v, _r) in calls if v == "sl-SI-PetraNeural") == 1

    async def test_render_speaks_lesson_title_first(self, tmp_path):
        """render() synthesizes the lesson title as the very first TTS call."""
        lesson = _minimal_lesson()
        fake_audio = _make_wav_bytes()

        synthesize_calls = []

        async def fake_synthesize(
            text,
            voice_id,
            output_path,
            rate="+0%",
            phonemes=None,
            speak_locale=None,
            enunciation=None,
            line=False,
            stressed=None,
            stress_spelling=None,
        ):
            synthesize_calls.append((text, voice_id))
            output_path.write_bytes(fake_audio)

        mock_tts = AsyncMock()
        mock_tts.synthesize = fake_synthesize

        rdr = _make_renderer(mock_tts)
        await rdr.render(lesson, tmp_path / "out.wav")

        assert synthesize_calls[0][0] == lesson.title
        assert synthesize_calls[0][1] == lesson.narrator_voice

    async def test_render_section_skips_silence_when_pause_is_zero(self, tmp_path):
        """_render_section skips adding silence when pause_ms == 0 (81->70 False branch)."""
        from unittest.mock import MagicMock

        lesson = _minimal_lesson()
        fake_audio = _make_wav_bytes()

        async def fake_synthesize(
            text,
            voice_id,
            output_path,
            rate="+0%",
            phonemes=None,
            speak_locale=None,
            enunciation=None,
            line=False,
            stressed=None,
            stress_spelling=None,
        ):
            output_path.write_bytes(fake_audio)

        mock_tts = AsyncMock()
        mock_tts.synthesize = fake_synthesize

        # Use a pause calculator that always returns 0
        zero_calc = MagicMock()
        zero_calc.get_phrase_pause.return_value = 0
        zero_calc.get_section_boundary_pause.return_value = 0

        rdr = LessonRenderer(
            tts=mock_tts,
            preprocessors={"sl": SlovenePreprocessor()},
            pause_calculator=zero_calc,
        )
        output = tmp_path / "nopause.wav"
        await rdr.render(lesson, output)
        assert output.exists()

    async def test_render_passes_phrase_rate_to_tts(self, tmp_path):
        """render() uses phrase.rate rather than hardcoding '+0%'."""
        lesson = Lesson(
            title="Test",
            language_code="sl",
            sections=[
                Section(
                    section_type=SectionType.NATURAL_SPEED,
                    phrases=[Phrase(text="hvala", voice_id="sl-SI-PetraNeural", language_code="sl", rate="-20%")],
                )
            ],
        )
        fake_audio = _make_wav_bytes()
        rate_calls = []

        async def fake_synthesize(
            text,
            voice_id,
            output_path,
            rate="+0%",
            phonemes=None,
            speak_locale=None,
            enunciation=None,
            line=False,
            stressed=None,
            stress_spelling=None,
        ):
            rate_calls.append((text, rate))
            output_path.write_bytes(fake_audio)

        mock_tts = AsyncMock()
        mock_tts.synthesize = fake_synthesize

        rdr = _make_renderer(mock_tts)
        await rdr.render(lesson, tmp_path / "out.wav")

        # Find the call for the phrase (not the title)
        phrase_call = next(c for c in rate_calls if c[0] == "hvala")
        assert phrase_call[1] == "-20%"

    async def test_render_raises_on_mismatched_rates_within_one_section(self, tmp_path):
        """A mismatch BETWEEN PHRASES, which is a different guard from the one
        above (bd tunatale-rwkz.2).

        The full-lesson export no longer concatenates, so the title-vs-sections
        case is now refused by the streaming writer. ``_concat`` still assembles
        each section from its phrases, and this is what still reaches its check —
        without this test that branch goes uncovered and the phrase-level
        mismatch would be free to ship.
        """
        lesson = _minimal_lesson()

        async def fake_synthesize(
            text,
            voice_id,
            output_path,
            rate="+0%",
            phonemes=None,
            speak_locale=None,
            enunciation=None,
            line=False,
            stressed=None,
            stress_spelling=None,
        ):
            sample_rate = 22050 if "hvala" in text else 11025
            output_path.write_bytes(_make_wav_bytes(rate=sample_rate))

        mock_tts = AsyncMock()
        mock_tts.synthesize = fake_synthesize
        rdr = _make_renderer(mock_tts)

        with pytest.raises(ValueError, match="mismatched"):
            await rdr.render(lesson, tmp_path / "lesson.wav")

    async def test_render_raises_on_mismatched_sample_rates(self, tmp_path):
        """Mismatched sample rates fail loudly rather than silently re-speeding.

        pydub's ``+`` used to implicitly resample (``_sync``) and hide a format
        mismatch; the soundfile/numpy assembly asserts a uniform rate instead.
        """
        lesson = _minimal_lesson()

        async def fake_synthesize(
            text,
            voice_id,
            output_path,
            rate="+0%",
            phonemes=None,
            speak_locale=None,
            enunciation=None,
            line=False,
            stressed=None,
            stress_spelling=None,
        ):
            # Title at 22.05 kHz, phrases at 11.025 kHz → mismatch in the full mix.
            sample_rate = 22050 if text == lesson.title else 11025
            output_path.write_bytes(_make_wav_bytes(rate=sample_rate))

        mock_tts = AsyncMock()
        mock_tts.synthesize = fake_synthesize

        rdr = _make_renderer(mock_tts)
        with pytest.raises(ValueError, match="mismatched"):
            await rdr.render(lesson, tmp_path / "out.wav")


class TestLessonRendererSectionOutput:
    """Tests for per-section file generation."""

    def _make_multi_section_lesson(self):
        return Lesson(
            title="Day 1: Test",
            language_code="sl",
            sections=[
                Section(
                    section_type=SectionType.KEY_PHRASES,
                    phrases=[Phrase(text="Key Phrases", voice_id="en-US-GuyNeural", language_code="en")],
                ),
                Section(
                    section_type=SectionType.NATURAL_SPEED,
                    phrases=[Phrase(text="dober dan", voice_id="sl-SI-PetraNeural", language_code="sl")],
                ),
            ],
        )

    async def test_render_produces_section_files(self, tmp_path):
        """render() writes one WAV per section when section_paths are provided."""
        lesson = self._make_multi_section_lesson()
        fake_audio = _make_wav_bytes(100)
        mock_tts = AsyncMock()

        async def fake_synthesize(
            text,
            voice_id,
            output_path,
            rate="+0%",
            phonemes=None,
            speak_locale=None,
            enunciation=None,
            line=False,
            stressed=None,
            stress_spelling=None,
        ):
            output_path.write_bytes(fake_audio)

        mock_tts.synthesize = fake_synthesize
        rdr = _make_renderer(mock_tts)

        full_path = tmp_path / "full.wav"
        section_paths = [tmp_path / f"s{i}.wav" for i in range(len(lesson.sections))]
        await rdr.render(lesson, full_path, section_paths=section_paths)

        for sp in section_paths:
            assert sp.exists(), f"{sp} not found"
            assert sp.stat().st_size > 0

    async def test_section_files_are_valid_wavs(self, tmp_path):
        """Each per-section file produced by render() is a valid WAV."""
        import wave

        lesson = self._make_multi_section_lesson()
        fake_audio = _make_wav_bytes(100)
        mock_tts = AsyncMock()

        async def fake_synthesize(
            text,
            voice_id,
            output_path,
            rate="+0%",
            phonemes=None,
            speak_locale=None,
            enunciation=None,
            line=False,
            stressed=None,
            stress_spelling=None,
        ):
            output_path.write_bytes(fake_audio)

        mock_tts.synthesize = fake_synthesize
        rdr = _make_renderer(mock_tts)

        full_path = tmp_path / "full.wav"
        section_paths = [tmp_path / f"s{i}.wav" for i in range(len(lesson.sections))]
        await rdr.render(lesson, full_path, section_paths=section_paths)

        for sp in section_paths:
            with wave.open(str(sp), "rb") as wf:
                assert wf.getnframes() > 0

    async def test_section_file_count_matches_sections(self, tmp_path):
        """render() creates exactly len(lesson.sections) section files."""
        lesson = self._make_multi_section_lesson()
        fake_audio = _make_wav_bytes(100)
        mock_tts = AsyncMock()

        async def fake_synthesize(
            text,
            voice_id,
            output_path,
            rate="+0%",
            phonemes=None,
            speak_locale=None,
            enunciation=None,
            line=False,
            stressed=None,
            stress_spelling=None,
        ):
            output_path.write_bytes(fake_audio)

        mock_tts.synthesize = fake_synthesize
        rdr = _make_renderer(mock_tts)

        full_path = tmp_path / "full.wav"
        section_paths = [tmp_path / f"s{i}.wav" for i in range(len(lesson.sections))]
        await rdr.render(lesson, full_path, section_paths=section_paths)

        assert len(section_paths) == len(lesson.sections)
        assert all(sp.exists() for sp in section_paths)

    async def test_full_wav_longer_than_section_files(self, tmp_path):
        """Full lesson WAV includes title + boundary silences so it's longer than any single section."""
        lesson = self._make_multi_section_lesson()
        fake_audio = _make_wav_bytes(200)
        mock_tts = AsyncMock()

        async def fake_synthesize(
            text,
            voice_id,
            output_path,
            rate="+0%",
            phonemes=None,
            speak_locale=None,
            enunciation=None,
            line=False,
            stressed=None,
            stress_spelling=None,
        ):
            output_path.write_bytes(fake_audio)

        mock_tts.synthesize = fake_synthesize
        rdr = _make_renderer(mock_tts)

        full_path = tmp_path / "full.wav"
        section_paths = [tmp_path / f"s{i}.wav" for i in range(len(lesson.sections))]
        await rdr.render(lesson, full_path, section_paths=section_paths)

        with wave.open(str(full_path), "rb") as wf:
            full_duration = wf.getnframes() / wf.getframerate()
        for sp in section_paths:
            with wave.open(str(sp), "rb") as wf:
                sec_duration = wf.getnframes() / wf.getframerate()
            assert full_duration > sec_duration, "Full WAV should be longer than individual section"

    async def test_render_without_output_path_writes_only_sections(self, tmp_path):
        """render(lesson, None) produces the section files and nothing else.

        The full-lesson encode is ~140s of a 345s render and nothing consumes
        the file, so the whole point is that it is not written. "Nothing else"
        is checked by listing the directory rather than by asserting the one
        path is absent: a stray export under a different name would pass that.
        """
        lesson = self._make_multi_section_lesson()
        fake_audio = _make_wav_bytes(100)
        mock_tts = AsyncMock()

        async def fake_synthesize(
            text,
            voice_id,
            output_path,
            rate="+0%",
            phonemes=None,
            speak_locale=None,
            enunciation=None,
            line=False,
            stressed=None,
            stress_spelling=None,
        ):
            output_path.write_bytes(fake_audio)

        mock_tts.synthesize = fake_synthesize
        rdr = _make_renderer(mock_tts)

        section_paths = [tmp_path / f"s{i}.wav" for i in range(len(lesson.sections))]
        cues = await rdr.render(lesson, None, section_paths=section_paths)

        # FILES only: an autouse conftest fixture parks a tt-media/ dir in
        # tmp_path, the same exclusion test_data_snapshot.py documents.
        written = sorted(p.name for p in tmp_path.iterdir() if p.is_file())
        assert written == sorted(p.name for p in section_paths), f"extra files: {written}"
        assert all(sp.exists() and sp.stat().st_size > 0 for sp in section_paths)
        assert cues, "a render with no full file still returns its cue manifest"

    async def test_render_without_output_path_returns_the_same_cues(self, tmp_path):
        """The timeline is a property of the lesson, not of the file: it must not
        shift by a frame when the full export is skipped."""
        lesson = self._make_multi_section_lesson()
        fake_audio = _make_wav_bytes(100)
        mock_tts = AsyncMock()

        async def fake_synthesize(
            text,
            voice_id,
            output_path,
            rate="+0%",
            phonemes=None,
            speak_locale=None,
            enunciation=None,
            line=False,
            stressed=None,
            stress_spelling=None,
        ):
            output_path.write_bytes(fake_audio)

        mock_tts.synthesize = fake_synthesize
        rdr = _make_renderer(mock_tts)

        with_full = await rdr.render(
            lesson,
            tmp_path / "full.wav",
            section_paths=[tmp_path / f"f{i}.wav" for i in range(len(lesson.sections))],
        )
        without_full = await rdr.render(
            lesson,
            None,
            section_paths=[tmp_path / f"n{i}.wav" for i in range(len(lesson.sections))],
        )
        assert without_full == with_full

    async def test_render_without_output_path_or_sections_raises(self, tmp_path):
        """Nothing deliverable would be written, so this is a caller bug."""
        lesson = _minimal_lesson()
        fake_audio = _make_wav_bytes(100)
        mock_tts = AsyncMock()
        synthesized: list[str] = []

        async def fake_synthesize(
            text,
            voice_id,
            output_path,
            rate="+0%",
            phonemes=None,
            speak_locale=None,
            enunciation=None,
            line=False,
            stressed=None,
            stress_spelling=None,
        ):
            synthesized.append(text)
            output_path.write_bytes(fake_audio)

        mock_tts.synthesize = fake_synthesize
        rdr = _make_renderer(mock_tts)

        with pytest.raises(ValueError):
            await rdr.render(lesson, None)
        assert synthesized == [], "a whole render was paid for and then thrown away"

    async def test_render_without_section_paths_still_works(self, tmp_path):
        """render() with no section_paths kwarg still produces the full WAV (backward compat)."""
        lesson = _minimal_lesson()
        fake_audio = _make_wav_bytes(100)
        mock_tts = AsyncMock()

        async def fake_synthesize(
            text,
            voice_id,
            output_path,
            rate="+0%",
            phonemes=None,
            speak_locale=None,
            enunciation=None,
            line=False,
            stressed=None,
            stress_spelling=None,
        ):
            output_path.write_bytes(fake_audio)

        mock_tts.synthesize = fake_synthesize
        rdr = _make_renderer(mock_tts)

        output = tmp_path / "lesson.wav"
        await rdr.render(lesson, output)  # no section_paths kwarg
        assert output.exists()


class TestLessonNarratorVoice:
    """Tests for Lesson.narrator_voice serialization."""

    def test_narrator_voice_default(self):
        """Lesson.narrator_voice defaults to en-US-DavisMultilingualNeural (tunatale-ucpg)."""
        lesson = Lesson(title="X", language_code="sl")
        assert lesson.narrator_voice == "en-US-DavisMultilingualNeural"

    def test_narrator_voice_serialization(self):
        """narrator_voice roundtrips through to_json/from_json."""
        lesson = Lesson(title="X", language_code="sl", narrator_voice="en-US-AriaNeural")
        restored = Lesson.from_json(lesson.to_json())
        assert restored.narrator_voice == "en-US-AriaNeural"


def _gained_marker(marker: float, code: str, voice_id: str) -> float:
    """The amplitude a constant-*marker* clip has AFTER the per-voice gain.

    These cue tests locate each clip by its unique constant sample value, so
    the per-voice loudness gain (``renderer._apply_voice_gain``) scales the very
    value they search for. Scaling the expectation keeps the tests about CUE
    ARITHMETIC — which a gain cannot move, because it changes amplitude and not
    sample count — and makes them prove that too. Controlled 2026-09-13: with
    every ``sl`` gain zeroed both tests pass untouched, which is what identified
    the marker scaling rather than a timing regression as the cause.
    """
    return marker * 10 ** (get_tts_voice_gain_db(code, voice_id) / 20)


class TestLessonRendererCues:
    """Tests that render() returns accurate cue offsets.

    Offsets are validated against MEASURED sample positions in the actual WAV
    buffer (not re-derived from the same arithmetic).
    """

    def _make_rendered_lesson(self, lesson: Lesson) -> Lesson:
        """Create a standardised multi-section lesson for cue tests."""
        return lesson

    def _measure_clip_starts(self, samples: np.ndarray, rate: int, markers: list[float]) -> list[int]:
        """Scan *samples* for transitions to each *marker* value.

        Returns list of frame positions (0 = not found) in the same order as
        *markers*. Each marker value is a constant written into its clip.
        """
        positions: list[int] = []
        search_from = 0
        for marker in markers:
            mask = np.abs(samples[search_from:, 0] - marker) < 0.001
            matches = np.where(mask)[0]
            if len(matches) == 0:
                positions.append(0)
            else:
                frame = search_from + matches[0]
                positions.append(frame)
                search_from = frame + 1
        return positions

    async def test_render_returns_cue_list(self, tmp_path):
        """render() returns a non-empty list of Cue objects."""
        lesson = Lesson(
            title="Cue Test",
            language_code="sl",
            sections=[
                Section(
                    section_type=SectionType.NATURAL_SPEED,
                    phrases=[Phrase(text="zdravo", voice_id="sl-SI-PetraNeural", language_code="sl")],
                ),
            ],
        )
        fake_audio = _make_wav_bytes(duration_ms=_PHRASE_DURATION_MS, marker=0.1)
        mock_tts = AsyncMock()

        async def fake_synth(
            text,
            voice_id,
            output_path,
            rate="+0%",
            phonemes=None,
            speak_locale=None,
            enunciation=None,
            line=False,
            stressed=None,
            stress_spelling=None,
        ):
            output_path.write_bytes(fake_audio)

        mock_tts.synthesize = fake_synth
        rdr = LessonRenderer(
            tts=mock_tts,
            preprocessors={"sl": SlovenePreprocessor()},
            pause_calculator=NaturalPauseCalculator(),
        )
        output = tmp_path / "lesson.wav"
        cues = await rdr.render(lesson, output)

        assert isinstance(cues, list)
        assert len(cues) > 0
        assert isinstance(cues[0], Cue)

    async def test_render_cues_title_first_at_frame_zero(self, tmp_path):
        """First cue is the lesson title starting at frame 0."""
        lesson = Lesson(title="Start Here", language_code="sl")
        mock_tts = AsyncMock()

        async def fake_synth(
            text,
            voice_id,
            output_path,
            rate="+0%",
            phonemes=None,
            speak_locale=None,
            enunciation=None,
            line=False,
            stressed=None,
            stress_spelling=None,
        ):
            output_path.write_bytes(_make_wav_bytes(duration_ms=_PHRASE_DURATION_MS, marker=0.1))

        mock_tts.synthesize = fake_synth
        rdr = LessonRenderer(
            tts=mock_tts,
            preprocessors={"sl": SlovenePreprocessor()},
            pause_calculator=NaturalPauseCalculator(),
        )
        output = tmp_path / "lesson.wav"
        cues = await rdr.render(lesson, output)

        assert cues[0].section_index is None
        assert cues[0].phrase_index == 0
        assert cues[0].start_ms == 0

    async def test_render_cue_offsets_match_measured_buffer(self, tmp_path):
        """Cue start_ms/end_ms match positions measured in the actual WAV buffer.

        Each fake clip uses a unique non-zero sample value so the test can
        locate it in the concatenated output.
        """
        lesson = Lesson(
            title="Match Me",
            language_code="sl",
            sections=[
                Section(
                    section_type=SectionType.NATURAL_SPEED,
                    phrases=[
                        Phrase(text="eno", voice_id="sl-SI-PetraNeural", language_code="sl"),
                        Phrase(text="dve", voice_id="sl-SI-PetraNeural", language_code="sl"),
                    ],
                ),
            ],
        )

        # Assign a unique marker AND a unique duration for each clip in render
        # order — varied durations mean a systematic end-frame bug (e.g. end
        # computed as start + constant) cannot hide behind uniform clips.
        all_phrases: list[dict] = [
            {
                "key": (None, 0),
                "text": lesson.title,
                "marker": 0.1,
                "duration_ms": 150,
                "voice_id": lesson.narrator_voice,
                # The title is English text, so its gain resolves in the "en"
                # table, not the lesson's (tunatale-ucpg).
                "code": "en",
            },
        ]
        for sec_idx, sec in enumerate(lesson.sections):
            for ph_idx, _ in enumerate(sec.phrases):
                n = len(all_phrases)
                all_phrases.append(
                    {
                        "key": (sec_idx, ph_idx),
                        "text": sec.phrases[ph_idx].text,
                        "marker": 0.1 * (n + 1),
                        "duration_ms": 150 + 70 * n,
                        "voice_id": sec.phrases[ph_idx].voice_id,
                        "code": sec.phrases[ph_idx].language_code,
                    }
                )

        # Lookup by (section_idx, phrase_idx) — synthesis is concurrent, so the
        # clip identity must come from the temp-file path, not call order.
        by_key: dict[tuple[int | None, int], dict] = {p["key"]: p for p in all_phrases}

        async def fake_synth(
            text,
            voice_id,
            output_path,
            rate="+0%",
            phonemes=None,
            speak_locale=None,
            enunciation=None,
            line=False,
            stressed=None,
            stress_spelling=None,
        ):
            stem = output_path.stem
            if stem == "title":
                spec = by_key[(None, 0)]
            else:
                # s{section_idx}_p{phrase_idx}
                parts = stem.split("_")
                spec = by_key[(int(parts[0][1:]), int(parts[1][1:]))]
            output_path.write_bytes(_make_wav_bytes(duration_ms=spec["duration_ms"], marker=spec["marker"]))

        mock_tts = AsyncMock()
        mock_tts.synthesize = fake_synth
        rdr = LessonRenderer(
            tts=mock_tts,
            preprocessors={"sl": SlovenePreprocessor()},
            pause_calculator=NaturalPauseCalculator(),
        )
        output = tmp_path / "lesson.wav"
        cues = await rdr.render(lesson, output)

        # Read the actual output buffer
        buf, buf_rate = sf.read(str(output), dtype="float32", always_2d=True)

        # Every cue must be locatable in the buffer as a contiguous run of its
        # marker value, and BOTH start_ms and end_ms must match the measured
        # run. No skips — an unfound marker is a failure, not a pass.
        assert len(cues) == len(all_phrases)
        for i, cue in enumerate(cues):
            spec = all_phrases[i]
            # The per-voice gain scales the constant this search looks for.
            expected_marker = _gained_marker(spec["marker"], spec["code"], spec["voice_id"])
            idx = np.where(np.abs(buf[:, 0] - expected_marker) < 0.003)[0]
            assert len(idx) > 0, f"Cue {i} '{cue.text}': marker {expected_marker} not found in buffer"
            assert idx[-1] - idx[0] + 1 == len(idx), f"Cue {i} '{cue.text}': marker run not contiguous"

            measured_start_ms = round(idx[0] / buf_rate * 1000)
            measured_end_ms = round((idx[-1] + 1) / buf_rate * 1000)
            assert abs(cue.start_ms - measured_start_ms) <= 2, (
                f"Cue {i} '{cue.text}': expected start_ms ≈ {measured_start_ms}, got {cue.start_ms}"
            )
            assert abs(cue.end_ms - measured_end_ms) <= 2, (
                f"Cue {i} '{cue.text}': expected end_ms ≈ {measured_end_ms}, got {cue.end_ms}"
            )

    async def test_render_cues_include_boundary_silence_in_offsets(self, tmp_path):
        """Cue offsets account for the 3000ms boundary silence between sections."""
        lesson = Lesson(
            title="B",
            language_code="sl",
            sections=[
                Section(
                    section_type=SectionType.NATURAL_SPEED,
                    phrases=[Phrase(text="prvi", voice_id="sl-SI-PetraNeural", language_code="sl")],
                ),
                Section(
                    section_type=SectionType.NATURAL_SPEED,
                    phrases=[Phrase(text="drugi", voice_id="sl-SI-PetraNeural", language_code="sl")],
                ),
            ],
        )

        markers: dict[str, float] = {"B": 0.1, "prvi": 0.2, "drugi": 0.3}

        async def fake_synth(
            text,
            voice_id,
            output_path,
            rate="+0%",
            phonemes=None,
            speak_locale=None,
            enunciation=None,
            line=False,
            stressed=None,
            stress_spelling=None,
        ):
            marker = markers.get(text, 0.5)
            output_path.write_bytes(_make_wav_bytes(duration_ms=_PHRASE_DURATION_MS, marker=marker))

        mock_tts = AsyncMock()
        mock_tts.synthesize = fake_synth
        rdr = LessonRenderer(
            tts=mock_tts,
            preprocessors={"sl": SlovenePreprocessor()},
            pause_calculator=NaturalPauseCalculator(),
        )
        output = tmp_path / "lesson.wav"
        cues = await rdr.render(lesson, output)

        buf, buf_rate = sf.read(str(output), dtype="float32", always_2d=True)

        # Measure the three markers
        measured = self._measure_clip_starts(
            buf,
            buf_rate,
            [
                _gained_marker(0.1, "en", lesson.narrator_voice),
                _gained_marker(0.2, lesson.language_code, "sl-SI-PetraNeural"),
                _gained_marker(0.3, lesson.language_code, "sl-SI-PetraNeural"),
            ],
        )

        # Each cue's start must match its measured buffer position (title at 0;
        # the other two found strictly after it — 0 would mean "not found").
        assert cues[0].start_ms == 0
        assert measured[1] > 0 and measured[2] > 0, "section markers not found in buffer"
        for cue, frame in zip(cues[1:3], measured[1:3], strict=True):
            assert abs(cue.start_ms - round(frame / buf_rate * 1000)) <= 2, (
                f"'{cue.text}': start_ms {cue.start_ms} vs measured {round(frame / buf_rate * 1000)}"
            )

        # Second section should start well after first + pause + boundary
        # The boundary is 3000ms, which at 11025 Hz = ~33075 frames
        boundary_frames = round(3000 / 1000 * buf_rate)
        gap = measured[2] - measured[1]
        # Expected: 200ms clip + pause + 3000ms boundary
        expected_gap_frames = _PHRASE_FRAMES + round(500 / 1000 * buf_rate) + boundary_frames  # ~500ms pause for L2
        assert abs(gap - expected_gap_frames) <= 100, (
            f"Gap between sections ≈ {gap} frames, expected ≈ {expected_gap_frames}"
        )

    async def test_render_existing_callers_still_work(self, tmp_path):
        """Callers that ignore the return value still get a valid WAV file."""
        lesson = Lesson(
            title="Compat",
            language_code="sl",
            sections=[
                Section(
                    section_type=SectionType.NATURAL_SPEED,
                    phrases=[Phrase(text="test", voice_id="sl-SI-PetraNeural", language_code="sl")],
                ),
            ],
        )
        fake_audio = _make_wav_bytes()
        mock_tts = AsyncMock()

        async def fake_synth(
            text,
            voice_id,
            output_path,
            rate="+0%",
            phonemes=None,
            speak_locale=None,
            enunciation=None,
            line=False,
            stressed=None,
            stress_spelling=None,
        ):
            output_path.write_bytes(fake_audio)

        mock_tts.synthesize = fake_synth
        rdr = LessonRenderer(
            tts=mock_tts,
            preprocessors={"sl": SlovenePreprocessor()},
            pause_calculator=NaturalPauseCalculator(),
        )
        output = tmp_path / "lesson.wav"
        _ = await rdr.render(lesson, output)  # ignore return value
        assert output.exists()
        assert output.stat().st_size > 0


class TestEventLoopResponsiveness:
    """Guardrail: ``LessonRenderer`` must not block the asyncio event loop.

    Without ``asyncio.to_thread`` offloading, synchronous file I/O (soundfile
    reads/writes, ffmpeg subprocess calls) starves concurrent coroutines.

    The measurement is taken INSIDE the faked encode, by the encode itself. Two
    earlier shapes of this test measured from outside and each went wrong:

    * a tick counter read after the render was decorative — ``asyncio.sleep``
      timers fire in real time and accumulate post-hoc, masking the blocking;
    * a monitor thread sampling a wall-clock window (0.2 s to 0.8 s after the
      start) was right only while the encode outlasted that window. It stopped
      doing so when a render with no section paths stopped encoding section
      files: one 0.25 s encode left about 80 ms of overlap, after which the
      test's own ``monitor_thread.join()`` blocked the loop. On an idle machine
      80 ms is seven ticks and passes; at load 18 it was fewer than three, and
      the gate went red on a tree whose renderer had not changed
      (tunatale-a0yw, 2026-10-06).
    """

    async def test_render_does_not_block_event_loop(self, tmp_path, monkeypatch):
        """The loop keeps ticking for as long as the encode is running.

        A slow fake stands at the ffmpeg boundary. While it "encodes" it reads
        the ticker before and after its own sleep — so the window IS the encode,
        whatever the machine is doing and however long the rest of the render
        takes. Offloaded, the fake runs on a worker thread and the loop ticks
        behind it. Not offloaded, the fake runs on the loop's own thread, the
        loop cannot tick at all while it sleeps, and the difference is zero.
        """
        phrases_per_section = 8
        lesson = Lesson(
            title="Guardrail Test",
            language_code="sl",
            sections=[
                Section(
                    section_type=SectionType.NATURAL_SPEED,
                    phrases=[
                        Phrase(text=f"fraza {j}", voice_id="sl-SI-PetraNeural", language_code="sl")
                        for j in range(phrases_per_section)
                    ],
                )
                for _ in range(5)  # 5 sections × 8 phrases = 40 phrases
            ],
        )
        fake_audio = _make_wav_bytes(duration_ms=100)

        mock_tts = AsyncMock()

        async def fake_synthesize(
            text,
            voice_id,
            output_path,
            rate="+0%",
            phonemes=None,
            speak_locale=None,
            enunciation=None,
            line=False,
            stressed=None,
            stress_spelling=None,
        ):
            output_path.write_bytes(fake_audio)

        mock_tts.synthesize = fake_synthesize

        ticks = 0
        ticks_during_encode: list[int] = []

        def slow_encode() -> None:
            """Stand in for ffmpeg: take a while, and count the loop's ticks meanwhile."""
            before = ticks
            time.sleep(0.5)
            ticks_during_encode.append(ticks - before)

        # Faked at the subprocess.Popen / subprocess.run boundary.
        def fake_run(cmd, *args, **kwargs):
            slow_encode()
            return subprocess.CompletedProcess(args=cmd, returncode=0, stdout=b"faked opus data")

        class _SlowPopen:
            """⚠️ Popen is faked TOO, and without it this test silently stops
            testing anything (bd tunatale-rwkz.2).

            The full-lesson export streams through ``subprocess.Popen`` now, not
            ``subprocess.run``, so faking only ``run`` left the encode fast and
            unmeasured. The assertion below that an encode was seen at all is
            what turns that from a silent pass into a failure: a green here
            means nothing unless the fake covers the boundary the code uses.
            """

            def __init__(self, cmd, *args, **kwargs):
                self.returncode = 0
                self.stdin = BytesIO()
                self.stderr = BytesIO(b"")
                # A pid above every platform's pid_max, so the spawn helper's
                # renice raises ESRCH and takes its documented "priority is an
                # optimisation" path. Deliberately NOT this process's own pid:
                # that would renice the pytest worker for the rest of the run.
                self.pid = 2**31 - 1

            def communicate(self, input=None):  # noqa: A002 - matches Popen's signature
                # encode_audio moved to Popen+communicate so its child could be
                # reniced; without this the fake loses the buffered path and the
                # test measures a real, fast ffmpeg instead of a slow one.
                slow_encode()
                return b"faked opus data", b""

            def wait(self):
                slow_encode()
                return 0

            def kill(self):  # pragma: no cover - only the mono guard calls this
                pass

        monkeypatch.setattr(subprocess, "run", fake_run)
        monkeypatch.setattr(subprocess, "Popen", _SlowPopen)

        rdr = LessonRenderer(
            tts=mock_tts,
            preprocessors={"sl": SlovenePreprocessor()},
            pause_calculator=NaturalPauseCalculator(),
            delivery_codec="opus",
        )
        output = tmp_path / "lesson.opus"

        async def ticker():
            nonlocal ticks
            while True:
                await asyncio.sleep(0.01)
                ticks += 1

        ticker_task = asyncio.create_task(ticker())

        await rdr.render(lesson, output)

        ticker_task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await ticker_task

        assert ticks_during_encode, (
            "No encode was seen: the fake no longer stands at the boundary the renderer "
            "uses, so nothing about the event loop was measured"
        )
        # 0.5 s of encode is fifty ticks on an idle machine. Three leaves room
        # for a starved one and is still infinitely more than a blocked loop's
        # zero.
        assert min(ticks_during_encode) >= 3, (
            "Event loop was blocked during render — the ticker stalled while an encode ran. "
            "Without to_thread offloading the sync subprocess calls starve the loop "
            f"(ticks during each encode: {ticks_during_encode})"
        )


# ---------------------------------------------------------------------------
# Stage 2c: Phoneme planner integration
# ---------------------------------------------------------------------------


class _StubChunkPlanner:
    """Deterministic chunk planner for renderer tests.

    Maps sub-word chunks to IPA: for a given source word and span, returns
    the chunk text uppercased as IPA (deterministic, easy to assert on).
    """

    def plan_chunk(
        self, source_word: str, span: tuple[int, int], upos: str | None = None, chunk_text: str | None = None
    ) -> str | None:
        # Return the span's "IPA" as a deterministic string
        return f"{source_word[span[0] : span[1]].upper()}"


class _NoneChunkPlanner:
    """Chunk planner that always returns None (simulates a language with no lexicon data)."""

    def plan_chunk(
        self, source_word: str, span: tuple[int, int], upos: str | None = None, chunk_text: str | None = None
    ) -> str | None:
        return None


def _no_lesson() -> Lesson:
    """A Norwegian KEY_PHRASES section for stage 2d renderer tests.

    Stage 2d inverts 2c: sub-word chunks (with source_word + syllable_span)
    get IPA from plan_chunk; whole phrases and whole words get None.

    The English title "Natural Speed" is an English phrase that WOULD resolve
    against the Norwegian lexicon — the leak guard has something real to catch.

    Structure per key phrase: 1 whole-word L2, 1 EN translation, 2 L2 repeats,
    then sub-word breakdown chunks carrying source_word + syllable_span.

    "hei" has no sub-word chunks (monosyllabic). "hagen" has 2 sub-word chunks:
    span (1,2) and span (0,1). The _StubChunkPlanner maps these to deterministic
    IPA strings for assertion.
    """
    l2, en = "nb-NO-PernilleNeural", "en-US-GuyNeural"

    def _l2(text: str, **kw) -> Phrase:
        return Phrase(text=text, voice_id=l2, language_code="no", **kw)

    def _en(text: str) -> Phrase:
        return Phrase(text=text, voice_id=en, language_code="en", role="narrator")

    return Lesson(
        title="Day 1",
        language_code="no",
        sections=[
            Section(
                section_type=SectionType.KEY_PHRASES,
                phrases=[
                    _en("Natural Speed"),
                    # key phrase 1: "hei" — monosyllabic, no sub-word chunks
                    _l2("hei"),
                    _en("hello"),
                    _l2("hei"),
                    _l2("hei"),
                    # key phrase 2: "hagen" — 2 sub-word chunks with provenance
                    _l2("hagen"),
                    _en("the garden"),
                    _l2("hagen"),
                    _l2("gen", source_word="hagen", syllable_span=(1, 2)),
                    _l2("ha", source_word="hagen", syllable_span=(0, 1)),
                    # ONE closing rung. This fixture used to carry two, mirroring
                    # a builder that appended the whole phrase twice; the cue
                    # manifest derives its expected count from
                    # build_word_breakdown_spans, so the stale copy made
                    # cues.py raise "1 extra phrases remain".
                    _l2("hagen"),
                ],
            )
        ],
        key_phrases=[
            KeyPhraseInfo(phrase="hei", translation="hello"),
            KeyPhraseInfo(phrase="hagen", translation="the garden"),
        ],
    )


class TestRendererPhonemePlanner:
    """Stage 2d: chunk planner wiring into the renderer.

    2d inverts 2c: sub-word chunks (with source_word + syllable_span) get IPA
    from plan_chunk; whole phrases and whole words get None. The section-type
    gate is removed — planning applies to any phrase with provenance, regardless
    of section type.
    """

    async def test_sub_word_chunk_gets_ipa(self, tmp_path):
        """A sub-word chunk (source_word + syllable_span) gets phonemes={text: ipa}."""
        from app.audio.preprocessing.base import TextPreprocessor

        lesson = _no_lesson()
        fake_audio = _make_wav_bytes()

        synth_kwargs: list[dict] = []

        async def fake_synthesize(
            text,
            voice_id,
            output_path,
            rate="+0%",
            phonemes=None,
            speak_locale=None,
            enunciation=None,
            line=False,
            stressed=None,
            stress_spelling=None,
        ):
            synth_kwargs.append({"text": text, "phonemes": phonemes})
            output_path.write_bytes(fake_audio)

        mock_tts = AsyncMock()
        mock_tts.synthesize = fake_synthesize

        class _NoPre(TextPreprocessor):
            def preprocess(self, text, section_type):
                return text

        rdr = LessonRenderer(
            tts=mock_tts,
            preprocessors={"no": _NoPre()},
            pause_calculator=NaturalPauseCalculator(),
            phoneme_planners={"no": _StubChunkPlanner()},
        )
        output = tmp_path / "out.wav"
        await rdr.render(lesson, output)

        # The two sub-word chunks: "gen" (hagen span 1,2) and "ha" (hagen span 0,1)
        gen_calls = [c for c in synth_kwargs if c["text"] == "gen"]
        ha_calls = [c for c in synth_kwargs if c["text"] == "ha"]
        assert len(gen_calls) == 1
        assert gen_calls[0]["phonemes"] is not None
        assert isinstance(gen_calls[0]["phonemes"], dict)
        assert len(ha_calls) == 1
        assert ha_calls[0]["phonemes"] is not None

    async def test_whole_phrase_gets_none(self, tmp_path):
        """A whole L2 phrase (no source_word) gets phonemes=None."""
        from app.audio.preprocessing.base import TextPreprocessor

        lesson = _no_lesson()
        fake_audio = _make_wav_bytes()

        synth_kwargs: list[dict] = []

        async def fake_synthesize(
            text,
            voice_id,
            output_path,
            rate="+0%",
            phonemes=None,
            speak_locale=None,
            enunciation=None,
            line=False,
            stressed=None,
            stress_spelling=None,
        ):
            synth_kwargs.append({"text": text, "phonemes": phonemes})
            output_path.write_bytes(fake_audio)

        mock_tts = AsyncMock()
        mock_tts.synthesize = fake_synthesize

        class _NoPre(TextPreprocessor):
            def preprocess(self, text, section_type):
                return text

        rdr = LessonRenderer(
            tts=mock_tts,
            preprocessors={"no": _NoPre()},
            pause_calculator=NaturalPauseCalculator(),
            phoneme_planners={"no": _StubChunkPlanner()},
        )
        output = tmp_path / "out.wav"
        await rdr.render(lesson, output)

        # Whole-word phrases: "hei" and "hagen" — no source_word, so None
        hei_calls = [c for c in synth_kwargs if c["text"] == "hei"]
        hagen_calls = [c for c in synth_kwargs if c["text"] == "hagen"]
        assert len(hei_calls) >= 1
        for c in hei_calls:
            assert c["phonemes"] is None
        assert len(hagen_calls) >= 1
        for c in hagen_calls:
            assert c["phonemes"] is None

    async def test_language_without_planner_gets_none(self, tmp_path):
        """A language with no planner passes phonemes=None to every phrase."""
        lesson = _minimal_lesson()  # language_code="sl"
        fake_audio = _make_wav_bytes()

        synth_kwargs: list[dict] = []

        async def fake_synthesize(
            text,
            voice_id,
            output_path,
            rate="+0%",
            phonemes=None,
            speak_locale=None,
            enunciation=None,
            line=False,
            stressed=None,
            stress_spelling=None,
        ):
            synth_kwargs.append({"text": text, "phonemes": phonemes})
            output_path.write_bytes(fake_audio)

        mock_tts = AsyncMock()
        mock_tts.synthesize = fake_synthesize

        rdr = _make_renderer(mock_tts)
        # No phoneme_planners dict at all — sl has no planner
        output = tmp_path / "out.wav"
        await rdr.render(lesson, output)

        phrase_calls = [c for c in synth_kwargs if c["text"] != lesson.title]
        for c in phrase_calls:
            assert c["phonemes"] is None

    async def test_en_narrator_gets_none(self, tmp_path):
        """An English narrator phrase gets phonemes=None (language guard)."""
        from app.audio.preprocessing.base import TextPreprocessor

        lesson = _no_lesson()
        fake_audio = _make_wav_bytes()

        synth_kwargs: list[dict] = []

        async def fake_synthesize(
            text,
            voice_id,
            output_path,
            rate="+0%",
            phonemes=None,
            speak_locale=None,
            enunciation=None,
            line=False,
            stressed=None,
            stress_spelling=None,
        ):
            synth_kwargs.append({"text": text, "phonemes": phonemes})
            output_path.write_bytes(fake_audio)

        mock_tts = AsyncMock()
        mock_tts.synthesize = fake_synthesize

        class _NoPre(TextPreprocessor):
            def preprocess(self, text, section_type):
                return text

        rdr = LessonRenderer(
            tts=mock_tts,
            preprocessors={"no": _NoPre()},
            pause_calculator=NaturalPauseCalculator(),
            phoneme_planners={"no": _StubChunkPlanner()},
        )
        output = tmp_path / "out.wav"
        await rdr.render(lesson, output)

        en_calls = [c for c in synth_kwargs if c["text"] == "Natural Speed"]
        assert len(en_calls) == 1
        assert en_calls[0]["phonemes"] is None

    async def test_lesson_title_has_no_phonemes(self, tmp_path):
        """The lesson title is synthesized with no phonemes at all."""
        from app.audio.preprocessing.base import TextPreprocessor

        lesson = _no_lesson()
        fake_audio = _make_wav_bytes()

        synth_kwargs: list[dict] = []

        async def fake_synthesize(
            text,
            voice_id,
            output_path,
            rate="+0%",
            phonemes=None,
            speak_locale=None,
            enunciation=None,
            line=False,
            stressed=None,
            stress_spelling=None,
        ):
            synth_kwargs.append({"text": text, "voice_id": voice_id, "phonemes": phonemes})
            output_path.write_bytes(fake_audio)

        mock_tts = AsyncMock()
        mock_tts.synthesize = fake_synthesize

        class _NoPre(TextPreprocessor):
            def preprocess(self, text, section_type):
                return text

        rdr = LessonRenderer(
            tts=mock_tts,
            preprocessors={"no": _NoPre()},
            pause_calculator=NaturalPauseCalculator(),
            phoneme_planners={"no": _StubChunkPlanner()},
        )
        output = tmp_path / "out.wav"
        await rdr.render(lesson, output)

        title_calls = [c for c in synth_kwargs if c["text"] == lesson.title]
        assert len(title_calls) == 1
        assert title_calls[0]["phonemes"] is None
        assert title_calls[0]["voice_id"] == lesson.narrator_voice

    async def test_same_text_whole_word_and_sub_word_gets_two_clips(self, tmp_path):
        """A whole-word phrase and a sub-word chunk sharing text get different audio.

        The memo key includes phonemes, so a whole-word chunk (None) and a
        sub-word chunk (with IPA) sharing text/voice/rate must not collapse.
        """
        from app.audio.preprocessing.base import TextPreprocessor

        l2, en = "nb-NO-PernilleNeural", "en-US-GuyNeural"
        lesson = Lesson(
            title="Day 1",
            language_code="no",
            sections=[
                Section(
                    section_type=SectionType.KEY_PHRASES,
                    phrases=[
                        Phrase(text="Key Phrases", voice_id=en, language_code="en", role="narrator"),
                        # Whole-word phrase: no source_word → None
                        Phrase(text="hagen", voice_id=l2, language_code="no"),
                        Phrase(text="the garden", voice_id=en, language_code="en", role="narrator"),
                        Phrase(text="hagen", voice_id=l2, language_code="no"),
                        # Sub-word chunk sharing voice/rate but different fate
                        Phrase(
                            text="gen",
                            voice_id=l2,
                            language_code="no",
                            source_word="hagen",
                            syllable_span=(1, 2),
                        ),
                        Phrase(
                            text="ha",
                            voice_id=l2,
                            language_code="no",
                            source_word="hagen",
                            syllable_span=(0, 1),
                        ),
                        # ONE closing rung — see the shared fixture above.
                        Phrase(text="hagen", voice_id=l2, language_code="no"),
                    ],
                )
            ],
            key_phrases=[KeyPhraseInfo(phrase="hagen", translation="the garden")],
        )
        fake_audio = _make_wav_bytes()
        synth_kwargs: list[dict] = []

        async def fake_synthesize(
            text,
            voice_id,
            output_path,
            rate="+0%",
            phonemes=None,
            speak_locale=None,
            enunciation=None,
            line=False,
            stressed=None,
            stress_spelling=None,
        ):
            synth_kwargs.append({"text": text, "phonemes": dict(phonemes) if phonemes else None})
            output_path.write_bytes(fake_audio)

        mock_tts = AsyncMock()
        mock_tts.synthesize = fake_synthesize

        class _NoPre(TextPreprocessor):
            def preprocess(self, text, section_type):
                return text

        rdr = LessonRenderer(
            tts=mock_tts,
            preprocessors={"no": _NoPre()},
            pause_calculator=NaturalPauseCalculator(),
            phoneme_planners={"no": _StubChunkPlanner()},
        )
        await rdr.render(lesson, tmp_path / "out.wav")

        # "hagen" whole word → None, "gen" sub-word → IPA — different keys
        hagen_calls = [c for c in synth_kwargs if c["text"] == "hagen"]
        gen_calls = [c for c in synth_kwargs if c["text"] == "gen"]
        assert len(hagen_calls) == 1
        assert hagen_calls[0]["phonemes"] is None
        assert len(gen_calls) == 1
        assert gen_calls[0]["phonemes"] is not None

    async def test_narrative_sections_no_sub_word_chunks_get_none(self, tmp_path):
        """A natural-speed section with no provenance chunks gets phonemes=None.

        Sub-word chunks only appear in KEY_PHRASES breakdowns. A
        NATURAL_SPEED section with plain phrases has no source_word on any
        phrase, so every phrase gets None.
        """
        from app.audio.preprocessing.base import TextPreprocessor

        lesson = Lesson(
            title="Day 1",
            language_code="no",
            sections=[
                Section(
                    section_type=SectionType.NATURAL_SPEED,
                    phrases=[Phrase(text="hei", voice_id="nb-NO-PernilleNeural", language_code="no")],
                )
            ],
        )
        fake_audio = _make_wav_bytes()
        synth_kwargs: list[dict] = []

        async def fake_synthesize(
            text,
            voice_id,
            output_path,
            rate="+0%",
            phonemes=None,
            speak_locale=None,
            enunciation=None,
            line=False,
            stressed=None,
            stress_spelling=None,
        ):
            synth_kwargs.append({"text": text, "phonemes": phonemes})
            output_path.write_bytes(fake_audio)

        mock_tts = AsyncMock()
        mock_tts.synthesize = fake_synthesize

        class _NoPre(TextPreprocessor):
            def preprocess(self, text, section_type):
                return text

        rdr = LessonRenderer(
            tts=mock_tts,
            preprocessors={"no": _NoPre()},
            pause_calculator=NaturalPauseCalculator(),
            phoneme_planners={"no": _StubChunkPlanner()},
        )
        await rdr.render(lesson, tmp_path / "out.wav")

        hei = [c for c in synth_kwargs if c["text"] == "hei"]
        assert len(hei) == 1
        assert hei[0]["phonemes"] is None

    async def test_chunk_planner_called_per_sub_word_chunk(self, tmp_path):
        """plan_chunk is called once per sub-word chunk with correct args."""
        from app.audio.preprocessing.base import TextPreprocessor

        call_args: list[tuple[str, tuple[int, int]]] = []

        class _RecordingPlanner:
            def plan_chunk(
                self, source_word: str, span: tuple[int, int], upos: str | None = None, chunk_text: str | None = None
            ) -> str | None:
                call_args.append((source_word, span))
                return f"IPA_{source_word}_{span[0]}_{span[1]}"

        lesson = _no_lesson()
        fake_audio = _make_wav_bytes()

        synth_calls: list[dict] = []

        async def fake_synthesize(
            text,
            voice_id,
            output_path,
            rate="+0%",
            phonemes=None,
            speak_locale=None,
            enunciation=None,
            line=False,
            stressed=None,
            stress_spelling=None,
        ):
            synth_calls.append({"text": text, "phonemes": dict(phonemes) if phonemes else None})
            output_path.write_bytes(fake_audio)

        mock_tts = AsyncMock()
        mock_tts.synthesize = fake_synthesize

        class _NoPre(TextPreprocessor):
            def preprocess(self, text, section_type):
                return text

        rdr = LessonRenderer(
            tts=mock_tts,
            preprocessors={"no": _NoPre()},
            pause_calculator=NaturalPauseCalculator(),
            phoneme_planners={"no": _RecordingPlanner()},
        )
        output = tmp_path / "out.wav"
        await rdr.render(lesson, output)

        # Two sub-word chunks: "gen" (hagen, 1,2) and "ha" (hagen, 0,1)
        assert call_args == [("hagen", (1, 2)), ("hagen", (0, 1))]

        # Both sub-word chunks got IPA
        gen_calls = [c for c in synth_calls if c["text"] == "gen"]
        ha_calls = [c for c in synth_calls if c["text"] == "ha"]
        assert len(gen_calls) == 1
        assert gen_calls[0]["phonemes"] == {"gen": "IPA_hagen_1_2"}
        assert len(ha_calls) == 1
        assert ha_calls[0]["phonemes"] == {"ha": "IPA_hagen_0_1"}

    async def test_ipa_chunk_not_sliced(self, tmp_path):
        """A chunk that received IPA must NOT be sliced.

        The slicer replaces audio with a cut from a whole-word parent render,
        which would discard the IPA. This is a sabotage-drill test: verify
        that IPA-bearing indices are excluded from slicing.
        """
        from app.audio.preprocessing.base import TextPreprocessor
        from app.audio.slicer import SliceSpec

        lesson = Lesson(
            title="Day 1",
            language_code="no",
            sections=[
                Section(
                    section_type=SectionType.KEY_PHRASES,
                    phrases=[
                        Phrase(
                            text="ha",
                            voice_id="nb-NO-PernilleNeural",
                            language_code="no",
                            source_word="hagen",
                            syllable_span=(0, 1),
                        ),
                    ],
                )
            ],
        )
        fake_audio = _make_wav_bytes()
        sliced_audio = _make_wav_bytes(marker=0.99)

        async def fake_synthesize(
            text,
            voice_id,
            output_path,
            rate="+0%",
            phonemes=None,
            speak_locale=None,
            enunciation=None,
            line=False,
            stressed=None,
            stress_spelling=None,
        ):
            output_path.write_bytes(fake_audio)

        mock_tts = AsyncMock()
        mock_tts.synthesize = fake_synthesize

        class _NoPre(TextPreprocessor):
            def preprocess(self, text, section_type):
                return text

        # A slicer that would always slice, and records what it was asked for.
        sliced_words: list[str] = []

        class _FakeSlicer:
            async def slice_to_file(self, spec: SliceSpec, output_path: Path) -> bool:
                sliced_words.append(spec.word)
                output_path.write_bytes(sliced_audio)
                return True

        rdr = LessonRenderer(
            tts=mock_tts,
            preprocessors={"no": _NoPre()},
            pause_calculator=NaturalPauseCalculator(),
            phoneme_planners={"no": _StubChunkPlanner()},
            slicers={"no": _FakeSlicer()},
        )
        output = tmp_path / "out.wav"
        await rdr.render(lesson, output)

        # NEGATIVE: the IPA-bearing chunk was never offered to the slicer.
        assert sliced_words == [], f"an IPA-bearing chunk was sliced, discarding its IPA: {sliced_words}"

        # POSITIVE CONTROL: the same lesson with a planner that declines IS
        # sliced — so the assertion above is about the bypass, not about the
        # slicer being unreachable in this fixture.
        sliced_words.clear()
        rdr_plain = LessonRenderer(
            tts=mock_tts,
            preprocessors={"no": _NoPre()},
            pause_calculator=NaturalPauseCalculator(),
            phoneme_planners={"no": _NoneChunkPlanner()},
            slicers={"no": _FakeSlicer()},
        )
        await rdr_plain.render(lesson, tmp_path / "out_plain.wav")
        assert sliced_words == ["hagen"], "the control did not slice; the fixture cannot reach the slicer"


class TestAboveSyllableInvariant:
    """tunatale-3q0u: nothing above the syllable may move.

    Stated as a property rather than as examples: every phrase that is NOT a
    provenance-carrying SUB-WORD chunk must reach the TTS with phonemes=None
    AND resolve to the same cache key it had before <phoneme> existed — so its
    already-rendered clip is still found and its audio is byte-identical.

    The per-case tests above each pin one phrase. This pins the whole lesson,
    which is what makes the claim checkable in one pass instead of by listening.
    It uses the REAL planner over a fixture lexicon, not _StubChunkPlanner:
    the stub answers every span, including whole-word ones, so the whole-word
    refusal (plan_chunk gate 2) would be supplied by the stub rather than tested.
    A whole-word span WITH provenance is the case that matters here — real
    lessons emit them ('personen', span (0,3)) and they are above the syllable.
    """

    async def test_every_non_subword_phrase_keeps_its_pre_ipa_cache_key(self, tmp_path: Path) -> None:
        import gzip

        from app.audio.azure_tts import AzureTTSService
        from app.audio.preprocessing.base import TextPreprocessor
        from app.plugins.languages.no.lexicon import build_lexicon_db
        from app.plugins.languages.no.norwegian_breakdown import flat_syllables
        from app.plugins.languages.no.phoneme_plan import NorwegianPhonemePlanner

        gz = tmp_path / "fixture.tsv.gz"
        gz.write_bytes(gzip.compress(b'hagen\tNN\t"hA:$g@n\t1\n', mtime=0))
        db = tmp_path / "lexicon.sqlite3"
        build_lexicon_db(gz, db)

        lesson = _no_lesson()
        # Give an EXISTING whole-word rung its provenance rather than adding a
        # phrase: the key-phrase cue arithmetic is 2 + len(breakdown) and would
        # reject an extra one. A whole-word span WITH provenance is the case
        # that matters — real lessons emit it ('personen', span (0,3)), it is
        # above the syllable, and a stub planner would silently answer it.
        whole_word_rung = next(
            p for p in reversed(lesson.sections[0].phrases) if p.text == "hagen" and p.source_word is None
        )
        whole_word_rung.source_word = "hagen"
        whole_word_rung.syllable_span = (0, 2)

        fake_audio = _make_wav_bytes()
        seen: list[dict] = []

        async def fake_synthesize(
            text,
            voice_id,
            output_path,
            rate="+0%",
            phonemes=None,
            speak_locale=None,
            enunciation=None,
            line=False,
            stressed=None,
            stress_spelling=None,
        ):
            seen.append({"text": text, "voice": voice_id, "rate": rate, "phonemes": phonemes})
            output_path.write_bytes(fake_audio)

        mock_tts = AsyncMock()
        mock_tts.synthesize = fake_synthesize

        class _NoPre(TextPreprocessor):
            def preprocess(self, text, section_type):
                return text

        rdr = LessonRenderer(
            tts=mock_tts,
            preprocessors={"no": _NoPre()},
            pause_calculator=NaturalPauseCalculator(),
            phoneme_planners={"no": NorwegianPhonemePlanner(db)},
        )
        await rdr.render(lesson, tmp_path / "out.wav")

        # Which texts are sub-word chunks, derived from the lesson rather than
        # hardcoded, so adding a phrase cannot silently escape the assertion.
        sub_word_texts = {
            p.text
            for sec in lesson.sections
            for p in sec.phrases
            if p.source_word is not None
            and p.syllable_span is not None
            and p.syllable_span != (0, len(flat_syllables(p.source_word) or []))
        }

        svc = AzureTTSService(key="k", region="r", cache_dir=tmp_path)
        violations = [c for c in seen if c["text"] not in sub_word_texts and c["phonemes"] is not None]
        assert violations == [], f"above-syllable phrases were given IPA: {violations}"

        for call in seen:
            if call["text"] in sub_word_texts:
                continue
            pre_ipa = svc._cache_path(call["text"], call["voice"], call["rate"])
            actual = svc._cache_path(call["text"], call["voice"], call["rate"], call["phonemes"])
            assert actual.name == pre_ipa.name, (
                f"{call['text']!r} would resolve to a DIFFERENT cached file than before <phoneme>"
            )

        # Anti-vacuity: if nothing was planned the loop above proves nothing.
        planned = [c for c in seen if c["phonemes"] is not None]
        assert planned, "no chunk was planned — the invariant held vacuously"
        assert {c["text"] for c in planned} <= sub_word_texts


class TestRenderSection:
    """LessonRenderer.render_section: the per-section half of render().

    Exists so a caller can rebuild ONE section without re-synthesizing the rest
    of the lesson. Tested against the real renderer, because the thing it must
    not do — emit a title or boundary silence — is invisible to a double.
    """

    async def test_renders_only_the_named_section(self, tmp_path: Path) -> None:
        from app.audio.preprocessing.base import TextPreprocessor

        lesson = _no_lesson()
        fake_audio = _make_wav_bytes()
        synthesized: list[str] = []

        async def fake_synthesize(
            text,
            voice_id,
            output_path,
            rate="+0%",
            phonemes=None,
            speak_locale=None,
            enunciation=None,
            line=False,
            stressed=None,
            stress_spelling=None,
        ):
            synthesized.append(text)
            output_path.write_bytes(fake_audio)

        mock_tts = AsyncMock()
        mock_tts.synthesize = fake_synthesize

        class _NoPre(TextPreprocessor):
            def preprocess(self, text, section_type):
                return text

        rdr = LessonRenderer(
            tts=mock_tts,
            preprocessors={"no": _NoPre()},
            pause_calculator=NaturalPauseCalculator(),
        )
        out = tmp_path / "section.wav"
        cues, rate = await rdr.render_section(lesson.sections[0], out, 0, "no")

        assert out.exists()
        assert rate > 0
        # One cue per phrase in the section, and NOTHING from outside it: the
        # lesson title is never synthesized, which is what separates this from
        # render().
        assert len(cues) == len(lesson.sections[0].phrases)
        assert lesson.title not in synthesized

    async def test_emits_no_leading_boundary_silence(self, tmp_path: Path) -> None:
        """The section file must start at the section's first phrase.

        render() prepends `title + boundary` when it ASSEMBLES; a section file
        carries neither. If render_section leaked the boundary, every section
        would gain 3s and a reassembled lesson would drift by 3s per section.
        """
        from app.audio.preprocessing.base import TextPreprocessor

        lesson = _no_lesson()
        fake_audio = _make_wav_bytes()

        async def fake_synthesize(
            text,
            voice_id,
            output_path,
            rate="+0%",
            phonemes=None,
            speak_locale=None,
            enunciation=None,
            line=False,
            stressed=None,
            stress_spelling=None,
        ):
            output_path.write_bytes(fake_audio)

        mock_tts = AsyncMock()
        mock_tts.synthesize = fake_synthesize

        class _NoPre(TextPreprocessor):
            def preprocess(self, text, section_type):
                return text

        rdr = LessonRenderer(
            tts=mock_tts,
            preprocessors={"no": _NoPre()},
            pause_calculator=NaturalPauseCalculator(),
        )
        cues, _rate = await rdr.render_section(lesson.sections[0], tmp_path / "s.wav", 0, "no")
        assert cues[0][1] == 0, f"section audio starts at frame {cues[0][1]}, not 0"

    def test_pause_calculator_is_readable(self) -> None:
        """Public so a reassembling caller reproduces the SAME boundary silence.

        Reaching for `_calc` instead works, but a test double would not think to
        imitate a private name — so the double passes and production raises
        AttributeError. That happened during tunatale-1d85.
        """
        calc = NaturalPauseCalculator()
        rdr = LessonRenderer(tts=AsyncMock(), preprocessors={}, pause_calculator=calc)
        assert rdr.pause_calculator is calc


# ---------------------------------------------------------------------------
# The <lang> seam reaches the wire per PHRASE, not per lesson (tunatale-rag.4)
# ---------------------------------------------------------------------------


class TestSpeakLocaleReachesTheAdapter:
    """A Multilingual voice needs its locale declared; a narrator must NOT."""

    @staticmethod
    def _lesson() -> Lesson:
        """One target-language line and one English narrator line, as lessons are."""
        return Lesson(
            title="Test",
            language_code="sl",
            sections=[
                Section(
                    section_type=SectionType.NATURAL_SPEED,
                    phrases=[
                        Phrase(text="Dober dan", voice_id="en-US-EmmaMultilingualNeural", language_code="sl"),
                        Phrase(text="Good day", voice_id="en-US-GuyNeural", language_code="en"),
                    ],
                )
            ],
        )

    async def _calls(self, tmp_path, **renderer_kwargs) -> dict[str, str | None]:
        seen: dict[str, str | None] = {}

        async def fake_synthesize(
            text,
            voice_id,
            output_path,
            rate="+0%",
            phonemes=None,
            speak_locale=None,
            enunciation=None,
            line=False,
            stressed=None,
            stress_spelling=None,
        ):
            seen[text] = speak_locale
            output_path.write_bytes(_make_wav_bytes())

        mock_tts = AsyncMock()
        mock_tts.synthesize = fake_synthesize
        rdr = LessonRenderer(
            tts=mock_tts,
            preprocessors={"sl": SlovenePreprocessor()},
            pause_calculator=NaturalPauseCalculator(),
            **renderer_kwargs,
        )
        await rdr.render(self._lesson(), tmp_path / "out.wav")
        return seen

    async def test_a_target_language_phrase_declares_the_locale(self, tmp_path):
        seen = await self._calls(tmp_path, tts_locales={"sl": "sl-SI"})

        assert seen["Dober dan"] == "sl-SI"

    async def test_an_english_narrator_phrase_declares_nothing(self, tmp_path):
        """THE discriminating case. The narrator's text is English and its voice
        is English; declaring the lesson's locale would tell Azure to read
        English as Slovene. Wrapping by lesson instead of by phrase is the easy
        mistake, and it is silent — the audio is still produced."""
        seen = await self._calls(tmp_path, tts_locales={"sl": "sl-SI"})

        assert seen["Good day"] is None

    async def test_a_renderer_with_no_locales_declares_nothing(self, tmp_path):
        """The default path: byte-identical to the behaviour before this seam."""
        seen = await self._calls(tmp_path)

        assert seen["Dober dan"] is None
        assert seen["Good day"] is None

    async def test_two_locales_do_not_share_one_memoised_render(self, tmp_path):
        """The memo key must carry the locale, like it carries the phoneme map.

        "kava" is a word in more than one Slavic language, and one Multilingual
        voice can be male-2 in several languages at once. Keyed without the
        locale, whichever language rendered first would serve both — the same
        collision class the phoneme mapping was added to the key for.
        """
        rendered: list[str | None] = []

        async def fake_synthesize(
            text,
            voice_id,
            output_path,
            rate="+0%",
            phonemes=None,
            speak_locale=None,
            enunciation=None,
            line=False,
            stressed=None,
            stress_spelling=None,
        ):
            rendered.append(speak_locale)
            output_path.write_bytes(_make_wav_bytes())

        mock_tts = AsyncMock()
        mock_tts.synthesize = fake_synthesize
        lesson = Lesson(
            title="Test",
            language_code="sl",
            sections=[
                Section(
                    section_type=SectionType.NATURAL_SPEED,
                    phrases=[
                        Phrase(text="kava", voice_id="en-US-EmmaMultilingualNeural", language_code="sl"),
                        Phrase(text="kava", voice_id="en-US-EmmaMultilingualNeural", language_code="en"),
                    ],
                )
            ],
        )
        rdr = LessonRenderer(
            tts=mock_tts,
            preprocessors={"sl": SlovenePreprocessor()},
            pause_calculator=NaturalPauseCalculator(),
            tts_locales={"sl": "sl-SI"},
        )
        await rdr.render(lesson, tmp_path / "out.wav")

        assert rendered.count("sl-SI") == 1, rendered
        assert rendered.count(None) == 2, rendered  # the English "kava" and the lesson title
