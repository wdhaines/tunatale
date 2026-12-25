"""Story generation endpoints."""

from __future__ import annotations

import logging
from typing import Literal

from fastapi import APIRouter, HTTPException, Request

from app.api import app_state
from app.api._serializers import serialize_lesson
from app.api.models import (
    GenerateStoryRequest,
    GenerateStoryResponse,
    GetStoryPromptResponse,
    ImportLessonRequest,
    ImportStoryResponse,
    LessonResponse,
    LessonSourceResponse,
    ReglossLessonResponse,
)
from app.audio.model_pin import import_gemini_model
from app.config import settings
from app.generation.course_level import day_level
from app.generation.glossing import ensure_dialogue_glosses
from app.generation.json_parsing import parse_json_object
from app.generation.key_phrase_repeats import drop_taught_key_phrases
from app.generation.publishing import CurriculumDayTarget, publish_lesson
from app.generation.story import (
    StoryGenerationError,
    build_lesson_from_story,
    build_story_prompts,
    with_glosses_from,
)
from app.models.lesson import Lesson
from app.models.strategy import ContentStrategy
from app.srs.lesson_card_mint import (
    attach_lesson_card_audio,
    day_was_studied,
    drill_suggestions,
    fill_deck_cue_context,
    lesson_card_rows,
    mint_lesson_cards,
    update_listed_lines,
    update_unlisted_lines,
)
from app.srs.sentence_lines import has_mined_lines, line_set
from app.storage.lesson_io import export_lesson, validate_story
from app.storage.user_dbs import pipeline_user_id

_logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/story", tags=["generation"])


def _injected_lemmatizer(request: Request) -> dict[str, object]:
    """Lemmatizer overrides from app state, or ``{}`` to resolve for real.

    The same seam ``annotate_chunk_upos_for_lesson`` already exposes as keyword
    arguments, reached the way every other dependency in this app is reached.
    Resolving for real loads Stanza, which the default gate deliberately does
    not run (``--run-stanza``), so without an injection point the ordering these
    endpoints depend on can only be checked by mocking into ``app.`` — which the
    mock-boundary rule forbids, and rightly: the fix is a seam, not a patch.
    """
    lemmatizer = app_state.lemmatizer(request)
    if lemmatizer is None:
        return {}
    return {"lemmatizer": lemmatizer, "model_version": app_state.model_version(request)}


@router.post("/generate", status_code=201, response_model=GenerateStoryResponse)
async def generate_story(body: GenerateStoryRequest, request: Request):
    store = request.state.content_store
    curriculum = store.get_curriculum(body.curriculum_id)
    if curriculum is None:
        raise HTTPException(status_code=404, detail="Curriculum not found")

    days = [d for d in curriculum.days if d.day == body.day]
    if not days:
        raise HTTPException(status_code=404, detail=f"Day {body.day} not found in curriculum")

    curriculum_day = days[0]
    strategy = ContentStrategy[body.strategy]
    language = request.state.language
    generator = request.app.state.story_generator

    try:
        lesson = await generator.generate(
            curriculum_day=curriculum_day,
            language=language,
            strategy=strategy,
            cefr_level=day_level(curriculum, curriculum_day, store=store, srs_db=request.state.srs_db).level,
            srs_db=request.state.srs_db,
            review_pressure=curriculum.review_pressure(body.review_pressure),
            content_store=store,
            curriculum_id=body.curriculum_id,
            owner=request.state.is_owner,
        )
    except StoryGenerationError as e:
        # Malformed LLM output — nothing persisted; the user retries.
        raise HTTPException(status_code=502, detail=str(e)) from e

    # request.state, NOT request.app.state (bd tunatale-pf4i). main.py:181 binds
    # app.state.srs_db to the DEFAULT language once at startup; main.py:310 resolves
    # request.state.srs_db per request from X-TT-Language. `store` and `language` in
    # this same handler already read request.state — reading app.state here
    # annotated and prewarmed the WRONG language's deck on any non-default-language
    # request, silently, because both are text-keyed caches.
    srs_db = getattr(request.state, "srs_db", None)

    # UPOS (awaited, pre-write), write, prewarm and render scheduling all live in
    # publish_lesson; its module docstring explains why the ordering is load-bearing.
    lesson_id = await publish_lesson(
        lesson,
        target=CurriculumDayTarget(
            store=store,
            language_code=request.state.language_code,
            curriculum_id=body.curriculum_id,
            day=body.day,
            pipeline=app_state.pipeline(request),
            user_id=pipeline_user_id(request.state),
        ),
        srs_db=srs_db,
        lemmatizer_kwargs=_injected_lemmatizer(request),
        replace=False,
        llm=app_state.llm(request),
    )

    sections = [{"type": s.section_type.value, "phrase_count": len(s.phrases)} for s in lesson.sections]
    return {
        "id": lesson_id,
        "title": lesson.title,
        "sections": sections,
    }


