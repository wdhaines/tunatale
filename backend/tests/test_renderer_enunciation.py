"""The renderer's hand-off of an Enunciated line to the TTS (tunatale-tyfk).

The Enunciated sections used to send `Dober ... dan` as text and hope. They now
send the natural line and say, separately, where its words are; each provider
pauses there in its own way. Decided by the user's ear on 2026-10-06, and the
end-to-end tests below finish at the REAL adapters, on the requests they heard:

* Azure (Tagalog, Norwegian): plain text, a ``<break>`` after every word and a
  short one inside a split word.
* Gemini (Cebuano): the natural line, with the pause asked for in the prompt
  beside the line's IPA.

The seam worth pinning is the one between "which words" (renderer, registry) and
"how to pause" (adapter). Each half was tested alone first and would pass alone
with the other broken — a renderer that never passed the cut, or passed it with
the old `` ... `` still in the text, sends a valid request that is simply the
wrong one.
"""

from __future__ import annotations

import asyncio
import json
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
import respx

from app.audio.azure_tts import AzureTTSService
from app.audio.gemini_tts import GeminiTTSService
from app.audio.model_pin import pinned_model
from app.audio.pause_calculator import NaturalPauseCalculator
from app.audio.preprocessing.base import TextPreprocessor
from app.audio.renderer import LessonRenderer, build_lesson_renderer
from app.config import settings
from app.generation.section_builder import build_key_phrases_section
from app.languages import get_language, get_phoneme_planner, get_slow_word, get_tts_locale
from app.models.lesson import Phrase, Section, SectionType
from tests.test_renderer import _make_wav_bytes

_AZURE_URL = "https://eastus.tts.speech.microsoft.com/cognitiveservices/v1"
_GEMINI_URL = "https://texttospeech.googleapis.com/v1/text:synthesize"
_NARRATOR = "en-US-DavisNeural"
_ANGELO = "fil-PH-AngeloNeural"
_ISELIN = "nb-NO-IselinNeural"
_ORUS = "ceb-PH-OrusGemini"


def _not_rewritten(audio: bytes, words: int) -> bytes:
    """Stands in for the pause rewrite, which is ffmpeg as well: the take as it came."""
    return audio


def _not_measured(audio: bytes) -> float:
    """The Gemini adapter's repeat guard measures each Enunciated take with
    ffmpeg. These tests are about the REQUEST a line reaches the provider as, and
    this module runs in the CI jobs that have no ffmpeg, so the measurement is
    stood in for: zero seconds is under any limit. The guard has its own tests
    (test_gemini_tts.py) and the measurement its own (test_speech_length.py)."""
    return 0.0


_SLOW = (SectionType.SLOW_SPEED, SectionType.SLOW_TRANSLATED, SectionType.SLOW_EN_TRANSLATED)


class _NoPre(TextPreprocessor):
    def preprocess(self, text, section_type):
        return text


def _line(text: str, voice: str, code: str) -> Phrase:
    return Phrase(text=text, voice_id=voice, language_code=code, role="male-1")


def _english(text: str) -> Phrase:
    return Phrase(text=text, voice_id=_NARRATOR, language_code="en", role="narrator")


def _renderer(tts, code: str, *, slow_word=None, planner=None) -> LessonRenderer:
    return LessonRenderer(
        tts=tts,
        preprocessors={code: _NoPre()},
        pause_calculator=NaturalPauseCalculator(),
        phoneme_planners={code: planner} if planner is not None else None,
        tts_locales={code: get_tts_locale(code), "en": "en-US"},
        slow_word_fns={code: slow_word} if slow_word is not None else None,
    )


async def _calls(tmp_path, code: str, sections: list[Section], **kw) -> list[dict]:
    """Render *sections* through a recording port, sharing one memo as a lesson does."""
    calls: list[dict] = []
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
        calls.append(
            {
                "text": text,
                "voice": voice_id,
                "phonemes": phonemes,
                "locale": speak_locale,
                "enunciation": enunciation,
                "line": line,
            }
        )
        output_path.write_bytes(fake_audio)

    tts = AsyncMock()
    tts.synthesize = fake_synthesize
    renderer = _renderer(tts, code, **kw)
    memo: dict = {}
    lock = asyncio.Lock()
    for idx, section in enumerate(sections):
        await renderer._render_section(section, tmp_path, idx, code, memo, lock)
    return calls


