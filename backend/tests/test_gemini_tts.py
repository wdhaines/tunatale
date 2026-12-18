"""GeminiTTSService — Google Cloud TTS behind the TTSService port.

Network is intercepted with respx at the httpx transport layer and credentials
are faked at google-auth's own boundary, so nothing here patches ``app.*``:
the boundaries being faked are a real socket and a real credential object, not
one of our own functions. That is why this file needs no
``mock_allowlist.txt`` entry — and no test here reads a real key file.
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import threading
import time

import google.auth
import google.auth.transport.requests
import google.oauth2.service_account
import httpx
import pytest
import respx

from app.audio import gemini_tts
from app.audio.gemini_tts import GeminiTTSService, RepeatedLineError, repeat_limit_seconds, resolve_ipa
from app.audio.ports import TTSExhausted
from app.audio.speech_length import speech_seconds

SYNTHESIS_URL = "https://texttospeech.googleapis.com/v1/text:synthesize"

# A real greeting, a real Gemini voice id for it, and the base64 of a
# three-byte mp3 — small enough to read in an assertion, real enough that the
# response is a plausible provider answer.
TEXT = "Maayong buntag!"
VOICE = "ceb-PH-KoreGemini"
MODEL = "gemini-2.5-flash-tts"
AUDIO_B64 = base64.b64encode(b"ID3-audio").decode()
_OK = {"audioContent": AUDIO_B64}

# The request body the provider is measured to accept, verbatim. speakingRate
# is ALWAYS present, 1.0 included.
REQUEST_BODY = {
    "input": {"text": "Maayong buntag!"},
    "voice": {"languageCode": "ceb-PH", "name": "Kore", "model_name": "gemini-2.5-flash-tts"},
    "audioConfig": {"audioEncoding": "MP3", "speakingRate": 0.8},
}


def _ok() -> httpx.Response:
    return httpx.Response(200, json=_OK)


async def _fake_token() -> str:
    return "test-access-token"


def _svc(**kw):
    # Timing and credentials are injected, not patched: the retry ladder, the
    # inter-request pacing and the auth path are all real code paths here, they
    # just cost nothing. Patching asyncio.sleep or a credential builder would
    # have meant a mock_allowlist.txt entry for a tuning knob.
    # The 2.5 adapter's own behaviour: named, since the configured model is 3.8 (tunatale-tegj.8).
    kw.setdefault("model", "gemini-2.5-flash-tts")
    kw.setdefault("min_delay", 0)
    kw.setdefault("token_provider", _fake_token)
    # The fake provider answers with nine bytes that are not audio, so the real
    # measurement (ffmpeg) is replaced for every test that is not about it. Zero
    # seconds is under any limit: the repeat guard is inert unless a test hands
    # it a measurement of its own.
    kw.setdefault("speech_seconds", lambda audio: 0.0)
    # The same for the pause inside a word said on its own, measured on a take
    # told its stressed syllable (a card's word, a one-word lesson step).
    kw.setdefault("longest_pause", lambda audio: 0.0)
    # The same for the pause rewrite, which is ffmpeg too: an Enunciated take
    # comes back as it went in unless a test hands the adapter a rewrite.
    kw.setdefault("rewrite_gaps", lambda audio, words: audio)
    return GeminiTTSService(**kw)


def _recording_sleep() -> tuple[list[float], object]:
    sleeps: list[float] = []

    async def fake_sleep(delay):
        sleeps.append(delay)

    return sleeps, fake_sleep


class _FakeClock:
    """The injected ``now``/``sleep`` pair, as one object.

    ``sleep`` is the ONLY thing that advances time, so every timestamp a test
    records off it is exact and the test costs no wall-clock — the same
    strategy the pacing test below uses, wrapped so the retry ladder can read
    the same clock the transport does.

    The ``asyncio.sleep(0)`` comes BEFORE the advance, and that ordering is
    load-bearing. Two properties depend on it:

    - Without any yield, a task that never blocks runs its whole retry ladder
      without handing the loop to its siblings, so a cohort of callers never
      contends for the request lock and a cooldown test measures nothing.
    - The yield must come first. Advancing the clock and then suspending lets
      one caller's twenty-second wait elapse as a single instantaneous jump
      that carries the clock past the quota window before the waiter the lock
      just released has run a single step. That erases precisely the overlap
      the cooldown exists to fix. Suspending first models a sleep as what it
      is — a window in which OTHER callers make progress.
    """

    def __init__(self, start: float = 0.0):
        self.t = start
        self.slept: list[float] = []

    def now(self) -> float:
        return self.t

    async def sleep(self, delay: float) -> None:
        self.slept.append(delay)
        await asyncio.sleep(0)
        self.t += delay


def _retry_sleeps(sleeps: list[float], min_delay: float) -> list[float]:
    """The ladder's waits, with the pacing delays filtered out.

    Both go through the same injected sleep — that is the point of injecting
    it — so a test that wants to pin the ladder has to say which of the two it
    is looking at. Pacing has its own test below.
    """
    return [s for s in sleeps if s != min_delay]


def _warnings(caplog) -> list[logging.LogRecord]:
    return [r for r in caplog.records if r.levelno == logging.WARNING]


# ------------------------------------------------------------------
# Voice id and rate parsing
# ------------------------------------------------------------------


@pytest.mark.parametrize(
    "voice_id,language_code,name",
    [
        ("ceb-PH-KoreGemini", "ceb-PH", "Kore"),
        ("en-US-CharonGemini", "en-US", "Charon"),
    ],
)
@respx.mock
async def test_voice_id_splits_into_language_code_and_name(tmp_path, voice_id, language_code, name):
    """The id carries both the locale and the voice name, and both reach the wire."""
    route = respx.post(SYNTHESIS_URL).mock(return_value=_ok())

    await _svc().synthesize(TEXT, voice_id, tmp_path / "o.mp3")

    voice = json.loads(route.calls[0].request.content)["voice"]
    assert voice["languageCode"] == language_code
    assert voice["name"] == name


@pytest.mark.parametrize(
    "voice_id",
    ["ceb-PH-Gemini", "KoreGemini", "ceb-PH-KoreNeural"],
    ids=["empty-name", "no-locale", "not-a-gemini-id"],
)
@respx.mock
async def test_a_voice_id_that_is_not_a_gemini_id_raises_and_names_it(tmp_path, voice_id):
    """Anything the provider would not accept as a Gemini voice id is refused
    up front, quoting the id — a wrong id must never reach the wire."""
    route = respx.post(SYNTHESIS_URL).mock(return_value=_ok())

    with pytest.raises(ValueError, match=voice_id):
        await _svc().synthesize(TEXT, voice_id, tmp_path / "o.mp3")

    assert route.call_count == 0
    assert not (tmp_path / "o.mp3").exists()


@pytest.mark.parametrize(
    "rate,speaking_rate",
    [("+0%", 1.0), ("-20%", 0.8), ("-40%", 0.6), ("+10%", 1.1)],
)
@respx.mock
async def test_rate_strings_map_to_speaking_rate(tmp_path, rate, speaking_rate):
    """The renderer speaks in percent strings; the provider wants a multiplier.

    ``1 + N/100`` for both signs. speakingRate is sent even at 1.0, so the
    provider never has to guess the default.
    """
    route = respx.post(SYNTHESIS_URL).mock(return_value=_ok())

    await _svc().synthesize(TEXT, VOICE, tmp_path / "o.mp3", rate=rate)

    sent = json.loads(route.calls[0].request.content)["audioConfig"]
    assert sent == {"audioEncoding": "MP3", "speakingRate": speaking_rate}


@respx.mock
async def test_a_rate_that_is_not_a_percentage_raises(tmp_path):
    """A rate the renderer never emits is refused rather than guessed at."""
    route = respx.post(SYNTHESIS_URL).mock(return_value=_ok())

    with pytest.raises(ValueError, match="fast"):
        await _svc().synthesize(TEXT, VOICE, tmp_path / "o.mp3", rate="fast")

    assert route.call_count == 0


# ------------------------------------------------------------------
# The request body and the auth header
# ------------------------------------------------------------------


@respx.mock
async def test_the_request_body_is_exactly_the_measured_shape(tmp_path):
    """The whole body, asserted literally, on the shipped default model.

    Measured against the live endpoint 2026-09-25: model_name nested under
    `voice`, audioEncoding MP3, speakingRate honoured (0.75 -> +29% duration).
    """
    route = respx.post(SYNTHESIS_URL).mock(return_value=_ok())

    await _svc().synthesize(TEXT, VOICE, tmp_path / "o.mp3", rate="-20%")

    raw = route.calls[0].request.content.decode()
    assert json.loads(raw) == REQUEST_BODY
    # model_name is snake_case on the wire — the one thing a tidy-up refactor
    # would "fix" into camelCase, which the provider would silently ignore.
    # Asserted on the raw bytes because httpx serializes compactly (no space
    # after the colon); a parsed assertion would not see the key at all.
    assert '"model_name":"gemini-2.5-flash-tts"' in raw


@respx.mock
async def test_the_access_token_travels_as_a_bearer_token(tmp_path):
    """A Gemini voice needs an OAuth token minted from a service account. An
    API key is rejected outright (403 aiplatform.endpoints.predict)."""

    async def provider():
        return "ya29.fresh-token"

    route = respx.post(SYNTHESIS_URL).mock(return_value=_ok())

    await _svc(token_provider=provider).synthesize(TEXT, VOICE, tmp_path / "o.mp3")

    assert route.calls[0].request.headers["Authorization"] == "Bearer ya29.fresh-token"


@respx.mock
async def test_synthesize_writes_the_decoded_audio_bytes(tmp_path):
    """audioContent is base64; what lands on disk is the decoded mp3."""
    route = respx.post(SYNTHESIS_URL).mock(return_value=_ok())
    out = tmp_path / "nested" / "o.mp3"

    await _svc().synthesize(TEXT, VOICE, out)

    assert out.read_bytes() == b"ID3-audio"
    assert route.called


async def test_list_voices_is_empty():
    """Gemini voices are not enumerable per language and nothing asks for them."""
    assert await _svc().list_voices() == []


# ------------------------------------------------------------------
# Cache
# ------------------------------------------------------------------

# Oracles measured from the key string f"gemini|{model}|{voice_id}|{rate}|{text}"
# hashed and truncated to 16 hex chars. The `gemini|` prefix is what makes
# these entries disjoint from the other adapter's keys in the ONE shared cache
# dir: two key spaces, one directory, and these digests are what pin the
# prefix — change it and every row below breaks.
_ORACLE_DIGESTS = [
    (MODEL, "-20%", "e488d618284a366e.mp3"),
    ("gemini-2.5-pro-tts", "-20%", "f6afa55b0691dffd.mp3"),
    (MODEL, "+0%", "474fb452fc283966.mp3"),
]


@pytest.mark.parametrize("model,rate,digest", _ORACLE_DIGESTS)
def test_cache_digest_oracles(tmp_path, model, rate, digest):
    """The three measured (model, rate) pairs hash to these three files."""
    svc = _svc(cache_dir=tmp_path, model=model)

    assert svc._cache_path(TEXT, VOICE, rate).name == digest


def test_a_model_change_is_a_different_cache_file(tmp_path):
    """A model swap must never serve audio the old model produced.

    Rows 1 and 2 of the oracle table: the model is part of the key, so the
    two are separate entries rather than one silently overwriting the other.
    """
    flash = _svc(cache_dir=tmp_path, model=MODEL)._cache_path(TEXT, VOICE, "-20%")
    pro = _svc(cache_dir=tmp_path, model="gemini-2.5-pro-tts")._cache_path(TEXT, VOICE, "-20%")

    assert (flash.name, pro.name) == ("e488d618284a366e.mp3", "f6afa55b0691dffd.mp3")


@respx.mock
async def test_a_cache_hit_copies_the_file_and_makes_zero_requests(tmp_path):
    """The provider is nondeterministic per call, so the cache is load-bearing:
    a hit must make ZERO requests, not merely a cheaper one."""
    route = respx.post(SYNTHESIS_URL).mock(return_value=_ok())
    svc = _svc(cache_dir=tmp_path / "cache")

    await svc.synthesize(TEXT, VOICE, tmp_path / "one.mp3", rate="-20%")
    assert route.call_count == 1

    await svc.synthesize(TEXT, VOICE, tmp_path / "two.mp3", rate="-20%")

    assert route.call_count == 1, "a cache hit went to the network"
    assert (tmp_path / "two.mp3").read_bytes() == b"ID3-audio"


@respx.mock
async def test_a_miss_writes_both_the_output_and_the_cache_file(tmp_path):
    """The cache file and output_path are both written on a miss."""
    cache = tmp_path / "cache"
    out = tmp_path / "o.mp3"
    respx.post(SYNTHESIS_URL).mock(return_value=_ok())

    await _svc(cache_dir=cache).synthesize(TEXT, VOICE, out, rate="-20%")

    assert out.read_bytes() == b"ID3-audio"
    assert (cache / "e488d618284a366e.mp3").read_bytes() == b"ID3-audio"


@respx.mock
async def test_no_cache_dir_means_no_cache_and_still_renders(tmp_path):
    """cache_dir=None is "no cache", not "no rendering" — the sibling's
    contract, and the one the vocab-card media path relies on."""
    route = respx.post(SYNTHESIS_URL).mock(return_value=_ok())
    out = tmp_path / "o.mp3"

    await _svc().synthesize(TEXT, VOICE, out)
    await _svc().synthesize(TEXT, VOICE, out)

    assert route.call_count == 2
    assert out.read_bytes() == b"ID3-audio"


# ------------------------------------------------------------------
# phonemes / speak_locale — per-token IPA, and the one shape it fits
# ------------------------------------------------------------------


@respx.mock
async def test_phonemes_are_ignored_but_warned_about_once(tmp_path, caplog):
    """A MULTI-WORD utterance with IPA: degrade with a warning.

    Gemini takes no SSML, so per-token IPA cannot be expressed as markup, and an
    instruction only fits one fragment. Degrade with a warning, as the port
    requires of an adapter that cannot express what it was handed — and warn ONCE
    per adapter, because the renderer would otherwise emit a line per render.
    """
    respx.post(SYNTHESIS_URL).mock(return_value=_ok())
    svc = _svc()

    with caplog.at_level(logging.WARNING):
        await svc.synthesize(TEXT, VOICE, tmp_path / "1.mp3", phonemes={"buntag": "bun.tɑɡ"})
        await svc.synthesize(TEXT, VOICE, tmp_path / "2.mp3", phonemes={"buntag": "bun.tɑɡ"})

    assert len(_warnings(caplog)) == 1, f"expected one warning, got {[w.getMessage() for w in caplog.records]}"


@respx.mock
async def test_phonemes_change_neither_the_body_nor_the_cache_key(tmp_path):
    """A MULTI-WORD utterance: identical request body and cache key to phonemes=None.

    The cache key is the load-bearing half: a mapping must not orphan an
    already-rendered clip, or the whole corpus re-renders to say nothing new.
    """
    bodies: list[dict] = []

    async def _record(request):
        bodies.append(json.loads(request.content))
        return _ok()

    respx.post(SYNTHESIS_URL).mock(side_effect=_record)
    with_map = tmp_path / "c1"
    without = tmp_path / "c2"

    await _svc(cache_dir=with_map).synthesize(
        TEXT, VOICE, tmp_path / "1.mp3", rate="-20%", phonemes={"buntag": "bun.tɑɡ"}
    )
    await _svc(cache_dir=without).synthesize(TEXT, VOICE, tmp_path / "2.mp3", rate="-20%", phonemes=None)

    assert bodies[0] == bodies[1]
    assert "prompt" not in bodies[0]["input"]
    assert (with_map / "e488d618284a366e.mp3").exists()
    assert (without / "e488d618284a366e.mp3").exists()


# ------------------------------------------------------------------
# the one shape a Gemini instruction fits: ONE token, spoken from its IPA
# ------------------------------------------------------------------

# A whole word, and the IPA a Cebuano planner spells off it. The user picked
# this shape by ear (tunatale-u8nz): gemini-2.5-flash-tts renders a lone drill
# fragment badly as bare text — extra words, clipped endings, English readings —
# and a wrong-IPA control proved 2.5 follows the IPA when told to.
_ONE_TOKEN = "inyong"
_ONE_TOKEN_IPA = "ʔinjoŋ"
_ONE_TOKEN_PROMPT = (
    "Say only this one Cebuano syllable or word, exactly once, with nothing "
    "before or after it. Pronounce it exactly as the IPA /ʔinjoŋ/."
)


@respx.mock
async def test_a_single_token_is_spoken_from_its_ipa(tmp_path, caplog):
    """The IPA reaches the model as an instruction, in ``input.prompt``.

    Cloud TTS rejects SSML ``<phoneme>`` for Gemini voices, so the prompt is the
    ONLY channel; the locale is named in words because an adapter never sees the
    language name otherwise. And it must NOT also warn "the phoneme mapping is
    ignored" — that would be false, and would be logged on every fragment of
    every lesson.
    """
    bodies: list[dict] = []

    async def _record(request):
        bodies.append(json.loads(request.content))
        return _ok()

    respx.post(SYNTHESIS_URL).mock(side_effect=_record)

    with caplog.at_level(logging.WARNING):
        await _svc().synthesize(_ONE_TOKEN, VOICE, tmp_path / "1.mp3", phonemes={_ONE_TOKEN: _ONE_TOKEN_IPA})

    assert bodies == [
        {
            "input": {"text": _ONE_TOKEN, "prompt": _ONE_TOKEN_PROMPT},
            "voice": {"languageCode": "ceb-PH", "name": "Kore", "model_name": MODEL},
            "audioConfig": {"audioEncoding": "MP3", "speakingRate": 1.0},
        }
    ]
    assert _warnings(caplog) == []


@respx.mock
async def test_a_prompted_fragment_gets_its_own_cache_file(tmp_path):
    """The prompt is part of the key; a plain render of the same text is not.

    Both halves matter. A key that ignored the IPA would serve a clip rendered
    from the bare text forever, and a key that ignored the WORDING would keep
    serving a clip an earlier wording produced — which is what PROMPT_VERSION is
    for. The two digests are pinned so neither half can move silently.
    """
    respx.post(SYNTHESIS_URL).mock(return_value=_ok())
    with_ipa = tmp_path / "ipa"
    plain = tmp_path / "plain"

    await _svc(cache_dir=with_ipa).synthesize(
        _ONE_TOKEN, VOICE, tmp_path / "1.mp3", phonemes={_ONE_TOKEN: _ONE_TOKEN_IPA}
    )
    await _svc(cache_dir=plain).synthesize(_ONE_TOKEN, VOICE, tmp_path / "2.mp3")

    assert (with_ipa / "0ea768a64fd8347a.mp3").exists()
    assert (plain / "280228822562fb94.mp3").exists()


@respx.mock
async def test_the_ipa_is_taken_from_the_mapping_not_from_looking_up_the_text(tmp_path):
    """A fragment keyed ``a`` in a chunk spelled ``-a``.

    The renderer's key is the bare word with sentence punctuation off, which
    is not always the text: a chunk whose caption carries a hyphen is keyed
    without one. Looking the entry up by text would find nothing, and the one
    case the prompt exists for would be the one case it skipped.
    """
    bodies: list[dict] = []

    async def _record(request):
        bodies.append(json.loads(request.content))
        return _ok()

    respx.post(SYNTHESIS_URL).mock(side_effect=_record)

    await _svc().synthesize("a", VOICE, tmp_path / "1.mp3", phonemes={"a": "ˈʔa"})

    assert bodies[0]["input"]["prompt"].endswith("the IPA /ˈʔa/.")


@respx.mock
async def test_a_single_token_is_measured_after_its_punctuation(tmp_path):
    """``inyong,`` is one token: the comma is on the phrase, not in the word."""
    bodies: list[dict] = []

    async def _record(request):
        bodies.append(json.loads(request.content))
        return _ok()

    respx.post(SYNTHESIS_URL).mock(side_effect=_record)

    await _svc().synthesize(f"{_ONE_TOKEN},", VOICE, tmp_path / "1.mp3", phonemes={_ONE_TOKEN: _ONE_TOKEN_IPA})

    assert bodies[0]["input"]["text"] == f"{_ONE_TOKEN},"
    assert bodies[0]["input"]["prompt"] == _ONE_TOKEN_PROMPT


@respx.mock
async def test_a_locale_no_language_registers_leaves_the_name_out(tmp_path):
    """No name, not a wrong one: the sentence still says what to do.

    ``xx-XX`` is a well-formed Gemini voice id that no plugin claims, and the
    prompt degrades to "this one syllable or word" rather than naming a language
    that is not being spoken.
    """
    bodies: list[dict] = []

    async def _record(request):
        bodies.append(json.loads(request.content))
        return _ok()

    respx.post(SYNTHESIS_URL).mock(side_effect=_record)

    await _svc().synthesize(_ONE_TOKEN, "xx-XX-TestGemini", tmp_path / "1.mp3", phonemes={_ONE_TOKEN: "ʔinjoŋ"})

    assert bodies[0]["input"]["prompt"] == (
        "Say only this one syllable or word, exactly once, with nothing "
        "before or after it. Pronounce it exactly as the IPA /ʔinjoŋ/."
    )


@respx.mock
async def test_two_phoneme_entries_degrade_to_the_warning(tmp_path, caplog):
    """Two entries means a phrase, and the instruction fits one fragment."""
    respx.post(SYNTHESIS_URL).mock(return_value=_ok())

    with caplog.at_level(logging.WARNING):
        await _svc().synthesize("a", VOICE, tmp_path / "1.mp3", phonemes={"a": "ˈʔa", "ko": "ko"})

    assert len(_warnings(caplog)) == 1


@respx.mock
async def test_a_single_token_with_two_phoneme_entries_warns_about_the_second(tmp_path, caplog):
    """The count is the discriminator, not the text: "a" has no whitespace."""
    respx.post(SYNTHESIS_URL).mock(return_value=_ok())
    bodies: list[dict] = []

    async def _record(request):
        bodies.append(json.loads(request.content))
        return _ok()

    respx.post(SYNTHESIS_URL).mock(side_effect=_record)

    with caplog.at_level(logging.WARNING):
        await _svc().synthesize(_ONE_TOKEN, VOICE, tmp_path / "1.mp3", phonemes={"in": "ʔin", "yong": "joŋ"})

    assert len(_warnings(caplog)) == 1
    assert "prompt" not in bodies[0]["input"]


# A MULTI-word drill step, and the phrase the user heard as "ilubong uglak".
# Plain Gemini got "ugma" wrong in 2 of 3 blind renders; told the reading, 2 of
# 2 right and not stiff (their A/B, 2026-09-25). A second instruction is needed
# because "say only this one syllable or word" is a lie about two words.
_PHRASE = "ilubong ugma"
_PHRASE_IPAS = {"ilubong": "ʔiluboŋ", "ugma": "ʔuɡma"}
_PHRASE_PROMPT = (
    "Say exactly this Cebuano phrase, once, with nothing before or after it. "
    "Pronounce it exactly as the IPA /ʔiluboŋ ʔuɡma/."
)


@respx.mock
async def test_a_phrase_is_spoken_from_the_ipa_of_its_words(tmp_path, caplog):
    """The mirror of the single-token path, and the row this adapter lacked.

    The words are joined into ONE reading, because the model is told one thing
    to say rather than one thing per word. And it must not warn: the mapping is
    honoured, and a warning here would be logged on every drill step of every
    Cebuano lesson.
    """
    bodies: list[dict] = []

    async def _record(request):
        bodies.append(json.loads(request.content))
        return _ok()

    respx.post(SYNTHESIS_URL).mock(side_effect=_record)

    with caplog.at_level(logging.WARNING):
        await _svc().synthesize(_PHRASE, VOICE, tmp_path / "1.mp3", phonemes=_PHRASE_IPAS)

    assert bodies[0]["input"]["prompt"] == _PHRASE_PROMPT
    assert _warnings(caplog) == []


@respx.mock
async def test_a_phrase_whose_map_does_not_cover_its_words_degrades_to_the_warning(tmp_path, caplog):
    """The counts disagree, so there is no reading to give.

    A half-filled map is not a phrase IPA with a missing word — it is a map
    whose alignment to the text is unknown, and speaking it would replace one
    word's reading with another's. A phrase REPEATING a word lands here for
    free: "ko ang ko" is three tokens and the map has collapsed to two.
    """
    respx.post(SYNTHESIS_URL).mock(return_value=_ok())
    bodies: list[dict] = []

    async def _record(request):
        bodies.append(json.loads(request.content))
        return _ok()

    respx.post(SYNTHESIS_URL).mock(side_effect=_record)

    with caplog.at_level(logging.WARNING):
        await _svc(cache_dir=tmp_path).synthesize(_PHRASE, VOICE, tmp_path / "1.mp3", phonemes={"ilubong": "ʔiluboŋ"})
        await _svc(cache_dir=tmp_path).synthesize(
            "ko ang ko", VOICE, tmp_path / "2.mp3", phonemes={"ko": "ko", "ang": "ˈʔaŋ"}
        )

    assert len(_warnings(caplog)) == 2
    assert "prompt" not in bodies[0]["input"]
    assert "prompt" not in bodies[1]["input"]
    # Today's key, unprompted: the fallback is exactly the render that was
    # heard and rejected, not a different one.
    assert (tmp_path / "7e03c60410f5ccb6.mp3").exists()


@respx.mock
async def test_a_prompted_phrase_gets_its_own_cache_file_and_never_the_plain_one(tmp_path):
    """The digests, pinned — and the plain one is the clip this replaces.

    feb482c2706b423c is the keyed render of "ilubong ugma"; 7e03c60410f5ccb6 is
    the bare-text render of the SAME words, which is the audio the user heard
    as "uglak". A phrase render served from it would be this change doing
    nothing at all, silently, for as long as the cache held.
    """
    respx.post(SYNTHESIS_URL).mock(return_value=_ok())
    with_ipa = tmp_path / "ipa"
    plain = tmp_path / "plain"

    await _svc(cache_dir=with_ipa).synthesize(_PHRASE, VOICE, tmp_path / "1.mp3", phonemes=_PHRASE_IPAS)
    await _svc(cache_dir=plain).synthesize(_PHRASE, VOICE, tmp_path / "2.mp3")

    assert (with_ipa / "feb482c2706b423c.mp3").exists()
    assert (plain / "7e03c60410f5ccb6.mp3").exists()


@respx.mock
async def test_speak_locale_is_ignored_silently(tmp_path, caplog):
    """The voice's own languageCode is explicit, so there is nothing to
    override and nothing to warn about."""
    bodies: list[dict] = []

    async def _record(request):
        bodies.append(json.loads(request.content))
        return _ok()

    respx.post(SYNTHESIS_URL).mock(side_effect=_record)

    with caplog.at_level(logging.WARNING):
        await _svc(cache_dir=tmp_path / "c1").synthesize(
            TEXT, VOICE, tmp_path / "1.mp3", rate="+0%", speak_locale="en-US"
        )
        await _svc(cache_dir=tmp_path / "c2").synthesize(TEXT, VOICE, tmp_path / "2.mp3", rate="+0%")

    assert bodies[0] == bodies[1]
    assert _warnings(caplog) == []
    # Same cache entry as a speak_locale=None render — row 3 of the oracle.
    assert (tmp_path / "c1" / "474fb452fc283966.mp3").exists()
    assert (tmp_path / "c2" / "474fb452fc283966.mp3").exists()


# ------------------------------------------------------------------
# Retries
# ------------------------------------------------------------------


def test_the_retry_ladder_is_six_attempts():
    """A throttling episode is exogenous and passes, so patience is the
    point; six rungs, the same sizing the other adapter uses."""
    assert gemini_tts.MAX_RETRIES == 6


@respx.mock
async def test_two_429s_wait_twenty_seconds_each_then_succeed(tmp_path):
    """429 waits a flat 20.0s: the quota is per-minute, so a doubling ladder
    would climb straight past the window it is waiting for.

    The wait is a COOLDOWN now, taken inside the request lock and shared with
    every queued caller, so what carries the twenty seconds is the gap between
    request STARTS rather than a sleep owned by the retry loop. On a fake clock
    the two waits are exact: 0.0, 20.0, 40.0.
    """
    clock = _FakeClock()
    starts: list[float] = []
    queued = [httpx.Response(429), httpx.Response(429), _ok()]

    def next_response(request):
        starts.append(clock.now())
        return queued.pop(0)

    route = respx.post(SYNTHESIS_URL).mock(side_effect=next_response)

    await _svc(min_delay=0.5, sleep=clock.sleep, now=clock.now).synthesize(TEXT, VOICE, tmp_path / "o.mp3")

    assert route.call_count == 3
    assert starts == [0.0, 20.0, 40.0], f"the two 20s cooldown waits did not arrive, starts were {starts}"
    # Pacing is still paid per attempt on top of the cooldown, exactly as the
    # sibling does: a throttled request that freed its slot instantly is what
    # turns a burst into a cascade.
    assert [s for s in clock.slept if s == 0.5] == [0.5, 0.5, 0.5]
    assert (tmp_path / "o.mp3").read_bytes() == b"ID3-audio"


@respx.mock
async def test_a_5xx_climbs_the_doubling_ladder_then_succeeds(tmp_path):
    """Server errors are transient; the ladder is 2**attempt seconds."""
    route = respx.post(SYNTHESIS_URL).mock(side_effect=[httpx.Response(500), httpx.Response(503), _ok()])
    sleeps, fake_sleep = _recording_sleep()

    await _svc(min_delay=0.5, sleep=fake_sleep).synthesize(TEXT, VOICE, tmp_path / "o.mp3")

    assert route.call_count == 3
    assert _retry_sleeps(sleeps, 0.5) == [1.0, 2.0], f"expected the doubling ladder, got {sleeps}"


@respx.mock
async def test_a_transport_error_is_retried(tmp_path):
    """A connection that never happened is transient too."""
    route = respx.post(SYNTHESIS_URL).mock(side_effect=[httpx.ConnectError("no route"), _ok()])
    sleeps, fake_sleep = _recording_sleep()

    await _svc(min_delay=0.5, sleep=fake_sleep).synthesize(TEXT, VOICE, tmp_path / "o.mp3")

    assert route.call_count == 2
    assert _retry_sleeps(sleeps, 0.5) == [1.0]
    assert (tmp_path / "o.mp3").read_bytes() == b"ID3-audio"


@respx.mock
@pytest.mark.parametrize("status", [400, 403, 404])
async def test_any_other_4xx_raises_immediately_with_the_body(tmp_path, status):
    """403 is a credentials or IAM problem; retrying it only spends the quota
    it is already short of. The body is the only place the reason is written
    down, so it has to be in the message."""
    route = respx.post(SYNTHESIS_URL).mock(
        return_value=httpx.Response(status, json={"error": {"message": "nope, not that"}})
    )
    sleeps, fake_sleep = _recording_sleep()

    with pytest.raises(RuntimeError) as exc:
        await _svc(min_delay=0.3, sleep=fake_sleep).synthesize(TEXT, VOICE, tmp_path / "o.mp3")

    assert str(status) in str(exc.value)
    assert "nope, not that" in str(exc.value)
    assert route.call_count == 1
    assert sleeps == [], f"a fatal status must record ZERO sleeps, got {sleeps}"


@respx.mock
async def test_exhaustion_raises_tts_exhausted_and_does_not_sleep_twice(tmp_path):
    """Six failures, five waits, and nothing after the last attempt.

    A trailing sleep is dead time on every terminal failure; on this ladder it
    is a 16-second rung nobody is waiting for.
    """
    route = respx.post(SYNTHESIS_URL).mock(return_value=httpx.Response(500))
    sleeps, fake_sleep = _recording_sleep()

    with pytest.raises(TTSExhausted):
        await _svc(min_delay=0.5, sleep=fake_sleep).synthesize(TEXT, VOICE, tmp_path / "o.mp3")

    assert route.call_count == 6
    assert _retry_sleeps(sleeps, 0.5) == [1.0, 2.0, 4.0, 8.0, 16.0], f"expected five rungs, got {sleeps}"
    assert not (tmp_path / "o.mp3").exists()


# ------------------------------------------------------------------
# Pacing
# ------------------------------------------------------------------


@respx.mock
async def test_consecutive_request_starts_are_at_least_min_delay_apart(tmp_path):
    """The per-minute quota is low — 429s arrive after ~30 fast requests — so
    the gap between request STARTS is the whole budget.

    On a fake clock: the injected sleep is the only thing that advances time,
    so the recorded starts are exact. Asserting the gap is exactly min_delay
    also pins that nothing double-pays it.
    """
    clock = [0.0]
    starts: list[float] = []

    async def _record(request):
        starts.append(clock[0])
        return _ok()

    respx.post(SYNTHESIS_URL).mock(side_effect=_record)

    async def fake_sleep(delay):
        clock[0] += delay

    svc = _svc(min_delay=0.75, sleep=fake_sleep)
    for i in range(4):
        await svc.synthesize(f"line {i}", VOICE, tmp_path / f"{i}.mp3")

    gaps = [starts[i + 1] - starts[i] for i in range(len(starts) - 1)]
    assert len(starts) == 4, "no request reached the transport — the test proves nothing"
    assert gaps == [0.75, 0.75, 0.75], f"starts were {starts}, gaps {gaps}"


@respx.mock
async def test_one_429_pauses_the_whole_cohort_not_only_the_caller_that_hit_it(tmp_path):
    """A 429 is a fact about the per-MINUTE quota, not about one request, so
    the wait belongs to every queued caller.

    Sleeping the twenty seconds outside the request lock let each queued caller
    fire in turn and be refused: measured on the live instance, 33 of 136
    requests were 429s, all logged as "attempt 1". The cooldown is taken INSIDE
    the lock, so the second caller waits out the same window the first is
    already waiting for instead of spending it finding out.

    The side effect is a server whose quota is exhausted until clock time 20.0,
    so a caller that ignores the cooldown is COUNTED rather than merely failed.
    The assertion is that count, not the presence of a success: three callers
    that all eventually succeed is also what today's code does.
    """
    clock = _FakeClock()
    throttled: list[float] = []

    def quota_exhausted(request):
        if clock.now() < 20.0:
            throttled.append(clock.now())
            return httpx.Response(429)
        return _ok()

    route = respx.post(SYNTHESIS_URL).mock(side_effect=quota_exhausted)
    svc = _svc(min_delay=2.0, sleep=clock.sleep, now=clock.now)

    await asyncio.gather(*(svc.synthesize(f"line {i}", VOICE, tmp_path / f"{i}.mp3") for i in range(3)))

    assert len(throttled) == 1, f"the cohort spent {len(throttled)} requests being refused, at {throttled}"
    assert route.call_count == 4
    for i in range(3):
        assert (tmp_path / f"{i}.mp3").read_bytes() == b"ID3-audio", f"caller {i} did not get audio"


# ------------------------------------------------------------------
# Settings resolution
# ------------------------------------------------------------------


def test_the_model_comes_from_settings(monkeypatch):
    from app.config import settings

    monkeypatch.setattr(settings, "gemini_tts_model", "gemini-2.5-pro-tts")

    assert GeminiTTSService()._model == "gemini-2.5-pro-tts"


def test_an_explicit_model_beats_the_setting(monkeypatch):
    from app.config import settings

    monkeypatch.setattr(settings, "gemini_tts_model", "gemini-2.5-pro-tts")

    assert GeminiTTSService(model="gemini-2.5-flash-tts")._model == "gemini-2.5-flash-tts"


def test_the_min_delay_comes_from_settings(monkeypatch):
    from app.config import settings

    monkeypatch.setattr(settings, "gemini_tts_min_delay", 3.5)

    assert GeminiTTSService()._min_delay == 3.5


def test_an_explicit_min_delay_beats_the_setting(monkeypatch):
    from app.config import settings

    monkeypatch.setattr(settings, "gemini_tts_min_delay", 3.5)

    assert GeminiTTSService(min_delay=0.25)._min_delay == 0.25


def test_the_shipped_settings_defaults():
    """Two seconds between starts, against a quota that 429s after ~30 fast
    requests, and an empty credential path meaning "use google-auth's own
    default discovery" so the app boots without this set.

    Read off the FIELD, not the loaded instance: `settings` carries whatever
    this machine's .env says, so asserting the shipped default against it
    would be asserting the developer's .env.
    """
    from app.config import Settings

    defaults = {name: field.default for name, field in Settings.model_fields.items()}

    assert defaults["gemini_tts_model"] == "gemini-3.8-flash-tts"
    assert defaults["gemini_tts_min_delay"] == 2.0
    assert defaults["google_application_credentials"] == ""


# ------------------------------------------------------------------
# The default token provider
# ------------------------------------------------------------------------

_SCOPE = "https://www.googleapis.com/auth/cloud-platform"


class _FakeCreds:
    """A google-auth Credentials stand-in that records what it was asked to do.

    No key file is read and no token endpoint is contacted: the boundary being
    faked is google-auth's own object, not one of ours.
    """

    def __init__(self, token: str = "first-token", valid: bool = True):
        self.token = token
        self.valid = valid
        self.refresh_calls: list[object] = []
        self.refresh_threads: list[int] = []

    def refresh(self, request):
        self.refresh_calls.append(request)
        self.refresh_threads.append(threading.get_ident())
        self.valid = True
        self.token = f"refreshed-{len(self.refresh_calls)}"


def _clear_cache(monkeypatch):
    monkeypatch.setattr(gemini_tts, "_CREDENTIALS", None)


def _use_settings_path(monkeypatch, value: str):
    from app.config import settings

    monkeypatch.setattr(settings, "google_application_credentials", value)


def _boom(*args, **kwargs):
    raise AssertionError("a real credential lookup was attempted in a test")


async def test_the_token_provider_reads_a_service_account_file(monkeypatch):
    """A configured path wins over discovery.

    Pydantic loads .env into settings, NOT into os.environ, so google-auth's
    own GOOGLE_APPLICATION_CREDENTIALS lookup would never see the value — which
    is why the path is a setting and passed in explicitly.
    """
    _clear_cache(monkeypatch)
    _use_settings_path(monkeypatch, "/somewhere/sa.json")
    creds = _FakeCreds()
    seen = {}

    def fake_from_file(path, scopes=None):
        seen["path"] = path
        seen["scopes"] = scopes
        return creds

    monkeypatch.setattr(google.oauth2.service_account.Credentials, "from_service_account_file", fake_from_file)

    assert await gemini_tts.default_token_provider() == "first-token"
    assert seen["path"] == "/somewhere/sa.json"
    assert list(seen["scopes"]) == [_SCOPE]
    assert creds.refresh_calls == [], "a valid credential must not be refreshed"


async def test_an_empty_path_falls_back_to_default_discovery(monkeypatch):
    """The other way round: with no path configured, google-auth's own
    discovery (workload identity, metadata server, gcloud) is the source."""
    _clear_cache(monkeypatch)
    _use_settings_path(monkeypatch, "")
    creds = _FakeCreds()
    seen = {}

    def fake_default(scopes=None):
        seen["scopes"] = scopes
        return creds, "some-project"

    monkeypatch.setattr(google.auth, "default", fake_default)

    assert await gemini_tts.default_token_provider() == "first-token"
    assert list(seen["scopes"]) == [_SCOPE]
    assert creds.refresh_calls == []


async def test_an_invalid_credential_is_refreshed_off_the_event_loop(monkeypatch):
    """The refresh is blocking I/O, so it runs in a worker thread — on the
    loop it would stall every other render task for the length of an HTTP round
    trip. Asserted by thread identity, not by patching asyncio."""
    _clear_cache(monkeypatch)
    _use_settings_path(monkeypatch, "/somewhere/sa.json")
    creds = _FakeCreds(token="stale", valid=False)
    monkeypatch.setattr(
        google.oauth2.service_account.Credentials,
        "from_service_account_file",
        lambda path, scopes=None: creds,
    )

    token = await gemini_tts.default_token_provider()

    assert token == "refreshed-1"
    assert creds.refresh_threads and creds.refresh_threads[0] != threading.get_ident()
    assert isinstance(creds.refresh_calls[0], google.auth.transport.requests.Request)


async def test_the_credential_object_is_cached_across_calls(monkeypatch):
    """The cache holds the OBJECT, not the token: building credentials is the
    expensive part, and a call arriving after expiry must reuse the object and
    refresh it rather than build a second one."""
    _clear_cache(monkeypatch)
    _use_settings_path(monkeypatch, "/somewhere/sa.json")
    creds = _FakeCreds()
    builds = []

    def fake_from_file(path, scopes=None):
        builds.append(path)
        return creds

    monkeypatch.setattr(google.oauth2.service_account.Credentials, "from_service_account_file", fake_from_file)

    assert await gemini_tts.default_token_provider() == "first-token"
    assert await gemini_tts.default_token_provider() == "first-token"
    assert builds == ["/somewhere/sa.json"], "credentials were rebuilt on the second call"

    # Expire it, and the SAME object refreshes.
    creds.valid = False
    assert await gemini_tts.default_token_provider() == "refreshed-1"
    assert builds == ["/somewhere/sa.json"]


@respx.mock
async def test_an_unconfigured_adapter_uses_the_default_provider(tmp_path, monkeypatch):
    """No token_provider argument means the module-level default runs — here
    proven by the adapter rendering with nothing but google-auth faked."""
    _clear_cache(monkeypatch)
    _use_settings_path(monkeypatch, "")
    creds = _FakeCreds(token="from-discovery")
    monkeypatch.setattr(google.auth, "default", lambda scopes=None: (creds, "proj"))
    route = respx.post(SYNTHESIS_URL).mock(return_value=_ok())

    await GeminiTTSService(min_delay=0).synthesize(TEXT, VOICE, tmp_path / "o.mp3")

    assert route.calls[0].request.headers["Authorization"] == "Bearer from-discovery"
    assert (tmp_path / "o.mp3").read_bytes() == b"ID3-audio"


@respx.mock
async def test_a_cache_hit_costs_neither_a_request_nor_a_token(tmp_path, monkeypatch):
    """Both axes of "free", because both are load-bearing.

    The provider is nondeterministic per call and the quota is small, so a
    warm cache that still mints an access token would put a network round trip
    in front of a cache hit. The cache is primed with an injected provider,
    then read by an adapter that has only the default one.
    """
    _clear_cache(monkeypatch)
    _use_settings_path(monkeypatch, "")
    monkeypatch.setattr(google.oauth2.service_account.Credentials, "from_service_account_file", _boom)
    monkeypatch.setattr(google.auth, "default", _boom)
    cache = tmp_path / "cache"
    # One route, re-pointed between the two phases: `respx.post` for a URL
    # already on the router returns that SAME route rather than adding one, so
    # a second registration would silently re-mock the route under test.
    route = respx.post(SYNTHESIS_URL).mock(return_value=_ok())

    await _svc(cache_dir=cache).synthesize(TEXT, VOICE, tmp_path / "one.mp3", rate="-20%")
    assert route.call_count == 1

    route.mock(side_effect=AssertionError("a cache hit went to the wire"))
    await GeminiTTSService(min_delay=0, cache_dir=cache).synthesize(TEXT, VOICE, tmp_path / "two.mp3", rate="-20%")

    assert route.call_count == 1, "a cache hit went to the wire"
    assert (tmp_path / "two.mp3").read_bytes() == b"ID3-audio"


# ── Audit fixes (orchestrator, 2026-09-25) ───────────────────────────────────


async def test_concurrent_callers_never_overlap_a_request_with_anothers_pacing(tmp_path):
    """The renderer gathers sections concurrently, so pacing must hold ACROSS
    callers, not just between one caller's calls. Pacing that sleeps after each
    request but lets a second task start meanwhile turns a render into a burst
    against a per-minute quota. The sibling holds a semaphore across the request
    AND its pacing sleep; so must this one.

    The log records when each pacing sleep begins and ends, and the sleep
    yields to the loop. A request that starts between some pace-begin and its
    pace-end is the overlap. A plain "count the starts" log cannot see it: with
    a zero-cost sleep the starts interleave identically either way.
    """
    import asyncio

    log: list[str] = []

    async def pacing_sleep(delay):
        log.append("pace-begin")
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        log.append("pace-end")

    async def yielding_token():
        await asyncio.sleep(0)
        return "t"

    def on_request(request):
        log.append("start")
        return _ok()

    svc = _svc(min_delay=2.0, sleep=pacing_sleep, token_provider=yielding_token)
    with respx.mock:
        respx.post(SYNTHESIS_URL).mock(side_effect=on_request)
        await asyncio.gather(*(svc.synthesize(f"line {i}", VOICE, tmp_path / f"{i}.mp3") for i in range(3)))

    assert log.count("start") == 3
    in_pacing = 0
    for event in log:
        if event == "pace-begin":
            in_pacing += 1
        elif event == "pace-end":
            in_pacing -= 1
        else:
            assert in_pacing == 0, f"a request started during another's pacing sleep: {log}"


@pytest.mark.parametrize("voice_id", ["ceb-PH-KoreGemini\n", "ceb-PH-KoreGemini\n\n"])
async def test_a_trailing_newline_is_not_a_voice_id(tmp_path, voice_id):
    """``$`` also matches before a final newline; the id must match exactly."""
    with pytest.raises(ValueError, match="not a Gemini voice id"):
        await _svc().synthesize(TEXT, voice_id, tmp_path / "out.mp3")


@pytest.mark.parametrize("rate", ["-100%", "-80%", "+301%", "-20%\n"])
async def test_a_rate_outside_what_the_provider_accepts_raises_locally(tmp_path, rate):
    """The provider accepts speakingRate 0.25 to 4.0. Outside that, a render
    would fail as an HTTP 400 mid-lesson; refusing it here names the rate."""
    with pytest.raises(ValueError, match="rate"):
        await _svc().synthesize(TEXT, VOICE, tmp_path / "out.mp3", rate=rate)


@pytest.mark.parametrize(("rate", "speaking_rate"), [("-75%", 0.25), ("+300%", 4.0), ("-70%", 0.3)])
async def test_the_rate_edges_are_accepted_and_carry_no_float_noise(tmp_path, rate, speaking_rate):
    """The inclusive bounds pass, and -70% is sent as 0.3, not
    0.30000000000000004: the body is what the provider sees."""
    with respx.mock:
        route = respx.post(SYNTHESIS_URL).mock(return_value=_ok())
        await _svc().synthesize(TEXT, VOICE, tmp_path / "out.mp3", rate=rate)
    sent = json.loads(route.calls.last.request.content)["audioConfig"]["speakingRate"]
    assert sent == speaking_rate
    assert repr(sent) == repr(speaking_rate)


# ---------------------------------------------------------------------------
# resolve_ipa — the ``(ipa, phrase)`` decision on its own, because a caller that
# only needs to know what the cache key would be (the render-cost report) must
# be able to derive it WITHOUT synthesizing. Same two numbers synthesize()
# computes, so a key it predicts is the key a render writes.
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "phonemes", "expected"),
    [
        # One entry, one token: the single-fragment instruction, phrase=False.
        ("buntag", {"buntag": "ˈbuntag"}, ("ˈbuntag", False)),
        # One entry per TOKEN: the whole phrase's reading, in word order.
        ("maayong buntag", {"maayong": "maˈʔaːjoŋ", "buntag": "ˈbuntag"}, ("maˈʔaːjoŋ ˈbuntag", True)),
        # No mapping at all, and an empty one: a plain render either way, and
        # the ipa=None that is the OTHER half of the warning's condition.
        ("x", None, (None, False)),
        ("x", {}, (None, False)),
        # A non-empty mapping whose SHAPE fits neither instruction: still
        # (None, False), which is the pair that makes synthesize() warn.
        ("x", {"a": "a", "b": "b"}, (None, False)),
    ],
    ids=["single-token", "phrase", "no-mapping", "empty-mapping", "unsupported-shape"],
)
def test_resolve_ipa(text, phonemes, expected):
    assert resolve_ipa(text, phonemes) == expected


# ---------------------------------------------------------------------------
# Enunciated lines: the pause is ASKED FOR, in the instruction (tunatale-tyfk)
# ---------------------------------------------------------------------------
#
# This provider refuses <break> (HTTP 400) and no text device is reliable:
# measured 2026-10-06 over 45 word gaps each, " ... " paused at 32, commas and
# periods at 37-39, and only asking in the prompt hit all 45, in 9 of 9 takes.
# The wording is the one the user chose by ear from seven ("Each word whole, at
# normal speed is sounding best"), and the two requests below are the ones they
# heard, copied verbatim from scripts/local/ipa_ab/compare/ceb_prompts.json.

_LINE = "Buntag sa Jimenez. Naglakaw si Paul."
_LINE_WORDS = (("Buntag",), ("sa",), ("Jimenez.",), ("Naglakaw",), ("si",), ("Paul.",))
_LINE_IPAS = {
    "buntag": "buntaɡ",
    "sa": "sa",
    "jimenez": "himɛnɛs",
    "naglakaw": "naɡlakaw",
    "si": "si",
    "paul": "pol",
}
_LINE_INPUT = {
    "text": "Buntag sa Jimenez. Naglakaw si Paul.",
    "prompt": (
        "Say exactly this Cebuano phrase, once, with nothing before or after it. "
        "Say each word whole and at a normal speaking speed, then stop briefly before the next word. "
        "Pronounce it exactly as the IPA /buntaɡ sa himɛnɛs. naɡlakaw si pol./."
    ),
}
_GREETING = "Liza! Maayong buntag. Kumusta ka?"
_GREETING_WORDS = (("Liza!",), ("Maayong",), ("buntag.",), ("Kumusta",), ("ka?",))
_GREETING_IPAS = {"liza": "lisa", "maayong": "maʔajoŋ", "buntag": "buntaɡ", "kumusta": "kumusta", "ka": "ka"}
_GREETING_INPUT = {
    "text": "Liza! Maayong buntag. Kumusta ka?",
    "prompt": (
        "Say exactly this Cebuano phrase, once, with nothing before or after it. "
        "Say each word whole and at a normal speaking speed, then stop briefly before the next word. "
        "Pronounce it exactly as the IPA /lisa! maʔajoŋ buntaɡ. kumusta ka?/."
    ),
}


async def _inputs(calls) -> list[dict]:
    """Run *calls* against a recording endpoint; return each request's ``input``."""
    bodies: list[dict] = []

    async def _record(request):
        bodies.append(json.loads(request.content))
        return _ok()

    respx.post(SYNTHESIS_URL).mock(side_effect=_record)
    await calls()
    return [body["input"] for body in bodies]


