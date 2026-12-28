"""Gemini38TTSService: gemini-3.8-flash-tts on Vertex generateContent (tunatale-tegj.5).

Same boundaries as ``test_gemini_tts.py``: the network is intercepted with respx
at the httpx transport, the token is an injected coroutine, and the ffmpeg steps
(WAV to MP3, speech length, the pause inside a word) are injected callables. No
``app.*`` patch, no vendor call.

The request shapes are the design's (``.beads-tasks/briefs/design-wolff3-38-test-2026-12.md``
§ 2.2), and each style string is the research scripts' constant verbatim, with
the language named from the voice's locale.
"""

from __future__ import annotations

import base64
import json
import logging
from pathlib import Path

import httpx
import pytest
import respx

from app.audio import gemini38_tts
from app.audio.gemini38_tts import Gemini38TTSService
from app.audio.gemini_tts import GeminiTTSService
from app.audio.model_pin import pinned_model
from app.audio.ports import TTSExhausted

MODEL = "gemini-3.8-flash-tts"
PROJECT = "test-project"
URL = (
    f"https://aiplatform.googleapis.com/v1/projects/{PROJECT}/locations/global/"
    f"publishers/google/models/{MODEL}:generateContent"
)
VOICE = "ceb-PH-KoreGemini"

STYLE_L = "Say exactly this Cebuano phrase, once, with nothing before or after it."
STYLE_D = STYLE_L + " Speak clearly and unhurriedly, like a teacher modelling the phrase for a beginner."
STYLE_PIECE = "Say only this one Cebuano syllable or word, exactly once, with nothing before or after it."
STYLE_FRAG = "Say only these Cebuano words, exactly as written, once, with nothing before or after them."


def _reply(audio: bytes = b"RIFF-wav") -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "candidates": [
                {
                    "content": {
                        "parts": [{"inlineData": {"mimeType": "audio/wav", "data": base64.b64encode(audio).decode()}}]
                    },
                    "finishReason": "STOP",
                }
            ],
            "usageMetadata": {"promptTokenCount": 20, "candidatesTokenCount": 50},
        },
    )


async def _fake_token() -> str:
    return "test-access-token"


def _marks(word: str, ipa: str) -> str:
    """A stand-in for the language's converter: an acute on the vowel after a stress mark."""
    if "ˈ" not in ipa:
        return word
    syllables = ipa.split(".")
    at = next(i for i, s in enumerate(syllables) if "ˈ" in s)
    vowels = [i for i, c in enumerate(word) if c in "aeiou"]
    if len(vowels) != len(syllables):
        raise ValueError(f"{word!r} does not match {ipa!r}")
    i = vowels[at]
    return word[:i] + {"a": "á", "e": "é", "i": "í", "o": "ó", "u": "ú"}[word[i]] + word[i + 1 :]


def _svc(**kw) -> Gemini38TTSService:
    kw.setdefault("min_delay", 0)
    kw.setdefault("token_provider", _fake_token)
    kw.setdefault("project", PROJECT)
    kw.setdefault("model", MODEL)
    kw.setdefault("to_mp3", lambda wav: b"MP3:" + wav)
    kw.setdefault("speech_seconds", lambda audio: 0.0)
    kw.setdefault("longest_pause", lambda audio: 0.0)
    kw.setdefault("marks", lambda locale: _marks)
    kw.setdefault("spell", lambda locale: None)
    return Gemini38TTSService(**kw)


def _body(route, i: int = 0) -> dict:
    return json.loads(route.calls[i].request.content)


def _expected(text: str, style: str, voice: str = "Kore") -> dict:
    return {
        "contents": [{"role": "user", "parts": [{"text": text, "speechMetadata": {"style": style}}]}],
        "generationConfig": {
            "responseModalities": ["AUDIO"],
            "speechConfig": {"voiceConfig": {"prebuiltVoiceConfig": {"voiceName": voice}}, "languageCode": "ceb-PH"},
        },
    }


# --- the route and the body ---------------------------------------------------


@respx.mock
async def test_a_line_is_sent_as_written_with_the_line_style(tmp_path):
    route = respx.post(URL).mock(return_value=_reply())

    await _svc().synthesize("Pila bay plete?", VOICE, tmp_path / "o.mp3", phonemes={"pila": "ˈpi.la"}, line=True)

    assert _body(route) == _expected("Pila bay plete?", STYLE_D)
    assert (tmp_path / "o.mp3").read_bytes() == b"MP3:RIFF-wav"


@respx.mock
async def test_the_token_and_the_quota_project_travel_with_the_request(tmp_path):
    route = respx.post(URL).mock(return_value=_reply())

    await _svc().synthesize("Pila bay plete?", VOICE, tmp_path / "o.mp3", line=True)

    headers = route.calls[0].request.headers
    assert headers["Authorization"] == "Bearer test-access-token"
    assert headers["x-goog-user-project"] == PROJECT


@respx.mock
async def test_a_drill_sentence_is_a_line_even_without_the_line_flag(tmp_path):
    """An affix drill sentence arrives with per-word readings and line=False; on 3.8 it is a line (§ 2.2)."""
    route = respx.post(URL).mock(return_value=_reply())

    await _svc().synthesize(
        "Nia si Huwan dinhi.", VOICE, tmp_path / "o.mp3", phonemes={"Nia": "ˈni.ja", "si": "si", "Huwan": "ˈhu.wan"}
    )

    assert _body(route) == _expected("Nia si Huwan dinhi.", STYLE_D)


@respx.mock
async def test_one_word_is_a_piece_said_through_the_marks(tmp_path):
    route = respx.post(URL).mock(return_value=_reply())

    await _svc().synthesize("dayon?", VOICE, tmp_path / "o.mp3", phonemes={"dayon": "da.ˈjon"})

    assert _body(route) == _expected("dayón", STYLE_PIECE)


@respx.mock
async def test_a_fragment_of_several_words_has_the_fragment_style_and_marks_on_each_word(tmp_path):
    route = respx.post(URL).mock(return_value=_reply())

    await _svc().synthesize("si Huwan", VOICE, tmp_path / "o.mp3", phonemes={"si": "si", "Huwan": "ˈhu.wan"})

    assert _body(route) == _expected("si Húwan", STYLE_FRAG)