# ---------------------------------------------------------------------------
# Which phrases are enunciated, and what the port is told.
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("section_type", _SLOW)
async def test_a_target_language_line_in_an_enunciated_section_is_cut_into_words(tmp_path, section_type):
    section = Section(section_type, [_english("Enunciated"), _line("Hei, dette er Anders.", _ISELIN, "no")])

    calls = await _calls(tmp_path, "no", [section])

    assert calls[1]["text"] == "Hei, dette er Anders."
    assert calls[1]["enunciation"] == (("Hei,",), ("dette",), ("er",), ("Anders.",))
    assert calls[1]["phonemes"] is None
    # The English beside it is not being taught: it is read as it always was.
    assert calls[0] == {
        "text": "Enunciated",
        "voice": _NARRATOR,
        "phonemes": None,
        "locale": "en-US",
        "enunciation": None,
        "line": False,
    }


@pytest.mark.parametrize(
    "section_type",
    [s for s in SectionType if s not in _SLOW],
)
async def test_no_other_section_is_enunciated(tmp_path, section_type):
    """Key phrases above all: nothing about them changes."""
    section = Section(section_type, [_line("Hei, dette er Anders.", _ISELIN, "no")])

    calls = await _calls(tmp_path, "no", [section])

    assert [c["enunciation"] for c in calls] == [None]


async def test_the_languages_own_cut_becomes_the_parts_of_a_word(tmp_path):
    section = Section(SectionType.SLOW_SPEED, [_line("Flyplassen er her.", _ISELIN, "no")])

    calls = await _calls(tmp_path, "no", [section], slow_word=get_slow_word("no"))

    assert calls[0]["enunciation"] == (("fly", "plassen"), ("er",), ("her.",))
    # The line itself is still the line as written.
    assert calls[0]["text"] == "Flyplassen er her."


async def test_a_one_word_line_is_the_natural_sections_clip(tmp_path):
    """Nothing to separate, so it is not a second request: the render-scoped
    memo serves the Enunciated section from the clip natural speed made."""
    natural = Section(
        SectionType.NATURAL_SPEED, [_line("Opo.", _ANGELO, "tl"), _line("Ako po si Mark.", _ANGELO, "tl")]
    )
    slow = Section(SectionType.SLOW_SPEED, [_line("Opo.", _ANGELO, "tl"), _line("Ako po si Mark.", _ANGELO, "tl")])

    calls = await _calls(tmp_path, "tl", [natural, slow])

    assert [(c["text"], c["enunciation"] is not None) for c in calls] == [
        ("Opo.", False),
        ("Ako po si Mark.", False),
        ("Ako po si Mark.", True),
    ]


async def test_the_same_line_in_two_enunciated_sections_is_one_request(tmp_path):
    """SLOW_TRANSLATED and SLOW_EN_TRANSLATED say the same lines; the cut is
    part of the memo key, so they still share."""
    sections = [Section(t, [_line("Ako po si Mark.", _ANGELO, "tl")]) for t in _SLOW]

    calls = await _calls(tmp_path, "tl", sections)

    assert len(calls) == 1


async def test_a_lesson_stored_in_the_old_notation_needs_only_a_re_render(tmp_path):
    """The stored text is a snapshot nobody rewrites. Its `` ... `` and its
    ``, `` are read as the cuts they were, and neither is sent as text."""
    stored = "Magandang ... gabi ... po. ... Nakikiramay ... po ... ako."
    section = Section(SectionType.SLOW_SPEED, [_line(stored, _ANGELO, "tl")])

    calls = await _calls(tmp_path, "tl", [section], slow_word=get_slow_word("tl"))

    assert calls[0]["text"] == "Magandang gabi po. Nakikiramay po ako."
    assert calls[0]["enunciation"] == (("Magandang",), ("gabi",), ("po.",), ("Nakiki", "ramay"), ("po",), ("ako.",))


async def test_tagalog_lines_carry_no_ipa_though_tagalog_has_a_planner(tmp_path):
    """Every Tagalog IPA route was heard and turned down for dialogue. The
    planner is there for the key-phrase drill and must not leak into a line."""
    section = Section(SectionType.SLOW_SPEED, [_line("Ako po si Mark.", _ANGELO, "tl")])

    calls = await _calls(tmp_path, "tl", [section], planner=get_phoneme_planner("tl"))

    assert calls[0]["phonemes"] is None
    # ...and so the line keeps its locale wrapper, which IPA would have dropped.
    assert calls[0]["locale"] == "fil-PH"