@respx.mock
@pytest.mark.parametrize(
    ("text", "words", "ipas", "heard"),
    [
        pytest.param(_LINE, _LINE_WORDS, _LINE_IPAS, _LINE_INPUT, id="names"),
        pytest.param(_GREETING, _GREETING_WORDS, _GREETING_IPAS, _GREETING_INPUT, id="short-sentences"),
    ],
)
async def test_an_enunciated_line_is_the_request_the_user_chose(tmp_path, caplog, text, words, ipas, heard):
    """The natural line as the text, its reading and the pause in the prompt.

    The text carries no " ... " and no added commas ("keep it simple"), and the
    reading keeps the line's own punctuation, as it did when it was heard.
    """
    with caplog.at_level(logging.WARNING):
        inputs = await _inputs(
            lambda: _svc().synthesize(text, VOICE, tmp_path / "1.mp3", phonemes=ipas, enunciation=words)
        )

    assert inputs == [heard]
    assert _warnings(caplog) == []


@respx.mock
async def test_a_line_that_repeats_a_word_is_still_read(tmp_path, caplog):
    """A drill phrase is read by POSITION, so "ko ang ko" has no reading there.
    A line is read by LOOKUP: dialogue repeats words all the time, and refusing
    those lines would leave most of a section unread."""
    with caplog.at_level(logging.WARNING):
        inputs = await _inputs(
            lambda: _svc().synthesize(
                "Ako, ako si Liza.",
                VOICE,
                tmp_path / "1.mp3",
                phonemes={"ako": "ʔako", "si": "si", "liza": "lisa"},
                enunciation=(("Ako,",), ("ako",), ("si",), ("Liza.",)),
            )
        )

    assert inputs[0]["prompt"].endswith("Pronounce it exactly as the IPA /ʔako, ʔako si lisa./.")
    assert _warnings(caplog) == []


