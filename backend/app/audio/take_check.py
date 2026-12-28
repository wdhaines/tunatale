"""Did a TTS take say the consonant it was asked for? (tunatale-ve4p.29)

The owner, 2026-10-14, on Cebuano day 5: the first key phrase, "Kaon na ta!",
said PA — "it's just unacceptable for those to keep being broken." The same
voice had said "adto" as "adpo" the day before. Gemini TTS is nondeterministic,
so a bad take is fixed by drawing another one; what was missing was a way to
know a take is bad without a listener.

How a take is scored
--------------------
A character CTC model (a language plugin's, see ``TakeCheckConfig``) turns the
audio into per-frame log-probabilities. The score is the CTC log-likelihood of
the text the take was asked to say, minus the best log-likelihood of the same
text with one consonant swapped for a rival the language names (Cebuano: ``t``
as ``p``/``b``, ``n`` as ``m``, ``h`` as ``z``/``y``/``l``), taken at the worst
one. Below zero, the model hears the rival.

Measured on live takes, 2026-10-14, with the Norwegian wav2vec2 model the
slicer already loads: 7 deliberate "pa"/"adpo" renders scored -5.2 to -8.7, and
19 fresh takes of "Kaon na ta!" and "adto" split into 17 at +1.4 to +10.3 and 2
at -6.5 / -6.9. Nothing fell between -5.2 and +1.4, so the threshold is zero.
Since 2026-12-04 (tunatale-f9bp) Cebuano's check runs on MMS-1b-all with its
Cebuano adapter, per the rule that a speech model hears the learner's language
(``tests/test_speech_model_languages.py``); the zero line held on the owner's
Day 3 drill labels (``app/plugins/languages/ceb/take_check.py`` has the table).

The whole-text comparison is load-bearing. The first measure scored only the
frames the aligner gave the ``t``, and on "adto" all three "adpo" controls
passed: in a ``dt`` cluster the aligner put the ``t`` on the ``d``'s frames.
Summing over every alignment (the CTC forward algorithm) asks the model the
question directly.

The same model pass also asks whether a line said a word twice
(``doubled_word_margin``, tunatale-gma0), for a language that names its word
break (``TakeCheckConfig.word_break``), and places the words whose s a voice
says as sh (``TakeChecker.hushed``, tunatale-h0q3.100) so their hiss can be
measured.
"""

from __future__ import annotations

import logging
import re
import subprocess
import threading
import unicodedata
from collections.abc import Callable, Mapping
from dataclasses import dataclass

import numpy as np

from app.audio.alignment import MODEL_SAMPLE_RATE
from app.languages import TakeCheckConfig, get_take_check_for_tts_locale

logger = logging.getLogger(__name__)

# A glottal stop between like vowels is a closure this long or longer: a dip of
# CLOSURE_DIP_DB under the word's loudest 10 ms frame, held. Measured against
# the owner's blind ear test, 2026-10-14 (tunatale-ve4p.24): 17 of 18 takes of
# miinom and kaayo agreed, the one that lacked the stop measured 20 ms, and the
# one disagreement was a take heard WITH the stop that also measured 20 ms — a
# false alarm, which costs one more take.
# Unchanged on gemini-3.8 (tunatale-tegj.6, 2026-12-23), for want of labels: of 11 such words the owner
# heard on 3.8, two lacked the stop ("Oo", at 30 ms, failed, and at 50 ms, passed) and nine had it (50 to
# 400 ms). Five without it are the least a new line could be drawn on.
CLOSURE_MIN_MS = 40
CLOSURE_DIP_DB = 20.0
# The word is the frames within this many dB of its peak; quieter is the
# silence around it, which is no closure.
_WORD_FLOOR_DB = 30.0
_FRAME = MODEL_SAMPLE_RATE // 100  # 10 ms

# How many more takes a failed one may draw. Measured: about one take in ten
# fails, so three re-draws leave about one clip in ten thousand unfixed, and
# that one is logged.
TAKE_CHECK_REROLLS = 3


def ctc_log_likelihood(log_probs: np.ndarray, tokens: list[int], blank: int) -> float:
    """``log P(tokens | audio)`` summed over every CTC alignment (the forward algorithm).

    States are ``[blank, t0, blank, t1, …, blank]``. A state is entered from
    itself, from the one before, or from two before when that skips a blank
    between two DIFFERENT tokens; a doubled letter must keep its blank.
    ``-inf`` when the text cannot fit in the frames. *tokens* is never empty:
    a text with nothing to say has nothing to check (``TakeChecker.margin``).
    """
    ext = [blank]
    for token in tokens:
        ext += [token, blank]
    n_states = len(ext)
    can_skip = np.array([s > 1 and ext[s] != blank and ext[s] != ext[s - 2] for s in range(n_states)])
    alpha = np.full(n_states, -np.inf)
    alpha[:2] = log_probs[0, ext[:2]]
    for t in range(1, len(log_probs)):
        stay = alpha
        step = np.concatenate(([-np.inf], alpha[:-1]))
        skip = np.where(can_skip, np.concatenate(([-np.inf, -np.inf], alpha[:-2])), -np.inf)
        alpha = np.logaddexp(np.logaddexp(stay, step), skip) + log_probs[t, ext]
    return float(np.logaddexp(alpha[-1], alpha[-2]))