@router.post("/import", status_code=201, response_model=ImportStoryResponse)
async def import_story(body: ImportLessonRequest, request: Request):
    """Rebuild a Lesson from an edited Story-JSON file (docs/lesson-authoring.md).

    Same shape as generate_story's response, plus `warnings` (e.g. a speaker
    missing from the voice map, which would silently fall back to the narrator).
    """
    store = request.state.content_store
    if store.get_curriculum(body.curriculum_id) is None:
        raise HTTPException(status_code=404, detail="Curriculum not found")

    language = request.state.language
    if body.raw is not None:
        try:
            story = parse_json_object(body.raw)
        except ValueError as e:
            raise HTTPException(status_code=422, detail=str(e)) from e
    else:
        story = body.story  # guaranteed non-None by model validator

    # The exported prompt is byte-identical to the generate-path prompt, so it no
    # longer asks for dialogue_glosses either (bd tunatale-yet7). Without this a
    # pasted story would build a lesson with no hover translations at all. A story
    # pasted WITH glosses — an older prompt, or hand-added — skips the call.
    await ensure_dialogue_glosses(story, app_state.llm(request), language)

    try:
        # Validate and rebuild BEFORE writing — the same derivation import_lesson
        # used, minus its write. publish_lesson runs UPOS before its single
        # write, so the old write-then-rewrite (import_lesson wrote, then a
        # second write persisted the tags) is gone.
        validate_story(story, language=language)
        if story.get("cards"):
            # A cue another card shares carries the lines before it (tunatale-fo9q): written
            # into the list the lesson stores, so every later mint and update reads it there.
            fill_deck_cue_context(
                getattr(request.state, "srs_db", None), request.state.language_code, story, store=store
            )
            validate_story(story, language=language)
        curriculum = store.get_curriculum(body.curriculum_id)
        review_words = curriculum.review_request(body.day) if curriculum is not None else ()
        story = drop_taught_key_phrases(store, body.curriculum_id, body.day, story, language.code)
        lesson = build_lesson_from_story(story, language=language, review_words=review_words)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e

    # request.state, NOT request.app.state (bd tunatale-pf4i): main.py:310
    # resolves request.state.srs_db per request from X-TT-Language; reading
    # app.state here annotated and prewarmed the WRONG language's deck on any
    # non-default-language request.
    srs_db = getattr(request.state, "srs_db", None)

    # The day's mined sentence lines keep their keys across the import (PR #449 review F1):
    # every import is a new lesson id, and a lesson with no card list keys its lines by it.
    _carry_line_set(store, srs_db, body, story, lesson)
    # Pinned before publishing: the card attach below and the first render read it (review 2026-12-18 F1, F2).
    lesson.gemini_model = import_gemini_model(store, story, body.replaces)

    lesson_id = await publish_lesson(
        lesson,
        target=CurriculumDayTarget(
            store=store,
            language_code=request.state.language_code,
            curriculum_id=body.curriculum_id,
            day=body.day,
            pipeline=app_state.pipeline(request),
            user_id=pipeline_user_id(request.state),
        ),
        srs_db=srs_db,
        lemmatizer_kwargs=_injected_lemmatizer(request),
        replace=False,
        llm=app_state.llm(request),
    )

    # A corrected scene line moves the blanks mined on it, as the study pass does for the
    # list's own lines (review F2). Only an import changes a line's text.
    if srs_db is not None and body.replaces is not None:
        if story.get("cards"):
            update_listed_lines(srs_db, story)
        update_unlisted_lines(srs_db, lesson, lesson_id)

    # A card list for a day already studied mints now (tunatale-h0q3.43): the
    # import is a new lesson id, so the day's earlier listen is what counts.
    # Otherwise the cards wait for this lesson's own "I listened".
    if story.get("cards") and srs_db is not None and day_was_studied(srs_db, store, body.curriculum_id, body.day):
        # Not the drill cards the deck lacks: they wait for the day's budget, and the sync's
        # waiting_drills phase brings them a few a day (tunatale-h0q3.117).
        waiting = frozenset(card.unit.disambig_key for card, _ in drill_suggestions(srs_db, story))
        mint_lesson_cards(srs_db, request.state.language_code, story, skip=waiting)
        attach_lesson_card_audio(
            srs_db,
            lesson_card_rows(srs_db, story),
            lesson,
            language.tts_voice_map,
            cache_dir=settings.tts_cache_dir,
            media_dir=settings.media_dir,
        )

    sections = [{"type": s.section_type.value, "phrase_count": len(s.phrases)} for s in lesson.sections]
    return {
        "id": lesson_id,
        "title": lesson.title,
        "sections": sections,
    }


