"""The two take checks new with gemini-3.8: an added word, and a contraction said in full (tunatale-tegj.5).

Design § 2.3: both are ported from research code with their measurements
(added words, tegj.15: recall 22/24, false alarms 4%; contractions, tegj.14
§ 2b: recall 29/29, false alarms 1/100) and ride the consonant model's pass on
the take, MMS-1b-all with its Cebuano adapter. They gate re-draws on 3.8 only:
2.5's checks keep their numbers, and nothing measured these on 2.5's takes.
"""

from __future__ import annotations

import base64

import httpx
import numpy as np
import respx

from app.audio.gemini38_tts import Gemini38TTSService
from app.audio.take_check import TakeChecker
from app.languages import TakeCheckConfig, get_spelling_marks_for_tts_locale, get_take_check_for_tts_locale
from app.plugins.languages.ceb import marks

_VOCAB = {"<b>": 0, "s": 1, "i": 2, "a": 3, "|": 4}


class _Model:
    vocab = _VOCAB
    blank = 0

    def __init__(self) -> None:
        self.calls = 0

    def log_probs(self, samples: np.ndarray) -> np.ndarray:
        self.calls += 1
        return np.log(np.full((4, len(_VOCAB)), 1 / len(_VOCAB)))


def _config(model: _Model, *, added=None, contraction=None) -> TakeCheckConfig:
    return TakeCheckConfig(
        model_id="test-model",
        model_language="test",
        model_factory=lambda model_id: model,
        swaps={},
        normalize=lambda text: text.lower(),
        added_letters_fn=added,
        contraction_fn=contraction,
    )


def _checker(model: _Model, **kw) -> TakeChecker:
    return TakeChecker(_config(model, **kw), decode=lambda audio: np.zeros(160, dtype=np.float32))


# --- the checker's two new questions ---------------------------------------------


def test_a_take_with_more_letters_than_its_text_fails_the_added_word_check():
    checker = _checker(_Model(), added=lambda lp, vocab, blank, text: 3)

    [check] = checker.added(b"take", "sila")

    assert (check.name, check.passed, check.margin) == ("added", False, -3.0)
    assert "3 letters more than 'sila'" in check.reason


def test_a_take_with_no_extra_letters_passes_it():
    [check] = _checker(_Model(), added=lambda lp, vocab, blank, text: -2).added(b"take", "sila")
    assert check.passed


def test_a_contraction_said_in_full_fails_and_one_said_as_written_passes():
    full = _checker(_Model(), contraction=lambda lp, vocab, blank, text: -4.5).contracted(b"take", "Naa ba?")
    short = _checker(_Model(), contraction=lambda lp, vocab, blank, text: 2.0).contracted(b"take", "Naa ba?")

    assert (full[0].name, full[0].passed, full[0].margin) == ("contraction", False, -4.5)
    assert "said in full" in full[0].reason
    assert short[0].passed


def test_a_line_with_no_known_contraction_is_not_asked():
    assert _checker(_Model(), contraction=lambda lp, vocab, blank, text: None).contracted(b"take", "Asa ka?") == []


def test_a_language_without_the_checks_asks_neither():
    checker = _checker(_Model())
    assert checker.added(b"take", "sila") == []
    assert checker.contracted(b"take", "Naa ba?") == []


def test_a_model_that_cannot_load_asks_neither():
    def broken(model_id):
        raise OSError("no weights")

    config = TakeCheckConfig(
        model_id="m",
        model_language="test",
        model_factory=broken,
        swaps={},
        normalize=str.lower,
        added_letters_fn=lambda *a: 3,
        contraction_fn=lambda *a: -1.0,
    )
    checker = TakeChecker(config, decode=lambda audio: np.zeros(160, dtype=np.float32))
    assert checker.added(b"take", "sila") == []
    assert checker.contracted(b"take", "Naa ba?") == []


def test_both_ride_one_model_pass_on_the_take():
    model = _Model()
    checker = _checker(model, added=lambda *a: 0, contraction=lambda *a: 1.0)

    checker.added(b"take", "sila")
    checker.contracted(b"take", "Naa ba?")

    assert model.calls == 1


# --- Cebuano wires the ported functions ----------------------------------------------


