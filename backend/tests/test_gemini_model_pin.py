"""A lesson keeps the Gemini model it was rendered with (tunatale-tegj.4).

Google retires gemini-2.5-flash-tts on 2027-06-15, and the owner's rule
(2026-12-09) is one model per lesson: lessons before the cutoff keep their 2.5
takes for good, lessons after it are wholly on the new model. So the model is a
property of the LESSON, stored with it, and everything that addresses a lesson's
clips (the renderer, the cost report, the re-roll and sweep tools) reads it from
there rather than from the one global setting.

The cache digests below are literals on purpose. A 2.5 key that drifts by one
byte is a frozen lesson that can never be re-assembled after June 15: every clip
would miss, and the model that made them no longer answers.
"""

from __future__ import annotations

import base64
import json
import sqlite3
from datetime import date
from pathlib import Path

import httpx
import pytest
import respx

from app.audio.gemini_tts import GeminiTTSService, TTSModelRetired
from app.audio.model_pin import (
    GEMINI_MODEL_RETIRES,
    LEGACY_GEMINI_MODEL,
    lesson_uses_gemini,
    pin_lesson_gemini_model,
    pinned_model,
    pinned_model_now,
)
from app.audio.render_cost import collect_keys, gemini_cache_path
from app.audio.render_service import render_lesson_audio
from app.models.lesson import Lesson, Phrase, Section, SectionType
from app.storage.store import ContentStore

SYNTHESIS_URL = "https://texttospeech.googleapis.com/v1/text:synthesize"
VOICE = "ceb-PH-KoreGemini"
AZURE_VOICE = "nb-NO-PernilleNeural"
NEW_MODEL = "gemini-3.8-flash-tts"
SAME_ENDPOINT_MODEL = "gemini-2.5-pro-tts"


async def _fake_token() -> str:
    return "test-access-token"


async def _no_token() -> str:
    raise AssertionError("a cache hit must make no request, so it must not even mint a token")


def _svc(**kw) -> GeminiTTSService:
    # The 2.5 adapter's own behaviour: named, since the configured model is 3.8 (tunatale-tegj.8).
    kw.setdefault("model", "gemini-2.5-flash-tts")
    kw.setdefault("min_delay", 0)
    kw.setdefault("token_provider", _fake_token)
    kw.setdefault("speech_seconds", lambda audio: 0.0)
    kw.setdefault("longest_pause", lambda audio: 0.0)
    kw.setdefault("rewrite_gaps", lambda audio, words: audio)
    return GeminiTTSService(**kw)


def _gemini_lesson(title: str = "Day 1", model: str | None = None) -> Lesson:
    return Lesson(
        title=title,
        language_code="ceb",
        narrator_voice="en-US-AndrewNeural",
        sections=[
            Section(
                section_type=SectionType.KEY_PHRASES,
                phrases=[Phrase(text="Maayong buntag.", voice_id=VOICE, language_code="ceb")],
            )
        ],
        gemini_model=model,
    )


def _azure_lesson() -> Lesson:
    return Lesson(
        title="Dag 1",
        language_code="no",
        narrator_voice="en-US-AndrewNeural",
        sections=[
            Section(
                section_type=SectionType.KEY_PHRASES,
                phrases=[Phrase(text="God morgen.", voice_id=AZURE_VOICE, language_code="no")],
            )
        ],
    )


# ── The 2.5 cache key stays byte-identical ───────────────────────────────────


@pytest.mark.parametrize(
    "kwargs,text,rate,digest",
    [
        ({}, "Maayong buntag.", "+0%", "ee7f3500c1e776f7"),
        ({"ipa": "maʔaˈjoŋ ˈbuntag"}, "Maayong buntag.", "-20%", "a23c27b45b80f7fb"),
        ({"enunciated": True}, "Maayong buntag.", "+0%", "9a9498153450c97f"),
        ({"stress": "sim-ba-HAN"}, "simbahan", "+0%", "6bfaf680be09c7ab"),
    ],
    ids=["plain", "ipa", "enunciated", "stress"],
)
def test_a_2_5_key_is_the_digest_it_was_before_pinning(tmp_path, kwargs, text, rate, digest):
    """Measured on the tree before this change (2026-12-09). Each of the three ways
    a lesson can be pinned to 2.5 lands on that same file."""
    constructed = _svc(cache_dir=tmp_path, model=LEGACY_GEMINI_MODEL)
    assert constructed._cache_path(text, VOICE, rate, **kwargs).stem == digest

    explicit = _svc(cache_dir=tmp_path, model=NEW_MODEL)
    assert explicit._cache_path(text, VOICE, rate, model=LEGACY_GEMINI_MODEL, **kwargs).stem == digest

    with pinned_model(LEGACY_GEMINI_MODEL, "Day 1"):
        assert explicit._cache_path(text, VOICE, rate, **kwargs).stem == digest