@respx.mock
async def test_a_line_with_no_reading_is_still_asked_to_pause(tmp_path, caplog):
    """The pause does not depend on the IPA. With no mapping the instruction
    stands alone, and says nothing about a reading it was not given."""
    with caplog.at_level(logging.WARNING):
        inputs = await _inputs(lambda: _svc().synthesize(_LINE, VOICE, tmp_path / "1.mp3", enunciation=_LINE_WORDS))

    assert inputs == [
        {
            "text": _LINE,
            "prompt": (
                "Say exactly this Cebuano phrase, once, with nothing before or after it. "
                "Say each word whole and at a normal speaking speed, then stop briefly before the next word."
            ),
        }
    ]
    assert _warnings(caplog) == []


@respx.mock
async def test_a_mapping_missing_a_word_of_the_line_warns_and_only_pauses(tmp_path, caplog):
    """A reading with a gap in it is not sent: the words after the gap would be
    told the wrong sounds. The mapping was handed over and not used, so it says so."""
    half = {"buntag": "buntaɡ", "sa": "sa"}

    with caplog.at_level(logging.WARNING):
        inputs = await _inputs(
            lambda: _svc().synthesize(_LINE, VOICE, tmp_path / "1.mp3", phonemes=half, enunciation=_LINE_WORDS)
        )

    assert "IPA" not in inputs[0]["prompt"]
    assert "then stop briefly before the next word." in inputs[0]["prompt"]
    assert len(_warnings(caplog)) == 1