def test_cebuano_wires_the_ported_checks_and_the_marks():
    config = get_take_check_for_tts_locale("ceb-PH")
    vocab = {"<pad>": 0, "|": 1, "a": 2, "b": 3, "o": 4}
    # argmax spells "ba bbu": 5 letters against "ba"'s 2.
    ids = [3, 3, 0, 2, 1, 1, 3, 0, 3, 4]
    lp = np.log(np.full((len(ids), len(vocab)), 1e-3))
    lp[np.arange(len(ids)), ids] = 0.0

    assert config.added_letters_fn(lp, vocab, 0, "ba") == 3
    assert config.contraction_fn(lp, vocab, 0, "Asa ka?") is None
    assert get_spelling_marks_for_tts_locale("ceb-PH") is marks.mark_word
    assert marks.mark_word("sila", "si.ˈla") == "silá"


# --- 3.8 re-draws on them; 2.5 does not ask -----------------------------------------------


_URL = (
    "https://aiplatform.googleapis.com/v1/projects/p/locations/global/"
    "publishers/google/models/gemini-3.8-flash-tts:generateContent"
)


def _reply(audio: bytes) -> httpx.Response:
    part = {"inlineData": {"mimeType": "audio/wav", "data": base64.b64encode(audio).decode()}}
    return httpx.Response(200, json={"candidates": [{"content": {"parts": [part]}}]})


class _Listening:
    """A take checker whose added-word and contraction verdicts are set per take."""

    passes = staticmethod(lambda margin: True)

    def __init__(self, added: set[bytes], contracted: set[bytes]) -> None:
        self.added_takes, self.contracted_takes = added, contracted

    def margin(self, audio, text):
        return 10.0

    def hears_stress_on(self, voice):
        return False

    def listen(self, audio, word, stress_spelling=None):
        return []

    def doubled(self, audio, text):
        return []

    def hushed(self, audio, text):
        return []

    def added(self, audio, text):
        from app.audio.take_check import Check

        return [Check("added", audio not in self.added_takes, -1.0, "added")]

    def contracted(self, audio, text):
        from app.audio.take_check import Check

        return [Check("contraction", audio not in self.contracted_takes, -1.0, "said in full")]

    def doubled_vowel(self, audio, text):
        return []


async def _token() -> str:
    return "t"


@respx.mock
async def test_3_8_draws_again_on_an_added_word_and_on_a_contraction_said_in_full(tmp_path):
    route = respx.post(_URL).mock(side_effect=[_reply(b"added"), _reply(b"full"), _reply(b"ok")])
    checker = _Listening(added={b"MP3:added"}, contracted={b"MP3:full"})
    svc = Gemini38TTSService(
        project="p",
        model="gemini-3.8-flash-tts",
        min_delay=0,
        token_provider=_token,
        to_mp3=lambda wav: b"MP3:" + wav,
        speech_seconds=lambda audio: 0.0,
        take_checker=lambda locale: checker,
    )

    await svc.synthesize("Naa ba si Huwan?", "ceb-PH-KoreGemini", tmp_path / "o.mp3", line=True)

    assert route.call_count == 3
    assert (tmp_path / "o.mp3").read_bytes() == b"MP3:ok"


@respx.mock
async def test_2_5_never_asks_the_3_8_checks(tmp_path):
    from app.audio.gemini_tts import GeminiTTSService

    route = respx.post("https://texttospeech.googleapis.com/v1/text:synthesize").mock(
        return_value=httpx.Response(200, json={"audioContent": base64.b64encode(b"x").decode()})
    )
    checker = _Listening(added={b"x"}, contracted={b"x"})
    svc = GeminiTTSService(min_delay=0, token_provider=_token, take_checker=lambda locale: checker)

    await svc.synthesize("Naa ba si Huwan?", "ceb-PH-KoreGemini", tmp_path / "o.mp3")

    assert route.call_count == 1


# --- 'Aa' said as one a (tunatale-tegj.25) ---------------------------------------------


def _spelled(transcript: str, vocab: dict[str, int]) -> np.ndarray:
    """Log-probs whose greedy decode is *transcript* (space = the word break), a blank between letters."""
    ids = []
    for ch in transcript:
        ids += [vocab["|" if ch == " " else ch], 0]
    lp = np.log(np.full((len(ids), len(vocab)), 1e-3))
    lp[np.arange(len(ids)), ids] = 0.0
    return lp