def swap_margin(
    log_probs: np.ndarray, text: str, vocab: Mapping[str, int], blank: int, swaps: Mapping[str, str]
) -> float | None:
    """The intended text's log-likelihood minus its best rival's, at the worst swappable character.

    ``None`` when *text* holds nothing *swaps* tests. The zero line holds on gemini-3.8 (tunatale-tegj.6): 2 of
    the 339 takes the owner heard right fall below it.
    """
    tokens = [vocab[ch] for ch in text]
    base = ctc_log_likelihood(log_probs, tokens, blank)
    margins = []
    for i, ch in enumerate(text):
        for rival in swaps.get(ch, ""):
            swapped = [*tokens[:i], vocab[rival], *tokens[i + 1 :]]
            margins.append(base - ctc_log_likelihood(log_probs, swapped, blank))
    return min(margins) if margins else None


def doubled_word_margin(
    log_probs: np.ndarray, text: str, vocab: Mapping[str, int], blank: int, word_break: str
) -> tuple[float, str]:
    """*text*'s log-likelihood minus its best rival with one word said twice, and that word.

    Below zero, the model hears a word twice (tunatale-gma0). The owner's Day 3
    drill, 2026-12-04, had "Ibilin ko ring akong amigo dinhi." with "akong" said
    twice; measured 2026-12-05 on that lesson's 60 takes (MMS-1b, Cebuano
    adapter), it scored -39.9 and every other take, passed or with a consonant
    fault, +16.9 or more. A take's length did not separate it (16th of 60
    against the length expected from its text): one short word is inside the
    voice's own spread of pace. The line is zero, as for ``swap_margin``. On gemini-3.8 (tunatale-tegj.6) 1 of the
    366 takes the owner heard right falls below it, and 34 of the 176 heard wrong for any reason.
    """

    def likelihood(spelled: str) -> float:
        return ctc_log_likelihood(log_probs, [vocab[ch] for ch in spelled], blank)

    words = text.split(word_break)
    base = likelihood(text)
    rival, word = max((likelihood(word_break.join([*words[: i + 1], *words[i:]])), w) for i, w in enumerate(words))
    return base - rival, word


def decode_audio(audio: bytes) -> np.ndarray:
    """Encoded audio (a take's MP3) as mono float32 at the model's rate, via ffmpeg."""
    proc = subprocess.run(
        ["ffmpeg", "-nostdin", "-loglevel", "error", "-i", "pipe:0", "-ac", "1", "-ar", str(MODEL_SAMPLE_RATE)]
        + ["-f", "f32le", "-"],
        input=audio,
        capture_output=True,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"ffmpeg decode failed: {proc.stderr.decode()[:300]}")
    return np.frombuffer(proc.stdout, dtype=np.float32)


def glottal_closure_ms(samples: np.ndarray) -> int:
    """The longest dip inside the word, in ms: frames ``CLOSURE_DIP_DB`` or more under its peak.

    *samples* is mono at the model's rate. Any oral stop (k, d, t) reads as a
    closure too, so this says something only about a word with none where the
    stop should be — which is why a language chooses the texts it screens.
    """
    n = len(samples) // _FRAME
    frames = samples[: n * _FRAME].astype(np.float64).reshape(n, _FRAME)
    db = 20 * np.log10(np.sqrt((frames**2).mean(axis=1)) + 1e-9)
    peak = db.max()
    word = np.flatnonzero(db > peak - _WORD_FLOOR_DB)
    longest = run = 0
    for level in db[word[0] : word[-1] + 1]:
        run = run + 1 if level < peak - CLOSURE_DIP_DB else 0
        longest = max(longest, run)
    return longest * 10