def _carry_line_set(store, srs_db, body: ImportLessonRequest, story: dict, lesson: Lesson) -> None:
    """Key an edited lesson's lines as the lesson it corrects (``body.replaces``) keys them.

    Only an edit carries (PR #449 review G1): a new story for the day has other lines,
    and keeping their keys would move mined cards onto unrelated sentences. With no
    card list, the lesson carries that line set. A list must use it as its ``set`` when
    lines under it hold mined rows: any other set would make those lines a second
    "TT Sentence" note in Anki. Refused loudly (422), naming the set to use.
    """
    if body.replaces is None:
        return
    row = store.get_lesson_row(body.replaces)
    if row is None or row["curriculum_id"] != body.curriculum_id or row["day"] != body.day:
        raise HTTPException(status_code=422, detail=f"replaces: {body.replaces!r} is not a lesson of this day")
    current_set = line_set(Lesson.from_json(row["data_json"]), body.replaces)
    cards = story.get("cards")
    if not cards:
        lesson.generation_metadata["line_set"] = current_set
        return
    if cards["set"] != current_set and srs_db is not None and has_mined_lines(srs_db, current_set):
        raise HTTPException(
            status_code=422,
            detail=(
                f"cards.set must be {current_set!r}: the learner mined sentence cards on this day's lines "
                f"(sent:{current_set}:…), and another set would give those lines a second note in Anki"
            ),
        )


