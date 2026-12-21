"""Lesson renderer — orchestrates preprocess → TTS → pauses → assembly."""

from __future__ import annotations

import asyncio
import logging
import tempfile
import time
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

import numpy as np
import soundfile as sf

from app.audio import assembly as _assembly
from app.audio.cues import Cue, CueTiming, build_cue_manifest
from app.audio.model_pin import gemini_model_for, is_v38_model, pinned_model, pinned_model_now
from app.audio.pause_calculator import NaturalPauseCalculator
from app.audio.ports import TTSService
from app.audio.preprocessing.base import TextPreprocessor
from app.audio.slicer import ChunkSlicer, SliceSpec
from app.audio.synth_plan import MemoKey, SynthRequest, cut_marked_words, plan_section
from app.audio.transcode import encode_audio_stream
from app.languages import (
    PhonemePlanner,
    get_language,
    get_phoneme_planner,
    get_preprocessor,
    get_slow_word,
    get_tts_locale,
    get_tts_voice_gain_db,
)
from app.models.language import Language
from app.models.lesson import (
    DRILL_PROMPT_ROLE,
    DRILL_SHOWN_CUE_ROLE,
    TAKE_ROLE_ANSWER_NEXT,
    TAKE_ROLE_NEXT,
    TAKE_ROLE_YOUR_TURN,
    Lesson,
    Section,
    SectionType,
    lesson_story,
    story_said,
)

if TYPE_CHECKING:
    from app.config import Settings

logger = logging.getLogger(__name__)

# The roles whose pause holds the length of the clip after them
# (``NaturalPauseCalculator.get_phrase_pause``'s ``next_duration_s``).
_PACED_BY_NEXT = frozenset(
    {DRILL_PROMPT_ROLE, DRILL_SHOWN_CUE_ROLE, TAKE_ROLE_ANSWER_NEXT, TAKE_ROLE_NEXT, TAKE_ROLE_YOUR_TURN}
)


def _report_nowhere(done: int, total: int) -> None:
    """The reporter a render nobody is watching gets.

    A real function rather than a ``None`` every caller has to test, so the
    counting path carries no ``None`` checks — and so a tally cannot be built
    in a state where reporting is undefined.
    """


@dataclass
class _ClipTally:
    """Render-scoped ``(done, total)`` clip counter, and who to tell about it.

    Shared by every section of one render because the memo they write into is:
    a section that discovers a new clip raises ``total`` for the whole render,
    and a finished task raises ``done`` for it. ``total`` is complete within
    milliseconds of the first request, so a caller can paint a real percentage
    from the first update rather than an indeterminate bar (tunatale-hbnd).

    Nothing is counted unless :attr:`watching`: a render that asked for no
    progress pays nothing per clip for progress nobody will read.
    """

    on_progress: Callable[[int, int], None] = _report_nowhere
    done: int = 0
    total: int = 0

    @property
    def watching(self) -> bool:
        """Whether a caller asked for progress, i.e. this is not the no-op."""
        return self.on_progress is not _report_nowhere

    def _on_task_done(self, task: asyncio.Task) -> None:
        """Count a memo task, but only if it actually produced a clip.

        A failed task and a cancelled one are both absent from the output, and
        a render that raises reports neither: a progress bar that reaches 100%
        on a lesson that was never written is worse than no bar. ``cancelled()``
        is tested first because ``exception()`` RAISES on a cancelled task.
        """
        if task.cancelled() or task.exception() is not None:
            return
        self.done += 1
        self.report()

    def report(self) -> None:
        """Publish the counts. Unconditional — the reporter is always callable."""
        self.on_progress(self.done, self.total)


_SAMPLE_DTYPE = "float32"
_WAV_SUBTYPE = "PCM_16"


@dataclass
class _Audio:
    """A decoded audio buffer: float32 samples shaped ``(frames, channels)`` + rate.

    Replaces pydub's ``AudioSegment`` for the small set of operations the
    renderer needs (decode, measure, silence, concatenate, export to WAV), so the
    audio pipeline depends only on maintained libraries (``soundfile`` decodes
    EdgeTTS MP3 via bundled libsndfile; ``numpy`` does the assembly).
    """

    samples: np.ndarray
    rate: int

    @property
    def duration_ms(self) -> float:
        return len(self.samples) / self.rate * 1000.0


def _read_audio(path: Path) -> _Audio:
    """Decode an audio file (EdgeTTS MP3 in prod, WAV in tests) to float32 samples."""
    samples, rate = sf.read(str(path), dtype=_SAMPLE_DTYPE, always_2d=True)
    return _Audio(samples, int(rate))


def _read_trimmed(path: Path) -> _Audio:
    """:func:`_read_audio`, cut to what is said in the clip."""
    return _trim_edges(_read_audio(path))


def _silence(duration_ms: float, like: _Audio) -> _Audio:
    """A silent buffer of *duration_ms*, matching *like*'s rate and channel count."""
    frames = round(duration_ms / 1000.0 * like.rate)
    return _Audio(np.zeros((frames, like.samples.shape[1]), dtype=_SAMPLE_DTYPE), like.rate)


# Cutting a drill clip to what is said in it (see ``_trim_edges``). The floor is
# relative to the clip's loudest window; the margins are what is kept around
# the voice, so a soft onset or a trailing consonant is never the thing cut.
_TRIM_WINDOW_MS = 10.0
_TRIM_FLOOR_DB = -45.0
_TRIM_LEAD_MS = 20.0
_TRIM_TAIL_MS = 100.0


