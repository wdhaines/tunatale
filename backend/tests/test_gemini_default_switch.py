"""The switch: gemini-3.8 is the configured model, and 2.5 lives on only where a lesson is pinned to it (tunatale-tegj.8).

tunatale-tegj.3 decided (2026-12-17): 3.8 Flash from Wolff 4 on, no 2.5 card
recordings, card audio follows its lesson's model. Wolff 1-2 lessons are pinned
to 2.5 (the store's backfill) and keep their takes; anything not pinned to a
2.5 lesson (a new lesson with no file pin, a card from an unpinned or absent
set, review audio) renders on 3.8.

"Not pinned" must mean the configured model everywhere a clip is addressed,
not "2.5": before this, render_cost, the renderer and the slicer read a missing
pin as 2.5 whatever the setting said, so flipping the setting alone would have
planned 2.5-shaped requests and looked up takes under keys no file has.
"""

from __future__ import annotations

import base64
from datetime import date

import httpx
import pytest
import respx

from app.audio.affix_card_audio import synthesize_drill_card_audio
from app.audio.gemini_tts import TTSModelRetired
from app.audio.model_pin import (
    LEGACY_GEMINI_MODEL,
    effective_gemini_model,
    gemini_model_for,
    is_v38_model,
    pinned_model,
)
from app.audio.render_cost import _planned_requests, _take_path
from app.audio.slicer import ChunkSlicer
from app.models.lesson import KeyPhraseInfo, Lesson, Section, SectionType
from app.srs.affix_drill_card import mint_affix_drill_card
from tests.test_affix_drill_card import _DAY_3, _drill_lesson, _learn, _media
from tests.test_gemini38_tts import URL as VERTEX_URL
from tests.test_gemini38_tts import _reply
from tests.test_gemini38_tts import _svc as _v38_svc
from tests.test_gemini_tts import SYNTHESIS_URL, _svc
from tests.test_grammar_lesson import owner  # noqa: F401

V38 = "gemini-3.8-flash-tts"


@pytest.fixture
def on_v38(monkeypatch):
    monkeypatch.setattr("app.config.settings.gemini_tts_model", V38)


@pytest.fixture
def on_v25(monkeypatch):
    monkeypatch.setattr("app.config.settings.gemini_tts_model", LEGACY_GEMINI_MODEL)


# --- the default ------------------------------------------------------------------


def test_the_shipped_default_is_gemini_3_8():
    """Read off the field: ``settings`` carries this machine's .env."""
    from app.config import Settings

    assert Settings.model_fields["gemini_tts_model"].default == V38


# --- an unpinned model is the configured one ------------------------------------


def test_a_pin_is_its_own_model_whatever_the_setting(on_v38):
    assert effective_gemini_model(LEGACY_GEMINI_MODEL) == LEGACY_GEMINI_MODEL
    assert not is_v38_model(LEGACY_GEMINI_MODEL)


def test_no_pin_is_the_configured_model_for_a_gemini_voice(on_v38):
    assert effective_gemini_model(None) == V38
    assert gemini_model_for(None, ["en-US-AndrewNeural", "ceb-PH-KoreGemini"]) == V38


def test_no_pin_on_an_azure_lesson_is_no_gemini_model(on_v38):
    assert gemini_model_for(None, ["en-US-AndrewNeural", "nb-NO-PernilleNeural"]) is None
    assert not is_v38_model(None)


def test_no_pin_on_a_2_5_setting_is_2_5(on_v25):
    """The control: the same call reads the setting, not a constant."""
    assert gemini_model_for(None, ["ceb-PH-KoreGemini"]) == LEGACY_GEMINI_MODEL


def _key_phrase_lesson(model: str | None) -> Lesson:
    from app.models.lesson import Phrase

    return Lesson(
        title="Day 9",
        language_code="ceb",
        narrator_voice="en-US-AndrewNeural",
        sections=[
            Section(
                section_type=SectionType.KEY_PHRASES,
                phrases=[Phrase(text="Asa ka moadto?", voice_id="ceb-PH-KoreGemini", language_code="ceb")],
            )
        ],
        gemini_model=model,
    )


def test_an_unpinned_lesson_is_planned_and_addressed_as_the_configured_model(on_v38, tmp_path):
    unpinned, pinned = _key_phrase_lesson(None), _key_phrase_lesson(V38)
    [(_, request)] = _planned_requests(unpinned, unpinned.sections[0])
    [(_, pinned_request)] = _planned_requests(pinned, pinned.sections[0])

    assert request == pinned_request
    assert _take_path(request, tmp_path, None) == _take_path(pinned_request, tmp_path, V38)