async def test_a_cebuano_line_carries_the_reading_of_every_word(tmp_path):
    section = Section(SectionType.SLOW_TRANSLATED, [_line("Liza! Maayong buntag. Kumusta ka?", _ORUS, "ceb")])

    calls = await _calls(tmp_path, "ceb", [section], planner=get_phoneme_planner("ceb"))

    assert calls[0]["text"] == "Liza! Maayong buntag. Kumusta ka?"
    assert calls[0]["enunciation"] == (("Liza!",), ("Maayong",), ("buntag.",), ("Kumusta",), ("ka?",))
    # Run together, with no mark at the syllable breaks: see the test below.
    assert calls[0]["phonemes"] == {
        "liza": "lisa",
        "maayong": "maʔajoŋ",
        "buntag": "buntaɡ",
        "kumusta": "kumusta",
        "ka": "ka",
    }


async def test_a_cebuano_line_on_3_8_carries_readings_split_at_the_syllables(tmp_path):
    """On gemini-3.8 a slow line is its words said alone, each through the
    marks, and the marks read the syllables: a run-together reading has none
    to read (tunatale-tegj.5 step 4). The pin is the lesson's, set by the render."""
    section = Section(SectionType.SLOW_SPEED, [_line("Liza! Maayong buntag.", _ORUS, "ceb")])

    with pinned_model("gemini-3.8-flash-tts", "a 3.8 lesson"):
        calls = await _calls(tmp_path, "ceb", [section], planner=get_phoneme_planner("ceb"))

    assert calls[0]["phonemes"] == {"liza": "lisa", "maayong": "ma.ʔa.joŋ", "buntag": "bun.taɡ"}
    assert calls[0]["enunciation"] == (("Liza!",), ("Maayong",), ("buntag.",))


async def test_a_cebuano_line_on_2_5_stays_run_together_under_its_pin(tmp_path):
    section = Section(SectionType.SLOW_SPEED, [_line("Liza! Maayong buntag.", _ORUS, "ceb")])

    with pinned_model("gemini-2.5-flash-tts", "a 2.5 lesson"):
        calls = await _calls(tmp_path, "ceb", [section], planner=get_phoneme_planner("ceb"))

    assert calls[0]["phonemes"] == {"liza": "lisa", "maayong": "maʔajoŋ", "buntag": "buntaɡ"}


async def test_a_cebuano_line_with_an_unreadable_word_is_still_enunciated(tmp_path):
    """No reading for one word means no reading for the line, not no pauses."""
    section = Section(SectionType.SLOW_SPEED, [_line("Naa koy 3 ka anak.", _ORUS, "ceb")])

    calls = await _calls(tmp_path, "ceb", [section], planner=get_phoneme_planner("ceb"))

    assert calls[0]["phonemes"] is None
    assert calls[0]["enunciation"] == (("Naa",), ("koy",), ("3",), ("ka",), ("anak.",))


async def test_a_natural_cebuano_line_carries_its_reading_and_is_not_enunciated(tmp_path):
    """Dialogue at natural speed is told how the line sounds, and that is all:
    a reading sent as a line, with no words to pause between.

    The two readings differ in one thing (tunatale-ve4p.24). At natural speed a
    word shows where its syllables part, as every other Cebuano reading does.
    An Enunciated line's words are run together: with the breaks its takes
    spoke 1.13 times as long (18 takes each way) and the owner heard words
    "chopped up very weirdly" and an Oo with no stop in it, on a section whose
    pace and word gaps are set after the take, by the pause rewrite.
    """
    natural = Section(SectionType.NATURAL_SPEED, [_line("Liza! Maayong buntag.", _ORUS, "ceb")])
    slow = Section(SectionType.SLOW_SPEED, [_line("Liza! Maayong buntag.", _ORUS, "ceb")])

    calls = await _calls(tmp_path, "ceb", [natural, slow], planner=get_phoneme_planner("ceb"))

    reading = {"liza": "lisa", "maayong": "ma.ʔa.joŋ", "buntag": "bun.taɡ"}
    assert (calls[0]["phonemes"], calls[0]["enunciation"], calls[0]["line"]) == (reading, None, True)
    # The Enunciated section's copy is a second request, not a reuse of this one.
    run_together = {"liza": "lisa", "maayong": "maʔajoŋ", "buntag": "buntaɡ"}
    assert (calls[1]["phonemes"], calls[1]["line"]) == (run_together, False)
    assert calls[1]["enunciation"] is not None