@respx.mock
@pytest.mark.parametrize(
    "enunciation",
    [None, (), (("buntag",),), (("bun", "tag"),)],
    ids=["none", "empty", "one-word", "one-split-word"],
)
async def test_one_word_has_no_gap_to_pause_in(tmp_path, enunciation):
    """Nothing to separate, so nothing changes: the request and the cache file
    are the plain render's, the one the natural-speed section already made. A
    split INSIDE a word is the other provider's device; this one says words."""
    cache = tmp_path / "cache"
    inputs = await _inputs(
        lambda: _svc(cache_dir=cache).synthesize("buntag", VOICE, tmp_path / "1.mp3", enunciation=enunciation)
    )

    assert inputs == [{"text": "buntag"}]
    assert [p.name for p in cache.iterdir()] == [_svc(cache_dir=cache)._cache_path("buntag", VOICE, "+0%").name]


@respx.mock
async def test_an_enunciated_line_never_shares_a_clip_with_any_other_render(tmp_path):
    """Four renders of one text that must be four files: natural, enunciated
    with a reading, enunciated without, and the drill-phrase reading. Output is
    nondeterministic, so nothing but the key tells them apart afterwards."""
    respx.post(SYNTHESIS_URL).mock(return_value=_ok())
    svc = _svc(cache_dir=tmp_path / "cache")
    text, words = "ilubong ugma", (("ilubong",), ("ugma",))

    await svc.synthesize(text, VOICE, tmp_path / "natural.mp3")
    await svc.synthesize(text, VOICE, tmp_path / "phrase.mp3", phonemes=_PHRASE_IPAS)
    await svc.synthesize(text, VOICE, tmp_path / "said.mp3", enunciation=words)
    await svc.synthesize(text, VOICE, tmp_path / "said_ipa.mp3", phonemes=_PHRASE_IPAS, enunciation=words)

    names = sorted(p.name for p in (tmp_path / "cache").iterdir())
    assert len(names) == 4
    # The two that existed before this change keep their digests: nothing
    # already in the cache is orphaned by it.
    assert {"7e03c60410f5ccb6.mp3", "feb482c2706b423c.mp3"} < set(names)


