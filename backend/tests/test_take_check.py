"""Is a TTS take saying the consonant it was asked for? (tunatale-ve4p.29)

The owner, 2026-10-14, on Cebuano day 5: "Kaon na ta!" said PA, and "it's just
unacceptable for those to keep being broken." The check scores a take with a
character CTC model: how much more likely the audio is as the text it was asked
to say than as the same text with a ``t`` turned into ``p`` or ``b``. Measured on
live takes that day (the bead holds the table): every deliberate "pa"/"adpo"
control scored -5.2 or lower, every take the model passed scored +1.4 or higher,
and nothing fell between.

These tests need no model: the scoring is plain numpy over emissions a test can
write by hand.
"""

from __future__ import annotations

import dataclasses
import itertools
import logging
import threading
import time

import numpy as np
import pytest

from app.audio.take_check import (
    HUSH_CUT_HZ,
    TakeChecker,
    ctc_log_likelihood,
    doubled_word_margin,
    sibilant_runs,
    swap_margin,
)
from app.languages import TakeCheckConfig

_VOCAB = {"<b>": 0, "t": 1, "p": 2, "b": 3, "a": 4, "|": 5}
_BLANK = 0


def _emissions(*frames: dict[str, float]) -> np.ndarray:
    """Log-probabilities per frame: each frame names the symbols it favours; the rest share what is left."""
    out = np.full((len(frames), len(_VOCAB)), 1e-3)
    for t, frame in enumerate(frames):
        for symbol, p in frame.items():
            out[t, _VOCAB[symbol]] = p
    out /= out.sum(axis=1, keepdims=True)
    return np.log(out)


def _brute_force(log_probs: np.ndarray, tokens: list[int], blank: int) -> float:
    """Sum over every frame labelling that collapses to *tokens* — the definition CTC computes."""
    total = -np.inf
    n_frames, n_symbols = log_probs.shape
    for labels in itertools.product(range(n_symbols), repeat=n_frames):
        collapsed = [k for k, _ in itertools.groupby(labels) if k != blank]
        if collapsed == tokens:
            total = np.logaddexp(total, sum(log_probs[t, s] for t, s in enumerate(labels)))
    return float(total)


@pytest.mark.parametrize("tokens", [[1, 4], [2, 4], [4], [1, 1], [4, 1, 4]])
def test_the_likelihood_is_the_sum_over_every_alignment(tokens):
    """[1, 1] is the case the blank-skip rule exists for: a doubled letter needs a blank between."""
    log_probs = np.log(np.random.default_rng(7).dirichlet(np.ones(len(_VOCAB)), size=4))

    assert ctc_log_likelihood(log_probs, tokens, _BLANK) == pytest.approx(_brute_force(log_probs, tokens, _BLANK))


def test_text_longer_than_the_audio_cannot_be_said():
    log_probs = _emissions({"t": 0.9}, {"a": 0.9})

    assert ctc_log_likelihood(log_probs, [1, 4, 1, 4], _BLANK) == -np.inf


def test_a_take_that_says_ta_passes():
    log_probs = _emissions({"<b>": 0.9}, {"t": 0.9}, {"a": 0.9}, {"<b>": 0.9})

    assert swap_margin(log_probs, "ta", _VOCAB, _BLANK, {"t": "pb"}) > 5


def test_a_take_that_says_pa_fails():
    log_probs = _emissions({"<b>": 0.9}, {"p": 0.9}, {"a": 0.9}, {"<b>": 0.9})

    assert swap_margin(log_probs, "ta", _VOCAB, _BLANK, {"t": "pb"}) < -5


def test_the_worst_rival_is_the_one_that_counts():
    """b, not p: either is a lost t."""
    log_probs = _emissions({"b": 0.9}, {"a": 0.9})

    assert swap_margin(log_probs, "ta", _VOCAB, _BLANK, {"t": "pb"}) < -5