def _trim_edges(audio: _Audio) -> _Audio:
    """*audio* without the near-silence a vendor put before and after the voice.

    Azure returns a short clip padded to a fixed 1.872 s whatever it says (a
    226 ms "walk" in 1872 ms of file, measured 2026-10-07), and a Gemini word
    arrives behind about 300 ms of silence. In the affix drill that padding is
    most of what the learner would hear between a word and its form, and it
    makes "how long the answer is" a fact about the file rather than the
    answer. Only the drill is cut: every other section's rhythm was settled by
    ear on the files as they are.

    A clip shorter than one window is returned as it is, and so is digital
    silence: every window of it ties for loudest, so all of it clears the floor.
    """
    window = max(1, int(_TRIM_WINDOW_MS / 1000.0 * audio.rate))
    count = len(audio.samples) // window
    if count == 0:
        return audio
    frames = audio.samples[: count * window].reshape(count, -1)
    db = 20.0 * np.log10(np.sqrt((frames.astype(np.float64) ** 2).mean(axis=1)) + 1e-10)
    loud = np.flatnonzero(db > db.max() + _TRIM_FLOOR_DB)
    start = max(0, loud[0] * window - round(_TRIM_LEAD_MS / 1000.0 * audio.rate))
    end = min(len(audio.samples), (loud[-1] + 1) * window + round(_TRIM_TAIL_MS / 1000.0 * audio.rate))
    return _Audio(audio.samples[start:end], audio.rate)


def _concat(parts: list[_Audio]) -> _Audio:
    """Concatenate audio buffers that share sample rate and channel count.

    EdgeTTS emits a uniform 24 kHz mono stream for every voice, so this holds in
    practice. A mismatch means a foreign/corrupt input; we fail loudly rather
    than silently re-speed it — pydub's implicit ``_sync`` resample used to hide
    that. Always called with a non-empty list (a section always has ≥1 phrase;
    the full mix always starts with the lesson title).
    """
    head = parts[0]
    channels = head.samples.shape[1]
    for part in parts[1:]:
        if part.rate != head.rate or part.samples.shape[1] != channels:
            raise ValueError(
                "cannot concatenate audio with mismatched format: "
                f"expected {head.rate} Hz / {channels} ch, "
                f"got {part.rate} Hz / {part.samples.shape[1]} ch"
            )
    return _Audio(np.concatenate([p.samples for p in parts], axis=0), head.rate)


# 10 ** (-1.0 / 20) — the peak clamp ceiling in linear amplitude.
# See _apply_voice_gain: a clip whose post-gain peak would exceed this
# lands exactly on it; never above, never raised.
_CEILING_LINEAR: float = 0.8912509381337456


def _apply_voice_gain(audio: _Audio, gain_db: float) -> _Audio:
    """Apply a constant dB gain with a peak clamp at −1.0 dBFS.

    Returns *audio* unchanged (bit-identical, same object) when *gain_db* is
    0.0 — the regression default for English/narrator and every unmeasured
    voice.  For a non-zero gain, multiplies every sample by ``10 ** (gain_db/20)``
    and then, if the result's own peak would exceed −1.0 dBFS, reduces THIS
    clip's gain just enough to land exactly on the ceiling.  Never raises a
    gain, never clips, never touches other clips.

    The clamp is an outlier guard, not the normal path: measured on the real
    corpus, 0 of 32 clips exceeded the ceiling after their table gains.
    """
    if gain_db == 0.0:
        return audio
    linear = np.float32(10 ** (gain_db / 20))
    gained = audio.samples * linear
    # An EMPTY clip has no peak: np.max over a zero-size array raises
    # ValueError rather than returning anything. Scaling it is still well
    # defined (it stays empty), so only the clamp needs the guard. Latent until
    # the narrator got a measured gain — every caller reached the 0.0 early
    # return above, so a zero-length synthesis never touched this line.
    if gained.size:
        peak = float(np.max(np.abs(gained)))
        if peak > _CEILING_LINEAR:
            gained = gained * np.float32(_CEILING_LINEAR / peak)
    return _Audio(gained, audio.rate)


# A lone English word (tunatale-rm9p). Measured 2026-12-16 on the live Cebuano
# deck's assembled audio, 854 English lines in 28 lessons: voiced RMS (20 ms
# frames above -50 dBFS) has a median of -19.8 dBFS after the per-voice gains,
# and only 4 lines sit more than 3 dB under it, all with under 1.5 s of voice:
# Perla's (Cora's) "Yes." -31.0 and "O.K." -26.5 on day 17 worst. The gains are
# measured in integrated LUFS on lines of 1.5 s or more, which cannot gate a
# clip that short, so this is the part of the level they cannot see.
_LEVEL_FRAME_MS = 20
_LEVEL_FLOOR_DBFS = -50.0
_LONE_WORD_VOICED_MS = 1500
_ENGLISH_LEVEL_DBFS = -20.0
_LIFT_WHEN_UNDER_DB = 3.0
_MAX_LIFT_DB = 12.0
# Azure pads a short clip to this length whatever it says; three of day 17's
# came back without it (0.70-0.82 s), and went by before they could be caught.
_AZURE_PADDED_MS = 1872
_UNPADDED_UNDER_MS = 1500  # well clear of 1872: a clip a few ms short of it is padded already
_ENGLISH_CODE = "en"
# Sections where an English clip's length is not the learner's time: the drill
# trims every clip to its voice, and Take a Role paces turns by clip length.
_KEEP_CLIP_SECTIONS = frozenset({SectionType.AFFIX_DRILL, SectionType.TAKE_ROLE})