@respx.mock
async def test_a_word_the_marks_cannot_read_goes_unmarked_and_is_logged(tmp_path, caplog):
    route = respx.post(URL).mock(return_value=_reply())

    with caplog.at_level(logging.INFO, logger="app.audio.gemini38_tts"):
        await _svc().synthesize("baay", VOICE, tmp_path / "o.mp3", phonemes={"baay": "ˈbaaj"})

    assert _body(route)["contents"][0]["parts"][0]["text"] == "baay"
    assert "MARKS_UNREAD 'baay'" in caplog.text


@respx.mock
async def test_a_step_with_no_reading_is_sent_unmarked(tmp_path):
    route = respx.post(URL).mock(return_value=_reply())

    await _svc().synthesize("ta", VOICE, tmp_path / "o.mp3")

    assert _body(route) == _expected("ta", STYLE_PIECE)


@respx.mock
async def test_a_word_named_its_stress_uses_the_stress_prompt_and_the_marks(tmp_path):
    route = respx.post(URL).mock(return_value=_reply())

    await _svc().synthesize("sila", VOICE, tmp_path / "o.mp3", phonemes={"sila": "si.ˈla"}, stress_spelling="si-LA")

    style = 'Say only this one Cebuano word, exactly once, with nothing before or after it. Put the stress on the LAST syllable, "la": si-LA.'
    assert _body(route) == _expected("silá", style)


# --- refusals ----------------------------------------------------------------


async def test_a_rate_other_than_zero_is_refused_before_anything_is_sent(tmp_path):
    with respx.mock(assert_all_called=False) as mock:
        route = mock.post(URL).mock(return_value=_reply())
        with pytest.raises(ValueError, match=r"-20%.*3\.8"):
            await _svc().synthesize("Pila bay plete?", VOICE, tmp_path / "o.mp3", rate="-20%", line=True)
    assert not route.called


async def test_a_locale_no_language_names_is_refused(tmp_path):
    with respx.mock(assert_all_called=False) as mock:
        route = mock.post(URL).mock(return_value=_reply())
        with pytest.raises(ValueError, match="names no language"):
            await _svc().synthesize("hello", "xx-XX-KoreGemini", tmp_path / "o.mp3", line=True)
    assert not route.called


@respx.mock
async def test_a_reply_with_no_audio_part_is_a_loud_error(tmp_path):
    respx.post(URL).mock(
        return_value=httpx.Response(
            200, json={"candidates": [{"content": {"parts": [{"text": "no"}]}, "finishReason": "OTHER"}]}
        )
    )

    with pytest.raises(RuntimeError, match="no audio"):
        await _svc().synthesize("Pila bay plete?", VOICE, tmp_path / "o.mp3", line=True)


# --- retries: the parent's ladder, on the new route ----------------------------


@respx.mock
async def test_a_5xx_is_retried_and_a_400_is_not(tmp_path):
    route = respx.post(URL).mock(side_effect=[httpx.Response(503), _reply()])
    await _svc(sleep=_no_sleep).synthesize("Pila bay plete?", VOICE, tmp_path / "a.mp3", line=True)
    assert route.call_count == 2

    respx.post(URL).mock(return_value=httpx.Response(400, text="bad style"))
    with pytest.raises(RuntimeError, match="bad style"):
        await _svc(sleep=_no_sleep).synthesize("Asa ka?", VOICE, tmp_path / "b.mp3", line=True)


@respx.mock
async def test_exhaustion_raises_tts_exhausted(tmp_path):
    respx.post(URL).mock(return_value=httpx.Response(500))
    with pytest.raises(TTSExhausted):
        await _svc(sleep=_no_sleep).synthesize("Pila bay plete?", VOICE, tmp_path / "o.mp3", line=True)


async def _no_sleep(delay: float) -> None:
    return None


# --- the cache -----------------------------------------------------------------


@respx.mock
async def test_a_cache_hit_sends_nothing_and_each_kind_has_its_own_file(tmp_path):
    route = respx.post(URL).mock(return_value=_reply())
    svc = _svc(cache_dir=tmp_path / "c")

    await svc.synthesize("Dayon.", VOICE, tmp_path / "a.mp3", line=True)
    await svc.synthesize("Dayon.", VOICE, tmp_path / "b.mp3", line=True)
    await svc.synthesize("Dayon.", VOICE, tmp_path / "c.mp3")

    assert route.call_count == 2
    assert len(list((tmp_path / "c").iterdir())) == 2


def test_cache_digest_oracle(tmp_path):
    """A key change re-renders every cached 3.8 clip: pinned here so it is never an accident."""
    svc = _svc(cache_dir=tmp_path)
    path = svc.cache_path("line", "Pila bay plete?", VOICE, STYLE_D)
    assert (
        path.name == gemini38_tts.cache_digest(f"gemini38|{MODEL}|{VOICE}|line|s1|{STYLE_D}|Pila bay plete?") + ".mp3"
    )
    assert path.name == "5dadddd7c5c9358f.mp3"
    assert gemini38_tts.STYLE_VERSION == 1


# --- the repeat guard and the word pause, on 3.8 takes --------------------------


@respx.mock
async def test_a_line_that_speaks_too_long_is_drawn_again(tmp_path):
    route = respx.post(URL).mock(side_effect=[_reply(b"long"), _reply(b"ok")])
    svc = _svc(speech_seconds=lambda audio: 99.0 if audio == b"MP3:long" else 0.5)

    await svc.synthesize("Dayon.", VOICE, tmp_path / "o.mp3", line=True)

    assert route.call_count == 2
    assert (tmp_path / "o.mp3").read_bytes() == b"MP3:ok"


@respx.mock
async def test_a_stress_word_that_pauses_inside_is_drawn_again(tmp_path):
    route = respx.post(URL).mock(side_effect=[_reply(b"twice"), _reply(b"once")])
    svc = _svc(longest_pause=lambda audio: 0.9 if audio == b"MP3:twice" else 0.1)

    await svc.synthesize("sila", VOICE, tmp_path / "o.mp3", phonemes={"sila": "si.ˈla"}, stress_spelling="si-LA")

    assert route.call_count == 2
    assert (tmp_path / "o.mp3").read_bytes() == b"MP3:once"