def test_a_take_that_said_aa_as_one_a_fails_the_vowel_check():
    checker = TakeChecker(
        TakeCheckConfig(
            model_id="m",
            model_language="test",
            model_factory=lambda model_id: _Model(),
            swaps={},
            normalize=str.lower,
            doubled_vowel_fn=lambda lp, vocab, blank, text: False,
        ),
        decode=lambda audio: np.zeros(160, dtype=np.float32),
    )

    [check] = checker.doubled_vowel(b"take", "Aa, diay.")

    assert (check.name, check.passed, check.margin) == ("vowels", False, -1.0)
    assert "'Aa, diay.'" in check.reason


def test_a_take_that_said_both_as_passes_and_a_line_without_aa_is_not_asked():
    def config(answer):
        return TakeCheckConfig(
            model_id="m",
            model_language="test",
            model_factory=lambda model_id: _Model(),
            swaps={},
            normalize=str.lower,
            doubled_vowel_fn=lambda lp, vocab, blank, text: answer,
        )

    def ask(answer):
        checker = TakeChecker(config(answer), decode=lambda audio: np.zeros(160, dtype=np.float32))
        return checker.doubled_vowel(b"take", "Aa, diay.")

    assert ask(True)[0].passed
    assert ask(None) == []
    assert _checker(_Model()).doubled_vowel(b"take", "Aa, diay.") == []


# The take checker's own model, greedy-decoded, on the owner's 13 labelled day-17/19 takes
# (2026-12-15): every take heard as one a decoded "a ..." (6 of 6, among them "a aku" for
# "Aa, akoy"), every take heard as a-a decoded "aa..." (7 of 7, among them "aadi ey").
_CEB = {"<pad>": 0, "|": 1} | {ch: i + 2 for i, ch in enumerate("abdeghiklmnorstuy")}


def test_cebuano_reads_the_opening_aa_from_the_greedy_transcript():
    said = get_take_check_for_tts_locale("ceb-PH").doubled_vowel_fn

    def heard(transcript, text):
        return said(_spelled(transcript, _CEB), _CEB, 0, text)

    assert heard("aa kadtong abangan natos balay", "Aa, kadtong abangan natos balay?") is True
    assert heard("aadi ey", "Aa, diay.") is True
    assert heard("a kadtong abangano natos balay", "Aa, kadtong abangan natos balay?") is False
    assert heard("a aku mengutana", "Aa, akoy mangutana?") is False
    # Asked of a line that opens with the word Aa only: not of a doubled vowel inside a word.
    assert heard("maayo", "Maayo.") is None
    assert heard("asa ka", "Asa ka?") is None


class _OneA(_Listening):
    """Says Aa as one a on the takes in *single*."""

    def __init__(self, single: set[bytes]) -> None:
        super().__init__(added=set(), contracted=set())
        self.single = single
        self.asked: list[str] = []

    def doubled_vowel(self, audio, text):
        from app.audio.take_check import Check

        self.asked.append(text)
        return [Check("vowels", audio not in self.single, -1.0, "one a")]


def _svc38(checker) -> Gemini38TTSService:
    return Gemini38TTSService(
        project="p",
        model="gemini-3.8-flash-tts",
        min_delay=0,
        token_provider=_token,
        to_mp3=lambda wav: b"MP3:" + wav,
        speech_seconds=lambda audio: 0.0,
        take_checker=lambda locale: checker,
    )


@respx.mock
async def test_3_8_draws_a_line_again_when_it_said_aa_as_one_a(tmp_path):
    route = respx.post(_URL).mock(side_effect=[_reply(b"one"), _reply(b"two")])
    checker = _OneA(single={b"MP3:one"})

    await _svc38(checker).synthesize("Aa, diay.", "ceb-PH-KoreGemini", tmp_path / "o.mp3", line=True)

    assert route.call_count == 2
    assert (tmp_path / "o.mp3").read_bytes() == b"MP3:two"


@respx.mock
async def test_3_8_does_not_ask_it_of_a_take_that_is_not_a_whole_line(tmp_path):
    respx.post(_URL).mock(side_effect=[_reply(b"one")])
    checker = _OneA(single={b"MP3:one"})

    await _svc38(checker).synthesize("Aa", "ceb-PH-KoreGemini", tmp_path / "o.mp3")

    assert checker.asked == []