def test_every_t_is_tested_and_the_worst_one_decides():
    good_then_bad = _emissions({"t": 0.9}, {"a": 0.9}, {"|": 0.9}, {"p": 0.9}, {"a": 0.9})

    assert swap_margin(good_then_bad, "ta|ta", _VOCAB, _BLANK, {"t": "pb"}) < -5


def test_a_text_with_nothing_to_swap_has_no_margin():
    assert swap_margin(_emissions({"a": 0.9}), "a", _VOCAB, _BLANK, {"t": "pb"}) is None


# --- a word said twice (tunatale-gma0) --------------------------------------
#
# The owner's Day 3 drill, 2026-12-04: "Ibilin ko ring akong amigo dinhi." came
# out with "akong" said twice. Measured 2026-12-05 on that lesson's 60 takes
# (MMS-1b ceb): the doubled take scored -39.9, every other take +16.9 or more.


def test_a_take_that_says_each_word_once_passes():
    once = _emissions({"t": 0.9}, {"a": 0.9}, {"|": 0.9}, {"p": 0.9}, {"a": 0.9})

    margin, word = doubled_word_margin(once, "ta|pa", _VOCAB, _BLANK, "|")

    assert margin > 5


def test_a_take_that_says_a_word_twice_fails_and_names_it():
    twice = _emissions({"t": 0.9}, {"a": 0.9}, {"|": 0.9}, {"t": 0.9}, {"a": 0.9}, {"|": 0.9}, {"p": 0.9}, {"a": 0.9})

    margin, word = doubled_word_margin(twice, "ta|pa", _VOCAB, _BLANK, "|")

    assert margin < -5
    assert word == "ta"


def test_a_one_word_text_said_twice_fails_too():
    twice = _emissions({"t": 0.9}, {"a": 0.9}, {"|": 0.9}, {"t": 0.9}, {"a": 0.9})

    assert doubled_word_margin(twice, "ta", _VOCAB, _BLANK, "|")[0] < -5


# --- the checker: text in, model lazily, a verdict out --------------------------


class _Model:
    """An emission model that says what it was built to say, and counts how often it was asked."""

    vocab = _VOCAB
    blank = _BLANK

    def __init__(self, emissions: np.ndarray) -> None:
        self.emissions = emissions
        self.calls = 0

    def log_probs(self, samples: np.ndarray) -> np.ndarray:
        self.calls += 1
        return self.emissions


def _config(model: _Model, loads: list[str] | None = None) -> TakeCheckConfig:
    def factory(model_id: str) -> _Model:
        if loads is not None:
            loads.append(model_id)
        return model

    return TakeCheckConfig(
        model_id="test-model",
        model_language="test",
        model_factory=factory,
        swaps={"t": "pb"},
        normalize=lambda text: text.lower().strip("!") if "?" not in text else None,
    )


def _decode(audio: bytes) -> np.ndarray:
    return np.zeros(160, dtype=np.float32)


def test_the_checker_scores_a_take_against_its_text():
    says_pa = _Model(_emissions({"p": 0.9}, {"a": 0.9}))
    checker = TakeChecker(_config(says_pa), decode=_decode)

    assert checker.margin(b"audio", "Ta!") < -5


def test_the_model_loads_once_and_only_when_a_take_needs_it():
    loads: list[str] = []
    model = _Model(_emissions({"t": 0.9}, {"a": 0.9}))
    checker = TakeChecker(_config(model, loads), decode=_decode)

    assert checker.margin(b"audio", "aa") is None  # nothing to swap: no load
    assert loads == []
    checker.margin(b"take 1", "ta")
    checker.margin(b"take 2", "ta")
    assert loads == ["test-model"]
    assert model.calls == 2


def test_a_text_the_language_cannot_spell_for_the_model_is_not_checked():
    model = _Model(_emissions({"t": 0.9}))
    checker = TakeChecker(_config(model), decode=_decode)

    assert checker.margin(b"audio", "ta?") is None  # normalize refuses
    assert checker.margin(b"audio", "tz") is None  # z is not in the model's vocabulary
    assert model.calls == 0