# --- the stress check is report-only on 3.8 (§ 3) --------------------------------


class _Checker:
    """Passes every consonant; fails the stress of every take, logs the call."""

    passes = staticmethod(lambda margin: True)

    def __init__(self) -> None:
        self.listened: list[tuple[str, str | None]] = []

    def margin(self, audio: bytes, text: str) -> float | None:
        return 10.0

    def hears_stress_on(self, voice: str) -> bool:
        return True

    def listen(self, audio: bytes, word: str, stress_spelling: str | None = None) -> list:
        from app.audio.take_check import Check

        self.listened.append((word, stress_spelling))
        return [Check("stress", False, -3.0, "stress heard on 'si'")] if stress_spelling else []

    def doubled(self, audio: bytes, text: str) -> list:
        return []

    def hushed(self, audio: bytes, text: str) -> list:
        return []

    def added(self, audio: bytes, text: str, spare: int = 0) -> list:
        return []

    def contracted(self, audio: bytes, text: str) -> list:
        return []

    def doubled_vowel(self, audio: bytes, text: str) -> list:
        return []

    def other_word(self, audio: bytes, text: str) -> list:
        return []


@respx.mock
async def test_the_stress_check_logs_but_never_redraws_on_3_8(tmp_path, caplog):
    route = respx.post(URL).mock(return_value=_reply())
    checker = _Checker()

    with caplog.at_level(logging.WARNING):
        await _svc(take_checker=lambda locale: checker).synthesize(
            "sila", VOICE, tmp_path / "o.mp3", phonemes={"sila": "si.ˈla"}, stress_spelling="si-LA"
        )

    assert route.call_count == 1
    assert ("sila", None) in checker.listened
    assert ("sila", "si-LA") in checker.listened
    assert "STRESS_REPORT 'sila'" in caplog.text
    assert "TAKE_CHECK_REROLL" not in caplog.text


# --- dispatch from the 2.5 adapter, by the lesson's pin --------------------------


@respx.mock
async def test_a_lesson_pinned_to_3_8_renders_through_the_3_8_adapter(tmp_path):
    route38 = respx.post(URL).mock(return_value=_reply())
    route25 = respx.post("https://texttospeech.googleapis.com/v1/text:synthesize").mock(
        return_value=httpx.Response(200, json={"audioContent": base64.b64encode(b"ID3").decode()})
    )
    svc = GeminiTTSService(min_delay=0, token_provider=_fake_token, model="gemini-2.5-flash-tts", v38=_svc())

    with pinned_model(MODEL, "Wolff 3 lesson"):
        await svc.synthesize("Dayon.", VOICE, tmp_path / "a.mp3", line=True)
    await svc.synthesize("Dayon.", VOICE, tmp_path / "b.mp3")

    assert route38.call_count == 1
    assert route25.call_count == 1


async def test_a_lesson_pinned_to_3_8_with_no_3_8_adapter_is_refused(tmp_path):
    svc = GeminiTTSService(min_delay=0, token_provider=_fake_token, model="gemini-2.5-flash-tts")
    with pinned_model(MODEL, "Wolff 3 lesson"), pytest.raises(RuntimeError, match="no 3.8 adapter"):
        await svc.synthesize("Dayon.", VOICE, tmp_path / "a.mp3", line=True)


# --- the factory, the project, and the ffmpeg steps --------------------------------


def test_the_factory_builds_the_3_8_adapter_behind_the_2_5_one_with_one_checker_lookup(tmp_path):
    from app.audio.tts_factory import get_tts_service

    router = get_tts_service(cache_dir=tmp_path)
    gemini = router._gemini
    assert isinstance(gemini._v38, Gemini38TTSService)
    assert gemini._v38._take_checker is gemini._take_checker
    assert gemini._v38._cache_dir == tmp_path


def test_the_project_is_the_setting_else_the_service_accounts(monkeypatch):
    from app.audio import gemini_tts
    from app.config import settings

    monkeypatch.setattr(settings, "gemini_vertex_project", "from-settings")
    assert gemini38_tts._default_project() == "from-settings"

    monkeypatch.setattr(settings, "gemini_vertex_project", "")
    monkeypatch.setattr(gemini_tts, "_CREDENTIALS", type("Key", (), {"project_id": "from-key"})())
    assert gemini38_tts._default_project() == "from-key"

    monkeypatch.setattr(gemini_tts, "_CREDENTIALS", type("Key", (), {"project_id": None})())
    with pytest.raises(RuntimeError, match="GEMINI_VERTEX_PROJECT"):
        gemini38_tts._default_project()


@respx.mock
async def test_with_no_project_injected_the_default_is_asked(tmp_path, monkeypatch):
    from app.config import settings

    monkeypatch.setattr(settings, "gemini_vertex_project", "from-settings")
    route = respx.post(URL.replace(PROJECT, "from-settings")).mock(return_value=_reply())

    await _svc(project=None).synthesize("Dayon.", VOICE, tmp_path / "o.mp3", line=True)

    assert route.called


def _wav(seconds: float = 0.5) -> bytes:
    import io
    import math
    import struct
    import wave

    rate = 24000
    samples = [int(12000 * math.sin(2 * math.pi * 440 * i / rate)) for i in range(int(seconds * rate))]
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(struct.pack(f"<{len(samples)}h", *samples))
    return out.getvalue()


def _duration(mp3: bytes) -> float:
    from app.audio.speech_length import speech_seconds

    return speech_seconds(mp3)


@pytest.mark.ffmpeg
def test_the_reply_wav_is_encoded_to_mp3():
    mp3 = gemini38_tts.wav_to_mp3(_wav(1.0))
    assert _duration(mp3) == pytest.approx(1.0, abs=0.1)


@pytest.mark.ffmpeg
def test_an_ffmpeg_failure_is_loud():
    with pytest.raises(RuntimeError, match="encode"):
        gemini38_tts.wav_to_mp3(b"not audio")