def test_a_2_5_lesson_is_addressed_as_it_was_before_the_switch(monkeypatch, tmp_path):
    """The same request and path on a 3.8 setting as on the 2.5 setting its takes were made under."""
    lesson = _key_phrase_lesson(LEGACY_GEMINI_MODEL)
    addressed = {}
    for setting in (LEGACY_GEMINI_MODEL, V38):
        monkeypatch.setattr("app.config.settings.gemini_tts_model", setting)
        [(_, request)] = _planned_requests(lesson, lesson.sections[0])
        addressed[setting] = (request, _take_path(request, tmp_path, LEGACY_GEMINI_MODEL))

    assert addressed[V38] == addressed[LEGACY_GEMINI_MODEL]


def test_the_slicers_unpinned_bounds_are_the_configured_models(on_v38, tmp_path):
    slicer = ChunkSlicer(
        tts=None, aligner_factory=None, model_id="m", syllabify_fn=lambda w: None, vowels="aeiou", cache_dir=tmp_path
    )

    unpinned = slicer._cache_path("balay", "ceb-PH-KoreGemini")
    with pinned_model(V38, "Day 9"):
        pinned = slicer._cache_path("balay", "ceb-PH-KoreGemini")
    with pinned_model(LEGACY_GEMINI_MODEL, "Day 2"):
        legacy = slicer._cache_path("balay", "ceb-PH-KoreGemini")

    assert unpinned == pinned
    assert legacy != pinned


# --- an affix drill card follows its lesson's model ------------------------------


async def test_an_affix_drill_card_from_a_2_5_lesson_stays_on_2_5(owner, on_v38, tmp_path):  # noqa: F811
    """Wolff 1-2: the setting moved, the lesson did not."""
    db, store = owner
    _learn(db, "gawas")
    lesson = _drill_lesson(_DAY_3)
    lesson.gemini_model = LEGACY_GEMINI_MODEL
    cid, card = mint_affix_drill_card(db, store, lesson)
    audio = {"audioContent": base64.b64encode(b"ID3-clip").decode()}
    cache, media = tmp_path / "cache", tmp_path / "media"
    media.mkdir()

    with respx.mock(assert_all_called=True) as mock:
        route = mock.post(SYNTHESIS_URL).mock(return_value=httpx.Response(200, json=audio))
        await synthesize_drill_card_audio(
            db, cid, card, "ceb", tts=_svc(cache_dir=cache), cache_dir=cache, media_dir=media, model=lesson.gemini_model
        )

    assert route.call_count == 13
    assert sorted(_media(db, cid)) == sorted(kind for kind, _ in card.media_kinds())


async def test_an_affix_drill_card_from_a_3_8_lesson_is_said_and_attached_on_3_8(owner, on_v25, tmp_path):  # noqa: F811
    """Its pin, not the setting (here still 2.5), decides: sent to Vertex, attached from the 3.8 cache."""
    db, store = owner
    _learn(db, "gawas")
    lesson = _drill_lesson(_DAY_3)
    lesson.gemini_model = V38
    cid, card = mint_affix_drill_card(db, store, lesson)
    cache, media = tmp_path / "cache", tmp_path / "media"
    media.mkdir()
    tts = _svc(cache_dir=cache, v38=_v38_svc(cache_dir=cache))

    with respx.mock(assert_all_called=False) as mock:
        old = mock.post(SYNTHESIS_URL).mock(return_value=httpx.Response(500))
        vertex = mock.post(VERTEX_URL).mock(return_value=_reply())
        await synthesize_drill_card_audio(
            db, cid, card, "ceb", tts=tts, cache_dir=cache, media_dir=media, model=lesson.gemini_model
        )

    assert old.call_count == 0
    assert vertex.call_count > 0
    assert sorted(_media(db, cid)) == sorted(kind for kind, _ in card.media_kinds())


# --- after June 15, a 2.5 miss fails loudly and asks for nothing -------------------


async def test_a_2_5_card_miss_after_retirement_names_the_card_set_and_sends_nothing(tmp_path):
    svc = _svc(cache_dir=tmp_path, today=lambda: date(2027, 6, 16))

    with respx.mock(assert_all_called=False) as mock:
        gone = mock.post(SYNTHESIS_URL).mock(return_value=httpx.Response(404, json={"error": {"code": 404}}))
        with pinned_model(LEGACY_GEMINI_MODEL, "card set wolff-2-1"), pytest.raises(TTSModelRetired) as caught:
            await svc.synthesize("balay", "ceb-PH-KoreGemini", tmp_path / "o.mp3")

    assert gone.call_count == 0
    assert "card set wolff-2-1" in str(caught.value)
    assert LEGACY_GEMINI_MODEL in str(caught.value)
    assert "2027-06-15" in str(caught.value)