def test_the_verdict_threshold_is_zero():
    """Measured gap: controls at -5.2 and below, passes at +1.4 and above."""
    checker = TakeChecker(_config(_Model(_emissions({"t": 0.9}, {"a": 0.9}))), decode=_decode)

    assert checker.passes(5.0) and checker.passes(0.0)
    assert not checker.passes(-0.1)
    assert checker.passes(None)


def test_a_model_that_fails_to_load_is_loud_and_checks_nothing(caplog):
    def broken(model_id: str):
        raise OSError("no such model")

    config = TakeCheckConfig(
        model_id="gone", model_language="test", model_factory=broken, swaps={"t": "pb"}, normalize=str.lower
    )
    checker = TakeChecker(config, decode=_decode)

    with caplog.at_level(logging.WARNING):
        assert checker.margin(b"audio", "ta") is None
        assert checker.margin(b"audio", "ta") is None
    assert caplog.text.count("TAKE_CHECK_UNAVAILABLE") == 1
    assert "no such model" in caplog.text


def _doubling_config(model: _Model, loads: list[str] | None = None, word_break: str | None = "|") -> TakeCheckConfig:
    def factory(model_id: str) -> _Model:
        if loads is not None:
            loads.append(model_id)
        return model

    return TakeCheckConfig(
        model_id="test-model",
        model_language="test",
        model_factory=factory,
        swaps={"t": "pb"},
        normalize=lambda text: text.lower().replace(" ", "|"),
        word_break=word_break,
    )


def test_a_take_with_a_word_said_twice_is_a_failed_doubled_check():
    twice = _Model(_emissions({"t": 0.9}, {"a": 0.9}, {"|": 0.9}, {"t": 0.9}, {"a": 0.9}, {"|": 0.9}, {"a": 0.9}))
    checker = TakeChecker(_doubling_config(twice), decode=_decode)

    [check] = checker.doubled(b"audio", "ta a")

    assert check.name == "doubled"
    assert not check.passed
    assert check.margin < -5
    assert check.reason == "said 'ta' twice"


def test_a_take_with_each_word_once_passes_the_doubled_check():
    once = _Model(_emissions({"t": 0.9}, {"a": 0.9}, {"|": 0.9}, {"a": 0.9}))
    checker = TakeChecker(_doubling_config(once), decode=_decode)

    [check] = checker.doubled(b"audio", "ta a")

    assert check.passed and check.margin > 5


def test_a_language_with_no_word_break_asks_no_doubled_question_and_loads_nothing():
    loads: list[str] = []
    checker = TakeChecker(_doubling_config(_Model(_emissions({"a": 0.9})), loads, word_break=None), decode=_decode)

    assert checker.doubled(b"audio", "ta a") == []
    assert loads == []


def test_a_text_the_model_cannot_spell_asks_no_doubled_question():
    model = _Model(_emissions({"t": 0.9}))
    checker = TakeChecker(_doubling_config(model), decode=_decode)

    assert checker.doubled(b"audio", "tz") == []
    assert model.calls == 0


def test_the_consonant_and_doubled_checks_of_one_take_share_one_model_pass():
    """The model is the 1B-parameter MMS: one forward pass per take, not one per question."""
    model = _Model(_emissions({"t": 0.9}, {"a": 0.9}))
    checker = TakeChecker(_doubling_config(model), decode=_decode)

    checker.margin(b"audio", "ta")
    checker.doubled(b"audio", "ta")
    assert model.calls == 1
    checker.margin(b"another take", "ta")
    assert model.calls == 2


def test_cebuano_checks_lines_for_a_word_said_twice():
    from app.plugins.languages.ceb.take_check import take_check_config

    assert take_check_config().word_break == "|"


# --- the registry: which languages are checked, and how Cebuano is spelled -----