# --- give-ups and the kinds not served yet ------------------------------------------


@respx.mock
async def test_a_line_too_long_on_every_take_caches_nothing(tmp_path):
    respx.post(URL).mock(return_value=_reply())
    svc = _svc(cache_dir=tmp_path / "c", speech_seconds=lambda audio: 99.0)

    with pytest.raises(gemini38_tts.UnusableLineError, match="too long on every take"):
        await svc.synthesize("Dayon.", VOICE, tmp_path / "o.mp3", line=True)

    assert not (tmp_path / "c").exists()


@respx.mock
async def test_a_stress_word_that_pauses_on_every_take_keeps_the_shortest(tmp_path, caplog):
    respx.post(URL).mock(side_effect=[_reply(b"a"), _reply(b"b"), _reply(b"c")])
    pauses = {b"MP3:a": 0.9, b"MP3:b": 0.6, b"MP3:c": 0.8}

    with caplog.at_level(logging.WARNING):
        await _svc(longest_pause=pauses.__getitem__).synthesize(
            "sila", VOICE, tmp_path / "o.mp3", stress_spelling="si-LA"
        )

    assert (tmp_path / "o.mp3").read_bytes() == b"MP3:b"
    assert "WORD_TAKE_GAVE_UP 'sila'" in caplog.text


# --- a slow line: its words said alone and joined (design § 2.2) ---------------


def _texts(route) -> list[str]:
    return [json.loads(c.request.content)["contents"][0]["parts"][0]["text"] for c in route.calls]


def _styles(route) -> list[str]:
    return [json.loads(c.request.content)["contents"][0]["parts"][0]["speechMetadata"]["style"] for c in route.calls]


def _joiner(log: list[list[bytes]]):
    def join(takes: list[bytes]) -> bytes:
        log.append(list(takes))
        return b"JOINED:" + b"|".join(takes)

    return join


@respx.mock
async def test_an_enunciated_line_is_each_word_said_alone_through_the_marks_then_joined(tmp_path):
    route = respx.post(URL).mock(side_effect=[_reply(b"w1"), _reply(b"w2"), _reply(b"w3")])
    joined: list[list[bytes]] = []

    await _svc(join=_joiner(joined)).synthesize(
        "¿asa ka, Liza?",
        VOICE,
        tmp_path / "o.mp3",
        phonemes={"asa": "ˈa.sa", "ka": "ka", "liza": "li.ˈsa"},
        enunciation=(("¿asa",), ("ka,",), ("Liza?",)),
    )

    # No punctuation rides with a lone word; each goes through the marks.
    assert _texts(route) == ["ása", "ka", "Lizá"]
    assert _styles(route) == [STYLE_PIECE] * 3
    assert joined == [[b"MP3:w1", b"MP3:w2", b"MP3:w3"]]
    assert (tmp_path / "o.mp3").read_bytes() == b"JOINED:MP3:w1|MP3:w2|MP3:w3"


@respx.mock
async def test_a_slow_lines_words_are_cached_one_by_one_and_shared_with_a_drill_piece(tmp_path):
    route = respx.post(URL).mock(return_value=_reply())
    svc = _svc(cache_dir=tmp_path / "c", join=_joiner([]))
    reading = {"asa": "ˈa.sa", "ka": "ka", "moadto": "mo.ˈad.to"}

    await svc.synthesize("asa", VOICE, tmp_path / "drill.mp3", phonemes=reading)
    await svc.synthesize("asa ka?", VOICE, tmp_path / "a.mp3", phonemes=reading, enunciation=(("asa",), ("ka?",)))
    await svc.synthesize(
        "asa ka moadto?", VOICE, tmp_path / "b.mp3", phonemes=reading, enunciation=(("asa",), ("ka",), ("moadto?",))
    )

    # asa once (the drill piece's take), ka once, moadto once.
    assert _texts(route) == ["ása", "ka", "moádto"]


@respx.mock
async def test_a_word_said_twice_in_a_slow_line_is_drawn_once(tmp_path):
    route = respx.post(URL).mock(return_value=_reply())
    joined: list[list[bytes]] = []

    await _svc(join=_joiner(joined)).synthesize(
        "ka ug ka.", VOICE, tmp_path / "o.mp3", phonemes={"ka": "ka"}, enunciation=(("ka",), ("ug",), ("ka.",))
    )

    assert _texts(route) == ["ka", "ug"]
    assert len(joined[0]) == 3


@respx.mock
async def test_each_word_of_a_slow_line_is_heard_by_the_take_check_as_one_word(tmp_path):
    route = respx.post(URL).mock(return_value=_reply())
    checker = _Checker()

    await _svc(take_checker=lambda locale: checker, join=_joiner([])).synthesize(
        "asa ka?", VOICE, tmp_path / "o.mp3", phonemes={"asa": "ˈa.sa", "ka": "ka"}, enunciation=(("asa",), ("ka?",))
    )

    assert route.call_count == 2
    assert checker.listened == [("asa", None), ("ka", None)]


def test_the_default_joiner_is_the_ladder_cutters():
    from app.audio.ladder_cut import join_words

    assert _svc()._join is join_words


@respx.mock
async def test_with_no_marks_for_the_language_the_words_go_as_written(tmp_path):
    route = respx.post(URL).mock(return_value=_reply())

    await _svc(marks=lambda locale: None).synthesize("dayon", VOICE, tmp_path / "o.mp3", phonemes={"dayon": "da.ˈjon"})

    assert _body(route)["contents"][0]["parts"][0]["text"] == "dayon"