# ── A one-word take, heard by a model that knows the language's family ──────────
#
# (tunatale-h0q3.40 stress, tunatale-gma0 S3 sound; measured 2026-12-01 on the
# owner's labelled takes, probes in ~/TunaTaleLive/research/ceb-sound-labels-2026-12/s3/.)
#
# A card's word is said on its own, so two more questions can be put to its
# take: which syllable it stresses, and whether it sounds more like a near-miss
# spelling than like the word. The Norwegian wav2vec2 the consonant check ran
# on until 2026-12-04 (tunatale-f9bp) answers neither: against the owner's 22 takes with a wrong sound it
# caught 3 at about 3 false alarms in 100 right takes. Four other models were
# measured on the same takes and cut; MMS-1b-all with its Tagalog adapter caught
# 13 (Cebuano's own adapter 5: it writes Spanish-era spelling, "victima",
# "cape", so it marks down right takes too). A language plugin names its
# listener (``TakeCheckConfig.listener_id``).
#
# Stress: the stressed syllable is the one whose vowel's pitch RISES most
# (``syllable_rises``), with the letters placed by the listener's own Viterbi
# path. Part A's bars and its rows on the same takes (labelled: wrong caught,
# right discarded; deck: the same):
#
#     bar                      >= 23/27   <= 22/83   >= 11/17   <= 22/97
#     MMS aligner timings         25/27      20/83      13/17      18/97
#     Norwegian timings           24/27      19/83      15/17      25/97
#     MMS-1b Tagalog (this)       25/27      14/83      13/17      16/97
#
# Sound: the word's CTC likelihood against its best near-miss rival
# (``class_rivals``: the kinds of error found in the owner's labels, a vowel
# shifted, a consonant swapped, a sound dropped or added, two sounds swapped, a
# syllable said again). A take fails below SOUND_CUT, the 2nd percentile of
# 117 right takes in the voice's own MP3 (24 kHz): 2 of them fall below it and
# 10 of 16 wrong ones. Cut on other words only (leave one word out), 13 of 22
# wrong takes and 7 of 250 right ones fell below.
#
# gemini-3.8 (tunatale-tegj.6, 2026-12-23): it hears far less. On the owner's verdicts on 223 one-word takes
# (25 with a wrong sound over 14 words, 198 right; 98 of them had already passed this check in a render):
#
#     cut                                     wrong caught    right failed
#     -7.8 (this)                                1/25          2/198 (1.0 %)
#     2nd percentile, leave one word out         2/25          5/198 (2.5 %)
#     3rd percentile (about -6.7)                5/25          7/198 (3.5 %), four of the five one word
#     10th percentile (about -4.4)              10/25         21/198 (10.6 %)
#
# No cut catches three more within 3 % false alarms, so it stays: it costs few re-draws, and a pass from it
# says little about a 3.8 word.
SOUND_CUT = -7.8

_VOWELS = "aeiou"
_CONSONANTS = "bdghklmnprstwy"
# The neighbours a consonant is swapped for: same place or manner (t said p, r said l, m said n).
_NEAR = {"p": "bm", "b": "pmw", "m": "nbp", "t": "dnp", "d": "trln", "n": "mtdg", "k": "gt", "g": "kn"}
_NEAR |= {"l": "rdn", "r": "ld", "s": "h", "h": "s", "w": "b", "y": "l"}
# A vowel's pitch window reaches this far past the letter's own frames (run.py's 20 ms).
_VOWEL_PAD_SECONDS = 0.02


# The checks whose failure changes what the line means (owner, 2026-12-17: a
# contraction said in full is acceptable, a change of meaning never is). A take
# that fails one is the last to be kept, and the gave-up bead leads with it
# (``.claude/hooks/take_gave_up_bead.py`` holds the same names, pinned by a test).
BLOCKING_CHECKS = frozenset({"word"})


@dataclass(frozen=True)
class Check:
    """One question asked of a take: did it pass, by how much (0 is the line), and what was heard."""

    name: str
    passed: bool
    margin: float
    reason: str

    @property
    def blocking(self) -> bool:
        """Whether failing this check changes the meaning of what is said (:data:`BLOCKING_CHECKS`)."""
        return self.name in BLOCKING_CHECKS


def letters(text: str) -> str:
    """*text* as plain lower-case letters: accents, marks, hyphens and spaces gone."""
    return re.sub(r"[^a-z]", "", unicodedata.normalize("NFD", text.lower()))


def letter_frames(log_probs: np.ndarray, tokens: list[int], blank: int) -> list[np.ndarray] | None:
    """The frames the best CTC path gives each token, or ``None`` when the text cannot fit the frames."""
    ext = [blank]
    for token in tokens:
        ext += [token, blank]
    n_states, n_frames = len(ext), len(log_probs)
    if n_frames < len(tokens):
        return None
    can_skip = np.array([s > 1 and ext[s] != blank and ext[s] != ext[s - 2] for s in range(n_states)])
    best = np.full(n_states, -np.inf)
    best[:2] = log_probs[0, ext[:2]]
    back = np.zeros((n_frames, n_states), dtype=int)
    for t in range(1, n_frames):
        moves = np.stack(
            [
                best,
                np.concatenate(([-np.inf], best[:-1])),
                np.where(can_skip, np.concatenate(([-np.inf, -np.inf], best[:-2])), -np.inf),
            ]
        )
        back[t] = moves.argmax(axis=0)
        best = moves.max(axis=0) + log_probs[t, ext]
    state = n_states - 1 if best[-1] >= best[-2] else n_states - 2
    if not np.isfinite(best[state]):
        return None
    path = []
    for t in range(n_frames - 1, -1, -1):
        path.append(state)
        state -= back[t, state]
    states = np.array(path[::-1])
    return [np.flatnonzero(states == 2 * i + 1) for i in range(len(tokens))]


