"""A card word heard by a model that knows the language's family (tunatale-h0q3.40, tunatale-gma0 S3).

A card's word is one word said on its own, and the request names its stressed
syllable ("sim-ba-HAN"), so two more questions can be asked of a take: which
syllable it stresses, and whether it sounds more like a near-miss spelling of
the word (a vowel shifted, a consonant swapped, a sound dropped, added,
repeated, or two sounds swapped) than like the word. Both were measured on the
owner's labelled takes (2026-12-01; the numbers are in ``app.audio.take_check``).

These tests need no model: every decision is numpy over a signal or over
emissions a test writes by hand.
"""

from __future__ import annotations

import logging

import numpy as np
import pytest

from app.audio.take_check import (
    SOUND_CUT,
    Check,
    TakeChecker,
    class_rivals,
    letter_frames,
    pitch_track,
    sound_margin,
    syllable_rises,
)
from app.languages import TakeCheckConfig

SR = 16_000


def _voiced(f0: np.ndarray) -> np.ndarray:
    """A buzz with five harmonics following the pitch contour *f0* (Hz per sample)."""
    phase = 2 * np.pi * np.cumsum(f0) / SR
    return 0.3 * sum(np.sin(h * phase) / h for h in range(1, 6))


# --- pitch: Boersma (1993) autocorrelation, published constants, nothing fitted --


@pytest.mark.parametrize("hz", [110, 200, 330])
def test_a_steady_tone_reads_as_its_pitch(hz):
    _, f0 = pitch_track(_voiced(np.full(SR, float(hz))))

    assert np.nanmedian(f0) == pytest.approx(hz, rel=0.002)
    assert np.isnan(f0).mean() < 0.1


def test_noise_has_no_pitch():
    _, f0 = pitch_track(np.random.default_rng(0).normal(size=SR))

    assert np.isnan(f0).mean() > 0.95


def test_a_one_octave_glide_is_followed_to_a_hundredth_of_a_semitone():
    glide = 150 * 2 ** (np.arange(SR) / SR)
    times, f0 = pitch_track(_voiced(glide))

    assert np.nanmax(np.abs(12 * np.log2(f0 / (150 * 2**times)))) < 0.01


def test_a_signal_shorter_than_one_window_has_no_frames():
    times, f0 = pitch_track(np.zeros(100))

    assert len(times) == len(f0) == 0


def test_no_pitch_above_the_ceiling_is_ever_reported():
    """503 Hz: the peak at the shortest lag tried interpolates past 500 Hz and is dropped (the octave below may stay)."""
    _, f0 = pitch_track(_voiced(np.full(SR, 503.0)))

    assert np.nanmax(f0) <= 500


def test_silence_has_no_pitch():
    _, f0 = pitch_track(np.zeros(SR))

    assert np.isnan(f0).all()


# --- where each letter sits: the Viterbi path through the model's emissions ------

_LETTERS = {"<b>": 0, **{ch: i + 1 for i, ch in enumerate("abcdefghijklmnopqrstuvwxyz")}}
_B = 0


def _spelled(n_frames: int, at: dict[int, str], sure: float = 0.999) -> np.ndarray:
    """Emissions over *n_frames* frames: frame t says ``at[t]``, every other frame says blank."""
    out = np.full((n_frames, len(_LETTERS)), 1e-6)
    for t in range(n_frames):
        out[t, _LETTERS[at.get(t, "<b>")]] = sure
    out /= out.sum(axis=1, keepdims=True)
    return np.log(out)


def test_each_letter_gets_the_frames_that_say_it():
    log_probs = _spelled(8, {1: "k", 2: "a", 3: "a", 5: "o", 6: "n"})

    frames = letter_frames(log_probs, [_LETTERS[c] for c in "kaon"], _B)

    assert [list(f) for f in frames] == [[1], [2, 3], [5], [6]]


def test_a_doubled_letter_needs_a_blank_between_and_two_frames_cannot_hold_one():
    log_probs = _spelled(2, {0: "a", 1: "a"})

    assert letter_frames(log_probs, [_LETTERS["a"], _LETTERS["a"]], _B) is None


