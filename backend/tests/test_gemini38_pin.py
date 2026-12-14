"""A Wolff 3 lesson is pinned to gemini-3.8 at import, and its cards' TTS follows that pin (tunatale-tegj.5).

Design § 2.5 and § 9.1 (the owner's option A): the configured model stays 2.5;
a lesson file names its model (``story.gemini_model``) and the import pins it.
A word card minted from that lesson records its card set, as sentence and drill
cards already do, and the card-audio pre-stage renders it under the set's pin.
"""

from __future__ import annotations

import pytest

from app.audio.model_pin import card_set_gemini_model, pinned_model_now
from app.cards.media.audio_prestage import prestage_card_audio
from app.cards.media.pipeline import MediaResult
from app.generation.story import build_lesson_from_story
from app.languages import get_language
from app.srs.database import SRSDatabase
from app.srs.lesson_card_mint import mint_lesson_cards
from app.storage.lesson_io import validate_story
from app.storage.store import ContentStore

V38 = "gemini-3.8-flash-tts"


def _story(**extra) -> dict:
    return {
        "title": "Wolff 3 Basic Sentences, part 1",
        "key_phrases": [{"phrase": "Maayong buntag.", "translation": "Good morning."}],
        "cards": {
            "set": "wolff-3-1",
            "items": [{"kind": "word", "form": "baay", "translation": "house"}],
        },
        **extra,
    }


# --- pin at import -------------------------------------------------------------


def test_a_story_that_names_its_model_builds_a_lesson_pinned_to_it():
    lesson = build_lesson_from_story(_story(gemini_model=V38), language=get_language("ceb"))
    assert lesson.gemini_model == V38


def test_a_story_that_names_no_model_leaves_the_lesson_unpinned():
    assert build_lesson_from_story(_story(), language=get_language("ceb")).gemini_model is None


@pytest.mark.parametrize("value", ["gemini-9-tts", "", 38])
def test_a_story_naming_an_unknown_model_is_refused(value):
    with pytest.raises(ValueError, match="gemini_model"):
        validate_story(_story(gemini_model=value))


def test_both_known_models_validate():
    validate_story(_story(gemini_model=V38))
    validate_story(_story(gemini_model="gemini-2.5-flash-tts"))


# --- a card set's model --------------------------------------------------------


@pytest.fixture
def store(tmp_path):
    s = ContentStore(str(tmp_path / "content.db"))
    yield s
    s.close()


def _save(store: ContentStore, lesson_id: str, story: dict, day: int = 1) -> None:
    lesson = build_lesson_from_story(story, language=get_language("ceb"))
    lesson.generation_metadata["story"] = story
    store.save_lesson(lesson_id, "wolff", day, lesson)


def test_a_card_set_takes_the_model_of_its_lesson(store):
    _save(store, "w3-1", _story(gemini_model=V38))
    _save(store, "w2-1", {**_story(), "cards": {"set": "wolff-2-1", "items": []}}, day=2)

    assert card_set_gemini_model(store, "wolff-3-1") == V38
    assert card_set_gemini_model(store, "wolff-2-1") is None
    assert card_set_gemini_model(store, "no-such-set") is None


# --- the word card records its set; the pre-stage pins it -----------------------


@pytest.fixture
def db():
    database = SRSDatabase(":memory:")
    yield database
    database.close()


@pytest.fixture(autouse=True)
def _media_dir(tmp_path, monkeypatch):
    monkeypatch.setattr("app.cards.media.vocab_media._MEDIA_DIR", tmp_path / "media")
    monkeypatch.setattr("app.config.settings.sync_log", str(tmp_path / "sync.log"))


def test_a_minted_word_card_records_its_card_set(db):
    mint_lesson_cards(db, "ceb", _story(gemini_model=V38))
    assert db.get_collocation("baay").syntactic_unit.source_lesson_id == "wolff-3-1"


async def test_the_pre_stage_renders_a_cards_tts_under_its_lessons_pin(db, store):
    _save(store, "w3-1", _story(gemini_model=V38))
    mint_lesson_cards(db, "ceb", _story(gemini_model=V38))
    seen: list[tuple[str, str | None]] = []

    async def fetch(word, english, **kwargs):
        seen.append((word, pinned_model_now()))
        return MediaResult(audio_bytes=b"MP3", audio_source="tts")

    await prestage_card_audio(db, language_code="ceb", limit=5, fetch_fn=fetch, store=store)

    assert seen == [("baay", V38)]


async def test_without_a_store_or_a_set_nothing_is_pinned(db, store):
    mint_lesson_cards(db, "ceb", {**_story(), "cards": {"set": "wolff-2-1", "items": _story()["cards"]["items"]}})
    seen: list[str | None] = []

    async def fetch(word, english, **kwargs):
        seen.append(pinned_model_now())
        return None

    await prestage_card_audio(db, language_code="ceb", limit=5, fetch_fn=fetch, store=store)
    await prestage_card_audio(db, language_code="ceb", limit=5, fetch_fn=fetch)

    assert seen == [None, None]
