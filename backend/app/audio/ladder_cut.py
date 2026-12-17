"""Cut a slow ladder take into its pieces, and join lone words back into one line.

Two directions of the same measurement. A slow line ("ladder") is drawn as one
take with a pause between the pieces, and is cut at the middle of each pause; a
line whose words came back as separate takes is trimmed at each edge and joined
by one gap. Neither direction knows the language: the thresholds are the
research rounds' own, measured there on Cebuano takes and carried over with
their findings.

The two audits these thresholds come from, both run before any label was read:

- **A tick is not a piece.** ``silencedetect`` ends a silence on a single loud
  window, so a click splits one pause in two and counts a piece with no sound in
  it: R4-231 (one 5 ms window at -37 dBFS, 1 ms between the silences; its speech
  peaks at -8 dBFS) and R4-225 (0 ms between them). No syllable is that short;
  R4-232's 220 ms stretch IS sound and still counts. Two silences under
  ``TICK_SECONDS`` apart are therefore one pause.
- **Quiet is not sound, however long.** The same class at a wider spacing:
  R5-008 (L7) had clicks 255 ms apart inside one pause (1.961-2.216 s), and the
  quiet between them (-66 to -78 dB RMS) is shorter than ``SPLIT_SECONDS``, so
  ``silencedetect`` reported sound there and the take "found 11 of 10". Sound now
  means a 10 ms window louder than the split's own threshold as RMS: a stretch
  between two silences with no such window is part of the pause. Measured before
  applying it: R5-008's stretch peaks at -49.2 dB; every other stretch between
  silences in round 5's 16 LN takes and round 4's 8 LD takes peaks at -12.5 dB or
  louder (speech), except R4-232's 220 ms at -39.6 dB, which round 4's audit
  ruled sound and this keeps. The gate changes R5-008 alone (11 -> 10).

Sources: ``~/TunaTaleLive/research/gemini38-round5-2026-12/build_page_r5.py``
(``silences``, the cut) and round 3's ``build_page.py`` (``WORD_TRIM``).
"""

from __future__ import annotations

import math
import subprocess
from collections.abc import Callable

import numpy as np

from app.audio.word_gaps import _OUTPUT

# The split smoke 3 calibrated: a pause is this quiet for this long. Round 5's
# own settings; changing either moves which takes split.
SPLIT_DB = -40.0
SPLIT_SECONDS = 0.35
# Two silences with less sound between them than this are one pause (R4-231, R4-225).
TICK_SECONDS = 0.02
# Only an interior silence is a pause: one starting at the clip's edge or ending at its end is not.
EDGE_SECONDS = 0.05
# The window "sound" is measured in: 10 ms at the module's rate (240 samples at 24 kHz).
WINDOW_SAMPLES = 240
SAMPLE_RATE = 24000
# A slow line's pace (owner's ear, tunatale-tegj.18, 2026-12-14). Round 3's 0.5 s
# gaps were "too slow and spaced. Give the words more length and a bit less
# space." Follow-up 1 (3 lines x 4 paces): 0.3 s gaps with each word stretched
# 1.2x won 2 of 3, "all too slow". Follow-up 2 (4 lines x 4, shuffled): ffmpeg
# atempo at 1.2x picked on every line answered (0.12 s gaps twice, 0.2 s once);
# rubberband at 1.2x drew "hard audio artifacts" on both lines it was judged on.
# With the 60 ms the trim keeps at each word's edge, 0.12 s is 0.24 s of quiet.
# Round 7 (tunatale-n0t1, 2026-12-16): heard as a whole lesson (day 17), the slow
# section at 1.2x was "excruciatingly slow" (1.89x the natural lines). Ear page of
# 10 consecutive day-17 lines, 4 paces: (1.2, 0.12) 65.4 s, (1.0, 0.12) 56.9 s,
# (0.9, 0.05) 50.4 s, (0.8, 0.05) 46.1 s, natural 37.0 s. Owner picked Pace 2:
# no stretch, gaps unchanged.
WORD_GAP_SECONDS = 0.12
# How much longer each lone word is said, by atempo before the trim. 1.0 is a
# pass-through (round 7); the knob stays for the next round.
SLOW_WORD_STRETCH = 1.0