def _join_marked(
    lines: Section, cut: Section, owners: list[int], files: list[Path], tmp: Path, section_idx: int
) -> list[Path]:
    """One file per phrase of *lines*: a line cut at its marked word said as its pieces back to back.

    Each piece is cut to what is said in it (``_trim_edges``), so what is left
    between two pieces is a piece's own margins, 100 ms after the voice and 20 ms
    before the next, and no list-like pause (tunatale-h0q3.109). Measured on a
    scratch render of Wolff 3's l03p3 and l03p5 (2026-12-17, -40 dB): 160-270 ms
    of quiet at a join, where the narrator's own comma pauses in the same lines run
    230-570 ms and a line ends on a 500 ms pause. A piece keeps its own voice's
    level: the line's gain is applied to the whole at assembly, so a piece gets the
    difference between the two here.
    """
    out: list[Path] = []
    for i, line in enumerate(lines.phrases):
        mine = [j for j, owner in enumerate(owners) if owner == i]
        if len(mine) == 1 and cut.phrases[mine[0]] is line:
            out.append(files[mine[0]])
            continue
        own = get_tts_voice_gain_db(line.language_code, line.voice_id)
        pieces = [
            _apply_voice_gain(
                _read_trimmed(files[j]),
                get_tts_voice_gain_db(cut.phrases[j].language_code, cut.phrases[j].voice_id) - own,
            )
            for j in mine
        ]
        joined = _concat(pieces)
        path = tmp / f"s{section_idx}_p{i}_joined.wav"
        sf.write(str(path), joined.samples, joined.rate)
        out.append(path)
    return out