@router.get("/prompt", status_code=200, response_model=GetStoryPromptResponse)
async def get_story_prompt(
    request: Request,
    curriculum_id: str,
    day: int,
    strategy: Literal["WIDER", "DEEPER", "REVIEW"] = "WIDER",
    review_pressure: Literal["NATURAL", "BALANCED", "INSISTENT"] | None = None,
):
    """Export the exact prompts that the generate path would send to the LLM."""
    store = request.state.content_store
    curriculum = store.get_curriculum(curriculum_id)
    if curriculum is None:
        raise HTTPException(status_code=404, detail="Curriculum not found")

    days = [d for d in curriculum.days if d.day == day]
    if not days:
        raise HTTPException(status_code=404, detail=f"Day {day} not found in curriculum")

    language = request.state.language
    prompts = build_story_prompts(
        days[0],
        language,
        ContentStrategy[strategy],
        day_level(curriculum, days[0], store=store, srs_db=request.state.srs_db).level,
        srs_db=request.state.srs_db,
        review_pressure=curriculum.review_pressure(review_pressure),
        content_store=store,
        curriculum_id=curriculum_id,
        owner=request.state.is_owner,
    )
    # A write on a GET, deliberately: recording what an EXPORT handed out is
    # part of exporting it, and this is the only moment the requested set exists
    # on the manual path. Re-exporting simply overwrites (bd tunatale-g4c9).
    curriculum.record_review_request(day, prompts.review_words)
    curriculum.record_practice_request(day, prompts.practice)
    store.save_curriculum(curriculum_id, curriculum)
    return {"system_prompt": prompts.system_prompt, "user_prompt": prompts.user_prompt}


@router.get("/{lesson_id}/source", status_code=200, response_model=LessonSourceResponse)
async def get_lesson_source(lesson_id: str, request: Request):
    """Export a lesson as its editable, self-describing Story-JSON file."""
    store = request.state.content_store
    try:
        return export_lesson(store, lesson_id)
    except KeyError:
        raise HTTPException(status_code=404, detail="Lesson not found") from None


@router.get(
    "/{lesson_id}",
    status_code=200,
    response_model=LessonResponse,
)
async def get_lesson(lesson_id: str, request: Request):
    store = request.state.content_store
    row = store.get_lesson_row(lesson_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Lesson not found")
    lesson = Lesson.from_json(row["data_json"])
    return serialize_lesson(
        lesson_id, lesson, day=row["day"], srs_db=request.state.srs_db, store=store, owner=request.state.is_owner
    )


@router.post("/{lesson_id}/regloss", status_code=200, response_model=ReglossLessonResponse)
async def regloss_lesson_story(lesson_id: str, request: Request):
    """Re-run the gloss pass on a stored lesson's story.

    Lessons can be stored with zero hover translations when
    ``ensure_dialogue_glosses`` degrades. This repairs them in place — only
    ``dialogue_glosses`` inside the story blob is replaced, then the lesson is
    rebuilt through the same derivation the import route uses.

    ⚠️ Uses ``update_lesson_data``, NEVER ``save_lesson``: the latter is
    ``INSERT OR REPLACE``, which assigns a NEW rowid and resets ``created_at``.
    ``get_lesson_days`` surfaces only ``MAX(rowid)``, so a regloss written that
    way would leave the previous row invisible-but-present — manufacturing the
    duplicate-row condition tracked as bd tunatale-326c.
    """
    store = request.state.content_store
    row = store.get_lesson_row(lesson_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Lesson not found")

    stored = Lesson.from_json(row["data_json"])
    lesson = stored
    story = lesson.generation_metadata.get("story")
    if story is None:
        raise HTTPException(
            status_code=409,
            detail="This lesson has no stored story to re-gloss",
        )

    story.pop("dialogue_glosses", None)
    language = request.state.language
    await ensure_dialogue_glosses(story, app_state.llm(request), language)

    try:
        validate_story(story, language=language)
        curriculum = store.get_curriculum(row["curriculum_id"])
        review_words = curriculum.review_request(row["day"]) if curriculum is not None else ()
        lesson = with_glosses_from(stored, build_lesson_from_story(story, language=language, review_words=review_words))
    except (StoryGenerationError, ValueError) as e:
        raise HTTPException(status_code=422, detail=str(e)) from e

    store.update_lesson_data(lesson_id, lesson)

    metadata = lesson.generation_metadata
    warnings: list[str] = []
    if metadata.get("gloss_entry_count") == 0:
        warnings.append("This lesson has no hover translations")
    return {
        "id": lesson_id,
        "gloss_entry_count": metadata.get("gloss_entry_count", 0),
        "warnings": warnings,
    }