# Round 5's edge filter, minus its loudnorm: 150 ms of silence kept at each edge.
_EDGE_FILTER = (
    "silenceremove=start_periods=1:start_threshold=-50dB:start_silence=0.15,areverse,"
    "silenceremove=start_periods=1:start_threshold=-50dB:start_silence=0.15,areverse"
)
# Round 3's WORD_TRIM: 60 ms kept at each edge of a lone word.
_TRIM_FILTER = (
    "silenceremove=start_periods=1:start_threshold=-60dB:start_silence=0.06,areverse,"
    "silenceremove=start_periods=1:start_threshold=-60dB:start_silence=0.06,areverse"
)


def _ffmpeg(args: list[str], audio: bytes) -> tuple[bytes, str]:
    """Run ffmpeg on *audio* and return its output bytes and its log, or raise ``RuntimeError``."""
    proc = subprocess.run(  # noqa: S603
        ["ffmpeg", "-hide_banner", "-nostats", *args],  # noqa: S607
        input=audio,
        capture_output=True,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"ffmpeg could not process the clip: {proc.stderr.decode(errors='replace')[-300:]}")
    return proc.stdout, proc.stderr.decode(errors="replace")


def parse_silences(ffmpeg_log: str, duration: float) -> list[tuple[float, float]]:
    """The interior silences in a ``silencedetect`` log, as ``(start, end)`` seconds.

    An unterminated ``silence_start`` runs to *duration*. The leading and
    trailing silences are then dropped: only ``start > EDGE_SECONDS`` and
    ``end < duration - EDGE_SECONDS`` is a pause.
    """
    start: float | None = None
    found: list[tuple[float, float]] = []
    for line in ffmpeg_log.splitlines():
        if "silence_start" in line:
            start = float(line.split("silence_start:")[1].split()[0])
        elif "silence_end" in line and start is not None:
            found.append((start, float(line.split("silence_end:")[1].split()[0])))
            start = None
    if start is not None:
        found.append((start, duration))
    return [s for s in found if s[0] > EDGE_SECONDS and s[1] < duration - EDGE_SECONDS]


def merge_pauses(
    silences: list[tuple[float, float]], louder: Callable[[float, float], bool]
) -> list[tuple[float, float]]:
    """*silences* with each pair that is really one pause merged into one.

    Two consecutive silences are one pause when the gap between them is under
    ``TICK_SECONDS``, or when *louder* says the stretch between them holds no
    sound.
    """
    merged: list[tuple[float, float]] = []
    for a, b in silences:
        if merged and (a - merged[-1][1] < TICK_SECONDS or not louder(merged[-1][1], a)):
            merged[-1] = (merged[-1][0], b)
        else:
            merged.append((a, b))
    return merged


def has_sound(samples: np.ndarray, a: float, b: float, rate: int = SAMPLE_RATE) -> bool:
    """Does ``samples[a:b]`` hold a full 10 ms window above ``SPLIT_DB``?

    The power of the loudest window, ``10 * log10(mean square)``, is compared with
    the split's own threshold. A span with no full window in it is not sound.
    """
    span = samples[int(a * rate) : int(b * rate)].astype(np.float64)
    window = rate * WINDOW_SAMPLES // SAMPLE_RATE
    windows = len(span) // window
    if windows == 0:
        return False
    power = float((span[: windows * window].reshape(windows, window) ** 2).mean(axis=1).max())
    return 10 * math.log10(power + 1e-12) >= SPLIT_DB


def find_pauses(audio: bytes) -> tuple[list[tuple[float, float]], float]:
    """The pauses in *audio* and its duration in seconds.

    ``silencedetect`` runs at ``SPLIT_DB``/``SPLIT_SECONDS`` on the bytes (any
    format ffmpeg reads), the same pass decodes mono s16le at ``SAMPLE_RATE`` for
    ``has_sound``, and the log goes through ``parse_silences`` and
    ``merge_pauses``. Raises ``RuntimeError`` when ffmpeg cannot read the audio.
    """
    out, log = _ffmpeg(
        [
            "-i",
            "pipe:0",
            "-af",
            f"silencedetect=n={SPLIT_DB}dB:d={SPLIT_SECONDS}",
            "-f",
            "s16le",
            "-ac",
            "1",
            "-ar",
            str(SAMPLE_RATE),
            "pipe:1",
        ],
        audio,
    )
    samples = np.frombuffer(out, dtype=np.int16).astype(np.float64) / 32768
    duration = len(samples) / SAMPLE_RATE
    pauses = parse_silences(log, duration)
    return merge_pauses(pauses, lambda a, b: has_sound(samples, a, b)), duration