def test_the_legacy_model_is_the_one_every_rendered_lesson_used():
    assert LEGACY_GEMINI_MODEL == "gemini-2.5-flash-tts"


# ── The pin reaches the adapter ──────────────────────────────────────────────


def test_no_pin_outside_a_lesson():
    assert pinned_model_now() is None
    with pinned_model(None, "a review session"):
        assert pinned_model_now() is None


@respx.mock
async def test_a_pinned_lesson_sends_and_caches_under_its_own_model(tmp_path):
    route = respx.post(SYNTHESIS_URL).mock(
        return_value=httpx.Response(200, json={"audioContent": base64.b64encode(b"ID3").decode()})
    )
    svc = _svc(cache_dir=tmp_path, model=LEGACY_GEMINI_MODEL)

    # A model served on this endpoint: a 3.8 pin goes to its own adapter
    # instead (tests/test_gemini38_tts.py, tunatale-tegj.5).
    with pinned_model(SAME_ENDPOINT_MODEL, "Day 3"):
        await svc.synthesize("Maayong buntag.", VOICE, tmp_path / "o.mp3")
        expected = svc._cache_path("Maayong buntag.", VOICE, "+0%")

    assert json.loads(route.calls[0].request.content)["voice"]["model_name"] == SAME_ENDPOINT_MODEL
    assert expected.exists()
    assert expected != svc._cache_path("Maayong buntag.", VOICE, "+0%")


async def test_a_pinned_cache_hit_makes_no_request(tmp_path):
    svc = _svc(cache_dir=tmp_path, model=NEW_MODEL, token_provider=_no_token)
    svc._cache_path("Maayong buntag.", VOICE, "+0%", model=LEGACY_GEMINI_MODEL).write_bytes(b"old take")

    with pinned_model(LEGACY_GEMINI_MODEL, "Day 1"):
        await svc.synthesize("Maayong buntag.", VOICE, tmp_path / "o.mp3")

    assert (tmp_path / "o.mp3").read_bytes() == b"old take"


# ── A retired model fails with the fix in the message ────────────────────────


async def test_a_retired_model_that_misses_names_the_lesson_the_retirement_and_the_fix(tmp_path):
    svc = _svc(cache_dir=tmp_path, token_provider=_no_token, today=lambda: date(2027, 6, 15))

    with pinned_model(LEGACY_GEMINI_MODEL, "Day 2: At the market"), pytest.raises(TTSModelRetired) as caught:
        await svc.synthesize("Pila ni?", VOICE, tmp_path / "o.mp3")

    message = str(caught.value)
    assert "Day 2: At the market" in message
    assert LEGACY_GEMINI_MODEL in message
    assert "2027-06-15" in message
    assert "re-pin" in message and "re-render" in message
    assert not (tmp_path / "o.mp3").exists()


async def test_a_retired_model_still_plays_what_it_cached(tmp_path):
    svc = _svc(cache_dir=tmp_path, token_provider=_no_token, today=lambda: date(2027, 7, 1))
    svc._cache_path("Pila ni?", VOICE, "+0%", model=LEGACY_GEMINI_MODEL).write_bytes(b"kept")

    with pinned_model(LEGACY_GEMINI_MODEL, "Day 2"):
        await svc.synthesize("Pila ni?", VOICE, tmp_path / "o.mp3")

    assert (tmp_path / "o.mp3").read_bytes() == b"kept"


@respx.mock
async def test_the_day_before_retirement_still_renders(tmp_path):
    respx.post(SYNTHESIS_URL).mock(
        return_value=httpx.Response(200, json={"audioContent": base64.b64encode(b"ID3").decode()})
    )
    svc = _svc(cache_dir=tmp_path, today=lambda: date(2027, 6, 14))

    with pinned_model(LEGACY_GEMINI_MODEL, "Day 2"):
        await svc.synthesize("Pila ni?", VOICE, tmp_path / "o.mp3")

    assert (tmp_path / "o.mp3").exists()


def test_the_retirement_date_is_googles():
    assert GEMINI_MODEL_RETIRES[LEGACY_GEMINI_MODEL] == date(2027, 6, 15)