@respx.mock
async def test_the_stress_report_is_silent_when_the_take_passes_or_the_voice_is_not_measured(tmp_path, caplog):
    respx.post(URL).mock(return_value=_reply())

    class Quiet(_Checker):
        def __init__(self, measured: bool) -> None:
            super().__init__()
            self.measured = measured

        def hears_stress_on(self, voice: str) -> bool:
            return self.measured

        def listen(self, audio, word, stress_spelling=None):
            self.listened.append((word, stress_spelling))
            return []

    unmeasured, passing = Quiet(False), Quiet(True)
    with caplog.at_level(logging.WARNING):
        await _svc(take_checker=lambda locale: unmeasured).synthesize(
            "sila", VOICE, tmp_path / "a.mp3", stress_spelling="si-LA"
        )
        await _svc(take_checker=lambda locale: passing).synthesize(
            "sila", VOICE, tmp_path / "b.mp3", stress_spelling="si-LA"
        )

    assert ("sila", "si-LA") not in unmeasured.listened
    assert ("sila", "si-LA") in passing.listened
    assert "STRESS_REPORT" not in caplog.text


@respx.mock
async def test_a_word_with_no_reading_in_a_fragment_goes_as_written_beside_its_marked_neighbour(tmp_path):
    route = respx.post(URL).mock(return_value=_reply())

    await _svc().synthesize("si Huwan,", VOICE, tmp_path / "o.mp3", phonemes={"huwan": "ˈhu.wan"})

    assert _body(route)["contents"][0]["parts"][0]["text"] == "si Húwan,"


# Kept takes of live Wolff 3-4 lines (text, seconds it speaks for), tunatale-tegj.6: the five slowest
# for their length of the 849 live ones, and a long one at the usual pace. The added-letters check
# heard no extra letter in any, so each is said once.
SAID_ONCE = [
    ("Nahoog sila pag-agi nila sa taytayan.", 4.18),
    ("Nia say usas ubos.", 2.27),
    ("Dili ko moadtos Carbon.", 2.69),
    ("Suki ni Pedro si Noy Antoy.", 2.95),
    ("Dunay amigo si Huwan.", 2.37),
    ("Nia mi kay nangita man gud ni si Mis Wilby ug kwarto.", 3.76),
]


@pytest.mark.parametrize(("text", "seconds"), SAID_ONCE)
def test_the_repeat_guard_passes_a_line_said_once_slowly(text, seconds):
    assert seconds <= gemini38_tts.line_limit_seconds(text)


@pytest.mark.parametrize(("text", "seconds"), SAID_ONCE)
def test_the_repeat_guard_catches_the_same_line_said_twice(text, seconds):
    assert 2 * seconds > gemini38_tts.line_limit_seconds(text)


def test_the_repeat_guard_catches_a_long_line_said_twice_at_a_brisk_pace():
    """Said once in 0.9 of the usual time, twice is 1.8 times it: 2.5's factor over 3.8's pace let that pass."""
    text = "Nia mi kay nangita man gud ni si Mis Wilby ug kwarto."
    once = 0.9 * len(text) / gemini38_tts.CHARS_PER_SECOND

    assert 2 * once > gemini38_tts.line_limit_seconds(text)


@respx.mock
async def test_a_line_said_twice_is_drawn_again(tmp_path):
    text = "Pila bay plete?"
    limit = gemini38_tts.line_limit_seconds(text)
    assert limit == pytest.approx(1.55 * (0.31 + 0.0648 * 15))
    route = respx.post(URL).mock(side_effect=[_reply(b"twice"), _reply(b"once")])
    spoke = {b"MP3:twice": limit + 0.1, b"MP3:once": limit - 0.1}

    await _svc(speech_seconds=spoke.__getitem__).synthesize(text, VOICE, tmp_path / "o.mp3", line=True)

    assert route.call_count == 2
    assert (tmp_path / "o.mp3").read_bytes() == b"MP3:once"


def test_the_teacher_styles_pace():
    """0.0726 s/char (round 6b); the live lines' median is 0.0760 (tunatale-tegj.6), inside its 10 %."""
    assert pytest.approx(13.77, abs=0.01) == gemini38_tts.CHARS_PER_SECOND


# --- a build-up ladder: one request, cut at its pauses (design § 2.2) -----------

STYLE_MIN = "Read this Cebuano text aloud."
LADDER = (("mat", (("mat", "ˈmat"),)), ("la", (("la", "la"),)), ("lamat", (("lamat", "la.ˈmat"),)), ("Salamat.", None))


def _cutter(log: list[int], counts: list[bool] | None = None):
    """Cuts a take into its pieces, or answers a wrong count while *counts* says so."""
    counts = list(counts or [])

    def cut(audio: bytes, pieces: int) -> list[bytes] | None:
        log.append(pieces)
        if counts and not counts.pop(0):
            return None
        return [audio + f"#{i}".encode() for i in range(pieces)]

    return cut


async def _ladder(svc, tmp_path, ladder=LADDER, voice=VOICE) -> list[bytes]:
    import asyncio

    paths = [tmp_path / f"p{i}.mp3" for i in range(len(ladder))]
    await asyncio.gather(
        *(
            svc.synthesize(text, voice, path, phonemes=dict(r) if r else None, ladder=ladder, ladder_index=i)
            for i, ((text, r), path) in enumerate(zip(ladder, paths, strict=True))
        )
    )
    return [p.read_bytes() for p in paths]


@respx.mock
async def test_a_ladder_is_one_request_its_steps_through_the_marks_then_the_phrase_as_written(tmp_path):
    route = respx.post(URL).mock(return_value=_reply(b"L"))
    cuts: list[int] = []

    got = await _ladder(_svc(cut=_cutter(cuts)), tmp_path)

    assert route.call_count == 1
    assert _body(route) == _expected("mát <long pause> la <long pause> lamát <long pause> Salamat.", STYLE_MIN)
    assert cuts == [4]
    assert got == [b"MP3:L#0", b"MP3:L#1", b"MP3:L#2", b"MP3:L#3"]


@respx.mock
async def test_a_ladder_cut_into_the_wrong_count_is_drawn_again(tmp_path):
    route = respx.post(URL).mock(side_effect=[_reply(b"bad"), _reply(b"good")])

    got = await _ladder(_svc(cut=_cutter([], [False, True])), tmp_path)

    assert route.call_count == 2
    assert got[0] == b"MP3:good#0"