# --- a re-import keeps its card list's model -----------------------------------


def _story_lesson(card_set: str, model: str | None) -> Lesson:
    lesson = _key_phrase_lesson(model)
    lesson.generation_metadata["story"] = {"cards": {"set": card_set, "items": []}}
    return lesson


def test_a_reimported_2_5_lesson_renders_on_2_5_after_the_switch(on_v38):
    """The Wolff 1-2 files name no model: their lessons were pinned by the store's
    backfill. A re-import is a new lesson id of the same card list, and must not
    re-render the whole lesson on 3.8 at its first render."""
    from app.audio.model_pin import pin_lesson_gemini_model
    from app.storage.store import ContentStore

    store = ContentStore()
    store.save_lesson("old", "wolff", 4, _story_lesson("wolff-2-1", LEGACY_GEMINI_MODEL))
    fresh = _story_lesson("wolff-2-1", None)
    store.save_lesson("new", "wolff", 4, fresh)

    assert pin_lesson_gemini_model(store, "new", fresh) == LEGACY_GEMINI_MODEL
    assert store.get_lesson("new").gemini_model == LEGACY_GEMINI_MODEL


def test_a_lesson_of_a_new_card_list_takes_the_configured_model(on_v38):
    """The control: no earlier lesson of its list, so the setting decides."""
    from app.audio.model_pin import pin_lesson_gemini_model
    from app.storage.store import ContentStore

    store = ContentStore()
    store.save_lesson("old", "wolff", 4, _story_lesson("wolff-2-1", LEGACY_GEMINI_MODEL))
    fresh = _story_lesson("wolff-4-1", None)
    store.save_lesson("new", "wolff", 9, fresh)

    assert pin_lesson_gemini_model(store, "new", fresh) == V38


def test_a_card_sets_model_skips_a_newer_unrendered_lesson(on_v38):
    """Its cards follow the list's pinned lesson until the re-import renders and pins."""
    from app.audio.model_pin import card_set_gemini_model
    from app.storage.store import ContentStore

    store = ContentStore()
    store.save_lesson("old", "wolff", 4, _story_lesson("wolff-2-1", LEGACY_GEMINI_MODEL))
    store.save_lesson("new", "wolff", 4, _story_lesson("wolff-2-1", None))

    assert card_set_gemini_model(store, "wolff-2-1") == LEGACY_GEMINI_MODEL


# --- an exercise card follows its lesson's model ---------------------------------


def _voiced_wolff_2_exercises(monkeypatch, tmp_path):
    """Exercises voiced on 2.5 before the switch, as Wolff 1-2's were; then the setting moves to 3.8."""
    import asyncio

    from app.audio.exercise_card_audio import exercise_lesson, synthesize_exercises
    from app.languages import get_language
    from app.srs.drill_card import drill_card
    from tests.test_exercise_card import _exercise_cards

    monkeypatch.setattr("app.config.settings.gemini_tts_model", LEGACY_GEMINI_MODEL)
    cache = tmp_path / "cache"
    voices = get_language("ceb").tts_voice_map
    lessons = [exercise_lesson(drill_card(c.unit), "ceb", voices[c.role]) for c in _exercise_cards()]
    audio = {"audioContent": base64.b64encode(b"ID3-clip").decode()}
    with respx.mock() as mock:
        mock.post(SYNTHESIS_URL).mock(return_value=httpx.Response(200, json=audio))
        asyncio.run(synthesize_exercises(lessons, "ceb", tts=_svc(cache_dir=cache), cache_dir=cache))
    monkeypatch.setattr("app.config.settings.gemini_tts_model", V38)
    return cache, voices


def _attached(cache, voices, tmp_path, model: str | None) -> bool:
    from app.srs.database import SRSDatabase
    from app.srs.drill_card import drill_card
    from app.srs.lesson_card_mint import attach_lesson_card_audio, lesson_card_rows, mint_lesson_cards
    from tests.test_exercise_card import _story

    db = SRSDatabase(":memory:")
    story = _story()
    mint_lesson_cards(db, "ceb", story)
    media = tmp_path / f"media-{model}"
    media.mkdir()
    lesson = Lesson(title="Practice", language_code="ceb", sections=[], gemini_model=model)
    attach_lesson_card_audio(db, lesson_card_rows(db, story), lesson, voices, cache_dir=cache, media_dir=media)
    _, item, cid = db.list_sibling_rows("sent:test-01:ex-1")[0]
    return all(db.has_media_row(cid, kind) for kind, _ in drill_card(item.syntactic_unit).media_kinds())