def _voiced(audio: _Audio) -> tuple[float, int]:
    """(RMS dBFS, ms) over the 20 ms frames above -50 dBFS; (-inf, 0) for silence."""
    n = max(1, audio.rate * _LEVEL_FRAME_MS // 1000)
    count = len(audio.samples) // n
    frames = audio.samples[: count * n].reshape(count, -1).astype(np.float64)
    power = (frames**2).mean(axis=1)
    on = power[10 * np.log10(power + 1e-24) > _LEVEL_FLOOR_DBFS]
    if not on.size:
        return float("-inf"), 0
    return float(10 * np.log10(on.mean())), int(on.size) * _LEVEL_FRAME_MS


def _lone_english_word(audio: _Audio) -> _Audio:
    """Lift a short English clip that sits well under the lesson's English, and give it Azure's padded length."""
    rms, voiced_ms = _voiced(audio)
    if voiced_ms and voiced_ms < _LONE_WORD_VOICED_MS and rms < _ENGLISH_LEVEL_DBFS - _LIFT_WHEN_UNDER_DB:
        audio = _apply_voice_gain(audio, min(_MAX_LIFT_DB, _ENGLISH_LEVEL_DBFS - rms))
    if audio.duration_ms < _UNPADDED_UNDER_MS:
        audio = _concat([audio, _silence(_AZURE_PADDED_MS - audio.duration_ms, audio)])
    return audio


def _on_v38(section: Section) -> bool:
    """Whether *section*'s Gemini clips are said on 3.8: the lesson's pin, else the configured
    model for a Gemini voice, never for an Azure lesson (``gemini_model_for``, tunatale-tegj.8)."""
    return is_v38_model(gemini_model_for(pinned_model_now(), [phrase.voice_id for phrase in section.phrases]))


class LessonRenderer:
    """Renders a Lesson to a WAV audio file using soundfile + numpy for assembly.

    Pipeline per phrase:
      1. Preprocess text (language-specific)
      2. Synthesize via TTS → temp file
      3. Decode to samples, measure actual duration
      4. Calculate post-phrase pause from real duration
      5. Concatenate all buffers with boundary gaps
    Then export the combined buffer as WAV.
    """

    def __init__(
        self,
        tts: TTSService,
        preprocessors: dict[str, TextPreprocessor],
        pause_calculator: NaturalPauseCalculator,
        delivery_codec: str = "wav",
        delivery_bitrate: str = "28k",
        slicers: dict[str, ChunkSlicer] | None = None,
        phoneme_planners: dict[str, PhonemePlanner] | None = None,
        tts_locales: dict[str, str] | None = None,
        slow_word_fns: dict[str, Callable[[str], str]] | None = None,
        marked_word_voices: dict[str, str] | None = None,
    ) -> None:
        self._tts = tts
        self._preprocessors = preprocessors
        self._calc = pause_calculator
        self._delivery_codec = delivery_codec
        self._delivery_bitrate = delivery_bitrate
        # Optional, and keyed by language exactly like ``preprocessors``: a
        # slicer owns one language's aligner and syllabifier, and multi-language
        # mode renders both languages from this one renderer — a single slicer
        # would leave the non-default language silently unsliced. Empty (the
        # default, and whenever the capability gate is closed) leaves every code
        # path below unchanged.
        self._slicers = slicers or {}
        # Keyed by language for the same reason, and empty by default: a
        # language with no planner, or a lexicon that was never built, renders
        # byte-for-byte as it did before <phoneme> existed.
        self._phoneme_planners = phoneme_planners or {}
        # language code -> the SSML locale its text is written in. Injected like
        # the maps above rather than read from the registry, so a renderer built
        # for one language cannot reach for another's config, and an omitted
        # entry means "declare nothing", which is the pre-<lang> behaviour. Only
        # a voice from ANOTHER locale is affected: the adapter drops the wrapper
        # when the voice already speaks the locale.
        self._tts_locales = tts_locales or {}
        # language code -> where that language cuts a long word when a line is
        # enunciated (``LanguageConfig.slow_word_fn``). Injected like the maps
        # above; an omitted entry means every word of that language is said
        # whole, which is right for a language that registers no rule and a
        # silent loss for one that does, hence ``build_lesson_renderer``.
        self._slow_word_fns = slow_word_fns or {}
        # language code -> the voice that says a word an English line marks
        # (``{may}``, tunatale-h0q3.109): the key-phrase voice. Injected like the
        # maps above; a mark in a language with no entry is refused, never guessed.
        self._marked_word_voices = marked_word_voices or {}

    @property
    def pause_calculator(self) -> NaturalPauseCalculator:
        """The pause calculator, read-only.

        Public so a caller reassembling a lesson can reproduce the SAME boundary
        silence this renderer puts between sections, without reaching for
        ``_calc`` — a private name a test double would not think to imitate, so
        the double would pass while production raised AttributeError.
        """
        return self._calc

    def _write_audio(self, path: Path, audio: _Audio) -> None:
        """Write *audio* to *path* in the configured delivery codec.

        ``"wav"`` writes uncompressed PCM (the historical default); any other
        codec routes the buffer through ffmpeg for a compressed, mobile-friendly
        file. The caller is responsible for giving *path* the matching extension.

        A one-piece stream (bd tunatale-rwkz.5): the old buffered route rendered
        the whole buffer to a WAV ``BytesIO`` for ffmpeg's stdin, which for a
        10-minute section was 32.4 MB extra; streamed it is 0.3 MB, same file
        length, same wall time. Every section writer (the export in ``render``,
        ``render_section`` and the breakdown previews) comes through here.
        """
        self._write_audio_stream(path, [audio], audio.rate)

    def _write_audio_stream(self, path: Path, pieces: list[_Audio | None], rate: int) -> None:
        """Write *pieces*, in order, as one continuous file — never joined first.

        The list is consumed destructively: each piece is released as soon as it
        has been handed to the writer, so the full lesson is never resident
        (bd tunatale-rwkz.2). ``pieces`` holds the ONLY remaining reference by
        the time this is called, which is what makes that release real rather
        than decorative.

        ⚠️ Still ONE encode, not a join of encoded parts: concatenating
        separately-encoded Opus segments drifts +20 ms per seam and yields
        chained Ogg that soundfile will not open. See ``encode_audio_stream``.
        """

        # ⚠️ VALIDATED UP FRONT, because dropping the concatenation dropped the
        # check that came with it. ``_concat`` was what refused a piece at a
        # foreign sample rate, and a stream that skipped that would hand ffmpeg
        # a 22 kHz title declared as 11 kHz — playing it at the wrong speed with
        # nothing raised. test_render_raises_on_mismatched_sample_rates caught
        # exactly this when the join was removed.
        head = next(p for p in pieces if p is not None)
        channels = head.samples.shape[1]
        for piece in pieces:
            if piece is None:  # pragma: no cover - defensive; the list is built full
                continue
            if piece.rate != rate or piece.samples.shape[1] != channels:
                raise ValueError(
                    "cannot concatenate audio with mismatched format: "
                    f"expected {rate} Hz / {channels} ch, "
                    f"got {piece.rate} Hz / {piece.samples.shape[1]} ch"
                )

        def drain():
            for i, piece in enumerate(pieces):
                if piece is None:  # pragma: no cover - defensive; the list is built full
                    continue
                pieces[i] = None
                yield piece.samples

        if self._delivery_codec == "wav":
            # soundfile writes incrementally through an open handle, so the WAV
            # path streams too rather than keeping a second full copy.
            with sf.SoundFile(str(path), "w", samplerate=rate, channels=1, subtype=_WAV_SUBTYPE) as out:
                for samples in drain():
                    out.write(samples)
        else:
            encode_audio_stream(drain(), rate, self._delivery_codec, self._delivery_bitrate, path)

    def _assemble_section_audio(
        self,
        section: Section,
        phrase_files: list[Path],
        calc: NaturalPauseCalculator,
        pace_files: list[Path] | None = None,
    ) -> tuple[_Audio, list[tuple[int, int, int]]]:
        """One section as a single joined buffer — see :meth:`_assemble_section_parts`."""
        parts, section_cues = self._assemble_section_parts(section, phrase_files, calc, pace_files)
        return _concat(parts), section_cues

    def _assemble_section_parts(
        self,
        section: Section,
        phrase_files: list[Path],
        calc: NaturalPauseCalculator,
        pace_files: list[Path] | None = None,
    ) -> tuple[list[_Audio], list[tuple[int, int, int]]]:
        """Synchronous assembly of a section's audio from pre-synthesised phrase files.

        Returns the section's pieces (phrase clips and pauses) in playback order,
        NOT joined: a caller that only writes the section streams them straight
        to the encoder and never holds a second, concatenated copy.

        Extracted so the caller can offload it with ``asyncio.to_thread`` and
        keep the event loop responsive during file I/O and numpy operations.

        ``pace_files`` supplies, per phrase, the file whose duration decides the
        following pause; it defaults to the file being played. The two differ
        only for a sliced chunk — see the note at the ``pause_ms`` call below.
        """
        parts: list[_Audio] = []
        section_cues: list[tuple[int, int, int]] = []
        current_frame = 0
        # The drill is paced by what is SAID, so its clips lose the vendor's
        # padding before anything measures them (see ``_trim_edges``).
        read = _read_trimmed if section.section_type is SectionType.AFFIX_DRILL else _read_audio
        # Read once: the lesson's pin is inherited by this thread from the render (tunatale-yi7g).
        v38 = _on_v38(section)
        for i, phrase in enumerate(section.phrases):
            phrase_audio = read(phrase_files[i])
            # Per-voice loudness gain, applied to the clip that goes into the
            # mix only. The pace_audio read below stays ungained: it exists
            # solely to decide the following pause, and gain is amplitude-only —
            # touching it there would invite confusion for no benefit.
            phrase_audio = _apply_voice_gain(
                phrase_audio,
                get_tts_voice_gain_db(phrase.language_code, phrase.voice_id),
            )
            if phrase.language_code == _ENGLISH_CODE and section.section_type not in _KEEP_CLIP_SECTIONS:
                phrase_audio = _lone_english_word(phrase_audio)
            start_frame = current_frame
            end_frame = current_frame + len(phrase_audio.samples)
            section_cues.append((i, start_frame, end_frame))
            parts.append(phrase_audio)
            current_frame = end_frame
            # A KEY_PHRASES L2 pause equals the chunk's own duration, so a
            # shorter sliced chunk would shorten the gap the learner repeats
            # into and silently rewrite the section's rhythm (measured on a real
            # lesson: 6.5 -> 5.1 min). Pace from the fallback render so slicing
            # changes how a chunk SOUNDS and nothing else.
            pace_audio = phrase_audio
            if pace_files is not None and pace_files[i] != phrase_files[i]:
                pace_audio = read(pace_files[i])
            # A drill prompt is paced by the clip AFTER it: the gap is the
            # learner's turn, and how long that takes is the length of the
            # answer. So is a take-a-role answer that another of the learner's
            # lines follows. Read from the pace file, like every other pause.
            next_duration_s = None
            if phrase.role in _PACED_BY_NEXT and i + 1 < len(section.phrases):
                next_duration_s = read((pace_files or phrase_files)[i + 1]).duration_ms / 1000.0
            pause_ms = calc.get_phrase_pause(
                audio_duration_s=pace_audio.duration_ms / 1000.0,
                word_count=len(phrase.text.split()),
                section_type=section.section_type,
                language_code=phrase.language_code,
                role=phrase.role,
                next_duration_s=next_duration_s,
                text=phrase.text,
                v38=v38,
            )
            if pause_ms > 0:
                pause = _silence(pause_ms, phrase_audio)
                parts.append(pause)
                current_frame += len(pause.samples)
        return parts, section_cues

    async def _render_section(
        self,
        section: Section,
        tmp: Path,
        section_idx: int,
        language_code: str,
        synth_memo: dict[MemoKey, tuple[Path, asyncio.Task]],
        memo_lock: asyncio.Lock,
        tally: _ClipTally | None = None,
        said: Mapping[str, str] | None = None,
    ) -> tuple[_Audio, list[tuple[int, int, int]]]:
        """Render a single section to an audio buffer (no boundary silence).

        Synthesis (:meth:`_synthesize_section`) then assembly. ``render`` calls
        the two halves separately so it can hold one section's audio at a time.
        """
        play_files, phrase_files = await self._synthesize_section(
            section, tmp, section_idx, language_code, synth_memo, memo_lock, tally, said=said
        )
        return await asyncio.to_thread(
            self._assemble_section_audio,
            section,
            play_files,
            self._calc,
            phrase_files,
        )

    async def _synthesize_section(
        self,
        section: Section,
        tmp: Path,
        section_idx: int,
        language_code: str,
        synth_memo: dict[MemoKey, tuple[Path, asyncio.Task]],
        memo_lock: asyncio.Lock,
        tally: _ClipTally | None = None,
        said: Mapping[str, str] | None = None,
    ) -> tuple[list[Path], list[Path]]:
        """Synthesize (and slice) one section's phrases; returns ``(play_files, pace_files)``.

        Everything a section needs on disk and nothing in memory: the audio
        stays in files until :meth:`_assemble_section_parts` reads it.

        Args:
            section: The Section to render.
            tmp: Temp directory for intermediate TTS files.
            section_idx: Index used for temp file naming.
            language_code: Language code for preprocessor lookup.
            synth_memo: Render-scoped cache mapping ``SynthRequest.key`` →
                ``(canonical_file, synth_task)``. Shared across all
                sections so an identical utterance (e.g. the same L2 line in the
                translated and en_translated sections) is synthesized once and
                its audio file reused, not re-spoken.
            memo_lock: Guards ``synth_memo`` while sections render concurrently.
            tally: Render-scoped clip counter to feed. ``None`` (the default,
                and what :meth:`render_section` passes) means nobody is watching,
                so the counting calls are skipped entirely.
            said: The lesson's said forms (``story_said``), passed on to
                ``plan_section``; ``None`` reads every word from its letters.

        Returns:
            ``(play_files, pace_files)``, one per phrase: the file to PLAY (a
            sliced chunk where the slicer applied) and the isolated TTS render
            that decides the following pause.
        """
        if tally is None:
            tally = _ClipTally()
        if language_code not in self._preprocessors:
            raise ValueError(
                f"No preprocessor configured for language {language_code!r}; renderer has {sorted(self._preprocessors)}"
            )
        # WHAT each phrase is sent as is decided by ``plan_section``, which the
        # cost report calls too, so the two cannot disagree about which clips a
        # lesson needs. What follows here is only the sending. A line that marks
        # a word is planned as its pieces, and said as one clip (``_join_marked``).
        lines = section
        section, owners = cut_marked_words(section, language_code, self._marked_word_voices.get(language_code))
        requests = plan_section(
            section,
            language_code,
            preprocessor=self._preprocessors[language_code],
            planner=self._phoneme_planners.get(language_code),
            locale_for=self._tts_locales.get,
            slow_word=self._slow_word_fns.get(language_code),
            said=said,
            split_readings=_on_v38(section),
            ladders=_on_v38(section),
        )
        # A ladder piece is cut from its ladder's take, so it is never sliced either.
        ipa_indices = {
            i for i, request in enumerate(requests) if request.phonemes is not None or request.ladder is not None
        }

        async def _synth(phrase_idx: int, request: SynthRequest) -> Path:
            """Synthesize (or reuse) one phrase; returns its audio file path.

            The first requester of a given request key synthesizes it into this
            phrase's natural ``s{section_idx}_p{i}.mp3`` file and records the
            task; later requesters await that same task and reuse the file.
            the TTS adapter's _semaphore still caps global TTS concurrency.
            What makes two requests the same clip is ``SynthRequest.key``.
            """
            key = request.key
            async with memo_lock:
                entry = synth_memo.get(key)
                if entry is None:
                    canonical = tmp / f"s{section_idx}_p{phrase_idx}.mp3"
                    task = asyncio.ensure_future(
                        self._tts.synthesize(
                            request.text,
                            request.voice_id,
                            canonical,
                            rate=request.rate,
                            phonemes=request.phonemes,
                            speak_locale=request.speak_locale,
                            enunciation=request.enunciation,
                            line=request.line,
                            stressed=request.stressed,
                            stress_spelling=request.stress_spelling,
                            # Only a 3.8 lesson's build-up has one, and only its adapter takes it.
                            **(
                                {"ladder": request.ladder, "ladder_index": request.ladder_index}
                                if request.ladder is not None
                                else {}
                            ),
                        )
                    )
                    entry = (canonical, task)
                    synth_memo[key] = entry
                    # Under the lock, so a task that finishes the instant it is
                    # created cannot report ``done`` before its own clip is in
                    # ``total`` — the callback runs from the event loop, never
                    # from here, so the counter needs no lock of its own.
                    if tally.watching:
                        task.add_done_callback(tally._on_task_done)
                        tally.total += 1
                        tally.report()
            canonical, task = entry
            try:
                await task
            except asyncio.CancelledError:
                # Our own doing (see render's cleanup) — the real cause is the
                # sibling that failed, and it does its own logging.
                raise
            except Exception:
                logger.error(
                    "TTS failed for section %d phrase %d (voice=%s, rate=%s): %r",
                    section_idx,
                    phrase_idx,
                    request.voice_id,
                    request.rate,
                    request.text,
                )
                raise
            return canonical

        phrase_files = list(await asyncio.gather(*[_synth(i, request) for i, request in enumerate(requests)]))

        # Assemble in phrase order while tracking frame positions.
        # Offsets are accumulated in frames (not ms) to avoid cumulative drift.
        # Offload the sync assembly (file I/O + numpy) so the event loop stays
        # responsive.
        play_files = await self._apply_slicing(section, phrase_files, tmp, section_idx, language_code, ipa_indices)
        if section is not lines:
            joined = await asyncio.to_thread(_join_marked, lines, section, owners, play_files, tmp, section_idx)
            return joined, joined
        return play_files, phrase_files

    async def _apply_slicing(
        self,
        section: Section,
        phrase_files: list[Path],
        tmp: Path,
        section_idx: int,
        language_code: str,
        ipa_indices: set[int] | None = None,
    ) -> list[Path]:
        """Replace provenance-carrying chunks with audio cut from their own word.

        A chunk that received IPA from the lexicon is NOT sliced: the slicer
        replaces the phrase's audio with a cut from a whole-word parent render,
        so slicing it would synthesize correct IPA and then discard it.

        Returns the files to PLAY. ``phrase_files`` (the isolated TTS renders)
        stay both the fallback and the pacing reference, so a phrase the slicer
        declines — or every phrase, when there is no slicer — comes back as the
        very same object and the render is byte-identical to today.
        """
        slicer = self._slicers.get(language_code)
        if slicer is None:
            return phrase_files

        skip = ipa_indices if ipa_indices is not None else set()
        play_files = list(phrase_files)
        for i, phrase in enumerate(section.phrases):
            if i in skip:
                continue
            if phrase.source_word is None or phrase.syllable_span is None:
                continue
            start, stop = phrase.syllable_span
            sliced = tmp / f"s{section_idx}_p{i}_sliced.wav"
            spec = SliceSpec(word=phrase.source_word, start=start, stop=stop, voice_id=phrase.voice_id)
            if await slicer.slice_to_file(spec, sliced):
                play_files[i] = sliced
        return play_files

    async def render_section(
        self,
        section: Section,
        output_path: Path,
        section_idx: int,
        language_code: str,
        said: Mapping[str, str] | None = None,
    ) -> tuple[list[tuple[int, int, int]], int]:
        """Render ONE section to *output_path*; returns (relative cues, sample rate).

        The per-section half of :meth:`render`, exposed so a caller can rebuild a
        single section's audio without re-synthesizing the rest of the lesson.
        Without it the only way to refresh one section is a full ``render()``,
        which re-synthesizes every phrase of every section — and, if handed the
        existing section paths, overwrites them in place.

        Emits no boundary silence and no title: those belong to the assembly,
        not to a section, and the caller is responsible for reproducing
        ``title + boundary + sec0 + boundary + sec1 + ...`` (tunatale-1d85).

        Cues are RELATIVE to the section start, exactly as ``_render_section``
        returns them, because that is the form ``derive_section_cues`` stores.
        """
        with tempfile.TemporaryDirectory() as tmp_dir:
            synth_memo: dict[MemoKey, tuple[Path, asyncio.Task]] = {}
            audio, cues = await self._render_section(
                section, Path(tmp_dir), section_idx, language_code, synth_memo, asyncio.Lock(), said=said
            )
        await asyncio.to_thread(self._write_audio, output_path, audio)
        return cues, int(audio.rate)

    async def render(
        self,
        lesson: Lesson,
        output_path: Path | None,
        section_paths: list[Path] | None = None,
        *,
        on_progress: Callable[[int, int], None] | None = None,
    ) -> list[Cue]:
        """Render *lesson* to *output_path* as a valid WAV file.

        Optionally writes per-section WAV files to *section_paths* (one per
        section, in lesson order). Each section file contains only the section
        content with no leading/trailing boundary silence.

        Args:
            lesson: Lesson with sections and phrases.
            output_path: Destination file path for the full lesson (written as
                WAV), or None to render the sections and NO full file. The
                concatenation is ~140s of a ~345s render (tunatale-guzo.3) and
                nothing plays it — a lesson is listened to section by section —
                so the row that keeps the timeline simply has no file behind it.
            section_paths: Optional list of paths for per-section output WAVs.
                           Must have same length as lesson.sections if provided.
            on_progress: Called as ``(done, total)`` over DISTINCT clips, both
                counts only ever rising: once per new synthesis memo entry, and
                once more when a clip's task finishes. ``total`` is final within
                milliseconds of the first request (every section gathers all of
                its phrases at once), so the first ``total`` a caller sees is the
                whole plan. Failed and cancelled clips never count as done.
                ``None`` (the default) reports nothing and renders identically.

        Returns:
            Timing manifest (list of Cue objects) for the rendered lesson.

        Every clip is rendered with the lesson's own Gemini model
        (``Lesson.gemini_model``, tunatale-tegj.4); an unpinned lesson uses the
        adapter's.
        """
        with pinned_model(lesson.gemini_model, lesson.title):
            return await self._render_pinned(lesson, output_path, section_paths, on_progress)

    async def _render_pinned(
        self,
        lesson: Lesson,
        output_path: Path | None,
        section_paths: list[Path] | None,
        on_progress: Callable[[int, int], None] | None,
    ) -> list[Cue]:
        if output_path is None and section_paths is None:
            raise ValueError(
                f"render() for lesson {lesson.title!r} was given neither a full output_path "
                "nor section_paths: it would synthesize a whole lesson and deliver nothing"
            )
        t_start = time.perf_counter()

        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp = Path(tmp_dir)

            # Render lesson title (full WAV only — not in section files)
            t0 = time.perf_counter()
            title_file = tmp / "title.mp3"
            await self._tts.synthesize(lesson.title, lesson.narrator_voice, title_file, rate="+0%")
            logger.debug("TTS title → %.0f ms", (time.perf_counter() - t0) * 1000)
            title_audio = await asyncio.to_thread(_read_audio, title_file)
            # Same per-voice gain as every phrase. The title is ENGLISH text,
            # so it resolves in the English table exactly as a section's
            # English phrase does — keyed on the lesson's own code it would
            # find no entry for the narrator and silently get 0.0.
            title_audio = _apply_voice_gain(
                title_audio,
                get_tts_voice_gain_db(Language.english().code, lesson.narrator_voice),
            )

            # Synthesize all sections concurrently — phrases within each section
            # are also parallelised; the TTS adapter's _semaphore caps total
            # concurrency. Only SYNTHESIS runs concurrently: it is network-bound
            # and its output is files on disk. Assembly happens below, one
            # section at a time (tunatale-guzo.5).
            # A render-scoped synthesis cache reuses identical utterances across
            # sections (e.g. the shared L2 line + English gloss in the translated
            # and en_translated sections) instead of re-running TTS for each.
            t0 = time.perf_counter()
            synth_memo: dict[MemoKey, tuple[Path, asyncio.Task]] = {}
            memo_lock = asyncio.Lock()
            tally = _ClipTally(on_progress=on_progress or _report_nowhere)
            said = story_said(lesson_story(lesson))
            section_tasks = [
                asyncio.ensure_future(
                    self._synthesize_section(
                        section, tmp, i, lesson.language_code, synth_memo, memo_lock, tally, said=said
                    )
                )
                for i, section in enumerate(lesson.sections)
            ]
            try:
                section_plans = await asyncio.gather(*section_tasks)
            except BaseException:
                # gather STOPS WAITING on the first failure; it does not cancel
                # the siblings it was waiting on. Left alone they keep
                # synthesizing into `tmp` while this very function is deleting
                # it (the adapter re-creates the directory to write, so the
                # damage is silent), and any that fail surface as a bare "Task
                # exception was never retrieved" with no lesson context.
                #
                # Cancel rather than drain: a TTS failure is nearly always
                # provider-level, so the ~150 clips still queued behind a
                # concurrency-1 semaphore would each fail in turn at 0.6s apart.
                # Nothing is lost by stopping — every clip that DID complete is
                # already in settings.tts_cache_dir and the re-render reuses it.
                for task in (*section_tasks, *(t for _canonical, t in synth_memo.values())):
                    task.cancel()
                await asyncio.gather(
                    *section_tasks,
                    *(t for _canonical, t in synth_memo.values()),
                    return_exceptions=True,
                )
                raise
            logger.debug("All sections TTS → %.0f ms", (time.perf_counter() - t0) * 1000)

            # ONE section's audio at a time (tunatale-guzo.5). Each section is
            # assembled, written, and released before the next is read, keeping
            # only what the timeline needs: its frame count and relative cues.
            # Holding every section at once is what put a 45.8-min lesson at a
            # 445 MB peak on a 1 GB box — the lesson's audio alone is 264 MB of
            # float32. The pieces are streamed to the encoder unjoined, so not
            # even one section is ever concatenated on the sections-only path.
            #
            # The full-lesson export (``output_path``) is the exception: it is
            # ONE encode over every section (joining encoded parts drifts +20 ms
            # per seam — see ``_write_audio_stream``), so it must keep them. No
            # production caller asks for it since guzo.3; tests and scripts do.
            section_frames: list[int] = []
            section_cue_lists: list[list[tuple[int, int, int]]] = []
            kept_audios: list[_Audio] = []
            for section_idx, (section, (play_files, pace_files)) in enumerate(
                zip(lesson.sections, section_plans, strict=True)
            ):
                pieces, sec_cues = await asyncio.to_thread(
                    self._assemble_section_parts, section, play_files, self._calc, pace_files
                )
                section_frames.append(sum(len(p.samples) for p in pieces))
                section_cue_lists.append(sec_cues)
                sec_rate = pieces[0].rate
                if output_path is not None:
                    joined = _concat(pieces)
                    kept_audios.append(joined)
                    pieces = [joined]
                if section_paths is not None:
                    sp = section_paths[section_idx]
                    sp.parent.mkdir(parents=True, exist_ok=True)
                    t0 = time.perf_counter()
                    # `_write_audio_stream` drains `pieces`, releasing each clip
                    # as it is handed to the encoder.
                    await asyncio.to_thread(self._write_audio_stream, sp, pieces, sec_rate)
                    logger.debug("Section %d export → %.0f ms", section_idx, (time.perf_counter() - t0) * 1000)
                del pieces

            # Assemble full lesson using the shared layout.
            # lesson_layout owns the piece order, the boundary count (N for N
            # sections) AND the boundary value.  The actual frame offsets come
            # from the sections' measured frame counts, not from the ms-based
            # layout — this avoids rounding differences between the two domains.
            boundary_ms = self._calc.get_section_boundary_pause()
            sec_durations_ms = [round(frames / title_audio.rate * 1000) for frames in section_frames]
            layout = _assembly.lesson_layout(
                sec_durations_ms, round(len(title_audio.samples) / title_audio.rate * 1000), boundary_ms
            )

            boundary = _silence(layout.boundary_ms, title_audio)
            # piece_descriptions starts with "title"; everything after it is a
            # boundary or a section, stitched in the shared order.
            # The pieces in playback order. NOT concatenated: joining them here
            # is the ~340 MB allocation this bead removes, and nothing below
            # needs the joined buffer — the cue offsets are computed from the
            # piece LENGTHS, which is why this could be split at all.
            #
            # Built ONLY for the export below. `boundary` itself is needed either
            # way (the cue offsets measure it), but the list of references is
            # not, and a caller rendering sections alone is not paying to
            # assemble an order it will not concatenate.
            parts: list[_Audio | None] = []
            if output_path is not None:
                parts.append(title_audio)
                for desc in layout.piece_descriptions[1:]:
                    if desc == "boundary":
                        parts.append(boundary)
                    else:
                        parts.append(kept_audios[int(desc.split("_")[1])])

            # Build cue manifest with absolute frame offsets.  Walk the shared
            # layout's piece order once, accumulating frame offsets so the
            # section boundary-count logic is owned by the layout (never
            # restated here).
            timing_entries: list[CueTiming] = [
                CueTiming(
                    section_index=None,
                    phrase_index=0,
                    start_frame=0,
                    end_frame=len(title_audio.samples),
                )
            ]
            current_abs_frame = len(title_audio.samples)
            boundary_frames = len(boundary.samples)
            for desc in layout.piece_descriptions[1:]:
                if desc == "boundary":
                    current_abs_frame += boundary_frames
                    continue
                # Index by sec_idx, never by iteration order: pairing cues to a
                # separate iterator would silently attach section i's cues to
                # section j if the layout ever emitted sections out of order —
                # the exact drift class this module exists to prevent.
                sec_idx = int(desc.split("_")[1])
                sec_cues = section_cue_lists[sec_idx]
                for ph_idx, rel_start, rel_end in sec_cues:
                    timing_entries.append(
                        CueTiming(
                            section_index=sec_idx,
                            phrase_index=ph_idx,
                            start_frame=current_abs_frame + rel_start,
                            end_frame=current_abs_frame + rel_end,
                        )
                    )
                current_abs_frame += section_frames[sec_idx]

            rate = int(title_audio.rate)
            cues = build_cue_manifest(lesson, timing_entries, rate)

        # From the LAYOUT, not from a joined buffer: there no longer is one,
        # and the layout is the same source the cue offsets come from — so this
        # line cannot drift from the timeline it reports on.
        audio_ms = layout.piece_offsets_ms[-1] + layout.piece_durations_ms[-1]
        wall_ms = (time.perf_counter() - t_start) * 1000
        if output_path is None:
            logger.info("Rendered lesson sections only (audio: %d ms, wall: %.0f ms)", audio_ms, wall_ms)
            return cues

        output_path.parent.mkdir(parents=True, exist_ok=True)
        t0 = time.perf_counter()
        await asyncio.to_thread(self._write_audio_stream, output_path, parts, rate)
        logger.debug("Full lesson export → %.0f ms", (time.perf_counter() - t0) * 1000)
        logger.info("Rendered lesson to %s (audio: %d ms, wall: %.0f ms)", output_path, audio_ms, wall_ms)

        return cues


def build_lesson_renderer(
    tts: TTSService,
    language_codes: Iterable[str],
    settings: Settings,
    *,
    slicers: dict[str, ChunkSlicer] | None = None,
) -> LessonRenderer:
    """The ONE way to build a renderer: the app and every re-render script.

    Each language gets its preprocessor, its phoneme planner, its SSML locale
    and its long-word cut from the registry. A hand-built renderer drops whatever keyword it
    forgets, and the constructor's defaults are silent: an omitted locale means
    "declare nothing", so a script re-render of the Tagalog key phrases sent
    "ng abuloy" to a German voice as German and it spelled "ng" out (live,
    2026-09-24). ``tests/test_build_lesson_renderer.py`` fails any other
    constructor call under ``app/`` or ``scripts/``.

    *slicers* is the scripts' opt-in; the app renders without them (see
    ``main.py``).
    """
    codes = list(language_codes)
    return LessonRenderer(
        tts=tts,
        preprocessors={code: get_preprocessor(code) for code in codes},
        pause_calculator=NaturalPauseCalculator(),
        delivery_codec=settings.audio_delivery_codec,
        delivery_bitrate=settings.audio_delivery_bitrate,
        slicers=slicers,
        phoneme_planners={code: planner for code in codes if (planner := get_phoneme_planner(code)) is not None},
        # English joins the lesson languages: every lesson has English phrases,
        # and _phrase_locale declares their locale too.
        tts_locales={
            code: locale for code in [*codes, Language.english().code] if (locale := get_tts_locale(code)) is not None
        },
        slow_word_fns={code: fn for code in codes if (fn := get_slow_word(code)) is not None},
        marked_word_voices={
            code: voice for code in codes if (voice := get_language(code).key_phrase_voice) is not None
        },
    )