@respx.mock
async def test_a_ladder_wrong_on_every_draw_falls_back_to_single_steps(tmp_path, caplog):
    route = respx.post(URL).mock(return_value=_reply())

    with caplog.at_level(logging.WARNING):
        await _ladder(_svc(cut=_cutter([], [False] * 4)), tmp_path)

    texts = _texts(route)
    assert texts[:4] == ["mát <long pause> la <long pause> lamát <long pause> Salamat."] * 4
    # Then each piece alone: the steps as pieces, the phrase as a step of its own.
    assert sorted(texts[4:]) == sorted(["mát", "la", "lamát", "Salamat"])
    assert "LADDER_FELL_BACK" in caplog.text


class _LadderChecker(_Checker):
    """Flags an added word on piece *bad* of the first take; logs what it was asked."""

    def __init__(self, bad: bytes) -> None:
        super().__init__()
        self.bad = bad
        self.asked_added: list[str] = []
        self.asked_contracted: list[str] = []

    def added(self, audio: bytes, text: str, spare: int = 0) -> list:
        from app.audio.take_check import Check

        self.asked_added.append(text)
        return [Check("added", False, -1.0, "an added word")] if audio == self.bad else []

    def contracted(self, audio: bytes, text: str) -> list:
        self.asked_contracted.append(text)
        return []

    def doubled_vowel(self, audio: bytes, text: str) -> list:
        return []


@respx.mock
async def test_a_ladder_with_a_flagged_piece_is_drawn_again_and_contractions_are_heard_on_the_last(tmp_path):
    route = respx.post(URL).mock(side_effect=[_reply(b"one"), _reply(b"two")])
    checker = _LadderChecker(bad=b"MP3:one#2")

    got = await _ladder(_svc(cut=_cutter([]), take_checker=lambda locale: checker), tmp_path)

    assert route.call_count == 2
    assert got[3] == b"MP3:two#3"
    assert checker.asked_added[:4] == ["mat", "la", "lamat", "Salamat."]
    assert checker.asked_contracted == ["Salamat.", "Salamat."]


@respx.mock
async def test_a_ladder_flagged_on_every_take_keeps_the_least_flagged(tmp_path, caplog):
    from app.audio.take_check import Check

    route = respx.post(URL).mock(side_effect=[_reply(b"a"), _reply(b"b"), _reply(b"c"), _reply(b"d")])

    class _Flags(_Checker):
        def added(self, audio: bytes, text: str, spare: int = 0) -> list:
            # take b flags one piece, every other take two.
            take = audio[4:5]
            bad = {b"b": {b"0"}}.get(take, {b"0", b"1"})
            return [Check("added", False, -1.0, "added")] if audio[-1:] in bad else []

    with caplog.at_level(logging.WARNING):
        got = await _ladder(_svc(cut=_cutter([]), take_checker=lambda locale: _Flags()), tmp_path)

    assert route.call_count == 4
    assert got[0] == b"MP3:b#0"
    assert "LADDER_GAVE_UP" in caplog.text


class _WordChecker(_Checker):
    """Says the word as another on pieces 0 and 3 of every take not in *right*; adds a word on every piece of those."""

    def __init__(self, right: set[bytes]) -> None:
        super().__init__()
        self.right = right
        self.asked: list[str] = []

    def added(self, audio: bytes, text: str, spare: int = 0) -> list:
        from app.audio.take_check import Check

        return [Check("added", False, -1.0, "added")] if audio[4:5] in self.right else []

    def other_word(self, audio: bytes, text: str) -> list:
        from app.audio.take_check import Check

        self.asked.append(text)
        wrong = audio[4:5] not in self.right and audio[-1:] in {b"0", b"3"}
        return [Check("word", not wrong, -12.0, "'kiri' said as 'kini'")]


@respx.mock
async def test_every_piece_of_a_ladder_is_heard_for_another_word_and_the_take_without_one_is_kept(tmp_path, caplog):
    """Take c flags all four pieces for a small fault; the others flag two for another word. c is kept."""
    respx.post(URL).mock(side_effect=[_reply(b"a"), _reply(b"b"), _reply(b"c"), _reply(b"d")])
    checker = _WordChecker(right={b"c"})

    got = await _ladder(_svc(cut=_cutter([]), take_checker=lambda locale: checker), tmp_path)

    assert checker.asked[:4] == ["mat", "la", "lamat", "Salamat."]
    assert got[0] == b"MP3:c#0"
    assert "TAKE_CHECK_GAVE_UP" not in caplog.text


@respx.mock
async def test_a_ladder_that_gives_up_on_another_word_says_so_for_each_piece(tmp_path, caplog):
    """In the line the gave-up bead counts: LADDER_GAVE_UP alone reaches no one."""
    respx.post(URL).mock(return_value=_reply(b"a"))

    await _ladder(_svc(cut=_cutter([]), take_checker=lambda locale: _WordChecker(right=set())), tmp_path)

    gave_up = [r.getMessage() for r in caplog.records if r.getMessage().startswith("TAKE_CHECK_GAVE_UP")]
    assert [line.split(":", 1)[0] for line in gave_up] == [
        "TAKE_CHECK_GAVE_UP 'mat' (build-up piece)",
        "TAKE_CHECK_GAVE_UP 'Salamat.' (build-up piece)",
    ]
    assert all(
        "kept the take that failed least: word ('kiri' said as 'kini', -12.0) — cached as it is" in line
        for line in gave_up
    )


@respx.mock
async def test_a_ladders_pieces_are_cached_and_a_new_service_sends_nothing(tmp_path):
    route = respx.post(URL).mock(return_value=_reply(b"L"))
    await _ladder(_svc(cache_dir=tmp_path / "c", cut=_cutter([])), tmp_path)

    again = await _ladder(_svc(cache_dir=tmp_path / "c", cut=_cutter([])), tmp_path)

    assert route.call_count == 1
    assert again == [b"MP3:L#0", b"MP3:L#1", b"MP3:L#2", b"MP3:L#3"]


def test_the_default_cutter_is_the_ladder_cutters():
    from app.audio.ladder_cut import cut_ladder

    assert _svc()._cut is cut_ladder