def test_cebuano_takes_are_checked_for_a_t_said_as_p_or_b():
    from app.audio.take_check import checkers_by_locale

    lookup = checkers_by_locale()
    checker = lookup("ceb-PH")

    assert isinstance(checker, TakeChecker)
    assert lookup("ceb-PH") is checker  # built once per process


def test_cebuano_consonants_are_heard_by_mms_in_cebuano_and_one_word_takes_in_tagalog():
    """tunatale-f9bp: the consonant check ran on the Norwegian model until 2026-12-04 (owner: "a priori bad").

    Each adapter by measurement: Cebuano's for consonants (Tagalog heard "dinhi" as
    "dinli" in 18 of 42 passed takes), Tagalog's for one-word sounds (12-01: 13 vs 5 of 22).
    """
    from app.languages import get_take_check_for_tts_locale

    config = get_take_check_for_tts_locale("ceb-PH")

    assert (config.model_id, config.model_language) == ("facebook/mms-1b-all", "ceb")
    assert (config.listener_id, config.listener_language) == ("facebook/mms-1b-all", "tgl")


def test_cebuano_swaps_the_consonants_the_owner_heard_swapped():
    """t said p/b (Oct) or k (2026-12-09: "ato" said "ako"); the Day 3 drill: n said m, h said z/y/l (dinhi)."""
    from app.languages import get_take_check_for_tts_locale

    assert get_take_check_for_tts_locale("ceb-PH").swaps == {"t": "pbk", "n": "m", "h": "zyl"}


class _FakeTokenizer:
    """Each adapter has its own letters in its own order, as MMS's tokenizer does."""

    pad_token_id = 0

    def __init__(self) -> None:
        self.lang = None

    def set_target_lang(self, lang: str) -> None:
        self.lang = lang

    def get_vocab(self) -> dict[str, int]:
        return {"<pad>": 0, f"letters-of-{self.lang}": 1}


class _FakeProcessor:
    def __init__(self) -> None:
        self.tokenizer = _FakeTokenizer()


class _FakeMms:
    def __init__(self) -> None:
        self.adapters_loaded: list[str] = []

    def load_adapter(self, lang: str, **kwargs) -> None:
        self.adapters_loaded.append(lang)


def test_the_consonant_check_and_the_listener_share_one_loaded_model(monkeypatch):
    """MMS-1b is about 4 GB in memory: two adapters of it must not load it twice, nor read each other's letters."""
    from app.languages import get_take_check_for_tts_locale
    from app.plugins.languages.ceb import take_check_model

    loads: list[str] = []
    model = _FakeMms()

    def load_base(model_id: str):
        loads.append(model_id)
        return _FakeProcessor(), model

    monkeypatch.setattr(take_check_model, "_load_base", load_base)
    monkeypatch.setattr(take_check_model, "_BASES", {})
    config = get_take_check_for_tts_locale("ceb-PH")

    consonants = config.model_factory(config.model_id)
    listener = config.listener_factory(config.listener_id)

    assert loads == ["facebook/mms-1b-all"]
    assert set(consonants.vocab) == {"<pad>", "letters-of-ceb"}
    assert set(listener.vocab) == {"<pad>", "letters-of-tgl"}
    # Each adapter is fetched in its factory, which TakeChecker guards: a missing
    # one is TAKE_CHECK_UNAVAILABLE, not an exception out of a render (review F1).
    assert model.adapters_loaded == ["ceb", "tgl"]


def test_a_locale_with_no_take_check_gets_none():
    from app.audio.take_check import checkers_by_locale

    assert checkers_by_locale()("nb-NO") is None


def test_a_locale_no_language_declares_gets_none():
    from app.audio.take_check import checkers_by_locale

    assert checkers_by_locale()("xx-XX") is None