def test_a_2_5_lessons_exercise_finds_its_2_5_clips_after_the_switch(monkeypatch, tmp_path):
    cache, voices = _voiced_wolff_2_exercises(monkeypatch, tmp_path)

    assert _attached(cache, voices, tmp_path, LEGACY_GEMINI_MODEL)
    # The control: read as the configured model, the same clips are not there.
    assert not _attached(cache, voices, tmp_path, None)


def test_exercises_of_two_models_are_priced_each_on_its_own(on_v38, tmp_path):
    from app.audio.exercise_card_audio import exercise_lesson, price_exercises
    from app.languages import get_language
    from app.srs.drill_card import drill_card
    from tests.test_exercise_card import _exercise_cards

    voices = get_language("ceb").tts_voice_map
    cards = [(drill_card(c.unit), voices[c.role]) for c in _exercise_cards()]
    old = [exercise_lesson(card, "ceb", voice, LEGACY_GEMINI_MODEL) for card, voice in cards]
    new = [exercise_lesson(card, "ceb", voice, V38) for card, voice in cards]

    both = price_exercises(old + new, "ceb", cache_dir=tmp_path)
    alone = [price_exercises(group, "ceb", cache_dir=tmp_path) for group in (old, new)]

    assert both.new_clips == sum(a.new_clips for a in alone) == 2 * alone[0].new_clips
    assert both.gemini_usd == pytest.approx(sum(a.gemini_usd for a in alone))
    assert alone[0].gemini_usd != pytest.approx(alone[1].gemini_usd)


# --- an Azure lesson is never planned as 3.8 ---------------------------------------


def _norwegian_key_phrases() -> Lesson:
    from app.generation.section_builder import build_key_phrases_section
    from app.languages import get_language

    voices = get_language("no").tts_voice_map
    section = build_key_phrases_section(
        [{"phrase": "God morgen.", "translation": "Good morning."}], voices, voices["narrator"], "no"
    )
    return Lesson(
        title="Dag 1",
        language_code="no",
        narrator_voice=voices["narrator"],
        sections=[section],
        key_phrases=[KeyPhraseInfo(phrase="God morgen.", translation="Good morning.")],
    )


def test_an_azure_lessons_build_up_is_never_a_ladder_on_a_3_8_setting(on_v38):
    """No pin on an Azure lesson means no Gemini model at all, not the configured one:
    the router refuses a ladder for a voice that is not Gemini."""
    lesson = _norwegian_key_phrases()

    planned = _planned_requests(lesson, lesson.sections[0])

    assert planned
    assert all(request.ladder is None for _, request in planned)


@pytest.mark.ffmpeg
async def test_an_azure_lesson_renders_with_no_ladder_on_a_3_8_setting(on_v38, tmp_path):
    from io import BytesIO

    import numpy as np
    import soundfile as sf

    from app.audio.pause_calculator import NaturalPauseCalculator
    from app.audio.renderer import LessonRenderer
    from app.languages import get_preprocessor

    asked: list[dict] = []

    class RecordingTTS:
        async def synthesize(self, text, voice_id, output_path, **kw):
            asked.append(kw)
            buf = BytesIO()
            sf.write(buf, np.zeros((2205, 1), dtype="float32"), 11025, format="WAV", subtype="PCM_16")
            output_path.write_bytes(buf.getvalue())

    renderer = LessonRenderer(
        tts=RecordingTTS(), preprocessors={"no": get_preprocessor("no")}, pause_calculator=NaturalPauseCalculator()
    )

    await renderer.render(_norwegian_key_phrases(), None, section_paths=[tmp_path / "s0.wav"])

    assert asked
    assert all(kw.get("ladder") is None for kw in asked)


# --- review 2026-12-18 F1/F2: the model is decided at import, before anything reads it ------------


def _ceb_story(*, cards: bool) -> dict:
    story = {
        "title": "Visiting Mr. Abaya (Wolff 1, part 1)",
        "key_phrases": [{"phrase": "Maayong buntag.", "translation": "Good morning."}],
        "scenes": [
            {
                "label": "At the door.",
                "lines": [{"speaker": "female-1", "text": "Maayong buntag.", "translation": "Good morning."}],
            }
        ],
        "dialogue_glosses": [{"word": "maayong", "translation": "good"}, {"word": "buntag", "translation": "morning"}],
    }
    if cards:
        story["cards"] = {"set": "wolff-01b", "items": []}
    return story