@respx.mock
async def test_the_2_5_adapter_hands_a_ladder_to_the_3_8_one(tmp_path):
    route = respx.post(URL).mock(return_value=_reply(b"L"))
    svc = GeminiTTSService(
        min_delay=0, token_provider=_fake_token, model="gemini-2.5-flash-tts", v38=_svc(cut=_cutter([]))
    )

    with pinned_model(MODEL, "a 3.8 lesson"):
        await svc.synthesize("la", VOICE, tmp_path / "o.mp3", ladder=LADDER, ladder_index=1)

    assert route.call_count == 1
    assert (tmp_path / "o.mp3").read_bytes() == b"MP3:L#1"


async def test_a_ladder_on_a_2_5_lesson_is_refused(tmp_path):
    svc = GeminiTTSService(min_delay=0, token_provider=_fake_token, model="gemini-2.5-flash-tts", v38=_svc())

    with pytest.raises(ValueError, match="ladder"):
        await svc.synthesize("la", VOICE, tmp_path / "o.mp3", ladder=LADDER, ladder_index=1)


@respx.mock
async def test_a_ladder_that_fails_is_loud_and_a_later_ask_draws_it_afresh(tmp_path):
    route = respx.post(URL).mock(side_effect=[httpx.Response(400, json={"error": {"message": "bad"}}), _reply(b"L")])
    svc = _svc(cut=_cutter([]))

    with pytest.raises(Exception):  # noqa: B017 - the 400's own error, whatever its class
        await svc.synthesize("la", VOICE, tmp_path / "a.mp3", ladder=LADDER, ladder_index=1)
    await svc.synthesize("la", VOICE, tmp_path / "b.mp3", ladder=LADDER, ladder_index=1)

    assert route.call_count == 2
    assert (tmp_path / "b.mp3").read_bytes() == b"MP3:L#1"


# --- planned(): the files a request writes, named without sending ----------------

_KINDS = {
    "line": dict(text="Pila bay plete?", kw=dict(line=True)),
    "stress": dict(text="sila", kw=dict(phonemes={"sila": "si.ˈla"}, stress_spelling="si-LA")),
    "piece": dict(text="dayon.", kw=dict(phonemes={"dayon": "da.ˈjon"})),
    "slow line": dict(
        text="ka ug ka.", kw=dict(phonemes={"ka": "ka", "ug": "ug"}, enunciation=(("ka",), ("ug",), ("ka.",)))
    ),
    "ladder": dict(text="la", kw=dict(ladder=LADDER, ladder_index=1)),
}


@pytest.mark.parametrize("kind", sorted(_KINDS))
@respx.mock
async def test_planned_names_exactly_the_files_synthesize_writes(tmp_path, kind):
    route = respx.post(URL).mock(return_value=_reply())
    svc = _svc(cache_dir=tmp_path / "c", cut=_cutter([]), join=_joiner([]))
    case = _KINDS[kind]
    kw = {k: v for k, v in case["kw"].items() if k != "ladder_index"}

    planned = svc.planned(case["text"], VOICE, **kw)
    await svc.synthesize(case["text"], VOICE, tmp_path / "o.mp3", **case["kw"])

    assert {f for p in planned for f in p.files} == set((tmp_path / "c").iterdir())
    assert len(planned) == route.call_count
    assert [p.sent for p in planned] == _texts(route)


def test_planned_says_what_each_request_speaks_and_sends():
    svc = _svc(cache_dir=Path("/nowhere"))

    (ladder,) = svc.planned("la", VOICE, ladder=LADDER)
    assert (ladder.spoken, ladder.style, ladder.pieces, len(ladder.files)) == (
        "mat la lamat Salamat.",
        STYLE_MIN,
        4,
        4,
    )
    (piece,) = svc.planned("dayon.", VOICE, phonemes={"dayon": "da.ˈjon"})
    assert (piece.spoken, piece.sent, piece.style) == ("dayon", "dayón", STYLE_PIECE)


# --- one draw per cache key, for the life of the server (review F2, F3, N1, N2) ---


@respx.mock
async def test_an_evicted_ladder_is_drawn_again_by_the_same_service(tmp_path):
    """The re-roll loop (design § 9.4) on the long-lived server: evict the pieces, render, a fresh take."""
    route = respx.post(URL).mock(side_effect=[_reply(b"L1"), _reply(b"L2")])
    cache = tmp_path / "c"
    svc = _svc(cache_dir=cache, cut=_cutter([]))
    await _ladder(svc, tmp_path)
    for f in sorted(cache.iterdir()):  # what reroll_tts_clip --apply does
        f.rename(tmp_path / ("evicted-" + f.name))

    again = await _ladder(svc, tmp_path)

    assert route.call_count == 2
    assert again[0] == b"MP3:L2#0"
    assert len(list(cache.iterdir())) == len(LADDER)


@respx.mock
async def test_with_no_cache_two_voices_each_draw_their_own_ladder(tmp_path):
    route = respx.post(URL).mock(side_effect=[_reply(b"KORE"), _reply(b"CHARON")])
    svc = _svc(cut=_cutter([]))

    await _ladder(svc, tmp_path / "k", voice=VOICE)
    charon = await _ladder(svc, tmp_path / "c", voice="ceb-PH-CharonGemini")

    assert route.call_count == 2
    assert charon[0] == b"MP3:CHARON#0"


@respx.mock
async def test_slow_lines_rendered_at_once_draw_a_shared_word_once(tmp_path):
    import asyncio
    import collections

    route = respx.post(URL).mock(return_value=_reply(b"W"))
    svc = _svc(cache_dir=tmp_path / "c", join=_joiner([]))
    ph = {"ania": "ʔa.ˈni.ja", "sa": "sa", "sebu": "ˈse.bu", "tua": "ˈtu.a", "baay": "ba.ˈʔaj"}

    await asyncio.gather(
        svc.synthesize(
            "Ania sa Sebu.", VOICE, tmp_path / "a.mp3", phonemes=ph, enunciation=(("Ania",), ("sa",), ("Sebu.",))
        ),
        svc.synthesize(
            "Tua sa baay.", VOICE, tmp_path / "b.mp3", phonemes=ph, enunciation=(("Tua",), ("sa",), ("baay.",))
        ),
    )

    assert collections.Counter(_texts(route))["sa"] == 1
    assert route.call_count == 5