@pytest.mark.parametrize("code,voice,text", [("no", _ISELIN, "Hei på deg."), ("tl", _ANGELO, "Magandang gabi po.")])
async def test_a_natural_line_in_another_language_is_not_a_line_request(tmp_path, code, voice, text):
    """Only a language that asked for the reading sends one."""
    section = Section(SectionType.NATURAL_SPEED, [_line(text, voice, code)])

    calls = await _calls(tmp_path, code, [section], planner=get_phoneme_planner(code))

    assert (calls[0]["phonemes"], calls[0]["line"]) == (None, False)


@pytest.mark.parametrize("code", ["no", "tl", "ceb", "sl"])
def test_the_one_renderer_factory_wires_each_languages_cut(code):
    """A hand-built renderer drops whatever keyword it forgets, silently, and
    here that would be Norwegian compounds and long Tagalog words said whole."""
    renderer = build_lesson_renderer(MagicMock(), [code], settings)

    assert renderer._slow_word_fns == ({code: fn} if (fn := get_slow_word(code)) is not None else {})


# ---------------------------------------------------------------------------
# End to end: stored phrase -> registry -> renderer -> the REAL adapter -> wire.
# The expected requests are the ones the user listened to, verbatim.
# ---------------------------------------------------------------------------

_TL_HEARD = (
    '<speak version="1.0" xmlns="http://www.w3.org/2001/10/synthesis" xml:lang="fil-PH">'
    '<voice name="fil-PH-AngeloNeural"><prosody rate="+0%">'
    'Magandang<break time="450ms"/> gabi<break time="450ms"/> po.<break time="450ms"/> '
    'Nakiki<break time="150ms"/>ramay<break time="450ms"/> po<break time="450ms"/> ako.'
    "</prosody></voice></speak>"
)
_NO_HEARD = (
    '<speak version="1.0" xmlns="http://www.w3.org/2001/10/synthesis" xml:lang="nb-NO">'
    '<voice name="nb-NO-IselinNeural"><prosody rate="+0%">'
    'mappen<break time="450ms"/> ble<break time="450ms"/> jo<break time="450ms"/> '
    'over<break time="150ms"/>ført<break time="450ms"/> til<break time="450ms"/> en<break time="450ms"/> '
    'annen<break time="450ms"/> avdeling<break time="450ms"/> for<break time="450ms"/> '
    'mange<break time="450ms"/> år<break time="450ms"/> siden.'
    "</prosody></voice></speak>"
)
_CEB_HEARD = {
    "text": "Buntag sa Jimenez. Naglakaw si Paul.",
    "prompt": (
        "Say exactly this Cebuano phrase, once, with nothing before or after it. "
        "Say each word whole and at a normal speaking speed, then stop briefly before the next word. "
        "Pronounce it exactly as the IPA /buntaɡ sa himɛnɛs. naɡlakaw si pol./."
    ),
}


async def _render_real(
    tmp_path, tts, code: str, text: str, voice: str, section_type: SectionType = SectionType.SLOW_SPEED
) -> None:
    renderer = build_lesson_renderer(tts, [code], settings)
    section = Section(section_type, [_line(text, voice, code)])
    await renderer._render_section(section, tmp_path, 0, code, {}, asyncio.Lock())


def _azure() -> AzureTTSService:
    return AzureTTSService(key="test-key", region="eastus", min_delay=0, retry_base_delay=0)


@respx.mock
@pytest.mark.parametrize(
    "stored",
    ["Magandang gabi po. Nakikiramay po ako.", "Magandang ... gabi ... po. ... Nakikiramay ... po ... ako."],
    ids=["natural", "old-notation"],
)
async def test_a_tagalog_line_reaches_azure_as_the_request_the_user_chose(tmp_path, stored):
    route = respx.post(_AZURE_URL).mock(return_value=httpx.Response(200, content=_make_wav_bytes()))

    await _render_real(tmp_path, _azure(), "tl", stored, _ANGELO)

    assert [c.request.content.decode() for c in route.calls] == [_TL_HEARD]