@respx.mock
async def test_an_enunciated_line_is_cached_and_reused(tmp_path):
    """Paid and nondeterministic: a second request for the line must be a hit."""
    route = respx.post(SYNTHESIS_URL).mock(return_value=_ok())
    svc = _svc(cache_dir=tmp_path / "cache")

    for name in ("one.mp3", "two.mp3"):
        await svc.synthesize(_LINE, VOICE, tmp_path / name, phonemes=_LINE_IPAS, enunciation=_LINE_WORDS)

    assert route.call_count == 1
    assert (tmp_path / "two.mp3").read_bytes() == b"ID3-audio"


def test_the_enunciation_wording_and_its_version_move_together():
    """The cache key holds the version, not the words. A reworded sentence under
    the old number is served the audio the old words produced, so the pair is
    pinned: whoever changes one meets this test and changes the other."""
    assert (gemini_tts._ENUNCIATION_INSTRUCTION, gemini_tts.ENUNCIATION_VERSION) == (
        "Say each word whole and at a normal speaking speed, then stop briefly before the next word.",
        3,
    )


def test_the_enunciation_wording_has_its_own_version_in_the_key(tmp_path, monkeypatch):
    """Rewording the instruction must not serve what the old words produced,
    and must not throw away every drill clip keyed on PROMPT_VERSION either."""
    svc = _svc(cache_dir=tmp_path)
    before = svc._cache_path(_LINE, VOICE, "+0%", None, True)
    drill = svc._cache_path(_PHRASE, VOICE, "+0%", "ʔiluboŋ ʔuɡma")

    monkeypatch.setattr(gemini_tts, "ENUNCIATION_VERSION", gemini_tts.ENUNCIATION_VERSION + 1)

    assert svc._cache_path(_LINE, VOICE, "+0%", None, True) != before
    assert svc._cache_path(_PHRASE, VOICE, "+0%", "ʔiluboŋ ʔuɡma") == drill


@pytest.mark.parametrize(
    ("text", "phonemes", "enunciation", "expected"),
    [
        (_LINE, _LINE_IPAS, _LINE_WORDS, ("buntaɡ sa himɛnɛs. naɡlakaw si pol.", True)),
        (_LINE, None, _LINE_WORDS, (None, False)),
        (_LINE, {"buntag": "buntaɡ"}, _LINE_WORDS, (None, False)),
        # One word: the enunciation is not in play, so the old rules decide.
        ("buntag", {"buntag": "ˈbuntag"}, (("buntag",),), ("ˈbuntag", False)),
    ],
    ids=["line", "no-mapping", "half-mapping", "one-word"],
)
def test_resolve_ipa_for_an_enunciated_line(text, phonemes, enunciation, expected):
    assert resolve_ipa(text, phonemes, enunciation) == expected


# A natural-speed line (tunatale-u8nz.26). Read plain, this voice invents a word
# now and then ("ugna" for "ugma"); told the line's reading it does not (the
# owner's ear, 2026-10-12). It is the Enunciated line's request with no pause
# asked for, so the two sections say the same sounds at two speeds.
_NATURAL_LINE_INPUT = {
    "text": "Buntag sa Jimenez. Naglakaw si Paul.",
    "prompt": (
        "Say exactly this Cebuano phrase, once, with nothing before or after it. "
        "Pronounce it exactly as the IPA /buntaɡ sa himɛnɛs. naɡlakaw si pol./."
    ),
}


@respx.mock
async def test_a_natural_speed_line_is_told_its_reading_and_asked_for_no_pause(tmp_path, caplog):
    with caplog.at_level(logging.WARNING):
        inputs = await _inputs(
            lambda: _svc().synthesize(_LINE, VOICE, tmp_path / "1.mp3", phonemes=_LINE_IPAS, line=True)
        )

    assert inputs == [_NATURAL_LINE_INPUT]
    assert _warnings(caplog) == []


@respx.mock
async def test_a_natural_speed_line_that_repeats_a_word_is_still_read(tmp_path):
    """Read by LOOKUP, as an Enunciated line is: by position this line has four
    tokens over three readings and would be refused."""
    inputs = await _inputs(
        lambda: _svc().synthesize(
            "Ako, ako si Liza.",
            VOICE,
            tmp_path / "1.mp3",
            phonemes={"ako": "ʔako", "si": "si", "liza": "lisa"},
            line=True,
        )
    )

    assert inputs[0]["prompt"].endswith("Pronounce it exactly as the IPA /ʔako, ʔako si lisa./.")