def test_a_word_longer_than_the_audio_has_no_frames():
    assert letter_frames(_spelled(2, {0: "k"}), [_LETTERS[c] for c in "kaon"], _B) is None


# --- which syllable rises: run.py's rule, the largest pitch rise in a vowel -------


def _two_syllables(first: np.ndarray, second: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """'kaon' over 1 s: k-a in the first half with pitch *first*, o-n in the second with *second*.

    The model's 50 frames (20 ms) put k at 0.10 s, a at 0.20-0.30 s, o at 0.60-0.70 s, n at 0.90 s.
    """
    samples = _voiced(np.concatenate([first, second]))
    at = {5: "k", **{t: "a" for t in range(10, 16)}, **{t: "o" for t in range(30, 36)}, 45: "n"}
    return samples, _spelled(50, at)


def _flat(hz: float) -> np.ndarray:
    return np.full(SR // 2, hz)


def _rising(lo: float, hi: float) -> np.ndarray:
    return np.linspace(lo, hi, SR // 2)


def test_the_syllable_whose_vowel_rises_is_the_stressed_one():
    samples, log_probs = _two_syllables(_flat(200), _rising(180, 280))

    rises = syllable_rises(samples, log_probs, ["ka", "on"], _LETTERS, _B)

    assert rises[1] > 1 > abs(rises[0])


def test_a_rise_on_the_first_syllable_is_heard_there():
    samples, log_probs = _two_syllables(_rising(180, 280), _flat(200))

    rises = syllable_rises(samples, log_probs, ["ka", "on"], _LETTERS, _B)

    assert rises[0] > 1 > abs(rises[1])


def test_a_word_the_model_cannot_place_has_no_rises():
    samples, _ = _two_syllables(_flat(200), _flat(200))

    assert syllable_rises(samples, _spelled(2, {0: "k"}), ["ka", "on"], _LETTERS, _B) is None


def test_a_syllable_without_a_vowel_is_measured_over_its_letters():
    """'bus' as b-us: a syllable written with no vowel letter still gets a window (its consonants')."""
    samples, log_probs = _two_syllables(_flat(200), _rising(180, 280))

    rises = syllable_rises(samples, log_probs, ["k", "aon"], _LETTERS, _B)

    assert len(rises) == 2


def test_a_vowel_with_no_voiced_frame_rises_by_nothing():
    samples, log_probs = _two_syllables(_flat(200), _flat(200))
    samples[SR // 2 :] = 0.0  # the second half is silent: no pitch to rise

    rises = syllable_rises(samples, log_probs, ["ka", "on"], _LETTERS, _B)

    assert rises[1] == 0.0


# --- near-miss spellings, by the kind of error the voice makes ------------------


@pytest.mark.parametrize(
    ("word", "kind", "rival"),
    [
        ("lamesa", "V", "lemesa"),  # a vowel shifted (owner, 12-01)
        ("hulagway", "V", "hulagwey"),
        ("ari", "C", "ali"),  # a consonant swapped
        ("ari", "N", "ali"),  # ... for a neighbour
        ("biktima", "N", "biktina"),
        ("kagabii", "D", "kagabi"),  # a sound dropped
        ("dyis", "D", "dis"),
        ("dyis", "I", "diyis"),  # a sound added
        ("babay", "I", "babaye"),
        ("hulagway", "T", "hulgaway"),  # two sounds swapped
        ("dali", "P", "lidali"),  # a syllable said again
        ("dali", "P", "dalili"),
    ],
)
def test_the_owners_heard_forms_are_among_the_rivals(word, kind, rival):
    assert rival in class_rivals(word)[kind]


def test_the_word_is_never_its_own_rival():
    rivals = class_rivals("aa")

    assert all("aa" not in group for group in rivals.values())


def test_a_take_that_says_the_word_passes_the_sound_check():
    log_probs = _spelled(8, {1: "a", 3: "r", 5: "i"})

    margin, _ = sound_margin(log_probs, "ari", _LETTERS, _B)

    assert margin > 5


def test_a_take_that_says_a_near_miss_fails_and_names_it():
    log_probs = _spelled(8, {1: "a", 3: "l", 5: "i"})

    margin, rival = sound_margin(log_probs, "ari", _LETTERS, _B)

    assert margin < SOUND_CUT
    assert rival == "ali"


def test_a_rival_the_model_cannot_spell_is_skipped():
    vocab = {"<b>": 0, "a": 1, "r": 2, "i": 3}
    out = np.full((6, 4), 1e-6)
    for t, s in enumerate([1, 0, 2, 0, 3, 0]):
        out[t, s] = 0.999
    log_probs = np.log(out / out.sum(axis=1, keepdims=True))

    margin, rival = sound_margin(log_probs, "ari", vocab, 0)

    assert set(rival) <= set("ari")
    assert margin > 5


def test_a_word_with_no_rival_the_model_can_spell_has_no_margin():
    assert sound_margin(np.log(np.full((3, 1), 1.0)), "", {"<b>": 0}, 0) == (None, None)


# --- the checker: a card word's take in, a list of checks out ------------------


class _Listener:
    vocab = _LETTERS
    blank = _B

    def __init__(self, log_probs: np.ndarray) -> None:
        self.emissions = log_probs
        self.calls = 0

    def log_probs(self, samples: np.ndarray) -> np.ndarray:
        self.calls += 1
        return self.emissions


def _checker(listener=None, *, samples=None, loads=None, fails=False) -> TakeChecker:
    def factory(model_id: str):
        if loads is not None:
            loads.append(model_id)
        if fails:
            raise OSError("no such model")
        return listener

    config = TakeCheckConfig(
        model_id="consonant-model",
        model_language="test",
        model_factory=lambda _: None,
        swaps={"t": "pb"},
        normalize=str.lower,
        listener_id="listener-model" if listener is not None or fails or loads is not None else None,
        listener_factory=factory,
    )
    return TakeChecker(config, decode=lambda audio: samples if samples is not None else np.zeros(SR, np.float32))


def test_a_card_word_said_right_passes_both_checks():
    samples, log_probs = _two_syllables(_flat(200), _rising(180, 280))

    checks = _checker(_Listener(log_probs), samples=samples).listen(b"take", "kaon", "ka-ON")

    assert [c.name for c in checks] == ["stress", "sound"]
    assert all(c.passed for c in checks)


def test_a_card_word_stressed_on_the_wrong_syllable_fails_and_says_which():
    """kaon, asked KA-on, said ka-ON (the owner's relisten, 12-01)."""
    samples, log_probs = _two_syllables(_flat(200), _rising(180, 280))

    stress = _checker(_Listener(log_probs), samples=samples).listen(b"take", "kaon", "KA-on")[0]

    assert (stress.name, stress.passed, stress.reason) == ("stress", False, "heard ON stressed, not KA")
    assert stress.margin < 0


def test_a_passing_stress_check_says_what_it_heard():
    samples, log_probs = _two_syllables(_flat(200), _rising(180, 280))

    stress = _checker(_Listener(log_probs), samples=samples).listen(b"take", "kaon", "ka-ON")[0]

    assert stress == Check("stress", True, stress.margin, "heard ON stressed")
    assert stress.margin > 0


def test_a_card_word_that_sounds_like_a_near_miss_fails_the_sound_check():
    log_probs = _spelled(8, {1: "a", 3: "l", 5: "i"})

    sound = _checker(_Listener(log_probs)).listen(b"take", "ari", "A-ri")[-1]

    assert sound.name == "sound"
    assert not sound.passed
    assert sound.reason == "sounds like 'ali'"
    assert sound.margin < 0


def test_a_word_sent_with_no_stress_spelling_gets_the_sound_check_only():
    """bus, dyis (one syllable) and kape (no known stress) go out without one; dyis was heard 'dis' (12-01)."""
    log_probs = _spelled(8, {1: "b", 3: "u", 5: "s"})

    checks = _checker(_Listener(log_probs)).listen(b"take", "bus")

    assert [c.name for c in checks] == ["sound"]


def test_a_spelling_with_no_capitalised_syllable_has_no_stress_to_check():
    log_probs = _spelled(8, {1: "a", 3: "r", 5: "i"})

    assert [c.name for c in _checker(_Listener(log_probs)).listen(b"take", "ari", "a-ri")] == ["sound"]


def test_a_word_the_listener_cannot_place_is_not_judged_on_stress():
    """Too short for its letters: no timings, so no stress verdict, and the sound check fails it."""
    samples, _ = _two_syllables(_flat(200), _flat(200))
    listener = _Listener(_spelled(3, {0: "k", 1: "a", 2: "o"}))

    checks = _checker(listener, samples=samples).listen(b"t", "kaon", "KA-on")

    assert [(c.name, c.passed) for c in checks] == [("sound", False)]


def test_accents_and_marks_in_the_spelling_are_not_letters():
    log_probs = _spelled(8, {1: "a", 3: "r", 5: "i"})

    checks = _checker(_Listener(log_probs)).listen(b"take", "Arì!", "Á-rì")

    assert [c.name for c in checks] == ["sound"]
    assert checks[0].passed


def test_a_spelling_with_an_empty_syllable_is_not_used_for_stress():
    """'BAG--o': a glottal hyphen left in. The pipeline strips them; a spelling that kept one is not guessed at."""
    log_probs = _spelled(8, {1: "b", 2: "a", 3: "g", 5: "o"})

    assert [c.name for c in _checker(_Listener(log_probs)).listen(b"take", "bag-o", "BAG--o")] == ["sound"]


def test_a_stress_spelling_of_another_word_is_not_used():
    samples, log_probs = _two_syllables(_flat(200), _rising(180, 280))

    checks = _checker(_Listener(log_probs), samples=samples).listen(b"take", "kaon", "SA-bot")

    assert [c.name for c in checks] == ["sound"]


def test_a_word_with_a_letter_the_listener_lacks_is_not_judged():
    listener = _Listener(_spelled(8, {1: "a"}))
    listener.vocab = {"<b>": 0, "a": 1}

    assert _checker(listener).listen(b"take", "ari", "A-ri") == []
    assert listener.calls == 0


def test_a_language_with_no_listener_judges_nothing():
    assert _checker().listen(b"take", "kaon", "KA-on") == []


def test_the_listener_loads_once_on_the_first_card_word():
    loads: list[str] = []
    listener = _Listener(_spelled(8, {1: "a", 3: "r", 5: "i"}))

    def factory(model_id: str):
        loads.append(model_id)
        return listener

    config = TakeCheckConfig(
        model_id="m",
        model_language="test",
        model_factory=lambda _: None,
        swaps={},
        normalize=str.lower,
        listener_id="listener-model",
        listener_factory=factory,
    )
    checker = TakeChecker(config, decode=lambda audio: np.zeros(SR, np.float32))

    checker.listen(b"one", "ari")
    checker.listen(b"two", "ari")

    assert loads == ["listener-model"]
    assert listener.calls == 2


def test_a_listener_that_cannot_load_is_reported_once_and_judges_nothing(caplog):
    checker = _checker(fails=True)

    with caplog.at_level(logging.WARNING):
        assert checker.listen(b"one", "kaon", "KA-on") == []
        assert checker.listen(b"two", "kaon") == []

    assert caplog.text.count("TAKE_CHECK_UNAVAILABLE model=listener-model") == 1
    assert "one-word takes are rendered UNCHECKED for stress and sound" in caplog.text


def test_the_consonant_check_does_not_load_the_listener():
    loads: list[str] = []
    checker = _checker(loads=loads)

    checker.margin(b"audio", "aa")

    assert loads == []


# --- which listener a language names ------------------------------------------


def test_cebuano_one_word_takes_are_heard_by_mms_with_its_tagalog_adapter():
    """Measured 2026-12-01 on the owner's 22 wrong-sound takes: Tagalog 13 caught, Cebuano's own adapter 5, Norwegian 3."""
    from app.languages import get_take_check_for_tts_locale
    from app.plugins.languages.ceb.take_check import LISTENER_ADAPTER
    from app.plugins.languages.ceb.take_check_model import create_listener

    config = get_take_check_for_tts_locale("ceb-PH")

    assert (config.listener_id, LISTENER_ADAPTER) == ("facebook/mms-1b-all", "tgl")
    assert config.listener_factory is create_listener