@respx.mock
async def test_a_stored_norwegian_line_reaches_azure_as_the_request_the_user_chose(tmp_path):
    """The very line they heard, as its lesson stores it today."""
    stored = (
        "mappen ... ble ... jo ... over, ført ... til ... en ... annen ... avdeling ... for ... mange ... år ... siden."
    )
    route = respx.post(_AZURE_URL).mock(return_value=httpx.Response(200, content=_make_wav_bytes()))

    await _render_real(tmp_path, _azure(), "no", stored, _ISELIN)

    assert [c.request.content.decode() for c in route.calls] == [_NO_HEARD]


@respx.mock
@pytest.mark.parametrize(
    "stored",
    ["Buntag sa Jimenez. Naglakaw si Paul.", "Buntag ... sa ... Jimenez. ... Naglakaw ... si ... Paul."],
    ids=["natural", "old-notation"],
)
async def test_a_cebuano_line_reaches_gemini_as_the_request_the_user_chose(tmp_path, stored):
    """Names corrected, particles unstressed, the pause asked for: all three
    come from different modules and have to meet in this one string.

    The old notation matters most here. This provider SPEAKS its text, so a
    lesson stored as ``Buntag ... sa ...`` and re-rendered must not send that:
    the dots were the device the user heard and called inconsistent.
    """
    inputs: list[dict] = []

    async def _record(request):
        inputs.append(json.loads(request.content)["input"])
        return httpx.Response(200, json={"audioContent": __import__("base64").b64encode(_make_wav_bytes()).decode()})

    respx.post(_GEMINI_URL).mock(side_effect=_record)

    async def _token() -> str:
        return "test-access-token"

    gemini = GeminiTTSService(
        min_delay=0, token_provider=_token, speech_seconds=_not_measured, rewrite_gaps=_not_rewritten
    )

    await _render_real(tmp_path, gemini, "ceb", stored, _ORUS)

    assert inputs == [_CEB_HEARD]


# ---------------------------------------------------------------------------
# The same line at natural speed (tunatale-u8nz.26)
# ---------------------------------------------------------------------------

_NATURAL = (SectionType.NATURAL_SPEED, SectionType.TRANSLATED, SectionType.EN_TRANSLATED)
_CEB_NATURAL_HEARD = {
    "text": "Buntag sa Jimenez. Naglakaw si Paul.",
    "prompt": (
        "Say exactly this Cebuano phrase, once, with nothing before or after it. "
        "Pronounce it exactly as the IPA /bun.taɡ sa himɛnɛs. naɡ.la.kaw si pol./."
    ),
}


async def _gemini_inputs(tmp_path, text: str, section_type: SectionType) -> list[dict]:
    """Render one Cebuano line through the real planner and adapter; return what was sent."""
    inputs: list[dict] = []

    async def _record(request):
        inputs.append(json.loads(request.content)["input"])
        return httpx.Response(200, json={"audioContent": __import__("base64").b64encode(_make_wav_bytes()).decode()})

    respx.post(_GEMINI_URL).mock(side_effect=_record)

    async def _token() -> str:
        return "test-access-token"

    gemini = GeminiTTSService(
        min_delay=0, token_provider=_token, speech_seconds=_not_measured, rewrite_gaps=_not_rewritten
    )
    await _render_real(tmp_path, gemini, "ceb", text, _ORUS, section_type)
    return inputs


@respx.mock
@pytest.mark.parametrize("section_type", _NATURAL)
async def test_a_cebuano_line_at_natural_speed_reaches_gemini_with_its_reading(tmp_path, section_type):
    """Read plain, this voice says "ugna" for "ugma" now and then; told the
    line's reading it does not (the owner's ear, 2026-10-12). It is the
    Enunciated request with the pause left out: the same reading, names
    corrected and particles unstressed, so both sections say the same sounds."""
    assert await _gemini_inputs(tmp_path, "Buntag sa Jimenez. Naglakaw si Paul.", section_type) == [_CEB_NATURAL_HEARD]


@respx.mock
async def test_a_one_word_cebuano_line_is_said_plainly_at_natural_speed(tmp_path):
    """One word is not a line. Left plain, it is the very clip the Enunciated
    section plays for the same word, as it was before."""
    assert await _gemini_inputs(tmp_path, "Salamat.", SectionType.NATURAL_SPEED) == [{"text": "Salamat."}]


