"""The ladder cut and the word join (tunatale-tegj.5, ports of round 5's ``silences()`` and round 3's WORD_TRIM).

Real ffmpeg on real audio, as ``test_word_gaps`` does and for the same reason:
the module IS its ffmpeg calls. Every clip is built here — a tone for speech,
digital silence for a pause, a short burst for the tick that round 4 and round 5
both tripped over — so each test states its own answer.

The two xhigh-audit rules these tests pin (both measured before any label):
a stretch between two silences with no full 10 ms window above the split's own
threshold is part of the pause (R5-008 was 11 pieces where the line had 10;
R4-232's 220 ms at -39.6 dB stays sound), and two silences under 20 ms apart
are one pause (R4-231's single 5 ms window at -37 dBFS, R4-225's 0 ms).
"""

from __future__ import annotations

import io
import math
import struct
import subprocess
import wave

import numpy as np
import pytest

from app.audio.ladder_cut import (
    SAMPLE_RATE,
    SLOW_WORD_STRETCH,
    SPLIT_DB,
    SPLIT_SECONDS,
    TICK_SECONDS,
    WORD_GAP_SECONDS,
    cut_ladder,
    cut_points,
    find_pauses,
    has_sound,
    join_words,
    merge_pauses,
    parse_silences,
    trim_word,
)
from app.audio.speech_length import speech_stretches

# Every test here shells out to a real ffmpeg. The two hostile-clock CI jobs run
# `-m "not ffmpeg"` on runners that do not install it (ci.yml says why).
pytestmark = pytest.mark.ffmpeg

_RATE = SAMPLE_RATE


def _tone(seconds: float, peak: float = 0.5) -> list[int]:
    return [int(peak * 32767 * math.sin(2 * math.pi * 440 * i / _RATE)) for i in range(int(seconds * _RATE))]


def _hush(seconds: float) -> list[int]:
    return [0] * int(seconds * _RATE)


def _burst(seconds: float, peak: float) -> list[int]:
    """A square burst at *peak*, so a half-filled window measures ``peak**2 / 2``."""
    amplitude = int(peak * 32767)
    return [amplitude if i % 2 == 0 else -amplitude for i in range(int(seconds * _RATE))]


def _wav(*pieces: list[int]) -> bytes:
    samples = [s for piece in pieces for s in piece]
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(_RATE)
        w.writeframes(struct.pack(f"<{len(samples)}h", *samples))
    return out.getvalue()


def _samples(*pieces: list[int]) -> np.ndarray:
    return np.concatenate([np.asarray(piece, dtype=np.float64) for piece in pieces]) / 32768


def _seconds(clip: bytes) -> float:
    proc = subprocess.run(  # noqa: S603
        [  # noqa: S607
            "ffmpeg",
            "-hide_banner",
            "-nostats",
            "-i",
            "pipe:0",
            "-f",
            "s16le",
            "-ac",
            "1",
            "-ar",
            str(_RATE),
            "pipe:1",
        ],
        input=clip,
        capture_output=True,
        check=True,
    )
    return len(proc.stdout) / 2 / _RATE


# ── the pure half ─────────────────────────────────────────────────────────────

_SILENCEDETECT_LOG = """ffmpeg version 7.1 Copyright (c) 2000-2024 the FFmpeg developers
  Duration: 00:00:03.00, start: 0.000000, bitrate: 384 kb/s
Stream mapping:
  Stream #0:0 -> #0:0 (pcm_s16le (native) -> pcm_s16le (native))
[silencedetect @ 0x600003f0c000] silence_start: 0
[silencedetect @ 0x600003f0c000] silence_end: 0.5 | silence_duration: 0.5
[silencedetect @ 0x600003f0c000] silence_start: 1
[silencedetect @ 0x600003f0c000] silence_end: 1.6 | silence_duration: 0.6
[silencedetect @ 0x600003f0c000] silence_start: 2.7
size=N/A time=00:00:03.00 bitrate=N/A speed= 302x
"""


def test_only_an_interior_silence_is_a_pause() -> None:
    """The leading silence and the one still running at the clip's end are not."""
    assert parse_silences(_SILENCEDETECT_LOG, 3.0) == [(1.0, 1.6)]


def test_an_unterminated_silence_ends_at_the_clip_duration() -> None:
    """``2.7`` has no ``silence_end``, so it runs to the duration — and is then dropped, at the edge."""
    assert parse_silences("[silencedetect @ 0x1] silence_start: 2.7\n", 5.0) == []


def test_the_middle_of_each_pause_is_a_cut() -> None:
    assert cut_points([(1.0, 1.6), (2.0, 3.0)]) == [pytest.approx(1.3), pytest.approx(2.5)]
    assert cut_points([]) == []


def test_two_silences_a_tick_apart_are_one_pause() -> None:
    assert merge_pauses([(1.0, 2.0), (2.0 + TICK_SECONDS / 2, 3.0)], lambda a, b: True) == [(1.0, 3.0)]


def test_two_silences_with_no_sound_between_them_are_one_pause() -> None:
    """The stretch between them is under the split's own threshold, so it is not sound."""
    assert merge_pauses([(1.0, 2.0), (2.3, 3.0)], lambda a, b: False) == [(1.0, 3.0)]


def test_two_silences_with_sound_between_them_stay_two_pauses() -> None:
    assert merge_pauses([(1.0, 2.0), (2.3, 3.0)], lambda a, b: True) == [(1.0, 2.0), (2.3, 3.0)]


def test_a_tone_is_sound() -> None:
    assert has_sound(_samples(_hush(0.02), _tone(0.1, 0.316), _hush(0.02)), 0.02, 0.12) is True