@respx.mock
async def test_a_failed_draw_is_loud_to_every_waiter_and_a_later_ask_draws_afresh(tmp_path):
    import asyncio

    route = respx.post(URL).mock(side_effect=[httpx.Response(400, json={"error": {"message": "bad"}}), _reply(b"OK")])
    svc = _svc(cache_dir=tmp_path / "c")

    results = await asyncio.gather(
        svc.synthesize("dayon", VOICE, tmp_path / "a.mp3"),
        svc.synthesize("dayon", VOICE, tmp_path / "b.mp3"),
        return_exceptions=True,
    )
    assert all(isinstance(r, Exception) for r in results)
    await svc.synthesize("dayon", VOICE, tmp_path / "c.mp3")

    assert route.call_count == 2
    assert (tmp_path / "c.mp3").read_bytes() == b"MP3:OK"


# --- the contraction check hears lines only (owner, F5, 2026-12-14: design § 2.2) ---


@respx.mock
async def test_the_contraction_check_hears_lines_and_never_a_lone_word(tmp_path):
    respx.post(URL).mock(return_value=_reply(b"W"))
    asked: list[str] = []

    class _Log(_Checker):
        def contracted(self, audio, text):
            asked.append(text)
            return []

    log = _Log()
    svc = _svc(cache_dir=tmp_path / "c", join=_joiner([]), take_checker=lambda locale: log)

    await svc.synthesize("Naa ba si Huwan?", VOICE, tmp_path / "line.mp3", line=True)
    await svc.synthesize("Nia si Huwan dinhi.", VOICE, tmp_path / "drill.mp3")
    await svc.synthesize("naa", VOICE, tmp_path / "piece.mp3")
    await svc.synthesize("sila", VOICE, tmp_path / "s.mp3", phonemes={"sila": "si.ˈla"}, stress_spelling="si-LA")
    await svc.synthesize(
        "Pila bay plete?", VOICE, tmp_path / "slow.mp3", enunciation=(("Pi", "la"), ("bay",), ("ple", "te?"))
    )

    assert asked == ["Naa ba si Huwan?", "Nia si Huwan dinhi."]


# --- the language's last word on the text sent (tunatale-tegj.18) -------------------------------------


def _split(text: str) -> str:
    """A stand-in for the language's spelling: a doubled a split by a hyphen."""
    return text.replace("aa", "a-a").replace("Aa", "A-a")


@respx.mock
async def test_a_line_is_sent_in_the_languages_spelling(tmp_path):
    route = respx.post(URL).mock(return_value=_reply())

    await _svc(spell=lambda locale: _split).synthesize("Aa, mangutana ta.", VOICE, tmp_path / "o.mp3", line=True)

    assert _body(route) == _expected("A-a, mangutana ta.", STYLE_D)


@respx.mock
async def test_a_piece_is_spelled_after_its_marks(tmp_path):
    """After, not before: the reading is keyed by the word as written, so a word split first would find
    none and lose its stress mark ("ma-ayo")."""
    route = respx.post(URL).mock(return_value=_reply())

    await _svc(spell=lambda locale: _split).synthesize(
        "maayo", VOICE, tmp_path / "o.mp3", phonemes={"maayo": "ma.a.ˈjo"}
    )

    assert _texts(route) == ["ma-ayó"]


@respx.mock
async def test_a_stress_word_a_slow_lines_words_and_a_ladder_are_spelled_too(tmp_path):
    route = respx.post(URL).mock(return_value=_reply())
    svc = _svc(spell=lambda locale: _split, join=_joiner([]), cut=_cutter([]))

    await svc.synthesize("baa", VOICE, tmp_path / "s.mp3", stress_spelling="ba-A")
    await svc.synthesize("maayo baa", VOICE, tmp_path / "e.mp3", enunciation=(("maayo",), ("baa",)))
    await svc.synthesize(
        "Maayo.", VOICE, tmp_path / "l.mp3", ladder=(("maayo", None), ("Maayo.", None)), ladder_index=1
    )

    # The stress word, the slow line's two words (a piece is its own request), the ladder's one.
    assert _texts(route) == ["ba-a", "ma-ayo", "ba-a", "ma-ayo <long pause> Ma-ayo."]


@respx.mock
async def test_with_no_spelling_for_the_language_the_text_goes_as_written(tmp_path):
    route = respx.post(URL).mock(return_value=_reply())

    await _svc(spell=lambda locale: None).synthesize("Aa, mangutana ta.", VOICE, tmp_path / "o.mp3", line=True)

    assert _texts(route) == ["Aa, mangutana ta."]


def test_planned_reports_the_spelled_text_so_the_reroll_script_finds_the_file(tmp_path):
    svc = _svc(cache_dir=tmp_path, spell=lambda locale: _split)

    (request,) = svc.planned("Aa, mangutana ta.", VOICE, line=True)

    assert request.sent == "A-a, mangutana ta."
    assert request.spoken == "Aa, mangutana ta."
    assert request.path == svc.cache_path("line", "A-a, mangutana ta.", VOICE, STYLE_D)


def test_the_default_spelling_is_the_languages_and_leaves_an_unsplit_line_on_its_live_take(tmp_path):
    """The live cache's own digests (2026-12-14, Wolff 3 day 17): a line with no doubled vowel keeps the file
    its take is cached under, so the change re-draws only the lines it respells."""
    from app.languages import get_tts_spelling_for_tts_locale

    svc = Gemini38TTSService(cache_dir=tmp_path, model=MODEL)
    assert svc._spell_for is get_tts_spelling_for_tts_locale

    (kept,) = svc.planned("Mangadto ta ron?", VOICE, line=True)
    (moved,) = svc.planned("Aa, mangutana ta.", "ceb-PH-DespinaGemini", line=True)
    assert kept.path.stem == "1351207d87ec87cf"
    assert moved.sent == "A-a, mangutana ta."
    assert moved.path.stem != "f6d73dde0ab8ed08"