@respx.mock
async def test_a_natural_speed_line_with_a_gap_in_its_reading_is_said_plainly_and_says_so(tmp_path, caplog):
    with caplog.at_level(logging.WARNING):
        inputs = await _inputs(
            lambda: _svc().synthesize(
                _LINE, VOICE, tmp_path / "1.mp3", phonemes={"buntag": "buntaɡ", "sa": "sa"}, line=True
            )
        )

    assert inputs == [{"text": _LINE}]
    assert len(_warnings(caplog)) == 1


def test_resolve_ipa_reads_a_line_by_lookup_and_a_phrase_by_position():
    """The same map, two shapes. Six tokens over six readings fits a drill
    phrase too, and by position the line's punctuation is gone: only being told
    it is a line keeps the reading the one that was heard."""
    assert resolve_ipa(_LINE, _LINE_IPAS, line=True) == ("buntaɡ sa himɛnɛs. naɡlakaw si pol.", True)
    assert resolve_ipa(_LINE, _LINE_IPAS) == ("buntaɡ sa himɛnɛs naɡlakaw si pol", True)
    assert resolve_ipa(_LINE, None, line=True) == (None, False)


def test_a_natural_speed_line_is_neither_the_plain_clip_nor_the_enunciated_one(tmp_path):
    svc = _svc(cache_dir=tmp_path)
    ipa, _ = resolve_ipa(_LINE, _LINE_IPAS, line=True)

    natural = svc._cache_path(_LINE, VOICE, "+0%", ipa)

    assert natural != svc._cache_path(_LINE, VOICE, "+0%")
    assert natural != svc._cache_path(_LINE, VOICE, "+0%", ipa, True)


def test_punctuation_standing_alone_passes_through_the_reading():
    assert resolve_ipa("Ja – takk", {"ja": "ja", "takk": "tak"}, (("Ja –",), ("takk",))) == ("ja – tak", True)


# ── The repeat guard on a prompted line (bd tunatale-u8nz.28, u8nz.31) ───────
#
# The provider sometimes says a line it was given an instruction for two or more
# times over: an Enunciated line, or a natural-speed line told its reading. It
# is random per take, the clip is cached, and every later render plays it. The
# adapter measures how long each fresh take SPEAKS for and takes another when
# that is too long for the text.


def _takes(*clips: bytes):
    """A provider that answers with *clips* in order, one per request."""
    answers = iter(clips)
    return lambda request: httpx.Response(200, json={"audioContent": base64.b64encode(next(answers)).decode()})


def _measured(lengths: dict[bytes, float]):
    """A measurement that knows each clip's speech length, and counts its calls."""
    calls: list[bytes] = []

    def measure(audio: bytes) -> float:
        calls.append(audio)
        return lengths[audio]

    measure.calls = calls  # type: ignore[attr-defined]
    return measure


# _LINE is 36 characters: at 11 characters a second it speaks for about 3.3 s.
# An Enunciated take may speak for 2.5 times that; a natural-speed one for 1.8.
_LIMIT = gemini_tts.ENUNCIATED_REPEAT_SPEECH_FACTOR * len(_LINE) / gemini_tts.CHARS_PER_SECOND
_NATURAL_LIMIT = gemini_tts.REPEAT_SPEECH_FACTOR * len(_LINE) / gemini_tts.CHARS_PER_SECOND


@respx.mock
async def test_a_repeated_take_is_thrown_away_and_only_the_good_one_is_kept(tmp_path):
    """One re-roll, the second clip on disk, and ONLY the second clip in the cache."""
    route = respx.post(SYNTHESIS_URL).mock(side_effect=_takes(b"said-twice", b"said-once"))
    measure = _measured({b"said-twice": _LIMIT * 1.3, b"said-once": _LIMIT * 0.6})
    cache = tmp_path / "cache"
    svc = _svc(cache_dir=cache, speech_seconds=measure)

    await svc.synthesize(_LINE, VOICE, tmp_path / "out.mp3", phonemes=_LINE_IPAS, enunciation=_LINE_WORDS)

    assert route.call_count == 2
    assert (tmp_path / "out.mp3").read_bytes() == b"said-once"
    assert [f.read_bytes() for f in cache.iterdir()] == [b"said-once"]
    assert measure.calls == [b"said-twice", b"said-once"]


@respx.mock
async def test_a_line_repeated_on_every_take_raises_and_caches_nothing(tmp_path):
    """Loud, not a warning: no clip is written, none is cached, and the error says why."""
    takes = [b"a", b"b", b"c"]
    assert len(takes) == gemini_tts.MAX_LINE_TAKES
    route = respx.post(SYNTHESIS_URL).mock(side_effect=_takes(*takes))
    measure = _measured({b"a": _LIMIT * 2, b"b": _LIMIT * 1.5, b"c": _LIMIT * 3})
    cache = tmp_path / "cache"
    svc = _svc(cache_dir=cache, speech_seconds=measure)

    with pytest.raises(RepeatedLineError) as raised:
        await svc.synthesize(_LINE, VOICE, tmp_path / "out.mp3", phonemes=_LINE_IPAS, enunciation=_LINE_WORDS)

    assert route.call_count == gemini_tts.MAX_LINE_TAKES
    assert not (tmp_path / "out.mp3").exists()
    assert not cache.exists() or list(cache.iterdir()) == []
    message = str(raised.value)
    assert _LINE in message
    assert "Enunciated line" in message
    # Every take's measurement and the limit: with them a reader can tell a line
    # that repeats (lengths all over the place) from a limit that is wrong for
    # this line (lengths all alike), without re-rendering anything.
    for seconds in (_LIMIT * 2, _LIMIT * 1.5, _LIMIT * 3, _LIMIT):
        assert f"{seconds:.2f}" in message


def test_a_repeated_line_is_not_a_throttling_episode():
    """The render-level retry loop re-runs ``TTSExhausted`` and nothing else. Three
    takes in a row have already been spent here; a fourth render would spend three more."""
    assert issubclass(RepeatedLineError, RuntimeError)
    assert not issubclass(RepeatedLineError, TTSExhausted)


@respx.mock
async def test_a_take_exactly_at_the_limit_is_kept(tmp_path):
    route = respx.post(SYNTHESIS_URL).mock(side_effect=_takes(b"at-the-limit"))
    svc = _svc(speech_seconds=_measured({b"at-the-limit": _LIMIT}))

    await svc.synthesize(_LINE, VOICE, tmp_path / "out.mp3", enunciation=_LINE_WORDS)

    assert route.call_count == 1


@respx.mock
async def test_a_take_just_over_the_limit_is_taken_again(tmp_path):
    route = respx.post(SYNTHESIS_URL).mock(side_effect=_takes(b"just-over", b"fine"))
    svc = _svc(speech_seconds=_measured({b"just-over": _LIMIT + 0.01, b"fine": 1.0}))

    await svc.synthesize(_LINE, VOICE, tmp_path / "out.mp3", enunciation=_LINE_WORDS)

    assert route.call_count == 2


@respx.mock
async def test_a_repeated_natural_speed_take_is_thrown_away_and_only_the_good_one_is_kept(tmp_path):
    """A natural-speed line told its reading repeats too: "Oo, Nong. Nalipay kaayo
    mi." was cached said twice, and the owner heard it on 2026-10-13."""
    route = respx.post(SYNTHESIS_URL).mock(side_effect=_takes(b"said-twice", b"said-once"))
    measure = _measured({b"said-twice": _NATURAL_LIMIT * 1.3, b"said-once": _NATURAL_LIMIT * 0.6})
    cache = tmp_path / "cache"
    svc = _svc(cache_dir=cache, speech_seconds=measure)

    await svc.synthesize(_LINE, VOICE, tmp_path / "out.mp3", phonemes=_LINE_IPAS, line=True)

    assert route.call_count == 2
    assert (tmp_path / "out.mp3").read_bytes() == b"said-once"
    assert [f.read_bytes() for f in cache.iterdir()] == [b"said-once"]
    assert measure.calls == [b"said-twice", b"said-once"]
    # Each take is the natural-speed request: its reading, and no pause asked for.
    assert [json.loads(call.request.content)["input"] for call in route.calls] == [_NATURAL_LINE_INPUT] * 2


@respx.mock
async def test_a_natural_speed_line_repeated_on_every_take_raises_and_names_its_kind(tmp_path):
    """The same loud failure, and the message says which section's clip it was:
    the two are different cache files and different instructions."""
    takes = [b"a", b"b", b"c"]
    assert len(takes) == gemini_tts.MAX_LINE_TAKES
    route = respx.post(SYNTHESIS_URL).mock(side_effect=_takes(*takes))
    cache = tmp_path / "cache"
    svc = _svc(cache_dir=cache, speech_seconds=_measured(dict.fromkeys(takes, _NATURAL_LIMIT * 2)))

    with pytest.raises(RepeatedLineError) as raised:
        await svc.synthesize(_LINE, VOICE, tmp_path / "out.mp3", phonemes=_LINE_IPAS, line=True)

    assert route.call_count == gemini_tts.MAX_LINE_TAKES
    assert not (tmp_path / "out.mp3").exists()
    assert not cache.exists() or list(cache.iterdir()) == []
    message = str(raised.value)
    assert "natural-speed line" in message
    assert "Enunciated" not in message
    assert f"{_NATURAL_LIMIT:.2f}" in message


@respx.mock
async def test_a_clip_the_guard_does_not_cover_is_never_measured(tmp_path, caplog):
    """Only a line sent with an instruction is measured. A line said plainly has
    no instruction to repeat under; a drill phrase and a single word are told
    their reading but are too short for this limit (see the piece below); and a
    one-word Enunciated line is the natural clip (``enunciates``)."""

    def never(audio: bytes) -> float:
        raise AssertionError("measured a clip the guard does not cover")

    route = respx.post(SYNTHESIS_URL).mock(return_value=_ok())
    svc = _svc(speech_seconds=never)

    await svc.synthesize(_LINE, VOICE, tmp_path / "plain.mp3")
    await svc.synthesize(_LINE, VOICE, tmp_path / "unread-line.mp3", line=True)
    with caplog.at_level(logging.WARNING):
        # A reading with a word missing is not sent, so this is the plain request.
        await svc.synthesize(_LINE, VOICE, tmp_path / "gap.mp3", phonemes={"buntag": "buntaɡ"}, line=True)
    await svc.synthesize("ko sa haya", VOICE, tmp_path / "piece.mp3", phonemes={"ko": "ko", "sa": "sa", "haya": "haja"})
    await svc.synthesize("haya", VOICE, tmp_path / "word.mp3", phonemes={"haya": "haja"})
    await svc.synthesize("Oo.", VOICE, tmp_path / "one-word.mp3", enunciation=(("Oo.",),))

    assert route.call_count == 6
    inputs = [json.loads(call.request.content)["input"] for call in route.calls]
    assert ["prompt" in sent for sent in inputs] == [False, False, False, True, True, False]


@respx.mock
async def test_a_cached_enunciated_line_is_not_measured_again(tmp_path):
    """The guard is on fresh takes. A hit costs nothing and is served as it is."""
    respx.post(SYNTHESIS_URL).mock(return_value=_ok())
    measure = _measured({b"ID3-audio": 0.5})
    svc = _svc(cache_dir=tmp_path / "cache", speech_seconds=measure)

    for name in ("one.mp3", "two.mp3"):
        await svc.synthesize(_LINE, VOICE, tmp_path / name, enunciation=_LINE_WORDS)

    assert measure.calls == [b"ID3-audio"]


# ── The pause rewrite on an Enunciated take (bd tunatale-u8nz.32) ────────────
#
# The voice is asked to stop after every word and does, but unevenly, and it
# breaks some words. Each kept take has its pauses rewritten (``word_gaps``)
# before it is written or cached; a take that ran two words together has no
# pause to rewrite and is taken again.


def _rewrites(answers: dict[bytes, bytes | None]):
    """A rewrite that knows what each take becomes (``None``: words ran together), and records its calls."""
    calls: list[tuple[bytes, int]] = []

    def rewrite(audio: bytes, words: int) -> bytes | None:
        calls.append((audio, words))
        return answers[audio]

    rewrite.calls = calls  # type: ignore[attr-defined]
    return rewrite