def test_silence_is_not_sound() -> None:
    assert has_sound(_samples(_hush(0.2)), 0.0, 0.2) is False


def test_a_click_under_one_window_wide_is_still_sound_when_loud_enough() -> None:
    """A -10 dBFS burst half-fills a 10 ms window: mean square 0.1/2, i.e. -13 dB, above -40."""
    samples = _samples(_hush(0.02), _burst(0.005, 0.316), _hush(0.02))

    assert pytest.approx(-40.0) == SPLIT_DB
    assert has_sound(samples, 0.0, 0.045) is True


def test_a_click_under_one_window_wide_is_not_sound_when_quiet() -> None:
    """The same window at -40 dBFS carries a mean square of 0.0001/2, i.e. -43 dB, under -40."""
    samples = _samples(_hush(0.02), _burst(0.005, 0.01), _hush(0.02))

    assert has_sound(samples, 0.0, 0.045) is False


def test_a_span_with_no_full_window_in_it_is_not_sound() -> None:
    assert has_sound(_samples(_tone(0.1, 0.316)), 0.0, 0.005) is False


# ── the end-to-end half ───────────────────────────────────────────────────────


def _ladder() -> bytes:
    """Three 0.4 s tones with 0.6 s pauses between them, 0.3 s of silence either end."""
    return _wav(_hush(0.3), _tone(0.4), _hush(0.6), _tone(0.4), _hush(0.6), _tone(0.4), _hush(0.3))


def test_the_pauses_of_a_ladder_are_found_where_they_were_built() -> None:
    pauses, duration = find_pauses(_ladder())

    assert len(pauses) == 2
    assert duration == pytest.approx(3.0, abs=0.02)
    assert [round(a, 1) for a, _ in pauses] == [0.7, 1.7]


def test_a_pause_shorter_than_the_split_threshold_is_not_a_pause() -> None:
    pauses, _ = find_pauses(_wav(_hush(0.3), _tone(0.4), _hush(0.2), _tone(0.4), _hush(0.3)))

    assert pauses == []
    assert pytest.approx(0.35) == SPLIT_SECONDS


def test_a_ladder_cuts_into_one_clip_per_piece() -> None:
    pieces = cut_ladder(_ladder(), 3)

    assert pieces is not None
    assert len(pieces) == 3
    for piece in pieces:
        assert 0.4 <= _seconds(piece) <= 0.8


def test_a_piece_count_that_disagrees_with_the_pauses_is_refused() -> None:
    assert cut_ladder(_ladder(), 4) is None
    assert cut_ladder(_ladder(), 2) is None


def test_a_click_under_a_tick_between_two_silences_is_one_pause() -> None:
    """15 ms is under TICK_SECONDS, so the two silences are one pause and the click is not a piece."""
    clip = _wav(_hush(0.3), _tone(0.4), _hush(0.5), _burst(0.015, 0.316), _hush(0.5), _tone(0.4), _hush(0.3))

    assert pytest.approx(0.02) == TICK_SECONDS
    assert len(find_pauses(clip)[0]) == 1


def test_a_burst_over_a_tick_between_two_silences_is_a_piece() -> None:
    clip = _wav(_hush(0.3), _tone(0.4), _hush(0.5), _burst(0.06, 0.316), _hush(0.5), _tone(0.4), _hush(0.3))

    assert len(find_pauses(clip)[0]) == 2


def test_a_word_is_trimmed_to_the_edges_it_kept() -> None:
    trimmed = trim_word(_wav(_hush(0.3), _tone(0.4), _hush(0.3)))

    assert _seconds(trimmed) == pytest.approx(0.4 + 2 * 0.06, abs=0.06)


def test_words_are_joined_by_one_gap_and_none_at_the_ends() -> None:
    takes = [_wav(_hush(0.3), _tone(0.4), _hush(0.3)) for _ in range(3)]

    joined = join_words(takes)

    stretches = speech_stretches(joined)
    assert len(stretches) == 3
    gaps = [stretches[i + 1][0] - stretches[i][1] for i in range(2)]
    # The gap plus what each trim keeps at its edges: 0.06 + 0.5 + 0.06 = 0.62 s,
    # measured 0.620 on this clip. Each take is decoded straight through the trim
    # (round 3's pcm(file, WORD_TRIM)); an MP3 between the trim and the join added
    # an encoder delay and measured 0.676.
    assert gaps == [pytest.approx(WORD_GAP_SECONDS + 2 * 0.06, abs=0.03)] * 2
    assert stretches[0][0] < 0.22


def test_each_word_is_said_at_its_own_length() -> None:
    """Owner's pick, 2026-12-16 (tunatale-n0t1, round 7): Pace 2, no stretch. 1.2x made a whole
    lesson's slow section "excruciatingly slow".

    Two joins of one word each, so the edges and the encoder's padding cancel: a word 0.5 s longer
    joins 0.5 s longer (0.6 s at round 6's 1.2x). The literal, not 0.5 * SLOW_WORD_STRETCH, so a
    change to the knob fails here."""
    long, short = (join_words([_wav(_hush(0.3), _tone(s), _hush(0.3))]) for s in (1.0, 0.5))

    assert _seconds(long) - _seconds(short) == pytest.approx(0.5, abs=0.03)
    assert SLOW_WORD_STRETCH == 1.0


def test_joining_no_words_is_a_refusal() -> None:
    with pytest.raises(ValueError):
        join_words([])


def test_audio_ffmpeg_cannot_read_is_an_error_not_a_refusal() -> None:
    with pytest.raises(RuntimeError, match="ffmpeg"):
        find_pauses(b"not audio at all")
    with pytest.raises(RuntimeError, match="ffmpeg"):
        trim_word(b"not audio at all")