# ── An s said as sh (tunatale-h0q3.100) ─────────────────────────────────────────
#
# The owner's day-6 marks, 2026-12-09: 10 of 11 wrong lines were siya said
# "shiya" or "sha", the Tagalog sound. A sh's hiss sits lower than an s's, so
# the measure is the spectral centroid of the hiss (power above 1.5 kHz). It
# needs no model; the model only says where the word is.
#
# Measured with this check and its model on the owner's labels, 2026-12-09:
# 24 blind A/B takes of two day-6 lines and the 24 day-6 lesson lines with siya.
# It agreed on 46 of 48. Every take heard "sh" measured 4,978 Hz or lower and
# every take heard with s 5,839 Hz or higher, apart from two misses. One line
# heard "sh" measured 5,788 Hz. The other take said its line twice: the owner
# judged the first siya, and the check judged the second, which was hushed at
# 4,973 Hz; the doubled check re-draws that take anyway. Probes, clips and
# labels: ~/TunaTaleLive/research/ceb-hush-labels-2026-12/ (control.py).
# Unchanged on gemini-3.8: it agreed with the owner on 43 of 45 takes (rounds 1, 2 and 4: 21/22, 12/12, 10/11).
HUSH_CUT_HZ = 5400.0
# A frame is hiss when this share of its power is above _HISS_FLOOR_HZ and it is
# louder than _HISS_LEVEL of the take's loudest frame; a run shorter than
# _HISS_MIN_FRAMES is a stop's release or a breath, which measured low.
_HISS_SHARE, _HISS_FLOOR_HZ, _HISS_LEVEL, _HISS_MIN_FRAMES = 0.7, 2500.0, 0.03, 3
_CENTROID_FLOOR_HZ = 1500.0
_HISS_WINDOW_S, _HISS_HOP_S = 0.02, 0.01
# How far from the frames the model gives the s a hiss may start or end.
_HUSH_REACH_S = 0.1


def sibilant_runs(samples: np.ndarray, rate: int = MODEL_SAMPLE_RATE) -> list[tuple[float, float, float]]:
    """Each run of hiss in *samples*: ``(start s, end s, centroid Hz)``, in order.

    Windows of 20 ms every 10 ms. A window is hiss when most of its power is
    high (``_HISS_SHARE`` above ``_HISS_FLOOR_HZ``) and it is not silence. The
    centroid is taken over the run's summed power above ``_CENTROID_FLOOR_HZ``.
    """
    window, hop = int(rate * _HISS_WINDOW_S), int(rate * _HISS_HOP_S)
    if len(samples) < window:
        return []
    starts = range(0, len(samples) - window + 1, hop)
    frames = np.stack([samples[i : i + window].astype(np.float64) for i in starts])
    power = np.abs(np.fft.rfft(frames * np.hanning(window), axis=1)) ** 2
    freqs = np.fft.rfftfreq(window, 1 / rate)
    loud = np.sqrt((frames**2).mean(axis=1))
    share = power[:, freqs > _HISS_FLOOR_HZ].sum(axis=1) / (power.sum(axis=1) + 1e-12)
    hiss = (loud > _HISS_LEVEL * loud.max()) & (share > _HISS_SHARE)
    band = freqs > _CENTROID_FLOOR_HZ
    runs = []
    i = 0
    while i < len(hiss):
        if not hiss[i]:
            i += 1
            continue
        j = i
        while j < len(hiss) and hiss[j]:
            j += 1
        if j - i >= _HISS_MIN_FRAMES:
            summed = power[i:j, band].sum(axis=0)
            centroid = float((summed * freqs[band]).sum() / summed.sum())
            runs.append((i * _HISS_HOP_S, (j - 1) * _HISS_HOP_S + _HISS_WINDOW_S, centroid))
        i = j
    return runs


# Boersma (1993) autocorrelation pitch, his published defaults; nothing here was
# fitted to the takes. Checked against Praat on 287 takes: median error 0.002
# semitones, 0.1% of frames off by more than one.
_PITCH_STEP, _PITCH_FLOOR, _PITCH_CEILING = 0.005, 75.0, 500.0
_VOICING, _SILENCE, _OCTAVE, _JUMP, _VOICED_UNVOICED, _CANDIDATES = 0.45, 0.03, 0.01, 0.35, 0.14, 15