@respx.mock
async def test_an_enunciated_take_is_rewritten_before_it_is_written_or_cached(tmp_path):
    respx.post(SYNTHESIS_URL).mock(side_effect=_takes(b"as-spoken"))
    rewrite = _rewrites({b"as-spoken": b"gaps-rewritten"})
    cache = tmp_path / "cache"
    svc = _svc(cache_dir=cache, rewrite_gaps=rewrite)

    await svc.synthesize(_LINE, VOICE, tmp_path / "out.mp3", phonemes=_LINE_IPAS, enunciation=_LINE_WORDS)

    assert (tmp_path / "out.mp3").read_bytes() == b"gaps-rewritten"
    assert [f.read_bytes() for f in cache.iterdir()] == [b"gaps-rewritten"]
    # The count it is handed is the line's WORDS, which is what sets how many gaps there are.
    assert rewrite.calls == [(b"as-spoken", len(_LINE_WORDS))]


@respx.mock
async def test_the_repeat_limit_is_read_off_the_take_as_spoken_not_as_rewritten(tmp_path):
    """The rewrite speeds the speech up, so a line said twice could come out
    under the limit. It is measured first, and a repeat is never rewritten."""
    respx.post(SYNTHESIS_URL).mock(side_effect=_takes(b"said-twice", b"said-once"))
    measure = _measured({b"said-twice": _LIMIT * 1.2, b"said-once": _LIMIT * 0.5})
    rewrite = _rewrites({b"said-once": b"rewritten"})
    svc = _svc(speech_seconds=measure, rewrite_gaps=rewrite)

    await svc.synthesize(_LINE, VOICE, tmp_path / "out.mp3", enunciation=_LINE_WORDS)

    assert measure.calls == [b"said-twice", b"said-once"]
    assert rewrite.calls == [(b"said-once", len(_LINE_WORDS))]
    assert (tmp_path / "out.mp3").read_bytes() == b"rewritten"


@respx.mock
async def test_a_take_that_ran_words_together_is_taken_again(tmp_path):
    route = respx.post(SYNTHESIS_URL).mock(side_effect=_takes(b"run-together", b"word-by-word"))
    rewrite = _rewrites({b"run-together": None, b"word-by-word": b"rewritten"})
    cache = tmp_path / "cache"
    svc = _svc(cache_dir=cache, rewrite_gaps=rewrite)

    await svc.synthesize(_LINE, VOICE, tmp_path / "out.mp3", enunciation=_LINE_WORDS)

    assert route.call_count == 2
    assert (tmp_path / "out.mp3").read_bytes() == b"rewritten"
    assert [f.read_bytes() for f in cache.iterdir()] == [b"rewritten"]


@respx.mock
async def test_a_line_run_together_on_every_take_raises_and_says_so(tmp_path):
    takes = [b"a", b"b", b"c"]
    assert len(takes) == gemini_tts.MAX_LINE_TAKES
    route = respx.post(SYNTHESIS_URL).mock(side_effect=_takes(*takes))
    cache = tmp_path / "cache"
    svc = _svc(cache_dir=cache, rewrite_gaps=_rewrites(dict.fromkeys(takes)))

    with pytest.raises(gemini_tts.UnusableLineError) as raised:
        await svc.synthesize(_LINE, VOICE, tmp_path / "out.mp3", enunciation=_LINE_WORDS)

    assert route.call_count == gemini_tts.MAX_LINE_TAKES
    assert not (tmp_path / "out.mp3").exists()
    assert not cache.exists() or list(cache.iterdir()) == []
    # Not a repeat, and the message must not send a reader to the repeat limit.
    assert not isinstance(raised.value, RepeatedLineError)
    assert "ran words together" in str(raised.value)
    assert _LINE in str(raised.value)


@respx.mock
async def test_takes_that_failed_for_different_reasons_are_each_named(tmp_path):
    """One said twice, two run together: neither word alone describes the line,
    so the error is the general one and carries what each take did."""
    respx.post(SYNTHESIS_URL).mock(side_effect=_takes(b"twice", b"run1", b"run2"))
    measure = _measured({b"twice": _LIMIT * 2, b"run1": 1.0, b"run2": 1.0})
    svc = _svc(speech_seconds=measure, rewrite_gaps=_rewrites({b"run1": None, b"run2": None}))

    with pytest.raises(gemini_tts.UnusableLineError) as raised:
        await svc.synthesize(_LINE, VOICE, tmp_path / "out.mp3", enunciation=_LINE_WORDS)

    assert not isinstance(raised.value, RepeatedLineError)
    assert f"{_LIMIT * 2:.2f}" in str(raised.value)
    assert str(raised.value).count("ran words together") == 2


def test_a_repeated_line_is_one_kind_of_unusable_line():
    assert issubclass(RepeatedLineError, gemini_tts.UnusableLineError)
    assert issubclass(gemini_tts.UnusableLineError, RuntimeError)
    assert not issubclass(gemini_tts.UnusableLineError, TTSExhausted)


@respx.mock
async def test_a_natural_speed_line_is_never_rewritten(tmp_path):
    """Its pauses are the line's own. Only a line asked to stop after each word has gaps to set."""

    def never(audio: bytes, words: int) -> bytes:
        raise AssertionError("rewrote a clip that is not an Enunciated line")

    respx.post(SYNTHESIS_URL).mock(return_value=_ok())
    svc = _svc(rewrite_gaps=never)

    await svc.synthesize(_LINE, VOICE, tmp_path / "plain.mp3")
    await svc.synthesize(_LINE, VOICE, tmp_path / "line.mp3", phonemes=_LINE_IPAS, line=True)
    await svc.synthesize("Oo.", VOICE, tmp_path / "one-word.mp3", enunciation=(("Oo.",),))

    assert (tmp_path / "line.mp3").read_bytes() == b"ID3-audio"


@respx.mock
async def test_a_cached_enunciated_line_is_not_rewritten_again(tmp_path):
    respx.post(SYNTHESIS_URL).mock(return_value=_ok())
    rewrite = _rewrites({b"ID3-audio": b"rewritten"})
    svc = _svc(cache_dir=tmp_path / "cache", rewrite_gaps=rewrite)

    for name in ("one.mp3", "two.mp3"):
        await svc.synthesize(_LINE, VOICE, tmp_path / name, enunciation=_LINE_WORDS)

    assert len(rewrite.calls) == 1
    assert (tmp_path / "two.mp3").read_bytes() == b"rewritten"


def test_the_gap_the_shut_pause_and_the_speed_are_the_ones_that_were_heard():
    """The owner's ear, 2026-10-13, on 25 lines: a 0.45 s gap with the speech at
    1.5x, which is 1.39 times natural. These numbers are in the cached audio and
    not in the cache key, so they are pinned with the version that IS in the key:
    change one and bump ENUNCIATION_VERSION, or old clips keep the old gaps."""
    assert (
        gemini_tts.WORD_GAP_SECONDS,
        gemini_tts.SHUT_PAUSE_SECONDS,
        gemini_tts.ENUNCIATED_SPEECH_SPEED,
        gemini_tts.ENUNCIATION_VERSION,
    ) == (0.45, 0.03, 1.5, 3)


def test_the_adapter_rewrites_with_ffmpeg_unless_told_otherwise():
    svc = GeminiTTSService(min_delay=0, token_provider=_fake_token)

    assert svc._rewrite_gaps is gemini_tts.rewrite_enunciated_take


@respx.mock
async def test_a_slowed_line_is_allowed_proportionally_longer(tmp_path):
    """The limit is in seconds of speech, and speakingRate stretches speech."""
    slowed = _LIMIT * 1.2  # over the limit at +0%, under it at -20% (limit / 0.8)
    route = respx.post(SYNTHESIS_URL).mock(side_effect=_takes(b"slowed"))
    svc = _svc(speech_seconds=_measured({b"slowed": slowed}))

    await svc.synthesize(_LINE, VOICE, tmp_path / "out.mp3", rate="-20%", enunciation=_LINE_WORDS)

    assert route.call_count == 1
    assert repeat_limit_seconds(_LINE, 0.8, enunciated=True) == pytest.approx(_LIMIT / 0.8)


# Speech-only seconds of real clips, measured 2026-10-13 with ``speech_seconds``.
# Enunciated rows are the wording in force (the one that stops after every word):
# 138 stored clips and 51 fresh takes. The two repeats were heard by the owner on
# 2026-10-09. Natural-speed rows are lines told their reading (51 clips).
@pytest.mark.parametrize(
    ("text", "spoken", "enunciated", "is_repeat"),
    [
        ("Pwede ko moapil kadiyot?", 7.29, True, True),  # heard: said several times, 3.34x
        ("Mouban ko ugma.", 3.87, True, True),  # heard: said several times, 2.84x
        ("Moadto ta sa baybayon?", 4.36, True, False),  # the longest single saying of 51, 2.18x
        ("Sige. Maglakaw una ta sa baybayon.", 6.18, True, False),  # the next longest, 2.00x
        ("Nindot! Init kaayo karon.", 2.71, True, False),  # the shortest, 1.19x
        ("Oo, Nong. Nalipay kaayo mi.", 5.84, False, True),  # heard 2026-10-13: said twice, 2.38x
        ("Oo. Tan-awa, naay iro.", 2.71, False, False),  # the longest single saying, 1.36x
        ("Traynta pesos ang usa.", 1.72, False, False),  # among the shortest, 0.86x
    ],
)
def test_the_limit_separates_the_measured_repeats_from_the_measured_lines(text, spoken, enunciated, is_repeat):
    assert (spoken > repeat_limit_seconds(text, 1.0, enunciated=enunciated)) is is_repeat


def test_an_enunciated_line_is_allowed_to_speak_for_longer_than_a_natural_one():
    """The wording that stops after every word also slows the words: its ordinary
    lines reach 2.18 times their text's length, past the natural limit of 1.8."""
    assert repeat_limit_seconds(_LINE, 1.0, enunciated=True) == pytest.approx(_LIMIT)
    assert repeat_limit_seconds(_LINE, 1.0) == pytest.approx(_NATURAL_LIMIT)
    assert _LIMIT > _NATURAL_LIMIT


def test_the_limit_is_wrong_for_a_breakdown_piece_which_is_why_pieces_are_not_measured():
    """A key phrase's pieces are told their reading as well, and nothing here
    says they never repeat. But a short piece said ONCE already runs past the
    limit ("ko sa haya": 1.68 s of speech, 1.85x its ten characters, measured
    2026-10-13), so measuring pieces with this factor would throw good takes
    away. A guard for pieces needs its own table."""
    assert repeat_limit_seconds("ko sa haya", 1.0) < 1.68


def test_the_repeat_limit_was_measured_on_the_wording_in_force():
    """The wording sets how long a line speaks for (the one that stops after every
    word runs a median 1.51x its text's length, the one before it ran 1.08x), so
    the Enunciated factor is a measurement OF a wording. Whoever rewords the instruction bumps ENUNCIATION_VERSION and lands
    here: re-measure the cached clips before moving this number."""
    assert gemini_tts.REPEAT_FACTOR_MEASURED_ON_VERSION == gemini_tts.ENUNCIATION_VERSION


def test_the_repeat_limit_was_measured_on_the_reading_instruction_in_force():
    """The natural-speed line's half of the same rule. Its instruction is the
    reading sentence, versioned by PROMPT_VERSION: a rewording that changes how
    long a line speaks for lands here."""
    assert gemini_tts.REPEAT_FACTOR_MEASURED_ON_PROMPT_VERSION == gemini_tts.PROMPT_VERSION


def test_the_adapter_measures_with_ffmpeg_unless_told_otherwise():
    assert GeminiTTSService(min_delay=0, token_provider=_fake_token)._speech_seconds is speech_seconds


# --- the take check: a take that says t as p is drawn again (tunatale-ve4p.29) --


def _takes(*names: bytes):
    """A provider that answers each request with the next of *names* as the audio."""
    return [httpx.Response(200, json={"audioContent": base64.b64encode(n).decode()}) for n in names]


class _Checker:
    """Scores each take by name: a take is judged by what it says, not by when it came."""

    passes = staticmethod(gemini_tts.TakeChecker.passes)

    def __init__(
        self,
        scores: dict[bytes, float | None],
        doubled: dict[bytes, list] | None = None,
        hushed: dict[bytes, list] | None = None,
    ) -> None:
        self.scores = scores
        self.doubles = doubled or {}
        self.hushes = hushed or {}
        self.asked: list[tuple[bytes, str]] = []

    def margin(self, audio: bytes, text: str) -> float | None:
        self.asked.append((audio, text))
        return self.scores[audio]

    def listen(self, audio: bytes, word: str, stress_spelling: str | None = None) -> list:
        return []

    def hears_stress_on(self, voice: str) -> bool:
        return True

    def doubled(self, audio: bytes, text: str) -> list:
        return self.doubles.get(audio, [])

    def hushed(self, audio: bytes, text: str) -> list:
        return self.hushes.get(audio, [])