# ── The lesson stores its pin ────────────────────────────────────────────────


def test_a_new_lesson_is_unpinned_and_says_so_in_its_json():
    data = json.loads(_gemini_lesson().to_json())
    assert "gemini_model" in data and data["gemini_model"] is None


def test_the_pin_round_trips():
    assert Lesson.from_json(_gemini_lesson(model=NEW_MODEL).to_json()).gemini_model == NEW_MODEL


def test_which_lessons_use_gemini():
    assert lesson_uses_gemini(_gemini_lesson())
    assert not lesson_uses_gemini(_azure_lesson())
    narrated = _azure_lesson()
    narrated.narrator_voice = "en-US-CharonGemini"
    assert lesson_uses_gemini(narrated)


def _write_legacy_row(db: Path, lesson_id: str, lesson: Lesson) -> None:
    """A row as every lesson rendered before this change is stored: no pin key."""
    data = json.loads(lesson.to_json())
    del data["gemini_model"]
    with sqlite3.connect(db) as conn:
        conn.execute(
            "INSERT INTO lessons (id, curriculum_id, day, data_json) VALUES (?, 'c', 1, ?)",
            (lesson_id, json.dumps(data, ensure_ascii=False)),
        )


def test_opening_the_store_pins_every_existing_gemini_lesson_to_2_5(tmp_path):
    db = tmp_path / "content.db"
    ContentStore(str(db)).close()
    _write_legacy_row(db, "ceb-1", _gemini_lesson())
    _write_legacy_row(db, "no-1", _azure_lesson())

    store = ContentStore(str(db))

    assert store.get_lesson("ceb-1").gemini_model == LEGACY_GEMINI_MODEL
    assert store.get_lesson("no-1").gemini_model is None
    with sqlite3.connect(db) as conn:
        rows = dict(conn.execute("SELECT id, data_json FROM lessons").fetchall())
    # The Azure lesson is marked too (an explicit null), so the next open skips it.
    assert json.loads(rows["no-1"])["gemini_model"] is None


def test_the_backfill_never_touches_a_lesson_that_carries_the_key(tmp_path):
    db = tmp_path / "content.db"
    store = ContentStore(str(db))
    store.save_lesson("new", "c", 2, _gemini_lesson())
    store.save_lesson("pinned", "c", 3, _gemini_lesson(model=NEW_MODEL))

    reopened = ContentStore(str(db))

    assert reopened.get_lesson("new").gemini_model is None
    assert reopened.get_lesson("pinned").gemini_model == NEW_MODEL


# ── A render pins an unpinned lesson, once ───────────────────────────────────


def test_the_first_render_pins_the_configured_model_and_stores_it(monkeypatch):
    monkeypatch.setattr("app.config.settings.gemini_tts_model", NEW_MODEL)
    store = ContentStore()
    store.save_lesson("l", "c", 1, _gemini_lesson())
    lesson = store.get_lesson("l")

    assert pin_lesson_gemini_model(store, "l", lesson) == NEW_MODEL
    assert lesson.gemini_model == NEW_MODEL
    assert store.get_lesson("l").gemini_model == NEW_MODEL


def test_a_pinned_lesson_keeps_its_pin_when_the_setting_moves(monkeypatch):
    monkeypatch.setattr("app.config.settings.gemini_tts_model", NEW_MODEL)
    store = ContentStore()
    store.save_lesson("l", "c", 1, _gemini_lesson(model=LEGACY_GEMINI_MODEL))
    lesson = store.get_lesson("l")

    assert pin_lesson_gemini_model(store, "l", lesson) == LEGACY_GEMINI_MODEL
    assert store.get_lesson("l").gemini_model == LEGACY_GEMINI_MODEL


def test_an_azure_lesson_and_an_unstored_one_are_never_pinned(monkeypatch):
    store = ContentStore()
    store.save_lesson("no", "c", 1, _azure_lesson())
    assert pin_lesson_gemini_model(store, "no", store.get_lesson("no")) is None
    assert store.get_lesson("no").gemini_model is None

    review_session = _gemini_lesson()
    assert pin_lesson_gemini_model(store, "not-a-lesson-row", review_session) is None
    assert review_session.gemini_model is None