def test_import_takes_the_storys_model_first(on_v38):
    from app.audio.model_pin import import_gemini_model
    from app.storage.store import ContentStore

    store = ContentStore()
    store.save_lesson("old", "wolff", 1, _story_lesson("wolff-01b", LEGACY_GEMINI_MODEL))
    assert import_gemini_model(store, {**_ceb_story(cards=True), "gemini_model": V38}, "old") == V38


def test_a_reimport_with_no_card_list_keeps_the_replaced_lessons_model(on_v38):
    """F1: days 1, 3 and 4 (Wolff 1 part 1, Wolff 2 parts 1-2) have no card list."""
    from app.audio.model_pin import import_gemini_model
    from app.storage.store import ContentStore

    store = ContentStore()
    old = _key_phrase_lesson(LEGACY_GEMINI_MODEL)
    store.save_lesson("old", "wolff", 1, old)
    assert import_gemini_model(store, _ceb_story(cards=False), "old") == LEGACY_GEMINI_MODEL


def test_a_new_story_with_a_card_list_takes_the_lists_model(on_v38):
    from app.audio.model_pin import import_gemini_model
    from app.storage.store import ContentStore

    store = ContentStore()
    store.save_lesson("old", "wolff", 2, _story_lesson("wolff-01b", LEGACY_GEMINI_MODEL))
    assert import_gemini_model(store, _ceb_story(cards=True), None) == LEGACY_GEMINI_MODEL


def test_control_a_new_story_of_a_new_list_is_left_to_the_setting(on_v38):
    from app.audio.model_pin import import_gemini_model
    from app.storage.store import ContentStore

    assert import_gemini_model(ContentStore(), _ceb_story(cards=False), None) is None


def _ceb_import_app():
    from app.generation.pipeline import LessonPipeline
    from app.languages import get_language
    from app.llm.activity import ActivityLog
    from app.main import app
    from app.models.curriculum import Curriculum, CurriculumDay
    from app.srs.database import SRSDatabase
    from app.storage.store import ContentStore

    store = ContentStore(":memory:")
    day = CurriculumDay(day=1, title="d", focus="f", learning_objective="o", collocations=[])
    store.save_curriculum("wolff", Curriculum(id="wolff", topic="t", language_code="ceb", cefr_level="A1", days=[day]))
    app.state.content_store = store
    app.state.language = get_language("ceb")
    app.state.srs_db = SRSDatabase(":memory:")
    app.state.pipeline = LessonPipeline(
        story_generator=None,
        renderer=None,
        audio_dir=None,
        content_stores={"ceb": store},
        languages={"ceb": get_language("ceb")},
        srs_dbs={},
        activity_log=ActivityLog(maxlen=100),
        llm_client=None,
    )
    return app, store


async def test_the_import_route_stores_the_replaced_lessons_model_before_any_render(on_v38):
    """F1 + F2 at the route: the new lesson is pinned when it is published, so the card
    attach right after it and the first render both read 2.5."""
    from httpx import ASGITransport, AsyncClient

    from app.generation.story import build_lesson_from_story
    from app.languages import get_language

    app, store = _ceb_import_app()
    old = build_lesson_from_story(_ceb_story(cards=False), language=get_language("ceb"))
    old.gemini_model = LEGACY_GEMINI_MODEL
    store.save_lesson("old-1", "wolff", 1, old)
    body = {"curriculum_id": "wolff", "day": 1, "story": _ceb_story(cards=False), "replaces": "old-1"}
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.post("/api/story/import", json=body, headers={"X-TT-Language": "ceb"})

    assert resp.status_code == 201, resp.text
    assert store.get_lesson(resp.json()["id"]).gemini_model == LEGACY_GEMINI_MODEL


def test_the_file_import_keeps_the_days_lessons_model(on_v38):
    """The CLI import (lesson_io.import_lesson): the day's latest lesson is the one it replaces."""
    from app.generation.story import build_lesson_from_story
    from app.languages import get_language
    from app.storage.lesson_io import import_lesson

    _app, store = _ceb_import_app()
    old = build_lesson_from_story(_ceb_story(cards=False), language=get_language("ceb"))
    old.gemini_model = LEGACY_GEMINI_MODEL
    store.save_lesson("old-1", "wolff", 1, old)

    _id, lesson = import_lesson(
        store, {"curriculum_id": "wolff", "day": 1, "story": _ceb_story(cards=False)}, get_language("ceb")
    )

    assert lesson.gemini_model == LEGACY_GEMINI_MODEL
