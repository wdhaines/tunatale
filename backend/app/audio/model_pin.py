"""Which Gemini TTS model a lesson is rendered with (tunatale-tegj.4).

Google retires gemini-2.5-flash-tts on 2027-06-15. The owner's rule
(2026-12-09) is one model per lesson: lessons before the cutoff keep their 2.5
takes for good, lessons after it are wholly on the new model, and no lesson
mixes the two. So the model is a property of the lesson
(``Lesson.gemini_model``), and this module is where it is decided and applied:

- **Backfill.** Every lesson stored before the pin existed was rendered on
  :data:`LEGACY_GEMINI_MODEL`; the store writes that into each such lesson that
  has a Gemini voice when it opens (``ContentStore._pin_legacy_gemini_models``).
- **First render.** An unpinned lesson takes the configured model the first time
  it renders, and keeps it (:func:`pin_lesson_gemini_model`).
- **Render.** While a lesson renders, its model is pinned here
  (:func:`pinned_model`), and the Gemini adapter sends and caches under it.

A context variable rather than an argument through ``TTSService.synthesize``:
the slicer, the title and every section's clips all synthesize inside one
render, every asyncio task a render starts inherits the pin, and a card render
running beside it in another task does not see it. Outside a lesson (card
audio, a review session) nothing is pinned, and the adapter's own model, the
configured one, is used.

Kept free of the adapter's imports (google-auth, httpx), because the store needs
it on every open.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import date
from typing import TYPE_CHECKING, Any

from app.audio.tts_router import provider_for

if TYPE_CHECKING:
    from app.models.lesson import Lesson
    from app.storage.store import ContentStore

# The model every lesson rendered before the pin existed was rendered with. Its
# cache keys must never change (tests/test_gemini_model_pin.py pins four digests).
LEGACY_GEMINI_MODEL = "gemini-2.5-flash-tts"

# The first day each model stops answering (Google's email, read 2026-12-09:
# from June 15, 2027, requests 404). From that day a lesson pinned to it can
# only play what it has cached.
GEMINI_MODEL_RETIRES: dict[str, date] = {LEGACY_GEMINI_MODEL: date(2027, 6, 15)}

# The models served by the generateContent adapter (``app.audio.gemini38_tts``,
# tunatale-tegj.5) rather than by Cloud TTS's text:synthesize.
V38_MODELS = frozenset({"gemini-3.8-flash-tts"})


def is_v38_model(model: str | None) -> bool:
    """Whether *model* renders through the 3.8 adapter. ``None`` (no Gemini model) never does."""
    return model in V38_MODELS


def effective_gemini_model(model: str | None) -> str:
    """The model a GEMINI clip pinned to *model* is said by: the pin, else the configured one.

    For a clip already known to be in a Gemini voice. "Not pinned" means the
    configured model there (tunatale-tegj.8); read as 2.5, it planned 2.5-shaped
    requests and looked up takes under keys no file has once the setting moved
    to 3.8. The adapter's own fallback (``GeminiTTSService.current_model``) is
    the same setting, so the two always agree.
    """
    if model is not None:
        return model
    from app.config import settings

    return settings.gemini_tts_model


def gemini_model_for(model: str | None, voices: Iterable[Any]) -> str | None:
    """The Gemini model clips in *voices* pinned to *model* are planned for, or ``None``.

    A pin is its own model. No pin is the configured model when any of *voices*
    is a Gemini voice (a lesson not rendered yet, card or review audio), and no
    model at all otherwise: an Azure lesson is never planned as 3.8, whose
    ladders the router refuses for a voice that is not Gemini.
    """
    if model is not None:
        return model
    return effective_gemini_model(None) if _uses_gemini(voices) else None


# What a lesson file may name as its model (``story.gemini_model``).
KNOWN_GEMINI_MODELS = frozenset({LEGACY_GEMINI_MODEL, *V38_MODELS})


def card_set_gemini_model(store: ContentStore, card_set: str) -> str | None:
    """The model the lesson whose card list is *card_set* is pinned to, or ``None``.

    A card's TTS follows its source lesson's pin (tunatale-tegj.5, owner option
    A): a word card minted from a 3.8 lesson renders on 3.8. The newest pinned
    lesson of the set wins, since a re-import is a new lesson id of the same
    list; one not rendered yet has no pin and is passed over (tunatale-tegj.8).
    """
    model = None
    for _id, _curriculum, _day, lesson in store.list_lessons():
        cards = (lesson.generation_metadata.get("story") or {}).get("cards") or {}
        if cards.get("set") == card_set and lesson.gemini_model is not None:
            model = lesson.gemini_model
    return model


def import_gemini_model(store: ContentStore, story: dict, replaces: str | None) -> str | None:
    """The model an imported lesson is pinned to when it is stored, or ``None`` to leave it to its first render.

    Decided at import, before anything reads the lesson (review 2026-12-18 F1, F2): a
    studied day's import attaches its card audio right after publishing, before any
    render, and an unpinned lesson's takes are planned and looked up under the setting.
    In order: the model the story names; else the pin of the lesson it replaces (a
    Wolff 1-2 day with no card list, re-imported after the switch, stays on 2.5); else
    its card list's (``card_set_gemini_model``). A new story of a new list gets
    ``None``, and its first render pins the setting (``pin_lesson_gemini_model``).
    """
    if story.get("gemini_model"):
        return story["gemini_model"]
    if replaces is not None:
        replaced = store.get_lesson(replaces)
        if replaced is not None and replaced.gemini_model is not None:
            return replaced.gemini_model
    card_set = (story.get("cards") or {}).get("set")
    return card_set_gemini_model(store, card_set) if card_set else None


# (model, the lesson's title) while a lesson renders.
_PIN: ContextVar[tuple[str, str] | None] = ContextVar("gemini_model_pin", default=None)


@contextmanager
def pinned_model(model: str | None, lesson: str) -> Iterator[None]:
    """Render *lesson*'s clips with *model* for the length of the block.

    *lesson* names the lesson in the error a retired model raises. ``None``
    pins nothing: the adapter's own model is used, as outside any lesson.
    """
    if model is None:
        yield
        return
    token = _PIN.set((model, lesson))
    try:
        yield
    finally:
        _PIN.reset(token)


def pinned_model_now() -> str | None:
    """The model pinned by the lesson rendering now, or ``None``."""
    pin = _PIN.get()
    return pin[0] if pin is not None else None


def _is_gemini(voice: Any) -> bool:
    """A voice id the router sends to Gemini. Anything the router refuses is not:
    it is refused again, naming itself, when the lesson renders."""
    try:
        return isinstance(voice, str) and provider_for(voice) == "gemini"
    except ValueError:
        return False


def _uses_gemini(voices: Iterable[Any]) -> bool:
    return any(_is_gemini(v) for v in voices)


def lesson_uses_gemini(lesson: Lesson) -> bool:
    """Whether any clip of *lesson* (its title included) is said by a Gemini voice."""
    return _uses_gemini([lesson.narrator_voice, *(p.voice_id for s in lesson.sections for p in s.phrases)])


def stored_lesson_uses_gemini(data: dict) -> bool:
    """:func:`lesson_uses_gemini` on a lesson's stored JSON, for the store's backfill.

    Read from the raw dict rather than through ``Lesson.from_json`` so the backfill
    rewrites only the one key and never re-serialises a lesson body it opened.
    """
    voices = [data.get("narrator_voice")]
    for section in data.get("sections") or []:
        voices.extend(phrase.get("voice_id") for phrase in section.get("phrases") or [])
    return _uses_gemini(voices)


def pin_lesson_gemini_model(store: ContentStore, lesson_id: str, lesson: Lesson) -> str | None:
    """The model *lesson* renders with, pinned on its first render: its card list's, else the configured one.

    Stored before anything is synthesized, so a render that fails half-way
    leaves the lesson on the model its cached clips were made with. Nothing is
    pinned for a lesson with no Gemini voice, nor for one that is not a stored
    lesson (a review session): those render with the adapter's own model.
    """
    if lesson.gemini_model is not None:
        return lesson.gemini_model
    if not lesson_uses_gemini(lesson):
        return None
    stored = store.get_lesson(lesson_id)
    if stored is None:
        return None
    if stored.gemini_model is not None:
        # The caller's copy is stale (read before the backfill, or built fresh):
        # the stored pin stands, and is never re-pinned to today's setting.
        lesson.gemini_model = stored.gemini_model
        return lesson.gemini_model
    # A re-import is a new lesson id of the same card list: it keeps the list's
    # model, so a Wolff 1-2 fix re-imported after the switch stays on 2.5
    # (tunatale-tegj.8). Only a lesson of no earlier list takes the setting.
    card_set = ((stored.generation_metadata.get("story") or {}).get("cards") or {}).get("set")
    model = card_set_gemini_model(store, card_set) if card_set else None
    stored.gemini_model = lesson.gemini_model = effective_gemini_model(model)
    store.update_lesson_data(lesson_id, stored)
    return lesson.gemini_model