@respx.mock
async def test_a_cebuano_line_with_an_unreadable_word_is_said_plainly_at_natural_speed(tmp_path):
    """A digit has no reading. A line with a hole in its reading is sent with
    none, and as a plain request: no half-used mapping for the adapter to warn about."""
    assert await _gemini_inputs(tmp_path, "Naa koy 3 ka iro.", SectionType.NATURAL_SPEED) == [
        {"text": "Naa koy 3 ka iro."}
    ]


@respx.mock
@pytest.mark.parametrize("section_type", _NATURAL)
async def test_a_tagalog_line_at_natural_speed_is_still_plain_text(tmp_path, section_type):
    """The reading is for a language that asked for it. Every Tagalog IPA route
    was heard and turned down, and this must not open one by the back door."""
    route = respx.post(_AZURE_URL).mock(return_value=httpx.Response(200, content=_make_wav_bytes()))

    await _render_real(tmp_path, _azure(), "tl", "Magandang gabi po. Nakikiramay po ako.", _ANGELO, section_type)

    [body] = [c.request.content.decode() for c in route.calls]
    assert "<phoneme" not in body
    assert "<break" not in body
    assert "Magandang gabi po. Nakikiramay po ako." in body


# ---------------------------------------------------------------------------
# gemini-3.8 build-up ladders (tunatale-tegj.5 step 5): the renderer hands each
# piece its ladder, and only a 3.8 lesson's.
# ---------------------------------------------------------------------------


def _salamat() -> Section:
    voices = get_language("ceb").tts_voice_map
    return build_key_phrases_section(
        [{"phrase": "Salamat.", "translation": "Thank you."}], voices, voices["narrator"], "ceb"
    )


async def _ladder_calls(tmp_path) -> list[dict]:
    calls: list[dict] = []
    fake_audio = _make_wav_bytes()

    async def fake_synthesize(text, voice_id, output_path, **kw):
        calls.append({"text": text, **kw})
        output_path.write_bytes(fake_audio)

    tts = AsyncMock()
    tts.synthesize = fake_synthesize
    renderer = _renderer(tts, "ceb", planner=get_phoneme_planner("ceb"))
    await renderer._render_section(_salamat(), tmp_path, 0, "ceb", {}, asyncio.Lock())
    return calls


async def test_a_3_8_lessons_build_up_reaches_the_adapter_as_one_ladder(tmp_path):
    with pinned_model("gemini-3.8-flash-tts", "a 3.8 lesson"):
        calls = await _ladder_calls(tmp_path)

    pieces = {
        c["text"]: c.get("ladder_index") for c in calls if c["text"] != "Thank you." and c["text"] != "Key Phrases"
    }
    assert pieces == {"Salamat.": 4, "mat": 0, "la": 1, "lamat": 2, "sa": 3}
    ladders = {c["ladder"] for c in calls if "ladder" in c}
    assert [text for text, _ in next(iter(ladders))] == ["mat", "la", "lamat", "sa", "Salamat."]
    assert len(ladders) == 1


async def test_a_2_5_lesson_sends_no_ladder_keyword_at_all(tmp_path):
    with pinned_model("gemini-2.5-flash-tts", "a 2.5 lesson"):
        calls = await _ladder_calls(tmp_path)

    assert all("ladder" not in c and "ladder_index" not in c for c in calls)


@pytest.mark.parametrize(("model", "sliced"), [("gemini-3.8-flash-tts", False), ("gemini-2.5-flash-tts", True)])
async def test_the_slicer_never_cuts_a_ladder_piece(tmp_path, model, sliced):
    """A ladder piece is cut from its ladder's take; a slice from a parent word
    would replace it. The 2.5 lesson is the control: there the chunks are sliced."""
    asked: list = []

    class _Slicer:
        async def slice_to_file(self, spec, path):
            asked.append(spec.word)
            return False

    async def fake_synthesize(text, voice_id, output_path, **kw):
        output_path.write_bytes(_make_wav_bytes())

    tts = AsyncMock()
    tts.synthesize = fake_synthesize
    renderer = _renderer(tts, "ceb")
    renderer._slicers = {"ceb": _Slicer()}
    with pinned_model(model, "a lesson"):
        await renderer._render_section(_salamat(), tmp_path, 0, "ceb", {}, asyncio.Lock())

    assert bool(asked) is sliced