@respx.mock
async def test_a_take_that_says_a_word_twice_is_drawn_again_and_the_log_names_the_word(tmp_path, caplog):
    """tunatale-gma0: the Day 3 drill's 'akong' said twice, a line the consonant check passed."""
    twice = gemini_tts.Check("doubled", False, -39.9, "said 'akong' twice")
    once = gemini_tts.Check("doubled", True, 21.0, "said 'ko' twice")
    route = respx.post(SYNTHESIS_URL).mock(side_effect=_takes(b"twice", b"once"))
    checker = _Checker({b"twice": 30.0, b"once": 30.0}, doubled={b"twice": [twice], b"once": [once]})

    with caplog.at_level(logging.WARNING):
        await _svc(cache_dir=tmp_path / "c", take_checker=lambda locale: checker).synthesize(
            "Ibilin ko ring akong amigo dinhi.", VOICE, tmp_path / "o.mp3"
        )

    assert route.call_count == 2
    assert (tmp_path / "o.mp3").read_bytes() == b"once"
    assert "failed doubled (said 'akong' twice, -39.9); drawing take 2" in caplog.text


# tunatale-82iq: the owner ruled sh for siya fine at natural speed (2026-12-10),
# so only careful speech is held to s: an Enunciated line, and a word said on
# its own (a card's, a build-up's one-word step, a piece of a word told its
# reading). tunatale-7f0e: a step of several words told its reading (an affix
# drill sentence, a key phrase's build-up) is said at natural speed, and is
# not held to s (owner, option B, 2026-12-10). Each entry is (label, text,
# synthesize kwargs).
_CAREFUL_TAKES = [
    ("enunciated line", _LINE, {"phonemes": _LINE_IPAS, "enunciation": _LINE_WORDS}),
    ("one word", "siya", {}),
    ("card word told its stress", "siya", {"stress_spelling": "si-YA"}),
    ("one-word build-up step told its reading", "siya", {"phonemes": {"siya": "sija"}}),
]
_NATURAL_TAKES = [
    (
        "affix drill sentence told its reading",
        "Hain man siya?",
        {"phonemes": {"hain": "hain", "man": "man", "siya": "sija"}},
    ),
    ("build-up step of several words told its reading", "Dia siya", {"phonemes": {"dia": "dija", "siya": "sija"}}),
    ("natural-speed line told its reading", _LINE, {"phonemes": _LINE_IPAS, "line": True}),
    ("natural-speed line with a gap in its reading", _LINE, {"phonemes": {"buntag": "buntaɡ"}, "line": True}),
    ("plain line", "Dia siya diri.", {}),
]


@pytest.mark.parametrize(("kind", "text", "kwargs"), _CAREFUL_TAKES, ids=[t[0] for t in _CAREFUL_TAKES])
@respx.mock
async def test_careful_speech_that_says_siya_as_shiya_is_drawn_again(tmp_path, caplog, kind, text, kwargs):
    """tunatale-h0q3.100: the owner's day-6 marks, siya said "shiya" on a line every other check passed."""
    shiya = gemini_tts.Check("hushed", False, -1.2, "said 'siya' with sh (4200 Hz)")
    siya = gemini_tts.Check("hushed", True, 0.9, "said 'siya' with s (6300 Hz)")
    route = respx.post(SYNTHESIS_URL).mock(side_effect=_takes(b"shiya", b"siya"))
    checker = _Checker({b"shiya": 30.0, b"siya": 30.0}, hushed={b"shiya": [shiya], b"siya": [siya]})

    with caplog.at_level(logging.WARNING):
        await _svc(cache_dir=tmp_path / "c", take_checker=lambda locale: checker).synthesize(
            text, VOICE, tmp_path / "o.mp3", **kwargs
        )

    assert route.call_count == 2
    assert (tmp_path / "o.mp3").read_bytes() == b"siya"
    assert "failed hushed (said 'siya' with sh (4200 Hz), -1.2); drawing take 2" in caplog.text


@pytest.mark.parametrize(("kind", "text", "kwargs"), _NATURAL_TAKES, ids=[t[0] for t in _NATURAL_TAKES])
@respx.mock
async def test_a_natural_speed_line_that_says_siya_as_shiya_is_kept(tmp_path, caplog, kind, text, kwargs):
    """tunatale-82iq: seven Wolff 1-2 lines re-rolled to the limit and gave up on
    sh, a sound the owner hears as fine at natural speed. The take is kept, and
    the check is not asked: its verdict could only cost a re-draw."""
    shiya = gemini_tts.Check("hushed", False, -1.2, "said 'siya' with sh (4200 Hz)")
    route = respx.post(SYNTHESIS_URL).mock(side_effect=_takes(b"shiya", b"siya"))
    checker = _Checker({b"shiya": 30.0, b"siya": 30.0}, hushed={b"shiya": [shiya]})

    with caplog.at_level(logging.WARNING):
        await _svc(cache_dir=tmp_path / "c", take_checker=lambda locale: checker).synthesize(
            text, VOICE, tmp_path / "o.mp3", **kwargs
        )

    assert route.call_count == 1
    assert (tmp_path / "o.mp3").read_bytes() == b"shiya"
    assert "hushed" not in caplog.text


@respx.mock
async def test_a_take_that_passes_is_kept_and_nothing_more_is_drawn(tmp_path):
    route = respx.post(SYNTHESIS_URL).mock(side_effect=_takes(b"ta"))
    checker = _Checker({b"ta": 9.0})

    await _svc(cache_dir=tmp_path / "c", take_checker=lambda locale: checker).synthesize(
        "Kaon na ta!", VOICE, tmp_path / "o.mp3"
    )

    assert route.call_count == 1
    assert checker.asked == [(b"ta", "Kaon na ta!")]
    assert (tmp_path / "o.mp3").read_bytes() == b"ta"


@respx.mock
async def test_a_take_that_fails_is_drawn_again_and_the_good_one_is_cached(tmp_path, caplog):
    route = respx.post(SYNTHESIS_URL).mock(side_effect=_takes(b"pa", b"ta"))
    svc = _svc(cache_dir=tmp_path / "c", take_checker=lambda locale: _Checker({b"pa": -6.2, b"ta": 9.0}))

    with caplog.at_level(logging.WARNING):
        await svc.synthesize("Kaon na ta!", VOICE, tmp_path / "o.mp3")

    assert route.call_count == 2
    assert (tmp_path / "o.mp3").read_bytes() == b"ta"
    assert [f.read_bytes() for f in (tmp_path / "c").glob("*.mp3")] == [b"ta"]
    assert "TAKE_CHECK_REROLL 'Kaon na ta!' failed consonant (scored -6.2); drawing take 2" in caplog.text
    assert "GAVE_UP" not in caplog.text


@respx.mock
async def test_after_every_reroll_fails_the_best_take_is_kept_and_it_says_so(tmp_path, caplog):
    route = respx.post(SYNTHESIS_URL).mock(side_effect=_takes(b"pa1", b"pa2", b"pa3", b"pa4"))
    checker = _Checker({b"pa1": -6.0, b"pa2": -1.0, b"pa3": -7.0, b"pa4": -5.0})

    with caplog.at_level(logging.WARNING):
        await _svc(take_checker=lambda locale: checker).synthesize("Kaon na ta!", VOICE, tmp_path / "o.mp3")

    assert route.call_count == 1 + gemini_tts.TAKE_CHECK_REROLLS
    assert (tmp_path / "o.mp3").read_bytes() == b"pa2"
    assert (
        "TAKE_CHECK_GAVE_UP 'Kaon na ta!': 4 takes, every one failed; kept the take that failed least: "
        "consonant (scored -1.0)"
    ) in caplog.text


@respx.mock
async def test_a_take_the_check_cannot_score_is_kept(tmp_path):
    route = respx.post(SYNTHESIS_URL).mock(side_effect=_takes(b"oo"))

    await _svc(take_checker=lambda locale: _Checker({b"oo": None})).synthesize("Oo!", VOICE, tmp_path / "o.mp3")

    assert route.call_count == 1


@respx.mock
async def test_a_redraw_the_check_cannot_score_ends_the_redraws(tmp_path):
    route = respx.post(SYNTHESIS_URL).mock(side_effect=_takes(b"pa", b"??"))

    await _svc(take_checker=lambda locale: _Checker({b"pa": -6.0, b"??": None})).synthesize(
        "Kaon na ta!", VOICE, tmp_path / "o.mp3"
    )

    assert route.call_count == 2
    assert (tmp_path / "o.mp3").read_bytes() == b"??"


@respx.mock
async def test_the_checker_is_looked_up_by_the_voices_locale(tmp_path):
    respx.post(SYNTHESIS_URL).mock(side_effect=_takes(b"ta"))
    asked: list[str] = []

    await _svc(take_checker=lambda locale: asked.append(locale)).synthesize(TEXT, VOICE, tmp_path / "o.mp3")

    assert asked == ["ceb-PH"]


@respx.mock
async def test_an_enunciated_line_is_checked_and_redrawn_too(tmp_path):
    route = respx.post(SYNTHESIS_URL).mock(side_effect=_takes(b"pa", b"ta"))
    checker = _Checker({b"pa": -6.0, b"ta": 3.0})

    await _svc(take_checker=lambda locale: checker).synthesize(
        "Kaon na ta!", VOICE, tmp_path / "o.mp3", enunciation=("Kaon", "na", "ta!")
    )

    assert route.call_count == 2
    assert (tmp_path / "o.mp3").read_bytes() == b"ta"


@respx.mock
async def test_a_take_that_passes_on_the_last_redraw_is_kept(tmp_path, caplog):
    route = respx.post(SYNTHESIS_URL).mock(side_effect=_takes(b"pa1", b"pa2", b"pa3", b"ta"))
    checker = _Checker({b"pa1": -6.0, b"pa2": -6.0, b"pa3": -6.0, b"ta": 4.0})

    with caplog.at_level(logging.WARNING):
        await _svc(take_checker=lambda locale: checker).synthesize("Kaon na ta!", VOICE, tmp_path / "o.mp3")

    assert route.call_count == 4
    assert (tmp_path / "o.mp3").read_bytes() == b"ta"
    assert "GAVE_UP" not in caplog.text


class _SlowChecker(_Checker):
    """A checker whose model pass takes a while, recording how many run at once and on which threads."""

    def __init__(self) -> None:
        super().__init__({b"ta": 9.0})
        self._lock = threading.Lock()
        self.active = 0
        self.most_at_once = 0
        self.threads: set[str] = set()

    def margin(self, audio: bytes, text: str) -> float | None:
        with self._lock:
            self.active += 1
            self.most_at_once = max(self.most_at_once, self.active)
            self.threads.add(threading.current_thread().name)
        try:
            time.sleep(0.05)
            return 9.0
        finally:
            with self._lock:
                self.active -= 1


@respx.mock
async def test_take_checks_run_one_at_a_time_off_the_default_executor(tmp_path):
    """tunatale-vagg: a render's take checks ran through asyncio.to_thread, the
    loop's default executor, which is also where asyncio resolves hostnames.
    A render with checks queued there starved getaddrinfo, and an unrelated
    outbound fetch (the owner's image save) failed with ConnectTimeout while
    the loop itself stayed responsive. The checks are CPU work on one model,
    so they get one thread of their own."""
    respx.post(SYNTHESIS_URL).mock(side_effect=lambda request: _takes(b"ta")[0])
    checker = _SlowChecker()
    svc = _svc(cache_dir=tmp_path / "c", take_checker=lambda locale: checker)

    await asyncio.gather(*(svc.synthesize(f"Kaon na ta {i}!", VOICE, tmp_path / f"o{i}.mp3") for i in range(8)))

    assert checker.most_at_once == 1
    assert checker.threads and not any(name.startswith("asyncio") for name in checker.threads)