def cut_points(pauses: list[tuple[float, float]]) -> list[float]:
    """The middle of each pause: the times a ladder take is cut at."""
    return [(a + b) / 2 for a, b in pauses]


def _encode(audio: bytes, af: str, start: float | None = None, end: float | None = None) -> bytes:
    """*audio* (or the span *start*..*end* of it) through *af*, as an MP3."""
    chain = af
    if start is not None:
        span = f"atrim=start={start:.3f}"
        if end is not None:
            span += f":end={end:.3f}"
        chain = f"{span},asetpts=PTS-STARTPTS,{af}"
    out, _ = _ffmpeg(["-i", "pipe:0", "-af", chain, "-map_metadata", "-1", *_OUTPUT], audio)
    return out


def cut_ladder(audio: bytes, pieces: int) -> list[bytes] | None:
    """*audio* cut at the middle of its pauses into *pieces* clips, or ``None`` if the count disagrees.

    Each clip has its own edge silence trimmed by round 5's filter. ``None`` means
    the take did not split into the pieces the line has, and should be redrawn.
    """
    pauses, _ = find_pauses(audio)
    if len(pauses) + 1 != pieces:
        return None
    edges: list[float | None] = [0.0, *cut_points(pauses), None]
    return [_encode(audio, _EDGE_FILTER, edges[i], edges[i + 1]) for i in range(pieces)]


def trim_word(audio: bytes) -> bytes:
    """One lone word with round 3's WORD_TRIM: 60 ms kept at each edge, MP3 out."""
    return _encode(audio, _TRIM_FILTER)


def _trimmed_pcm(audio: bytes) -> np.ndarray:
    """*audio* (any format) said :data:`SLOW_WORD_STRETCH` longer, then through WORD_TRIM, as mono
    s16le samples at ``SAMPLE_RATE``. Stretched first, so the trim keeps its 60 ms at each edge.

    Decoded straight through the filter, as round 3 did (``pcm(file, WORD_TRIM)``):
    an MP3 in between would add an encoder delay to every word's edge.
    """
    out, _ = _ffmpeg(
        [
            "-i",
            "pipe:0",
            "-af",
            f"atempo={1 / SLOW_WORD_STRETCH:.4f},{_TRIM_FILTER}",
            "-f",
            "s16le",
            "-ac",
            "1",
            "-ar",
            str(SAMPLE_RATE),
            "pipe:1",
        ],
        audio,
    )
    return np.frombuffer(out, dtype=np.int16)


def _encode_pcm(samples: np.ndarray) -> bytes:
    """Mono s16le *samples* at ``SAMPLE_RATE`` as one MP3."""
    out, _ = _ffmpeg(
        [
            "-f",
            "s16le",
            "-ac",
            "1",
            "-ar",
            str(SAMPLE_RATE),
            "-i",
            "pipe:0",
            "-map_metadata",
            "-1",
            *_OUTPUT,
        ],
        samples.tobytes(),
    )
    return out


def join_words(takes: list[bytes], gap_seconds: float = WORD_GAP_SECONDS) -> bytes:
    """The lone-word *takes* stretched, trimmed and joined in order, one gap between them and none at the ends.

    Raises ``ValueError`` when *takes* is empty: a line with no words is a caller
    bug, not a take to redraw.
    """
    if not takes:
        raise ValueError("join_words needs at least one take")
    gap = np.zeros(int(gap_seconds * SAMPLE_RATE), dtype=np.int16)
    parts: list[np.ndarray] = []
    for i, take in enumerate(takes):
        if i:
            parts.append(gap)
        parts.append(_trimmed_pcm(take))
    return _encode_pcm(np.concatenate(parts))