def pitch_track(samples: np.ndarray, rate: int = MODEL_SAMPLE_RATE) -> tuple[np.ndarray, np.ndarray]:
    """Frame times (s) and f0 (Hz, NaN where unvoiced), one frame every 5 ms."""
    x = np.asarray(samples, dtype=np.float64)
    width = int(round(3 / _PITCH_FLOOR * rate))
    hop = int(round(_PITCH_STEP * rate))
    n = (len(x) - width) // hop + 1
    if n <= 0:
        return np.zeros(0), np.zeros(0)
    times = (len(x) / rate - (n - 1) * _PITCH_STEP) / 2 + np.arange(n) * _PITCH_STEP
    window = np.hanning(width)
    size = 1 << int(np.ceil(np.log2(2 * width)))

    def autocorrelation(s: np.ndarray) -> np.ndarray:
        return np.fft.irfft(np.abs(np.fft.rfft(s, size)) ** 2)[:width]

    window_ac = autocorrelation(window)
    window_ac /= window_ac[0]
    peak = np.abs(x - x.mean()).max()
    lo, hi = int(rate / _PITCH_CEILING), int(np.ceil(rate / _PITCH_FLOOR))
    freqs = np.zeros((n, _CANDIDATES))
    strengths = np.full((n, _CANDIDATES), -np.inf)
    for i in range(n):
        start = min(max(int(round(times[i] * rate - width / 2)), 0), len(x) - width)
        s = x[start : start + width]
        s = s - s.mean()
        local = np.abs(s[width // 2 - width // 6 : width // 2 + width // 6]).max()
        strengths[i, 0] = _VOICING + max(0.0, 2 - (local / peak if peak else 0.0) / (_SILENCE / (1 + _VOICING)))
        r = autocorrelation(s * window)
        if r[0] <= 0:
            continue
        r = r / r[0] / window_ac
        lags = np.arange(lo, min(hi, width // 2 + width // 6))
        lags = lags[(r[lags] > r[lags - 1]) & (r[lags] >= r[lags + 1]) & (r[lags] > 0.5 * _VOICING)]
        found = []
        for j in lags:
            p, q, u = r[j - 1], r[j], r[j + 1]
            curve = p - 2 * q + u
            d = 0.5 * (p - u) / curve if curve else 0.0
            f = rate / (j + d)
            v = q - 0.25 * (p - u) * d
            v = 1 / v if v > 1 else v
            if _PITCH_FLOOR <= f <= _PITCH_CEILING:
                found.append((v - _OCTAVE * np.log2(_PITCH_FLOOR / f), f))
        for m, (v, f) in enumerate(sorted(found, reverse=True)[: _CANDIDATES - 1]):
            freqs[i, m + 1], strengths[i, m + 1] = f, v
    scale = 0.01 / _PITCH_STEP
    score = strengths[0].copy()
    back = np.zeros((n, _CANDIDATES), dtype=int)
    for i in range(1, n):
        a, b = freqs[i - 1][:, None], freqs[i][None]
        both = (a > 0) & (b > 0)
        ratio = np.where(a > 0, a, 1) / np.where(b > 0, b, 1)
        cost = np.where(both, _JUMP * np.abs(np.log2(ratio)), np.where((a > 0) != (b > 0), _VOICED_UNVOICED, 0)) * scale
        moves = score[:, None] - cost
        back[i] = moves.argmax(axis=0)
        score = moves.max(axis=0) + strengths[i]
    best = int(score.argmax())
    f0 = np.zeros(n)
    for i in range(n - 1, -1, -1):
        f0[i] = freqs[i, best]
        best = back[i, best]
    return times, np.where(f0 > 0, f0, np.nan)


def syllable_rises(
    samples: np.ndarray, log_probs: np.ndarray, syllables: list[str], vocab: Mapping[str, int], blank: int
) -> list[float] | None:
    """How far each syllable's pitch rises over its vowel, in semitones; ``None`` if nothing could be measured.

    The vowel's frames come from the listener's best path, and the window
    reaches 20 ms either side (run.py's two fallbacks, the whole syllable and
    30 ms around its middle, are left out: a window at least 60 ms wide always
    holds one of the tracker's 5 ms frames). A window with fewer than two voiced
    frames rises by nothing.
    """
    word = "".join(syllables)
    frames = letter_frames(log_probs, [vocab[ch] for ch in word], blank)
    if frames is None:
        return None
    seconds = len(samples) / len(log_probs) / MODEL_SAMPLE_RATE
    times, f0 = pitch_track(samples)
    tones = 12 * np.log2(f0 / 100)
    rises, at, measured = [], 0, False
    for syllable in syllables:
        own = frames[at : at + len(syllable)]
        vowel = [f for f, ch in zip(own, syllable, strict=True) if ch in _VOWELS] or own
        at += len(syllable)
        v0, v1 = vowel[0][0] * seconds, (vowel[-1][-1] + 1) * seconds
        voiced = tones[(times >= v0 - _VOWEL_PAD_SECONDS) & (times <= v1 + _VOWEL_PAD_SECONDS)]
        voiced = voiced[~np.isnan(voiced)]
        measured |= len(voiced) > 1
        rises.append(float(voiced[-1] - voiced[0]) if len(voiced) > 1 else 0.0)
    return rises if measured else None


def _syllables_of(word: str) -> list[str]:
    """Onset + vowels + a coda the next syllable does not need: enough to place a repeated syllable."""
    return re.findall(r"[^aeiou]*[aeiou]+(?:[^aeiou]+$|[^aeiou](?=[^aeiou]))?", word) or [word]


def class_rivals(word: str) -> dict[str, set[str]]:
    """Near-miss spellings of *word*, by the kind of error: V vowel, C consonant, N neighbour consonant,
    D dropped, I added, T two sounds swapped, P a syllable or letter said again."""
    out: dict[str, set[str]] = {k: set() for k in "VCNDITP"}
    for i, ch in enumerate(word):
        head, tail = word[:i], word[i + 1 :]
        if ch in _VOWELS:
            out["V"] |= {head + r + tail for r in _VOWELS if r != ch}
        if ch in _CONSONANTS:
            out["C"] |= {head + r + tail for r in _CONSONANTS if r != ch}
        out["N"] |= {head + r + tail for r in _NEAR.get(ch, "")}
        out["D"].add(head + tail)
        if tail and tail[0] != ch:
            out["T"].add(head + tail[0] + ch + tail[1:])
        out["P"].add(head + ch + ch + tail)
    for i in range(len(word) + 1):
        out["I"] |= {word[:i] + r + word[i:] for r in _VOWELS + _CONSONANTS}
    parts = _syllables_of(word)
    for j, part in enumerate(parts):
        out["P"] |= {"".join(parts[:j]) + part + part + "".join(parts[j + 1 :]), part + word, word + part}
    return {k: v - {word} for k, v in out.items()}


def sound_margin(
    log_probs: np.ndarray, word: str, vocab: Mapping[str, int], blank: int
) -> tuple[float, str] | tuple[None, None]:
    """*word*'s log-likelihood minus its most likely near-miss rival's, and that rival."""
    rivals = [r for group in class_rivals(word).values() for r in group if r and all(ch in vocab for ch in r)]
    if not rivals:
        return None, None
    base = ctc_log_likelihood(log_probs, [vocab[ch] for ch in word], blank)
    margins = {r: base - ctc_log_likelihood(log_probs, [vocab[ch] for ch in r], blank) for r in sorted(set(rivals))}
    rival = min(margins, key=margins.__getitem__)
    return margins[rival], rival


class TakeChecker:
    """Scores takes for one language. The model loads on the first take that needs it."""

    def __init__(self, config: TakeCheckConfig, *, decode: Callable[[bytes], np.ndarray] = decode_audio) -> None:
        self._config = config
        self._decode = decode
        self._model = None
        self._unavailable = False
        self._listener = None
        self._listener_unavailable = config.listener_id is None or config.listener_factory is None
        # Takes can arrive together on several threads; without this each started
        # a load of its own of a ~1B-parameter model (tunatale-vagg).
        self._load_lock = threading.Lock()
        # The last take's emissions: the consonant and doubled checks ask the
        # same model about the same take, and its pass is the expensive part.
        self._last: tuple[bytes, np.ndarray] | None = None

    def _loaded(self):
        with self._load_lock:
            return self._load_model()

    def _load_model(self):
        if self._model is None and not self._unavailable:
            try:
                self._model = self._config.model_factory(self._config.model_id)
            except Exception as e:  # noqa: BLE001 — an unloadable model must not fail a render
                self._unavailable = True
                logger.warning(
                    "TAKE_CHECK_UNAVAILABLE model=%s: %s — takes are rendered UNCHECKED"
                    " for a consonant said wrong or a word said twice",
                    self._config.model_id,
                    e,
                )
        return self._model

    def unavailable(self, *, one_word: bool) -> bool:
        """Whether a take just asked about went unheard because a model would not load (tunatale-bcrf).

        Known only after asking: the models load on the first take that needs
        them. *one_word*: the take was also put to the listener. A language that
        names no listener is not missing one.
        """
        wants_listener = self._config.listener_id is not None and self._config.listener_factory is not None
        return self._unavailable or (one_word and wants_listener and self._listener_unavailable)

    def hears_stress_on(self, voice: str) -> bool:
        """Whether a take by *voice* is asked its stress: only a voice it was measured on."""
        return voice in self._config.stress_voices

    def margin(self, audio: bytes, text: str) -> float | None:
        """How well *audio* says *text*: below zero fails. ``None`` when nothing could be asked.

        The worst of the checks that apply: the consonant swap (``swap_margin``)
        and, for a text the language screens, the glottal closure, scored as
        tens of ms over ``CLOSURE_MIN_MS``. Both are zero at their own line, so
        the lower one decides, and a re-draw keeps the take that scored best.
        """
        samples: list[np.ndarray] = []

        def decoded() -> np.ndarray:
            if not samples:
                samples.append(self._decode(audio))
            return samples[0]

        scores = []
        screen = self._config.closure_screen
        if screen is not None and screen(text):
            scores.append((glottal_closure_ms(decoded()) - CLOSURE_MIN_MS) / 10)
        swapped = self._swap_margin(decoded, text, audio)
        if swapped is not None:
            scores.append(swapped)
        return min(scores) if scores else None

    def _swap_margin(self, decoded: Callable[[], np.ndarray], text: str, audio: bytes) -> float | None:
        spelled = self._config.normalize(text)
        if spelled is None or not any(ch in self._config.swaps for ch in spelled):
            return None
        model = self._loaded()
        if model is None or any(ch not in model.vocab for ch in spelled):
            return None
        return swap_margin(
            self._log_probs(model, decoded, audio), spelled, model.vocab, model.blank, self._config.swaps
        )

    def _log_probs(self, model, decoded: Callable[[], np.ndarray], audio: bytes) -> np.ndarray:
        last = self._last
        if last is not None and last[0] == audio:
            return last[1]
        log_probs = model.log_probs(decoded())
        self._last = (audio, log_probs)
        return log_probs

    def _asked(self, fn, audio: bytes, text: str):
        """*fn* of the consonant model's emissions for *audio*, or ``None`` when no model loaded."""
        model = self._loaded()
        if model is None:
            return None
        return fn(self._log_probs(model, lambda: self._decode(audio), audio), model.vocab, model.blank, text)

    def added(self, audio: bytes, text: str, spare: int = 0) -> list[Check]:
        """Whether *audio* holds a word *text* lacks (tunatale-tegj.15): one ``Check``, or none.
        It passes with up to *spare* letters more than the text."""
        fn = self._config.added_letters_fn
        extra = self._asked(fn, audio, text) if fn is not None else None
        if extra is None:
            return []
        return [Check("added", extra <= spare, float(-extra), f"heard {extra} letters more than {text!r}")]

    def contracted(self, audio: bytes, text: str) -> list[Check]:
        """Whether *audio* said a contraction of *text* in full (tegj.14 § 2b): one ``Check``, or none."""
        fn = self._config.contraction_fn
        margin = self._asked(fn, audio, text) if fn is not None else None
        if margin is None:
            return []
        return [Check("contraction", margin >= 0, margin, f"a contraction in {text!r} said in full")]

    def other_word(self, audio: bytes, text: str) -> list[Check]:
        """Whether *audio* said a listed word of *text* as a different word (tegj.17): one ``Check``, or none."""
        fn = self._config.other_word_fn
        said = self._asked(fn, audio, text) if fn is not None else None
        if said is None:
            return []
        margin, word, rival = said
        return [Check("word", margin >= 0, margin, f"{word!r} said as {rival!r}")]

    def doubled_vowel(self, audio: bytes, text: str) -> list[Check]:
        """Whether *audio* said the doubled vowel *text* opens with (Aa) as one vowel (tegj.25): one ``Check``, or none."""
        fn = self._config.doubled_vowel_fn
        said = self._asked(fn, audio, text) if fn is not None else None
        if said is None:
            return []
        return [Check("vowels", said, 1.0 if said else -1.0, f"the opening doubled vowel of {text!r} said as one")]

    def doubled(self, audio: bytes, text: str) -> list[Check]:
        """Whether *audio* said a word of *text* twice: one ``Check``, or none when nothing could be asked."""
        word_break = self._config.word_break
        spelled = self._config.normalize(text) if word_break is not None else None
        if spelled is None:
            return []
        model = self._loaded()
        if model is None or any(ch not in model.vocab for ch in spelled + word_break):
            return []
        log_probs = self._log_probs(model, lambda: self._decode(audio), audio)
        margin, word = doubled_word_margin(log_probs, spelled, model.vocab, model.blank, word_break)
        return [Check("doubled", self.passes(margin), margin, f"said {word!r} twice")]

    def hushed(self, audio: bytes, text: str) -> list[Check]:
        """Whether *audio* said a listed word's s as sh: one ``Check`` (the lowest), or none when nothing could be asked.

        The model places each s of a listed word (``letter_frames``), and the
        hiss nearest it is measured (``sibilant_runs``). Placing matters: "sa
        siya" has sa's hiss first, and a rule that judged the first hiss would
        judge the wrong word.
        """
        words, word_break = self._config.hush_words, self._config.word_break
        spelled = self._config.normalize(text) if words and word_break is not None else None
        if spelled is None:
            return []
        places = []
        at = 0
        for word in spelled.split(word_break):  # type: ignore[arg-type]
            if word in words:
                places += [(at + i, word) for i, ch in enumerate(word) if ch == "s"]
            at += len(word) + len(word_break)  # type: ignore[arg-type]
        if not places:
            return []
        model = self._loaded()
        if model is None or any(ch not in model.vocab for ch in spelled):
            return []
        samples = self._decode(audio)
        log_probs = self._log_probs(model, lambda: samples, audio)
        frames = letter_frames(log_probs, [model.vocab[ch] for ch in spelled], model.blank)
        if frames is None:
            return []
        seconds_per_frame = len(samples) / MODEL_SAMPLE_RATE / len(log_probs)
        runs = sibilant_runs(samples)
        heard = []
        for index, word in places:
            when = (float(frames[index].mean()) + 0.5) * seconds_per_frame
            near = [r for r in runs if r[0] - _HUSH_REACH_S <= when <= r[1] + _HUSH_REACH_S]
            if near:
                start, end, hz = min(near, key=lambda r: max(r[0] - when, when - r[1], 0.0))
                heard.append((hz, word))
        if not heard:
            return []
        hz, word = min(heard)
        passed = hz >= HUSH_CUT_HZ
        sound = "s" if passed else "sh"
        return [Check("hushed", passed, (hz - HUSH_CUT_HZ) / 1000, f"said {word!r} with {sound} ({hz:.0f} Hz)")]

    def _listener_loaded(self):
        with self._load_lock:
            return self._load_listener()

    def _load_listener(self):
        if self._listener is None and not self._listener_unavailable:
            try:
                self._listener = self._config.listener_factory(self._config.listener_id)  # type: ignore[misc]
            except Exception as e:  # noqa: BLE001 — an unloadable model must not fail a render
                self._listener_unavailable = True
                logger.warning(
                    "TAKE_CHECK_UNAVAILABLE model=%s: %s — one-word takes are rendered UNCHECKED for stress and sound",
                    self._config.listener_id,
                    e,
                )
        return self._listener

    def listen(self, audio: bytes, word: str, stress_spelling: str | None = None) -> list[Check]:
        """The stress and sound checks for a take of one word said on its own; ``[]`` when none can be asked.

        *stress_spelling* is the word in syllables with the stressed one in
        capitals ("sim-ba-HAN"), as the voice was asked for it; without one (a
        one-syllable word, or no known stress) only the sound is checked.
        """
        target = letters(word)
        listener = self._listener_loaded() if target else None
        if listener is None or any(ch not in listener.vocab for ch in target):
            return []
        samples = self._decode(audio)
        log_probs = listener.log_probs(samples)
        checks = []
        syllables = [letters(s) for s in stress_spelling.split("-")] if stress_spelling else []
        stressed = [i for i, s in enumerate(stress_spelling.split("-")) if s.isupper()] if stress_spelling else []
        if len(syllables) > 1 and all(syllables) and len(stressed) == 1 and "".join(syllables) == target:
            rises = syllable_rises(samples, log_probs, syllables, listener.vocab, listener.blank)
            if rises is not None:
                want, heard = stressed[0], int(np.argmax(rises))
                margin = rises[want] - max(r for i, r in enumerate(rises) if i != want)
                said = f"heard {syllables[heard].upper()} stressed"
                passed = heard == want
                checks.append(
                    Check("stress", passed, margin, said if passed else f"{said}, not {syllables[want].upper()}")
                )
        # Never None here: the word's own letters are in the vocabulary, so a
        # letter said twice is always a rival the listener can spell.
        margin, rival = sound_margin(log_probs, target, listener.vocab, listener.blank)
        checks.append(Check("sound", margin >= SOUND_CUT, margin - SOUND_CUT, f"sounds like {rival!r}"))  # type: ignore[operator]
        return checks

    @staticmethod
    def passes(margin: float | None) -> bool:
        """A take with no score passes: there was nothing the check could say against it."""
        return margin is None or margin >= 0


def checkers_by_locale() -> Callable[[str], TakeChecker | None]:
    """A locale -> checker lookup that builds each language's checker once and keeps it.

    One per process (``tts_factory``), so a model is loaded once however many
    takes a render draws.
    """
    built: dict[str, TakeChecker | None] = {}

    def lookup(locale: str) -> TakeChecker | None:
        if locale not in built:
            config = get_take_check_for_tts_locale(locale)
            built[locale] = TakeChecker(config) if config is not None else None
        return built[locale]

    return lookup