class _PinRecordingRenderer:
    """Stands in for LessonRenderer at the render service's seam: records which
    model was pinned while it ran and what the lesson said."""

    def __init__(self):
        self.seen: list[tuple[str | None, str | None]] = []

    async def render(self, lesson, output_path, section_paths=None, on_progress=None):
        self.seen.append((pinned_model_now(), lesson.gemini_model))
        for path in section_paths or []:
            path.write_bytes(b"")
        return []


async def test_render_lesson_audio_pins_before_it_renders(tmp_path, monkeypatch):
    monkeypatch.setattr("app.config.settings.gemini_tts_model", NEW_MODEL)
    store = ContentStore()
    store.save_lesson("l", "c", 1, _gemini_lesson())
    renderer = _PinRecordingRenderer()

    await render_lesson_audio(store, renderer, tmp_path, "l", store.get_lesson("l"))

    assert renderer.seen == [(None, NEW_MODEL)]
    assert store.get_lesson("l").gemini_model == NEW_MODEL


# ── Every tool that addresses a clip follows the lesson's pin ────────────────


def _keys(lessons):
    from app.languages import get_preprocessor

    return collect_keys(
        lessons,
        language_code="ceb",
        preprocessor=get_preprocessor("ceb"),
        planner=None,
        target_locale="ceb-PH",
        syllabify_fn=None,
        slicer_enabled=False,
        parent_rate="+0%",
        slow_word_fn=None,
    )


def test_two_lessons_on_two_models_are_two_files(tmp_path):
    keys = _keys([_gemini_lesson("Day 1", LEGACY_GEMINI_MODEL), _gemini_lesson("Day 3", NEW_MODEL)])
    gemini = GeminiTTSService(cache_dir=tmp_path, model=NEW_MODEL)

    paths = {gemini_cache_path(gemini, value) for value in keys.gemini_values}

    assert len(paths) == 2
    # The 2.5 lesson's clip is today's file, whatever model the tool was built with.
    assert gemini._cache_path("Maayong buntag.", VOICE, "+0%", model=LEGACY_GEMINI_MODEL) in paths


def test_an_unpinned_lesson_is_addressed_under_the_tools_model(tmp_path):
    keys = _keys([_gemini_lesson()])
    gemini = GeminiTTSService(cache_dir=tmp_path, model=NEW_MODEL)

    [path] = {gemini_cache_path(gemini, value) for value in keys.gemini_values}

    assert path == gemini._cache_path("Maayong buntag.", VOICE, "+0%")


# ── The real renderer pins every clip of the lesson, the title included ─────


@pytest.mark.ffmpeg
async def test_every_clip_a_lesson_renders_is_asked_for_under_its_pin(tmp_path):
    from io import BytesIO

    import numpy as np
    import soundfile as sf

    from app.audio.pause_calculator import NaturalPauseCalculator
    from app.audio.renderer import LessonRenderer
    from app.languages import get_preprocessor

    seen: list[tuple[str, str | None]] = []

    class RecordingTTS:
        async def synthesize(self, text, voice_id, output_path, **_kw):
            seen.append((text, pinned_model_now()))
            buf = BytesIO()
            sf.write(buf, np.zeros((2205, 1), dtype="float32"), 11025, format="WAV", subtype="PCM_16")
            Path(output_path).write_bytes(buf.getvalue())

    lesson = _azure_lesson()
    lesson.gemini_model = NEW_MODEL
    renderer = LessonRenderer(
        tts=RecordingTTS(), preprocessors={"no": get_preprocessor("no")}, pause_calculator=NaturalPauseCalculator()
    )

    await renderer.render(lesson, None, section_paths=[tmp_path / "s0.wav"])

    assert [text for text, _ in seen] == ["Dag 1", "God morgen."]
    assert {model for _, model in seen} == {NEW_MODEL}
    assert pinned_model_now() is None


def test_a_stale_unpinned_copy_never_overwrites_the_stored_pin(monkeypatch):
    """Review F3 (PR #547): a caller holding a lesson read before the backfill, or
    one built fresh from the same row, must not re-pin it to today's setting."""
    monkeypatch.setattr("app.config.settings.gemini_tts_model", NEW_MODEL)
    store = ContentStore()
    store.save_lesson("l", "c", 1, _gemini_lesson(model=LEGACY_GEMINI_MODEL))
    stale = _gemini_lesson()

    assert pin_lesson_gemini_model(store, "l", stale) == LEGACY_GEMINI_MODEL
    assert stale.gemini_model == LEGACY_GEMINI_MODEL
    assert store.get_lesson("l").gemini_model == LEGACY_GEMINI_MODEL