@pytest.mark.parametrize(
    ("text", "spelled"),
    [
        ("Kaon na ta!", "kaon|na|ta"),
        ("adto", "adto"),
        ("Kanus-a ka moabot?", "kanus|a|ka|moabot"),
        ("Napulo'g duha.", "napulo|g|duha"),
        ("…", None),
    ],
)
def test_cebuano_is_spelled_in_the_models_letters(text, spelled):
    from app.plugins.languages.ceb.take_check import spell_for_model

    assert spell_for_model(text) == spelled


@pytest.mark.ffmpeg
def test_a_take_is_decoded_to_mono_at_the_models_rate():
    import subprocess

    from app.audio.alignment import MODEL_SAMPLE_RATE
    from app.audio.take_check import decode_audio

    mp3 = subprocess.run(
        ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "sine=frequency=440:duration=0.5:sample_rate=24000"]
        + ["-ac", "2", "-f", "mp3", "-"],
        capture_output=True,
        check=True,
    ).stdout

    samples = decode_audio(mp3)

    assert samples.dtype == np.float32
    # Half a second at 16 kHz, give or take the MP3 encoder's padding (~50 ms).
    # The source rate (24 kHz) would give ~12,000 and interleaved stereo ~17,600.
    assert abs(len(samples) - MODEL_SAMPLE_RATE // 2) < MODEL_SAMPLE_RATE // 10


@pytest.mark.ffmpeg
def test_audio_ffmpeg_cannot_read_raises_naming_ffmpeg():
    from app.audio.take_check import decode_audio

    with pytest.raises(RuntimeError, match="ffmpeg decode failed"):
        decode_audio(b"not audio")


# --- the glottal stop between like vowels (tunatale-ve4p.24) ---------------------
#
# The owner's blind ear test, 2026-10-14: with the dotted reading, miinom kept
# its stop in 5 of 6 takes. The closure screen (a dip of 20 dB or more under the
# word's peak, held 40 ms or more) agreed with the ear on 17 of 18 takes: it
# caught the one that lacked the stop, and called one take that had it open (a
# false alarm costs one more take). The owner chose to re-draw on it.

_RATE = 16_000


def _tone(ms: int) -> np.ndarray:
    t = np.arange(int(_RATE * ms / 1000)) / _RATE
    return (0.5 * np.sin(2 * np.pi * 220 * t)).astype(np.float32)


def _silence(ms: int) -> np.ndarray:
    return np.zeros(int(_RATE * ms / 1000), dtype=np.float32)


def test_a_closure_inside_the_word_is_measured():
    from app.audio.take_check import glottal_closure_ms

    assert glottal_closure_ms(np.concatenate([_tone(200), _silence(60), _tone(200)])) == 60


def test_a_word_with_no_closure_measures_zero():
    from app.audio.take_check import glottal_closure_ms

    assert glottal_closure_ms(_tone(400)) == 0


def test_the_silence_around_the_word_is_not_a_closure():
    from app.audio.take_check import glottal_closure_ms

    assert glottal_closure_ms(np.concatenate([_silence(300), _tone(400), _silence(300)])) == 0


def test_the_longest_dip_is_the_one_that_counts():
    from app.audio.take_check import glottal_closure_ms

    word = np.concatenate([_tone(100), _silence(20), _tone(100), _silence(50), _tone(100)])

    assert glottal_closure_ms(word) == 50


def _closure_config(model=None, loads=None) -> TakeCheckConfig:
    def factory(model_id: str):
        if loads is not None:
            loads.append(model_id)
        return model

    return TakeCheckConfig(
        model_id="test-model",
        model_language="test",
        model_factory=factory,
        swaps={"t": "pb"},
        normalize=str.lower,
        closure_screen=lambda text: text == "miinom",
    )


def test_a_take_that_runs_like_vowels_together_fails():
    checker = TakeChecker(_closure_config(), decode=lambda audio: _tone(400))

    assert not checker.passes(checker.margin(b"audio", "miinom"))


def test_a_take_that_keeps_the_stop_passes_and_scores_by_how_long_it_closes():
    long_stop = TakeChecker(
        _closure_config(), decode=lambda audio: np.concatenate([_tone(200), _silence(90), _tone(200)])
    )
    short_stop = TakeChecker(
        _closure_config(), decode=lambda audio: np.concatenate([_tone(200), _silence(50), _tone(200)])
    )

    assert long_stop.margin(b"a", "miinom") > short_stop.margin(b"a", "miinom") >= 0


def test_the_closure_screen_needs_no_model():
    """Plain signal arithmetic: it runs where the speech model cannot load."""
    loads: list[str] = []
    checker = TakeChecker(_closure_config(loads=loads), decode=lambda audio: _tone(400))

    checker.margin(b"audio", "miinom")

    assert loads == []


def test_a_text_the_screen_does_not_ask_about_is_not_screened():
    checker = TakeChecker(_closure_config(), decode=lambda audio: _tone(400))

    assert checker.margin(b"audio", "moinom") is None


def test_a_take_must_pass_both_checks_when_both_apply():
    """A t said as p fails a take whose stop closed cleanly."""
    says_pa = _Model(_emissions({"p": 0.9}, {"a": 0.9}))
    config = TakeCheckConfig(
        model_id="m",
        model_language="test",
        model_factory=lambda _: says_pa,
        swaps={"t": "pb"},
        normalize=str.lower,
        closure_screen=lambda t: True,
    )
    checker = TakeChecker(config, decode=lambda audio: np.concatenate([_tone(200), _silence(90), _tone(200)]))

    assert not checker.passes(checker.margin(b"audio", "ta"))


@pytest.mark.parametrize(
    ("text", "screened"),
    [
        ("miinom", True),
        ("kaayo", True),
        ("Maayo!", True),
        ("moinom", False),  # unlike vowels: the ear passes them without a closure
        ("Maayong gabii.", False),  # a line: the pauses between words would read as closures
        ("adto", False),
    ],
)
def test_cebuano_screens_one_word_with_like_vowels_side_by_side(text, screened):
    from app.plugins.languages.ceb.take_check import needs_closure_screen

    assert needs_closure_screen(text) is screened


def test_concurrent_first_takes_load_the_model_once():
    """tunatale-vagg: the model loads lazily, and four takes arriving together each
    started a load of their own (facebook/mms-1b-all for Cebuano, ~1B parameters)."""
    loads: list[str] = []
    model = _Model(_emissions({"t": 0.9}, {"a": 0.9}))
    base = _config(model)

    def slow_factory(model_id: str) -> _Model:
        loads.append(model_id)
        time.sleep(0.1)
        return model

    checker = TakeChecker(dataclasses.replace(base, model_factory=slow_factory), decode=_decode)
    threads = [threading.Thread(target=checker.margin, args=(f"take {i}".encode(), "ta")) for i in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert loads == ["test-model"]
    assert model.calls == 4


# --- an s said as sh: siya heard as "shiya" (tunatale-h0q3.100) --------------
#
# The owner's day-6 marks, 2026-12-09: 10 of 11 wrong lines were siya said
# "shiya" or "sha", the Tagalog sound. The audio here is made, not recorded:
# band-limited hiss stands in for the fricative, a harmonic tone for a vowel, so
# the tests hold no course audio and pin the measure, not a take.

_RATE = 16_000
_S_BAND = (5500.0, 7800.0)  # where an s's hiss sits
_SH_BAND = (2500.0, 4200.0)  # where a sh's sits, lower
_SIYA_VOCAB = {"<b>": 0, "s": 1, "a": 2, "i": 3, "y": 4, "|": 5}


def _hiss(seconds: float, band: tuple[float, float], seed: int = 1) -> np.ndarray:
    n = int(seconds * _RATE)
    spectrum = np.fft.rfft(np.random.default_rng(seed).standard_normal(n))
    freqs = np.fft.rfftfreq(n, 1 / _RATE)
    spectrum[(freqs < band[0]) | (freqs > band[1])] = 0
    out = np.fft.irfft(spectrum, n)
    return (0.3 * out / np.abs(out).max()).astype(np.float32)


def _vowel(seconds: float) -> np.ndarray:
    t = np.arange(int(seconds * _RATE)) / _RATE
    tone = sum(np.sin(2 * np.pi * k * 150 * t) / k for k in range(1, 6))
    return (0.5 * tone / np.abs(tone).max()).astype(np.float32)


def _quiet(seconds: float) -> np.ndarray:
    return np.zeros(int(seconds * _RATE), dtype=np.float32)


def _sa_siya(first_s: np.ndarray, siya_s: np.ndarray) -> np.ndarray:
    """One second of "sa siya": sa's s at 0.10-0.16 s, siya's at 0.40-0.46 s, vowels after each."""
    return np.concatenate([_quiet(0.10), first_s, _vowel(0.10), _quiet(0.14), siya_s, _vowel(0.14), _quiet(0.40)])


def _sa_siya_emissions() -> np.ndarray:
    """50 frames of 20 ms that spell s-a-|-s-i-y-a, siya's s on frames 20-22 (0.40-0.46 s)."""
    frames = [{"<b>": 0.9}] * 50
    for at, symbol in [(5, "s"), (6, "s"), (7, "s"), (8, "a"), (9, "a"), (10, "a"), (13, "|"), (14, "|")]:
        frames[at] = {symbol: 0.9}
    for at, symbol in [(20, "s"), (21, "s"), (22, "s"), (23, "i"), (24, "i"), (25, "y"), (26, "a"), (27, "a")]:
        frames[at] = {symbol: 0.9}
    out = np.full((len(frames), len(_SIYA_VOCAB)), 1e-3)
    for t, frame in enumerate(frames):
        for symbol, p in frame.items():
            out[t, _SIYA_VOCAB[symbol]] = p
    return np.log(out / out.sum(axis=1, keepdims=True))


class _SiyaModel(_Model):
    vocab = _SIYA_VOCAB


def _hush_config(model: _Model, loads: list[str] | None = None, words: frozenset[str] = frozenset({"siya"})):
    def factory(model_id: str) -> _Model:
        if loads is not None:
            loads.append(model_id)
        return model

    return TakeCheckConfig(
        model_id="test-model",
        model_language="test",
        model_factory=factory,
        swaps={"t": "pb"},
        normalize=lambda text: text.lower().strip(".").replace(" ", "|"),
        word_break="|",
        hush_words=words,
    )


def _hush_checker(samples: np.ndarray, model: _Model | None = None, loads: list[str] | None = None, **kw):
    model = model if model is not None else _SiyaModel(_sa_siya_emissions())
    return TakeChecker(_hush_config(model, loads, **kw), decode=lambda audio: samples)


def test_a_hiss_is_a_sibilant_run_and_its_band_says_s_or_sh():
    runs = sibilant_runs(_sa_siya(_hiss(0.06, _S_BAND), _hiss(0.06, _SH_BAND, seed=2)))

    assert [round(start, 2) for start, _end, _hz in runs] == pytest.approx([0.10, 0.40], abs=0.03)
    (_, _, s_hz), (_, _, sh_hz) = runs
    assert s_hz > HUSH_CUT_HZ > sh_hz


def test_a_take_shorter_than_one_window_has_no_sibilant():
    """A take can come back nearly empty; 20 ms is the shortest stretch the measure reads."""
    assert sibilant_runs(_hiss(0.01, _SH_BAND)) == []


def test_a_hiss_shorter_than_three_frames_is_not_a_sibilant():
    """Bursts of 10-20 ms (a stop's release, breath) measured low on the owner's takes; a fricative runs longer."""
    assert sibilant_runs(np.concatenate([_vowel(0.2), _hiss(0.02, _SH_BAND), _vowel(0.2)])) == []


def test_siya_said_with_sh_fails_the_hushed_check():
    checker = _hush_checker(_sa_siya(_hiss(0.06, _S_BAND), _hiss(0.06, _SH_BAND, seed=2)))

    [check] = checker.hushed(b"audio", "sa siya.")

    assert check.name == "hushed"
    assert not check.passed
    assert check.margin < 0
    assert check.reason.startswith("said 'siya' with sh")


def test_the_check_hears_siyas_own_s_not_the_first_hiss_in_the_line():
    """sa's s is hushed here and siya's is plain: the model places the word, so the take passes.
    A rule that judged the first hiss in the take would fail it."""
    checker = _hush_checker(_sa_siya(_hiss(0.06, _SH_BAND), _hiss(0.06, _S_BAND, seed=2)))

    [check] = checker.hushed(b"audio", "sa siya.")

    assert check.passed and check.margin > 0
    assert check.reason.startswith("said 'siya' with s")


def test_a_line_without_a_listed_word_asks_nothing_and_loads_nothing():
    loads: list[str] = []
    checker = _hush_checker(_sa_siya(_hiss(0.06, _SH_BAND), _hiss(0.06, _SH_BAND)), loads=loads)

    assert checker.hushed(b"audio", "sa sa.") == []
    assert loads == []


def test_a_language_that_lists_no_words_or_writes_no_word_break_asks_nothing():
    loads: list[str] = []
    samples = _sa_siya(_quiet(0.06), _hiss(0.06, _SH_BAND))
    no_words = _hush_checker(samples, loads=loads, words=frozenset())
    no_break = TakeChecker(
        dataclasses.replace(_hush_config(_SiyaModel(_sa_siya_emissions()), loads), word_break=None),
        decode=lambda audio: samples,
    )

    assert no_words.hushed(b"audio", "sa siya.") == []
    assert no_break.hushed(b"audio", "sa siya.") == []
    assert loads == []


def test_no_hiss_where_the_model_puts_siyas_s_asks_nothing():
    """Silence there is some other fault (a dropped sound); this check has nothing to measure."""
    checker = _hush_checker(_sa_siya(_hiss(0.06, _SH_BAND), _quiet(0.06)))

    assert checker.hushed(b"audio", "sa siya.") == []


def test_a_text_the_model_cannot_spell_or_place_asks_no_hushed_question():
    checker = _hush_checker(_sa_siya(_hiss(0.06, _S_BAND), _hiss(0.06, _SH_BAND)))
    too_few_frames = _hush_checker(np.zeros(_RATE, dtype=np.float32), model=_SiyaModel(_sa_siya_emissions()[:3]))

    assert checker.hushed(b"audio", "ta siya.") == []  # t is not a letter this model writes
    assert too_few_frames.hushed(b"audio", "sa siya.") == []  # seven letters cannot fit three frames


def test_an_unloadable_model_asks_no_hushed_question():
    def broken(model_id: str):
        raise OSError("no such model")

    samples = _sa_siya(_hiss(0.06, _S_BAND), _hiss(0.06, _SH_BAND))
    config = dataclasses.replace(_hush_config(_SiyaModel(_sa_siya_emissions())), model_factory=broken)

    assert TakeChecker(config, decode=lambda audio: samples).hushed(b"audio", "sa siya.") == []


def test_the_hushed_and_doubled_checks_of_one_take_share_one_model_pass():
    model = _SiyaModel(_sa_siya_emissions())
    checker = _hush_checker(_sa_siya(_hiss(0.06, _S_BAND), _hiss(0.06, _SH_BAND)), model=model)

    checker.doubled(b"audio", "sa siya.")
    checker.hushed(b"audio", "sa siya.")

    assert model.calls == 1


def test_cebuano_listens_for_siya_said_with_sh():
    from app.plugins.languages.ceb.take_check import take_check_config

    assert take_check_config().hush_words == frozenset({"siya"})
