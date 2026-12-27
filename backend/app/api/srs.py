"""SRS state and review endpoints."""

from __future__ import annotations

import dataclasses
import datetime
import json
import logging
import re
from collections import Counter
from collections.abc import Callable, Mapping
from datetime import timedelta
from typing import NamedTuple

import anyio
from fastapi import APIRouter, BackgroundTasks, HTTPException, Request, Response
from fastapi.responses import FileResponse, JSONResponse

from app.api import app_state
from app.api.models import (
    BackfillTranslationsResponse,
    BulkDeleteRequest,
    BulkDeleteResponse,
    CreateBaseCardRequest,
    CreateCardResponse,
    CreateItemRequest,
    CreateSenseCardRequest,
    DrillFeedbackResponse,
    DrillRequest,
    DueCollocationsResponse,
    IgnoreLemmaRequest,
    ImportListensRequest,
    ImportListensResponse,
    InflectionClozeRequest,
    LessonTranscriptResponse,
    ListensResponse,
    ListItemsResponse,
    NewCollocationsResponse,
    ProductionRequestResponse,
    ProposeClozeResponse,
    QueueStatsResponse,
    ReviewQueueResponse,
    SetClozeSentenceRequest,
    SetClozeSentenceResponse,
    SetStateRequest,
    SrsItemResponse,
    SrsStatsResponse,
    StatusResponse,
    SuspendRequest,
    TranslateMissingResponse,
    TranslateRequest,
    TranslateResponse,
    UndoGradeResponse,
    UntrackItemResponse,
    UpdateItemRequest,
)
from app.audio.affix_card_audio import synthesize_drill_card_audio
from app.audio.cloze_tts import synthesize_cloze_audios
from app.audio.tts_router import provider_for
from app.cards.field_map import upos_for_disambig
from app.cards.media.langeek import base_forms
from app.cards.pronoun_picture import load_senses, merged_card, pronoun_gloss, second_sense_for
from app.cards.spatial_picture import spatial_gloss
from app.cards.vocab_notetype import ALSO_FIELD
from app.common.guid import compute_guid
from app.config import settings
from app.generation.grammar_lesson import contrast_cards
from app.languages import (
    card_surface_variants,
    chart_card_html,
    dictionary_gloss,
    format_vocab_headword,
    get_gender_article,
    get_language,
    get_lemma_plausible,
    get_tts_voice,
    known_language_codes,
    zipf_for,
)
from app.llm.call_sites import CallSite
from app.llm.cloze_quality import ClozeVerdict, generate_cloze_sentence, judge_cloze
from app.llm.translate import generate_word_gloss, translate_term
from app.models.lesson import KeyPhraseInfo, lesson_story, project_key_phrases, story_people
from app.models.srs_item import Direction, DirectionState, SRSItem, SRSState
from app.models.syntactic_unit import BackField, SyntacticUnit
from app.srs.affix_drill_card import mint_affix_drill_card
from app.srs.anki_mirror.queue_engine import assemble_review_queue
from app.srs.anki_mirror.queue_stats import (
    advance_learning_cutoff,
    build_live_load_balancer,
    effective_review_budget,
    new_card_budget_left,
    resolve_bury_new,
    resolve_col_crt,
    resolve_daily_new_cap,
    resolve_daily_review_cap,
    resolve_fsrs_params,
    resolve_learning_steps,
    resolve_new_cards_ignore_review_limit,
    resolve_relearning_steps,
)
from app.srs.anki_mirror.rollover import anki_day_bounds_utc_dt, anki_today, due_at_rollover_utc
from app.srs.collocation_matcher import match_spans
from app.srs.contrast_card import paradigm
from app.srs.drill_card import DrillCard, DrillView, drill_card, is_drill_key
from app.srs.feedback import rating_from_input
from app.srs.focus_card import FocusCard, focus
from app.srs.fsrs import Rating, build_revlog_row, schedule
from app.srs.function_words import (
    inflection_cloze_grammar,
    is_clozes_only_verb,
    is_function_word_for,
    make_cloze_text,
    make_morphology_cloze_text,
    normalize_sentence_key,
    uncloze_text,
)
from app.srs.gloss_definiteness import align_gloss_definiteness
from app.srs.gloss_verb_form import align_gloss_verb_form
from app.srs.grade_undo import UndoNotAvailable, record_grade_snapshot, undo_last_grade
from app.srs.lemmatizer import align_analyses, analyze_sentence_cached, get_lemmatizer, model_version_for
from app.srs.lesson_card_mint import attach_lesson_card_audio, lesson_card_rows, mint_lesson_cards
from app.srs.multiword import is_trapped_occurrence
from app.srs.note_assembly import review_note
from app.srs.sense_match import names_same_sense, sense_label
from app.srs.sentence_card import is_sentence_key, sentence_card
from app.srs.tokenizer import tokenize
from app.srs.transcript import (
    LemmaCard,
    TranscriptData,
    _build_inflection_index,
    _build_variant_index,
    build_phrase_index,
    choose_lemma_card,
    course_readings,
    extract_transcript,
    lesson_line_senses,
    line_readings,
    phrase_span_keys,
    resolve_via_inflection_index,
)

_logger = logging.getLogger(__name__)


def _balancer_add(
    balancer: object | None, *, card_id: int | None, note_id: int | None, interval: int, state: SRSState
) -> None:
    """Feed a just-graded card back into the live load-balancer histogram (Layer 55).

    Mirrors Anki's per-answer ``load_balancer.add_card`` so later grades in the
    same request see this one. No-op when the balancer is absent (LB off / pre-sync).
    A card left in (re)learning is never added: its revlog interval is a step, which
    is written in days once it reaches the next cutoff (``fsrs._compute_revlog_interval``)
    and would otherwise read as a review day.
    """
    if balancer is not None and state not in (SRSState.LEARNING, SRSState.RELEARNING):
        balancer.add_card(card_id or 0, note_id or 0, interval)


router = APIRouter(prefix="/api/srs", tags=["srs"])
# Resolved from the setting, not from __file__, so the serve side cannot drift
# from the import side (media/importer.py) — see Settings.media_dir. Read at
# import, matching the ~/.tunatale expanduser pattern: env is set before launch.
_MEDIA_DIR = settings.media_dir

# The lemmatizer is resolved per-request from the content's language_code, never a
# process-wide singleton — multi-language mode (settings.database_urls) serves both
# languages from one process, so a frozen import-time lemmatizer would analyze e.g.
# Norwegian transcripts with the Slovene model. See get_lemmatizer(language_code).

# Rating-word → Rating: the string→Rating seam for ``_apply_grade_now`` (Grade's Save).
_WORD_RATING_MAP: dict[str, Rating] = {
    "again": Rating.AGAIN,
    "hard": Rating.HARD,
    "good": Rating.GOOD,
    "easy": Rating.EASY,
}


def _direction_to_dict(ds: DirectionState) -> dict:
    result = {
        "state": ds.state.value,
        "due_at": ds.due_at.isoformat(),
        "stability": ds.stability,
        "difficulty": ds.difficulty,
        "reps": ds.reps,
        "lapses": ds.lapses,
        "last_review": ds.last_review.isoformat() if ds.last_review else None,
        "last_review_time_ms": ds.last_review_time_ms,
        "anki_card_id": ds.anki_card_id,
    }
    if ds.left is not None:
        result["left"] = ds.left
    return result


def _paradigm_dict(language_code: str, unit: SyntacticUnit) -> dict | None:
    """A contrast card's grid for the review screen, or ``None`` for every other card."""
    card = paradigm(language_code, unit)
    if card is None:
        return None
    return {
        "root": card.root,
        "english": card.english,
        "cells": [
            {"form": form, "english": english, "blank": i == card.blank} for i, (form, english) in enumerate(card.cells)
        ],
    }


def _focus_dict(language_code: str, unit: SyntacticUnit) -> dict | None:
    """A focus card's bold runs for the review screen, or ``None`` for every other card."""
    card = focus(language_code, unit)
    if card is None:
        return None
    return {
        "prompt": [{"text": text, "bold": bold} for text, bold in card.prompt_parts()],
        "answer": [{"text": text, "bold": bold} for text, bold in card.answer_parts()],
    }


def _drill_dict(unit: SyntacticUnit, db, row_id: int) -> dict | None:
    """A drill card's step view for the review screen (tunatale-5i1p.4), or ``None`` for every other card.

    Built on every request from the steps the card's answers have passed
    (``count_steps_passed``), never stored: a learning answer leaves the step where it
    is, the graduating one moves it on, and a missed step stays until a review of it
    is not Again (tunatale-h0q3.73). The Grade page reads it; the Review card draws ``sentence_note``.
    """
    card = drill_card(unit)
    if card is None:
        return None
    return drill_view_dict(card.view(db.count_steps_passed(row_id)))


def drill_view_dict(view: DrillView) -> dict:
    """An ``ItemDrill``: what the Say it rows and the drill suggestions both draw (tunatale-h0q3.116)."""
    return {
        "kind": view.kind,
        "step": view.step + 1,
        "of": view.of,
        "cue": view.cue,
        "answer": view.answer,
        "english": view.english,
        "before": view.before,
        "before_cue": view.before_cue,
        "before_english": view.before_english,
        "before_cue_english": view.before_cue_english,
        "cue_english": view.cue_english,
        "parts": [{"text": part.text, "hidden": part.hidden} for part in view.parts],
        "choices": list(view.choices),
        "also": view.also,
        "who": view.who,
        "where": view.where,
        "picture_url": f"/api/srs/media/{view.picture}" if view.picture else None,
    }


def _audio_redraws(audio_source: str | None, language_code: str) -> bool:
    """Whether a fresh draw would give a different take (tunatale-mtmt).

    True for a Forvo recording, and for a Gemini take — both re-draw. An Azure
    (``*Neural``) take is deterministic: the same voice returns the same clip,
    so 'Sounds wrong?' is hidden for it (owner, 2026-12-06, option b).
    """
    if audio_source == "forvo":
        return True
    return audio_source == "tts" and provider_for(get_tts_voice(language_code)) == "gemini"


class _QueuePrefetch:
    """One review queue's per-card reads, made once for the whole queue (tunatale-xnv9.3).

    Media slots (:meth:`SRSDatabase.get_queue_media`) and the day-level directions
    (:meth:`SRSDatabase.day_level_directions`), which the serializer otherwise asked
    for card by card.
    """

    def __init__(self, db, ids: list[int]) -> None:
        self._media = db.get_queue_media(ids)
        self.day_level = db.day_level_directions(ids)

    def media(self, row_id: int) -> dict[str, str]:
        return self._media.get(row_id, {})


def _due_day_level(
    db, row_id: int, direction: Direction, ds: DirectionState | None, day_level: set | None = None
) -> bool:
    """Whether *ds*'s ``due_at`` names a day, not an instant: a (re)learning step Anki
    put in queue 3 (``db.day_level_directions``, Layer 109). A screen reads such a due
    by its UTC date, as it reads a review's; read as an instant, the 04:00-UTC
    representative showed the previous day west of UTC (PR #570 review F3). Review
    dues are always day-level and every reader already knows it, so this is False there.
    """
    if ds is None or ds.state not in (SRSState.LEARNING, SRSState.RELEARNING):
        return False
    if day_level is None:
        day_level = db.day_level_directions([row_id])
    return (row_id, direction) in day_level


def _tier(extra: BackField, same_front: bool) -> str:
    """Where *extra* renders. The Also line waits for the answer, except on a card whose front another shares."""
    return "answer" if extra.label == ALSO_FIELD and not same_front else extra.tier


def _item_to_dict(
    row_id: int,
    item: SRSItem,
    language_code: str,
    image_url: str | None = None,
    audio_url: str | None = None,
    ambiguous_surfaces: set[str] | None = None,
    homograph_surfaces: set[str] | None = None,
    same_front_ids: frozenset[int] | set[int] = frozenset(),
    *,
    db,
    prefetched: _QueuePrefetch | None = None,
) -> dict:
    """Serialize an SRSItem to a response dict.

    Single-template Anki notes (e.g., Basic phonics) have no production
    direction after migration v15→v16 — emit `null` rather than fabricating
    one. Flat back-compat fields read from recognition for vocab cards and
    from production for cloze cards (which have no recognition direction).
    """
    rec = item.directions.get(Direction.RECOGNITION)
    prod = item.directions.get(Direction.PRODUCTION)
    flat_dir = Direction.PRODUCTION if item.syntactic_unit.card_type == "cloze" else Direction.RECOGNITION
    flat_src = item.directions.get(flat_dir)
    flat: dict[str, object] = {
        "state": flat_src.state.value if flat_src else SRSState.NEW.value,
        "due_at": flat_src.due_at.isoformat() if flat_src else None,
        "stability": flat_src.stability if flat_src else 1.0,
        "difficulty": flat_src.difficulty if flat_src else 5.0,
        "reps": flat_src.reps if flat_src else 0,
        "lapses": flat_src.lapses if flat_src else 0,
        "last_review": flat_src.last_review.isoformat() if flat_src and flat_src.last_review else None,
        "due_day_level": _due_day_level(
            db, row_id, flat_dir, flat_src, prefetched.day_level if prefetched is not None else None
        ),
    }
    if item.syntactic_unit.card_type != "vocab":
        audio_source = None
    elif prefetched is not None:
        audio_source = prefetched.media(row_id).get("audio_source")
    else:
        audio_source = db.get_audio_source(row_id)
    return {
        "id": row_id,
        "text": item.syntactic_unit.text,
        "translation": item.syntactic_unit.translation,
        "word_count": item.syntactic_unit.word_count,
        **flat,
        "language_code": language_code,
        "guid": item.guid,
        "anki_note_id": item.anki_note_id,
        "directions": {
            "recognition": _direction_to_dict(rec) if rec else None,
            "production": _direction_to_dict(prod) if prod else None,
        },
        "card_type": item.syntactic_unit.card_type,
        "source_sentence": item.syntactic_unit.source_sentence,
        "source_sentence_translation": item.syntactic_unit.source_sentence_translation,
        "image_url": image_url,
        "audio_url": audio_url,
        "audio_redraws": _audio_redraws(audio_source, language_code),
        "grammar": item.syntactic_unit.grammar,
        "paradigm": _paradigm_dict(language_code, item.syntactic_unit),
        "focus": _focus_dict(language_code, item.syntactic_unit),
        "lesson_line": sentence_card(item.syntactic_unit) is not None,
        "drill": _drill_dict(item.syntactic_unit, db, row_id),
        "note": item.syntactic_unit.note,
        # Gender article (en/ei/et) — display-time prefix on the headword.
        "article": item.syntactic_unit.article,
        # Rich back-of-card fields (IPA, inflections, dictionary entry…), each
        # tagged with where it renders: summary (always visible), details
        # (collapsed disclosure), or deep (its own nested disclosure). Empty list
        # for cards without any.
        # The verb forms gain links into the chart as they are served (tunatale-h0q3.47);
        # the stored fields, which are the Anki note's, keep none.
        "extras": [
            {
                "label": e.label,
                "html": chart_card_html(language_code, e.html),
                "tier": _tier(e, row_id in same_front_ids),
            }
            for e in item.syntactic_unit.extras
        ],
        # Part of speech, shown ONLY when the surface is ambiguous across POS
        # (e.g. "fange" noun vs verb). Empty otherwise, so unambiguous cards
        # stay uncluttered. ``ambiguous_surfaces`` is None on endpoints that
        # don't compute it (single-item views) → no POS shown there.
        # A key that is not a word class is a SENSE key — the card's English
        # meaning ("time") — and printing it on the front answers the card
        # (bd tunatale-p7ak), so it is never shown.
        "pos": (
            item.syntactic_unit.disambig_key
            if ambiguous_surfaces is not None
            and item.syntactic_unit.text.casefold() in ambiguous_surfaces
            and upos_for_disambig(item.syntactic_unit.disambig_key) is not None
            else ""
        ),
        # What tells two cards with one spelling apart without answering either:
        # the sentence each was met in (the user, 2026-10-06). Empty for a card
        # with its spelling to itself, and for one that carries no sentence.
        "context_sentence": (
            item.syntactic_unit.source_sentence
            if homograph_surfaces is not None
            and item.syntactic_unit.card_type == "vocab"
            and item.syntactic_unit.text.casefold() in homograph_surfaces
            else ""
        ),
    }


def _triples_to_dicts(db, triples: list[tuple[int, SRSItem, str]]) -> list[dict]:
    result = []
    seen_ids: set[int] = set()
    for row_id, item, lang in triples:
        if row_id in seen_ids:
            continue
        seen_ids.add(row_id)
        img = db.get_image_filename(row_id)
        image_url = f"/api/srs/media/{img}" if img else None
        aud = db.get_audio_filename(row_id)
        audio_url = f"/api/srs/media/{aud}" if aud else None
        result.append(_item_to_dict(row_id, item, lang, image_url, audio_url, db=db))
    return result


async def _generate_add_time_media(
    db,
    llm,
    coll_id: int,
    unit: SyntacticUnit,
    *,
    language_code: str,
    used_image_urls: set[str] | None = None,
    media_word: str | None = None,
) -> None:
    """Fetch image + word audio for a freshly-created vocab card, inline.

    So a card the user creates in TunaTale is complete in /review immediately —
    not blank until its first sync (the nasvidenje gap). Cloze cards are skipped
    (they get sentence audio via ``synthesize_cloze_audios``), and the underlying
    ``generate_vocab_media`` no-ops when no Pixabay key is configured. Best-effort:
    never raises, so a media hiccup can't fail card creation. ``sync_create_new``
    reuses whatever this stores rather than re-fetching.

    ``media_word`` decouples "what to fetch media for" from "what the card
    displays": a Norwegian verb card fronts as ``"å lyve"`` but Forvo/Pixabay are
    indexed by the bare lemma, so callers pass ``media_word=lemma``. ``None``
    falls back to ``unit.text`` (today's behavior for every pre-existing caller).
    """
    if unit.card_type == "cloze":
        return
    from app.cards.media.vocab_media import generate_vocab_media
    from app.config import settings

    word = media_word if media_word is not None else unit.text
    await generate_vocab_media(
        db,
        coll_id,
        word,
        unit.translation,
        llm=llm,
        pixabay_key=settings.pixabay_api_key,
        language_code=language_code,
        source_sentence=unit.source_sentence or "",
        grammar=unit.grammar or "",
        used_image_urls=used_image_urls,
        disambig=unit.disambig_key or "",
    )


@router.get("/due", status_code=200, response_model=DueCollocationsResponse)
async def get_due_collocations(request: Request, direction: str = "recognition"):
    db = request.state.srs_db
    today = anki_today()
    if direction == "any":
        rec = db.get_due_items(today, Direction.RECOGNITION)
        prod = db.get_due_items(today, Direction.PRODUCTION)
        triples = rec + prod
    else:
        try:
            dir_enum = Direction(direction)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=f"Invalid direction: {direction!r}") from exc
        triples = db.get_due_items(today, dir_enum)
    return {"due": _triples_to_dicts(db, triples)}


@router.get("/new", status_code=200, response_model=NewCollocationsResponse)
async def get_new_collocations(request: Request, limit: int = 10, direction: str = "recognition"):
    db = request.state.srs_db
    try:
        dir_enum = Direction(direction)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=f"Invalid direction: {direction!r}") from exc
    triples = db.get_new_items(limit=limit, direction=dir_enum)
    return {"new": _triples_to_dicts(db, triples)}


@router.post(
    "/items/{item_id}/direction/{direction}/feedback",
    status_code=200,
    response_model=DrillFeedbackResponse,
)
async def drill_feedback(item_id: int, direction: str, body: DrillRequest, request: Request):
    try:
        dir_enum = Direction(direction)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=f"Invalid direction: {direction!r}") from exc

    try:
        rating = rating_from_input(rating=body.rating, signal=body.signal)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    db = request.state.srs_db
    result = db.get_collocation_by_id(item_id)
    if result is None:
        raise HTTPException(status_code=404, detail="Item not found")
    _, item, _ = result

    fsrs_params, _ = resolve_fsrs_params(db)
    learn_steps, _ = resolve_learning_steps(db)
    relearn_steps, _ = resolve_relearning_steps(db)
    col_crt = resolve_col_crt(db)
    now = datetime.datetime.now(datetime.UTC)
    balancer = build_live_load_balancer(db, now=now, col_crt=col_crt)
    prev_dir = item.directions[dir_enum]
    updated = schedule(
        item,
        rating,
        direction=dir_enum,
        params=fsrs_params,
        time_ms=body.time_ms,
        now=now,
        col_crt=col_crt,
        load_balancer=balancer,
        learn_steps=learn_steps,
        relearn_steps=relearn_steps,
    )
    db.update_direction_by_id(item_id, dir_enum, updated.directions[dir_enum])
    # A not-due REVIEW card is Anki's review-ahead (kind 3, uncharged).
    review_kind = _review_ahead_kind(prev_dir)
    row = build_revlog_row(
        item_id,
        dir_enum,
        prev_dir,
        updated.directions[dir_enum],
        rating,
        body.time_ms,
        now=now,
        col_crt=col_crt,
        review_kind=review_kind,
        learn_steps=learn_steps,
        relearn_steps=relearn_steps,
    )
    db.append_revlog(row)
    # Single-level undo: snapshot the verbatim pre-grade state so the popover's
    # "Got it ✓" can cycle back via "Undo ↩" (see app.srs.grade_undo).
    record_grade_snapshot(db, item_id=item_id, direction=dir_enum, prior=prev_dir, revlog_id=row.id)
    _balancer_add(
        balancer,
        card_id=prev_dir.anki_card_id,
        note_id=item.anki_note_id,
        interval=row.interval,
        state=updated.directions[dir_enum].state,
    )
    # Anki parity: advance the learning cutoff at grade time. The next /review-queue
    # call uses this snapshot (not live `now`) to decide which queue=1 cards are
    # ready, so a learning card whose timer expired between this grade and the
    # previous one becomes eligible — but a card that ticks past-due *after* this
    # grade stays pending until the next grade.
    advance_learning_cutoff(db, now)

    new_dir = updated.directions[dir_enum]
    response = {
        "status": "ok",
        "direction": dir_enum.value,
        "new_due_at": new_dir.due_at.isoformat(),
        "new_state": new_dir.state.value,
    }
    if new_dir.left is not None:
        response["left"] = new_dir.left
    return response


@router.post("/items/{item_id}/direction/{direction}/undo", status_code=200, response_model=UndoGradeResponse)
async def undo_grade(item_id: int, direction: str, request: Request):
    """Undo the most recent TT-native grade on (item, direction).

    409 when the grade was superseded by a newer one, already synced to Anki
    (dirty_fsrs cleared), or there is nothing to undo.
    """
    try:
        dir_enum = Direction(direction)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=f"Invalid direction: {direction!r}") from exc

    db = request.state.srs_db
    if db.get_collocation_by_id(item_id) is None:
        raise HTTPException(status_code=404, detail="Item not found")

    try:
        restored = undo_last_grade(db, item_id=item_id, direction=dir_enum)
    except UndoNotAvailable as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc

    return {
        "status": "ok",
        "direction": dir_enum.value,
        "restored_state": restored.state.value,
        "restored_due_at": restored.due_at.isoformat(),
    }


def _budget_after_pool(intro_budget: int, new_state_rows: list, live_new: list, live_creates: list) -> int:
    """What the introduction budget has left once the ranked pool took its share.

    The pool charged its live NEW-state rows that were not free (created today), plus its live
    creations. The contrast cards draw on what is left, and the sentence suggestions after them.
    """
    charged = len(live_new) - sum(1 for new_row in new_state_rows if new_row[1]) + len(live_creates)
    return max(0, intro_budget - charged)


def _due_contrast_cards(
    db, store, lesson, content_id: str, *, intro_budget: int, new_state_rows: list, live_new: list, live_creates: list
) -> list[tuple[FocusCard, bool]]:
    """The focus cards a Save of *lesson* may add, each with whether the budget reaches it.

    A word pattern offers none (``grammar_lesson.contrast_cards``; tunatale-ve4p.36).

    Called once per plan by ``_build_listen_plan``, whose ``offered`` both the
    Grade plan shows and the Save adds from, which is what keeps a row's
    ``will_create`` and what the Save then does in step (the 6a5c718 class). The cards draw on the SAME introduction budget as
    everything else, after the pool has taken its share: what the pool charged
    is its live NEW-state rows that were not free (created today), plus its
    live creations.

    A review session has no curriculum to read lesson lines from and no affix
    drill, so it offers none.
    """
    row = store.get_lesson_row(content_id)
    if row is None:
        return []
    left = _budget_after_pool(intro_budget, new_state_rows, live_new, live_creates)
    cards = contrast_cards(lesson, srs_db=db, store=store, curriculum_id=row["curriculum_id"])
    return [(card, i < left) for i, card in enumerate(cards)]


def _add_contrast_cards(
    db,
    language_code: str,
    offered: list[tuple[FocusCard, bool]],
    *,
    skipped: set[str],
    over_cap: set[str],
) -> list[tuple[int, str, str, str]]:
    """Add the *offered* focus cards the learner left on.

    A card the budget reaches is added unless its row was skipped; a skip
    keeps its slot, so the next card is not promoted into it. A card past the
    budget is added only when its row was opted in.

    Returns one ``(collocation_id, sentence, form, root)`` per card added, the
    shape ``_complete_listen_media`` voices after the response. The sentence
    is the card's lesson line, or its form when it has none: never the grid,
    which is not stored (``app.srs.contrast_card``).

    Each card is written the way the card-adding contract asks of any card TT
    originates (``.claude/rules/anki-sync.md``): through ``add_collocation``,
    as a NEW production-only cloze with no Anki ids. The next sync mints its
    note.
    """
    added: list[tuple[int, str, str, str]] = []
    for card, live in offered:
        if card.form in skipped or not (live or card.form in over_cap):
            continue
        unit = card.unit()
        db.add_collocation(unit, language_code=language_code)
        guid = compute_guid(unit.text, language_code, unit.disambig_key)
        added.append((db.get_collocation_id_by_guid(guid), uncloze_text(unit.source_sentence), card.form, card.root))
    return added


async def _complete_listen_media(db, llm, *, vocab, clozes, reglosses=(), language_code: str) -> None:
    """Fetch the media for cards a Grade Save just created — AFTER the response.

    The retired ``/listen`` (tunatale-5i1p.16), whose creation path the Save
    inherited, had three inline network sites in one request: cloze audio for
    each new function word, image + word audio for each new vocab word, and an
    audio backfill for pre-existing cloze rows missing it. Each is a TTS call or
    an LLM-plus-Pixabay round trip, awaited serially while the user waits, so a
    lesson introducing N new words cost N round trips before the response.

    That is the same shape that made peer-sync take 46-101s (tunatale-byw): the
    reconcile was slow because production minting fetched an image per card
    inline, and tunatale-6xa fixed it by moving those fetches to a
    ``BackgroundTask``. This is that treatment applied to the ``/listen`` mint
    path — the user reported it as slow, and it is the same cause.

    Sequential on purpose. ``used_image_urls`` is shared across the batch so two
    new words cannot pick the same picture, which is an ordering dependency:
    running these concurrently would reintroduce the duplicate-image collision
    the shared set exists to prevent. Off the critical path, the serial cost is
    no longer the user's problem.

    Every item is guarded individually. An exception in a background task is
    invisible — no response carries it — so one word that cannot be pictured or
    synthesized must not silently strand the rest of the batch.

    ``reglosses`` runs FIRST, and that ordering is load-bearing: the Pixabay
    query is built from the translation, so fetching the image before the gloss
    lands is what produced the real card's ``img_.jpg`` filename (an empty
    query). See ``cards/gloss_llm``.
    """
    used_image_urls: set[str] = set()
    for _coll_id, guid, word, sentence in reglosses:
        if llm is None:
            break
        # The existing per-word helper, not a parallel call: it already builds a
        # POS-aware prompt and fail-softs to "" (llm/translate.py).
        gloss = await generate_word_gloss(llm, surface=word, lemma=word, source_lang=language_code, sentence=sentence)
        if gloss:
            # Marked dirty: the card may already be in Anki with an empty back.
            db.set_translation_dirty(guid, gloss)
        else:
            # Left unglossed on purpose. sync_create_new holds it out of Anki,
            # and the next listen of this lesson retries.
            _logger.info("No gloss for %r after retry; card held back from Anki", word)
    for coll_id, sentence, word, lemma in clozes:
        try:
            await synthesize_cloze_audios(db, coll_id, sentence, word, voice=get_tts_voice(language_code))
        except Exception:
            _logger.warning("Failed to synthesize cloze audio for %r", lemma)
    for coll_id, unit, card_lemma in vocab:
        try:
            await _generate_add_time_media(
                db,
                llm,
                coll_id,
                unit,
                language_code=language_code,
                used_image_urls=used_image_urls,
                media_word=card_lemma,
            )
        except Exception:
            _logger.warning("Failed to generate add-time media for %r", card_lemma)


@router.get(
    "/media/{filename}",
    status_code=200,
    response_class=FileResponse,
    responses={200: {"content": {"application/octet-stream": {}}}},
)
async def serve_media(filename: str):
    media_dir = _MEDIA_DIR
    file_path = (media_dir / filename).resolve()
    # is_relative_to, not str.startswith — a prefix check passes for sibling
    # directories whose name extends the media dir's ("media" vs "media-evil").
    if not file_path.is_relative_to(media_dir.resolve()):
        raise HTTPException(status_code=400, detail="Invalid filename")
    if not file_path.exists():
        raise HTTPException(status_code=404, detail="Media file not found")
    return FileResponse(file_path)


def _headword_upos(
    lemma: str,
    first_surface: str,
    surfaces: set[str],
    surface_upos: dict[str, str],
) -> str | None:
    """The headword's UPOS from the surface→UPOS map, or None.

    The map is keyed by surface, so the lemma itself may be absent (classla
    ``sem`` → ``biti``); walk lemma then surfaces in gloss-lookup priority order
    so the upos and the gloss agree on which form they describe.
    """
    for key in (lemma.casefold(), first_surface.casefold(), *(s.casefold() for s in sorted(surfaces))):
        upos = surface_upos.get(key)
        if upos:
            return upos
    return None


def _lookup_verb_base_gloss(
    verb_base_glosses: dict[str, str] | None,
    lemma: str,
    first_surface: str,
    surfaces: set[str],
) -> str | None:
    """Look up a VERB's base-form gloss in the lesson's verb-only map.

    Mirrors ``_resolve_gloss_translation``'s key order against ``token_glosses``
    (lemma first, then the first surface, then any other surface) because the
    map is keyed with the same surface-key + lemma-fallback shape. ``None`` —
    no map at all, or no entry for this verb — means "fall back to the
    aligner", never a partial pass-through.
    """
    if not verb_base_glosses:
        return None
    for key in (lemma, first_surface.lower(), *(s.lower() for s in sorted(surfaces))):
        base = verb_base_glosses.get(key)
        if base:
            return base
    return None


def _resolve_gloss_translation(
    lemma: str,
    token_glosses: dict[str, str],
    surfaces: set[str],
    first_surface: str,
    *,
    language_code: str,
    warn_on_missing: bool = True,
    surface_upos: dict[str, str] | None = None,
    verb_base_glosses: dict[str, str] | None = None,
) -> str:
    """Resolve a token's English translation from the lesson's gloss map.

    The card is keyed by the runtime lemmatizer's lemma, but the LLM may have
    glossed the token under a different key: an inflected surface (Stanza
    lemmatizes ``snøen`` → ``snø`` while the gloss is keyed ``snøen``) or the
    dictionary infinitive (``gå``) while the card is the surface ``går``. Try the
    lemma first, then the surface as it first appeared, then any other surface.
    Returns ``""`` when no gloss covers the token — and logs a warning so the
    silent-empty-translation class (the ``går`` bug: lemma and surface are both
    ``går``, but the LLM only glossed ``gå`` + the multiword ``i går``) is
    visible instead of shipping a blank card.

    The UPOS is derived here too (from *surface_upos*), never at a call site:
    the create path and the Grade plan's suggestion must resolve the SAME gloss for the
    SAME headword, and a VERB headword gets its gloss reduced to the bare
    dictionary form (``lyver`` → "is lying" but ``lyve`` → "lie") so the card's
    back cannot contradict its infinitive front. ``surface_upos=None`` (no
    analyzer) skips the verb branch entirely.

    *verb_base_glosses* is the generation-time map of VERB base forms (the
    lesson's ``verb_base_glosses`` metadata; empty/None for lessons generated
    before it existed). For a VERB headword it is preferred verbatim over the
    aligner — an LLM-authored base form has no wordfreq ceiling — and the
    aligner is the fallback when the map has no entry, so old lessons are
    repaired rather than passed through.

    ``warn_on_missing=False`` for read-only callers. The Grade plan resolves
    the same glosses to display them, but it creates nothing and re-runs every
    time the page opens — warning there would repeat indefinitely and claim a
    card was created when none was.

    A listed pronoun's gloss is the pronoun table's, whatever surface it came
    from, under the same tag gate as ``POST /items``. Cebuano ``ila`` was minted
    from the surface ``ilang`` as "their (ila + the linker -ng)": the lesson's
    override runs over surfaces, and ``ila`` was never one (tunatale-v2tz).
    """
    upos = _headword_upos(lemma, first_surface, surfaces, surface_upos) if surface_upos is not None else None
    if upos in (None, "", "PRON") and (table := pronoun_gloss(lemma, language_code)):
        return table
    if table := spatial_gloss(lemma, language_code):
        return table
    for key in [lemma, first_surface.lower(), *sorted(s.lower() for s in surfaces)]:
        gloss = token_glosses.get(key)
        if gloss:
            # The LLM glosses a bare noun as if it were definite ("the murderer"
            # for `morder`), so the card contradicted its own front. Drops the
            # article only when the headword cannot carry one; a no-op for
            # languages with no definiteness checker registered.
            gloss = align_gloss_definiteness(lemma, gloss, language_code)
            if surface_upos is not None and _headword_upos(lemma, first_surface, surfaces, surface_upos) == "VERB":
                base = _lookup_verb_base_gloss(verb_base_glosses, lemma, first_surface, surfaces)
                gloss = base if base is not None else align_gloss_verb_form(gloss)
            return gloss
    if not warn_on_missing:
        return ""
    _logger.warning(
        "No gloss for lemma %r (surfaces=%s) in %s lesson; card created with empty translation",
        lemma,
        sorted(surfaces),
        language_code,
    )
    return ""


def _listen_day_window() -> tuple[datetime.datetime, datetime.datetime, str]:
    """Today's Anki day as ``(today_start, today_end, end_of_day_utc)``.

    Anki-day rollover, NOT local midnight (a card graded in [midnight, 4 AM) is
    still "today" for Anki until rollover). ``end_of_day_utc`` is a naive
    local-date cutoff string, correct ONLY because REVIEW-state ``due_at`` is
    date-encoded at 04:00 UTC (``rollover.py::due_at_rollover_utc``) — the
    lexicographic compare is a due-DATE <= today check in disguise, and it must
    stay identical to ``count_review_due_collocations``'.

    Read by the Grade page's classifier (``srs_grade._Window``), the plan's
    created-today check and ``_review_ahead_kind``. Two hand-rolled copies of
    this window is how two sides drift apart.
    """
    today = anki_today()
    today_start, today_end = anki_day_bounds_utc_dt(today)
    return today_start, today_end, datetime.datetime.combine(today, datetime.time.max).isoformat()


def _review_is_due(rec: DirectionState, end_of_day_utc: str) -> bool:
    """Whether a REVIEW direction is due by the end of today's Anki day.

    The boundary ``count_review_due_collocations`` uses (``due_at <= end_of_day_utc``);
    a NULL ``due_at`` is not counted as due there, so it is not due here.
    """
    if rec.due_at is None:
        return False
    due_str = rec.due_at.isoformat() if isinstance(rec.due_at, datetime.datetime) else str(rec.due_at)
    return due_str <= end_of_day_utc


def _review_ahead_kind(prev_dir: DirectionState) -> int | None:
    """Anki's review-ahead kind (3) for a grade on a REVIEW card that is not due; else ``None``.

    Every TT grade path passes this (owner, 2026-11-13: "Match Anki"). Anki cannot
    grade a not-due card in its home deck; its one early path, a rescheduling
    filtered deck, logs type 3 and does not charge the home deck's review count
    (measured: briefs/design-grade-page-2026-11.md § P1). ``None`` lets the revlog
    take the kind of the card's state.

    Dueness alone decides, and it is read NOW: never from a ``grade_class`` stored
    on a pending row (a sync or day rollover since staging can have moved
    ``due_at``), and not gated on "graded today" (a same-day re-grade of a card
    the first grade sent out by days is review-ahead in Anki too).
    """
    if prev_dir.state != SRSState.REVIEW:
        return None
    _, _, end_of_day_utc = _listen_day_window()
    return None if _review_is_due(prev_dir, end_of_day_utc) else 3


def _created_in_window(
    created_at: str | None,
    today_start: datetime.datetime,
    today_end: datetime.datetime,
) -> bool:
    """Whether a collocation's ``created_at`` falls inside today's Anki day.

    Deliberately takes the window from ``_listen_day_window`` rather than
    consulting ``datetime.date.today()``: the Anki day rolls over at 4 AM local,
    so a card created at 01:00 belongs to *yesterday*'s allowance
    (``scripts/check_date_today.py`` enforces this repo-wide).

    ``collocations.created_at`` is SQLite ``datetime('now')`` format — UTC,
    space-separated, no timezone suffix — which ``fromisoformat`` accepts; a
    legacy or malformed value simply reads as "not today" rather than 500ing
    the Grade plan.
    """
    if not created_at:
        return False
    try:
        stamp = datetime.datetime.fromisoformat(created_at)
    except ValueError:
        return False
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=datetime.UTC)
    return today_start <= stamp.astimezone(datetime.UTC) < today_end


def _allocate_intro_pool[T](
    new_state_rows: list[tuple[T, bool, str, bool]],
    creation_lemmas: list[str],
    budget: int,
    *,
    zipf: Callable[[str], float] | None = None,
    occurrences: Mapping[str, int],
) -> tuple[list[T], list[T], list[str], list[str]]:
    """Allocate ONE introduction budget across NEW-state rows AND creations.

    Returns ``(live_new, tail_new, ranked_creates, live_creates)``.
    ``new_state_rows`` is ``(payload, created_today, text, is_key_phrase)`` in
    lesson order; ``creation_lemmas`` is the untracked lemmas.

    A NEW-state card is an introduction, so introductions and creations draw on
    one budget — otherwise a lesson with 40 NEW-state words would leave a
    creation no slot only by luck. (A listen introduced the live NEW-state rows
    until tunatale-5i1p.16; the Grade page does not, but they keep their place in
    the ranking, so the day's creations are the same ones.)

    **The two kinds compete on corpus frequency in a single ranked pool** (F-2,
    user decision 2026-08-04). The predecessor ``_allocate_new_state_budget``
    allocated NEW-state rows *first* and returned the remainder for creation,
    which with >= cap NEW-state rows is always 0 — so a creation candidate could
    never outrank a NEW-state row however common it was, and the frequency
    ranking shipped in ``9e42b83`` was dead code against real lesson data. That
    also means the old docstring's rule, "cards already in the deck get finished
    before more are added", is **deliberately abandoned**: frequency alone
    decides. The two kinds are not equal in cost (a create writes a collocation
    row and fetches media; a NEW-state row only stamps ``introduced_at``) and
    the decision is that this does not matter — do not reintroduce a weighting.

    Two rules survive the merge, both load-bearing:

    * A card **created today is free**. It already holds a slot via
      ``count_new_created_today``, which is subtracted when the budget is
      computed; charging it again would double-count the same card. Free rows
      never enter the pool and are live regardless of frequency.
    * **Key phrases are never frequency-ranked.** ``_rank_listen_candidates``
      has always held them ahead of the lemmas in lesson order — they are the
      lesson's pedagogical core. A multi-word phrase is OOV in wordfreq (zipf
      0.0), so ranking it in the pool would sink every key phrase below every
      word and they would stop being introduced at all. Charged key phrases
      lead the charged order instead; only NEW-state *words* join the pool.

    Ranking goes through ``_rank_listen_candidates`` rather than a second sort
    here, so the pool and the creation list cannot drift apart. Callers must
    pass the SAME ``zipf`` object to both call sites (resolve once per request
    via ``zipf_for``) or the suggestions and the Save diverge — the 6a5c718 bug class.
    """
    free = [row for row in new_state_rows if row[1]]
    charged_kps = [row for row in new_state_rows if not row[1] and row[3]]
    charged_words = [row for row in new_state_rows if not row[1] and not row[3]]

    # One pool. A lemma cannot be both untracked (a create) and carded-and-NEW,
    # so text -> entry is a bijection and the rank order maps back cleanly.
    pooled: dict[str, tuple[bool, object]] = {row[2]: (True, row[0]) for row in charged_words}
    pooled.update({lemma: (False, lemma) for lemma in creation_lemmas})
    ranked_pool = _rank_listen_candidates([], list(pooled), occurrences, zipf=zipf)

    charged: list[tuple[bool, object]] = [(True, row[0]) for row in charged_kps]
    charged += [pooled[text] for _kind, text in ranked_pool]

    live_charged, tail_charged = charged[:budget], charged[budget:]
    live_new = [row[0] for row in free] + [value for is_new, value in live_charged if is_new]
    tail_new = [value for is_new, value in tail_charged if is_new]
    ranked_creates = [text for _kind, text in ranked_pool if not pooled[text][0]]
    live_creates = [value for is_new, value in live_charged if not is_new]
    return live_new, tail_new, ranked_creates, live_creates


def _bump_grade_clock(last_ms: int) -> tuple[datetime.datetime, int]:
    """Monotonic per-grade timestamp for a request that applies many grades.

    ``tt_revlog.id`` is a millisecond-epoch primary key and ``append_revlog``
    is INSERT OR IGNORE (sync-replay idempotency), so two grades landing in
    the same millisecond would silently drop the second row — losing FSRS
    replay history and under-counting ``count_reviews_completed_today``.
    Anki never faces this (one answer per user interaction).

    ``_apply_grade_now`` calls it once per grade of a Grade Save: the
    many-grades-in-one-request shape it was written for (the retired /listen
    was its first caller).
    """
    now = datetime.datetime.now(datetime.UTC)
    ms = int(now.timestamp() * 1000)
    if ms <= last_ms:
        ms = last_ms + 1
        now = datetime.datetime.fromtimestamp(ms / 1000, tz=datetime.UTC)
    return now, ms


def _rank_listen_candidates(
    key_phrases, lemmas, occurrences, *, zipf: Callable[[str], float] | None = None
) -> list[tuple[str, object]]:
    """Rank untracked creation candidates for a lesson's plan (plan D2).

    Key phrases first, in lesson order — they're the lesson's pedagogical
    core, never reordered by frequency. Then lemmas: when ``zipf`` is provided,
    by corpus frequency (wordfreq zipf) descending — the most useful word is
    created first, and OOV lemmas (zipf 0.0, typically proper nouns) sink to
    the end, so names stop becoming a lesson's first cards. Equal frequency
    breaks on in-lesson occurrence count descending, then first-appearance
    order (the stable sort keeps ``lemmas``' order). With ``zipf=None`` the
    sort is EXACTLY today's behavior — in-lesson occurrence count descending,
    stable ties — the fallback for a language with no ``wordfreq_lang``.
    Returns ``("kp", key_phrase)`` / ``("lemma", lemma)`` tuples.
    """
    if zipf is None:
        ranked_lemmas = sorted(lemmas, key=lambda lem: -occurrences.get(lem, 0))
    else:
        ranked_lemmas = sorted(lemmas, key=lambda lem: (-zipf(lem), -occurrences.get(lem, 0)))
    return [("kp", kp) for kp in key_phrases] + [("lemma", lem) for lem in ranked_lemmas]


class _LessonWords(NamedTuple):
    """Lemma-level analysis of a lesson's NATURAL_SPEED section.

    Shared by /listen and /lesson/{id}/review-queue so their word-set
    derivations cannot drift (plan Step 4). All maps are keyed by lemma;
    insertion order of ``first_sentence`` is first-appearance order and
    doubles as the ordered set of unique lemmas.
    """

    occurrences: Counter[str]
    first_sentence: dict[str, str]
    surfaces: dict[str, set[str]]
    first_surface: dict[str, str]
    # Each lemma's surfaces' word classes, from that lemma's OWN occurrences (tunatale-id1z):
    # lemma -> casefolded surface -> UPOS, the first reading winning within the lemma. Keyed by
    # spelling alone, short kini 'ni' took the name marker's DET.
    upos: dict[str, dict[str, str]]
    # Ids of the phrase cards the lesson's lines matched, in first-appearance
    # order (a dict used as an ordered set). An occurrence inside one of these
    # is counted HERE and in none of the lemma maps above.
    phrase_cards: dict[int, None]

    def upos_of(self, lemma: str) -> dict[str, str]:
        """*lemma*'s surfaces and their classes, as its own occurrences read them; ``{}`` if none."""
        return self.upos.get(lemma, {})


class _DeckIndexes:
    """The deck-wide indexes a lesson's read builds, memoised per language (tunatale-5i1p.11).

    One per read-only request that reads several lessons (``GET /api/srs/due-counts``),
    so N lessons read the deck once rather than N times. Valid only while no card
    is written: never hold one across a write.
    """

    def __init__(self, db) -> None:
        self._db = db
        self._memo: dict[tuple[str, str], object] = {}

    def _get(self, kind: str, code: str, build):
        if (kind, code) not in self._memo:
            self._memo[kind, code] = build()
        return self._memo[kind, code]

    def phrases(self, lemmatizer, code: str):
        return self._get("phrase", code, lambda: build_phrase_index(self._db, lemmatizer, code))

    def variants(self, code: str):
        return self._get("variant", code, lambda: _build_variant_index(self._db, code))

    def inflections(self, code: str):
        return self._get("inflection", code, lambda: _build_inflection_index(self._db, code))

    def drilled(self, code: str) -> set[str]:
        """``drilled_words``: a quarter of the due-counts request while each of 53 lessons read it again."""
        return self._get("drilled", code, lambda: drilled_words(self._db, code))

    def new_budget(self, today: datetime.date) -> tuple[int, int]:
        """The daily new-card cap, and how many of *today*'s are left."""
        return self._get(
            "budget",
            today.isoformat(),
            lambda: (resolve_daily_new_cap(self._db)[0], new_card_budget_left(self._db, today)),
        )

    # The two card reads ``choose_lemma_card`` and ``resolve_via_inflection_index`` make, under the
    # database's own names, so either can be handed this in the database's place: a course says the
    # same words in lesson after lesson (tunatale-xnv9.20).
    def get_collocations_by_lemma_with_id(self, lemma: str) -> list[tuple[int, SRSItem]]:
        return self._get("lemma", lemma, lambda: self._db.get_collocations_by_lemma_with_id(lemma))

    def get_collocation_by_id(self, row_id: int):
        return self._db.get_collocation_by_id(row_id)


def card_free_lemmas(db, lesson, indexes: _DeckIndexes | None = None) -> set[str]:
    """The lemmas a listen or Grade never makes a card for: the ignore list, the people the lesson names,
    and the words a drill card already practises (tunatale-5i1p.13: kana and tua were offered as new)."""
    ignored = {lem.lower() for lem in db.get_ignored_lemmas(lesson.language_code)}
    return ignored | story_people(lesson_story(lesson)) | (indexes or _DeckIndexes(db)).drilled(lesson.language_code)


def drilled_words(db, language_code: str) -> set[str]:
    """Every word a drill card of *language_code* asks for (``DrillCard.words``)."""
    words: set[str] = set()
    for key, raw in db.list_drill_card_data(language_code):
        card = DrillCard.from_json(raw) if is_drill_key(key) else None
        if card is not None:
            words |= card.words()
    return words


def _analyze_lesson_words(lesson, db, indexes: _DeckIndexes | None = None) -> _LessonWords:
    """Run the lemmatizer over the lesson's L2 NATURAL_SPEED phrases.

    Blocking (classla under the hood) — callers offload via
    ``anyio.to_thread.run_sync``. Cheap after the first listen thanks to
    ``db_lemma_cache``. ``upos`` maps lemma → casefolded surface → UPOS for
    POS-first function-word detection: empty under LowercaseLemmatizer (the
    curated include-list is then the only signal, legacy behavior); classla
    supplies AUX/ADP/PRON/… and catches the whole biti paradigm (ste/smo/so)
    without enumerating surfaces.
    """
    from app.models.lesson import SectionType

    words = _LessonWords(Counter(), {}, {}, {}, {}, {})
    natural_speed = next(
        (s for s in lesson.sections if s.section_type == SectionType.NATURAL_SPEED),
        None,
    )
    if natural_speed is None:
        return words
    lemmatizer = get_lemmatizer(lesson.language_code)
    model_version = model_version_for(lemmatizer)
    # The reader's own span index, so a listen and the reader agree on where a
    # phrase card is. `match_spans` is greedy longest-first: nested phrases
    # yield the OUTERMOST card only.
    phrase_index, exact_form = (indexes or _DeckIndexes(db)).phrases(lemmatizer, lesson.language_code)
    # A course word's host and markers, from the book's build-up rows: the reader reads them the same way.
    course = course_readings(lesson_story(lesson))
    phrases = [p for p in natural_speed.phrases if p.language_code == lesson.language_code]
    for phrase, senses in zip(phrases, lesson_line_senses(lesson, [p.text for p in phrases]), strict=True):
        surfaces = tokenize(phrase.text)
        readings = line_readings(
            surfaces, phrase.text, lemmatizer, lesson.language_code, course, db, model_version, senses
        )
        analysis = analyze_sentence_cached(db, lemmatizer, phrase.text, lesson.language_code, model_version)
        for surface, lemma, ta in zip(
            readings.card_surfaces, readings.lemmas, align_analyses(surfaces, analysis), strict=True
        ):
            if ta is not None:
                words.upos.setdefault(lemma, {}).setdefault(surface.casefold(), ta.upos)
        # Spans first: a phrase card's key is the lemmatizer's, not the lesson's own reading (tunatale-h08n).
        spans = match_spans(phrase_span_keys(surfaces, readings.span_lemmas, exact_form), phrase_index)
        previous_surface = ""
        for surface, lemma, markers, card_surface, card_free, (span_id, _) in zip(
            surfaces,
            readings.lemmas,
            readings.markers,
            readings.card_surfaces,
            readings.card_free,
            spans,
            strict=True,
        ):
            # Inside a phrase card the word is part of the phrase, not a use of
            # its own card: `gang` in "med en gang" (at once) is not the card
            # "hall" (bd tunatale-ceuc). The phrase card is graded instead — see
            # `_listen_key_phrases`. Per occurrence: a word the lesson also uses
            # on its own is still counted there.
            if span_id is not None:
                words.phrase_cards.setdefault(span_id, None)
                previous_surface = surface
                continue
            # "i går" is *yesterday*; the lemmatizer reads the second token as a
            # standalone NOUN and TT would card it as the verb `gå`. Suppress this
            # occurrence only — the word is still cardable where it stands alone.
            if is_trapped_occurrence(previous_surface, surface, lesson.language_code):
                previous_surface = surface
                continue
            previous_surface = surface
            # A use no card holds (ka in 'sa ka Doktor Fernandez') is no use of its spelling's
            # card, and never a new one (tunatale-iiwm.19).
            if card_free:
                continue
            words.occurrences[lemma] += 1
            # A joined word's marker (kog: ko + og) is counted once per use, and nothing
            # else: no sentence, surface or spelling, so a marker used only joined is never
            # a row or a candidate, and its cloze is never built from kog (tunatale-u8nz.37).
            for marker in markers:
                words.occurrences[marker] += 1
            if lemma not in words.first_sentence:
                words.first_sentence[lemma] = phrase.text
                words.first_surface[lemma] = card_surface
            words.surfaces.setdefault(lemma, set()).add(card_surface)
    return words


def _listen_key_phrases(lesson, words: _LessonWords, db) -> list[KeyPhraseInfo]:
    """The phrases a listen grades: the lesson's key phrases, then every phrase
    card its lines matched.

    A matched phrase card rides the key-phrase rails — same gates, same budget,
    same ``kp_ratings`` keyed by the row's text — rather than a third pass that
    would have to re-derive all of them. Before this a listen graded a phrase
    card only when the lesson happened to name it a key phrase, which on the
    live decks was never (0 of 75 Norwegian key phrases had a card, 2026-10-06).

    Called once per plan by ``_build_listen_plan``, whose key-phrase pass both
    lists the lesson's phrase cards and claims a card shared with a word row, so
    the two cannot disagree about which phrases the lesson has (the 6a5c718 class).

    A matched card the lesson already names is not listed twice. Identity is
    the collocation id, never the text.

    ⚠️ A matched card that has never been introduced (recognition NEW) is left
    out: a listen REVIEWS a matched phrase, it does not introduce one. On the
    key-phrase rails a NEW row leads the daily introduction budget ahead of
    every frequency-ranked word (``_allocate_intro_pool``), which is right for
    the handful of phrases a lesson is built around and wrong for whatever
    deck phrase a line happens to contain — the Tagalog deck holds 327 phrase
    cards, and one lesson matched 12 of them. A lesson's OWN key phrase keeps
    its lead. Its words stay out of the lemma maps either way: `gang` in
    "med en gang" is not the card "hall" whether or not the phrase is learned.
    """
    phrases = list(lesson.key_phrases)
    named: set[int] = set()
    for kp in phrases:
        item = db.get_collocation(kp.phrase)
        if item is not None:
            named.add(db.get_collocation_id_by_guid(item.guid))
    for coll_id in words.phrase_cards:
        if coll_id in named:
            continue
        found = db.get_collocation_by_id(coll_id)
        if found is None:
            continue  # deleted since this request built its index (tunatale-mmcl)
        item = found[1]
        rec = item.directions.get(Direction.RECOGNITION)
        if rec is not None and rec.state == SRSState.NEW:
            continue
        unit = item.syntactic_unit
        phrases.append(KeyPhraseInfo(phrase=unit.text, translation=unit.translation or ""))
    return phrases


def _card_key_for_lemma(
    lemma: str,
    first_surface: str,
    *,
    is_func: bool,
    lemma_plausible: Callable[[str, str], bool] | None,
) -> str:
    """The lemma a card is actually keyed on — THE one place that decision lives.

    Stanza can return a truncated fragment as the lemma (`trøtt` → `trø`,
    `snømenn` → `snøm`). When the fragment fails the language's plausibility
    check, the card is keyed on the surface as it appeared instead: the headword
    stays a real word, and the surface key means the next listen resolves the
    same card rather than spawning a duplicate.

    ⚠️ Called by the plan (``_build_listen_plan``) AND by the Save's create path
    (``_create_ranked_words``), so the two cannot disagree about a word's identity — the same "by construction rather
    than by coincidence" the plan's gloss lookup gets by reusing
    ``_resolve_gloss_translation``.

    bd tunatale-q5pl is what this extraction is for. The commit path had this
    logic inline and the preview never had it at all, so a listen resolved the
    real `snømenn` card while the preview offered `snøm` — a non-word, labelled
    with the found card's own translation. Nothing was ever mis-CREATED; the
    preview simply named the wrong thing, on every listen, indefinitely.

    ``lemma_plausible`` of ``None`` is "cannot tell" (Slovene, ``en``) and keeps
    the lemma, never a guess. Function words keep theirs too: they are carded on
    the lemma by design and never take the surface fallback.
    """
    if is_func or lemma_plausible is None or lemma_plausible(first_surface, lemma):
        return lemma
    return first_surface.casefold()


def _resolve_card_for_lemma(
    db,
    lemma: str,
    surfaces: set[str],
    variant_index: dict[str, tuple[int, SRSItem]] | None = None,
    inflection_index: dict[str, int] | None = None,
    surface_upos: dict[str, str] | None = None,
    gloss: str | None = None,
    language_code: str | None = None,
):
    """Resolve the tracked card for a lemma, or None if untracked.

    Falls back to surface-keyed rows (e.g. greeting "dobrodošli", whose
    dictionary lemma "dobrodošel" has no card) so /listen grades the surface
    card instead of spawning a duplicate — and the lesson review queue
    resolves the same card /listen would.

    When *variant_index* is provided (built once per request by
    ``_build_variant_index``), also resolves comma-variant card fronts
    (Norwegian ``mot, imot``) whose surface matches a variant spelling.

    *inflection_index* (``_build_inflection_index``) is the LAST resort: the
    deck's own Inflections table, which lists ``ferskt`` under ``fersk``. It is
    tried only after every lemma and surface key has missed, so a form that is
    also some other card's headword resolves to that card rather than to the
    card whose table happens to mention it — 16 forms in the real Norwegian deck
    are both. Ambiguous forms are already absent from the index (see its
    docstring); nothing here arbitrates.

    *surface_upos* (casefolded surface → UPOS, from the lesson's analysis) lets
    a homograph resolve to the meaning the lesson uses — the same
    ``resolve_lemma_card`` the transcript calls, so a listen grades the card the
    reader shows (tunatale-u8nz.22). The lemma's tag is its most frequent
    surface tag.
    """
    return _choose_card_for_lemma(
        db, lemma, surfaces, variant_index, inflection_index, surface_upos, gloss, language_code
    ).card


def _choose_card_for_lemma(
    db,
    lemma: str,
    surfaces: set[str],
    variant_index: dict[str, tuple[int, SRSItem]] | None = None,
    inflection_index: dict[str, int] | None = None,
    surface_upos: dict[str, str] | None = None,
    gloss: str | None = None,
    language_code: str | None = None,
) -> LemmaCard:
    """``_resolve_card_for_lemma``, also saying whether the card is a guess.

    ``undecided`` is ``choose_lemma_card``'s: the spelling has several cards and
    the lesson's gloss singled out none. The plan's word loop skips such a
    lemma: it is tracked, so it is not a creation candidate, and it is not a
    Grade row, because nothing says which card the lesson means.
    """
    upos = _lemma_upos(surfaces, surface_upos)
    choice = choose_lemma_card(db, lemma, upos, gloss, language_code)
    if choice.card is None:
        for s in surfaces:
            if s.lower() != lemma:
                choice = choose_lemma_card(db, s.lower(), upos, gloss, language_code)
                if choice.card is not None:
                    break
    if choice.card is not None:
        return choice
    res = None
    if variant_index:
        # Index keys are casefolded (_build_variant_index) — match that, or a
        # capitalized lemma from the Norwegian lemmatizer silently misses.
        res = variant_index.get(lemma.casefold())
    if res is None and inflection_index:
        res = resolve_via_inflection_index(db, inflection_index, lemma, *sorted(surfaces))
    return LemmaCard(res, False)


def _choose_card_for_card_key(
    db,
    lemma: str,
    card_key: str,
    surfaces: set[str],
    variant_index: dict[str, tuple[int, SRSItem]] | None = None,
    inflection_index: dict[str, int] | None = None,
    surface_upos: dict[str, str] | None = None,
    gloss: str | None = None,
    language_code: str | None = None,
) -> LemmaCard:
    """The plan's resolution: by *card_key*, then by the lemmatizer's raw *lemma*.

    The plan names a word by its card key and looks the card up on it (bd
    tunatale-q5pl). That misses a card whose stored ``lemma`` IS the rejected
    fragment (`text='trøtt'`, `lemma='trø'`): the key is the surface `trøtt`,
    the lemma lookup on it misses, and the surface fallback skips a surface
    equal to the key. The reader found that card while the plan offered the
    word as a card to create (bd tunatale-706z).

    Falling back to the raw lemma — the lookup the reader makes — makes that
    miss impossible by construction. The key lookup stays first, so nothing
    that resolved before resolves differently.
    """
    args = (variant_index, inflection_index, surface_upos, gloss, language_code)
    choice = _choose_card_for_lemma(db, card_key, surfaces, *args)
    if choice.card is None and card_key != lemma:
        choice = _choose_card_for_lemma(db, lemma, surfaces, *args)
    return choice


def _lemma_gloss(lemma: str, surfaces: set[str], token_glosses: dict[str, str]) -> str:
    """Every gloss the lesson gave *lemma* or one of its surfaces, as one string.

    A listen decides a lemma's sense once per lesson (per-occurrence resolution
    is bd tunatale-id1z), so it pools the evidence: ``gang`` glossed "time" and
    ``gangen`` glossed "the time" both speak for the same card. Sorted, so
    every caller reads the same string.
    """
    keys = [lemma, *sorted(s.lower() for s in surfaces if s.lower() != lemma)]
    return " ".join(g for key in keys if (g := token_glosses.get(key)))


def _lemma_upos(surfaces: set[str], surface_upos: dict[str, str] | None) -> str | None:
    """The most frequent non-empty tag among a lemma's surfaces; ties by name."""
    if not surface_upos:
        return None
    tags = Counter(t for s in surfaces if (t := surface_upos.get(s.casefold())))
    if not tags:
        return None
    return min(tags, key=lambda t: (-tags[t], t))


def _lemmas_losing_a_shared_card(
    resolved: dict[str, tuple[int, SRSItem] | None],
    card_key_by_lemma: dict[str, str],
) -> set[str]:
    """Which lemmas the plan's word pass skips, because another lemma owns the same card.

    ⚠️ Identity is the collocation id, NEVER the text. The key-phrase pass
    already claims by id against the word pass; two keys for one card is the
    same defect on a second axis (bd ``tunatale-og4d``). A NEW card read twice
    would spend two slots of the day's introduction budget.

    Two keys arise from a lemmatizer defect plus a fallback working as designed:
    Stanza over-strips ``mappen`` to ``mapp``, ``_card_key_for_lemma`` rejects
    the fragment against NST and keys the card on the surface ``mappen``, and
    that surface resolves — through the deck's own Inflections table — to the
    card ``mappe`` already has a row for. The fallback is load-bearing (bd
    ``tunatale-q5pl``) and is NOT the thing to remove.

    **The winner is the lemma whose card key equals the card's own stored
    lemma** — the headword the deck itself uses — so a NEW card is ranked on a
    real word's frequency rather than on whichever surface the dialogue
    happened to use first (owner, 2026-09-15, when it also named the listen
    preview's row). When no key matches, first-in-candidate-order wins; ``resolved`` is
    insertion-ordered by the caller's candidate order (the lesson's).

    Pure function over an already-resolved map (``_build_listen_plan`` resolves
    by card key, falling back to the lemma — ``_choose_card_for_card_key``).
    """
    sharers_by_card: dict[int, list[str]] = {}
    for lemma, res in resolved.items():
        if res is not None:
            sharers_by_card.setdefault(res[0], []).append(lemma)

    dropped: set[str] = set()
    for sharers in sharers_by_card.values():
        if len(sharers) == 1:
            continue
        stored_lemma = resolved[sharers[0]][1].syntactic_unit.lemma  # type: ignore[index]
        winner = next(
            (lem for lem in sharers if card_key_by_lemma.get(lem, lem) == stored_lemma),
            sharers[0],
        )
        dropped.update(lem for lem in sharers if lem != winner)
    return dropped


@dataclasses.dataclass
class _Created:
    """What a creation pass made: a count, and the media work to run after the response."""

    created: int = 0
    vocab: list = dataclasses.field(default_factory=list)
    clozes: list = dataclasses.field(default_factory=list)
    reglosses: list = dataclasses.field(default_factory=list)


def _lesson_sentence_translations(lesson) -> dict[str, str]:
    """The lesson's sentence → English map, recovered from TRANSLATED for lessons that predate it.

    A copy: the lesson's own metadata is not written to. First occurrence wins.
    """
    from app.models.lesson import extract_sentence_translations_from_translated

    translations = dict(lesson.generation_metadata.get("sentence_translations", {}))
    for k, v in extract_sentence_translations_from_translated(lesson).items():
        translations.setdefault(k, v)
    return translations


def _create_ranked_words(
    db,
    lesson,
    words: _LessonWords,
    ranked: list[str],
    live_creates: list[str],
    *,
    opted_in: set[str],
    skipped: set[str],
) -> _Created:
    """Create the ranked untracked lemmas a listen (or a Grade Save) makes, in rank order.

    A lemma is made when the shared introduction budget reaches it
    (``live_creates``) or the learner opted it past the budget (``opted_in``),
    and it was not ``skipped``: a skip consumes its slot, so nothing below it is
    promoted (``1535071``). ``ranked`` and ``live_creates`` must come from the
    same ``_allocate_intro_pool`` call the plan made. Called by ``grade_lesson``
    (the retired ``mark_lesson_listened`` shared it until tunatale-5i1p.16).
    """
    made = _Created()
    token_glosses: dict[str, str] = lesson.generation_metadata.get("token_glosses", {})
    sentence_translations = _lesson_sentence_translations(lesson)
    verb_base_glosses: dict[str, str] = lesson.generation_metadata.get("verb_base_glosses", {})
    lemma_plausible = get_lemma_plausible(lesson.language_code)
    lemma_to_surfaces = words.surfaces
    lemma_to_sentence = words.first_sentence
    lemma_to_first_surface = words.first_surface
    skipped_lemmas = skipped
    live_create_set = set(live_creates)
    for cand in ranked:
        # Over-budget rows are skipped (a gated `continue`, not a `break`) so
        # an opted-in tail lemma ranked BELOW the first over-budget row is still
        # reached. A name is honoured only here, while iterating real ranked
        # candidates — an unknown or in-budget lemma matches nothing and
        # creates nothing, structurally (no standalone validation pass).
        if cand not in live_create_set and cand not in opted_in:
            continue
        if cand in skipped_lemmas:
            continue  # slot consumed, nothing created — no promotion
        lemma = cand
        is_func = is_function_word_for(
            lemma, lemma_to_surfaces.get(lemma, set()), lesson.language_code, words.upos_of(lemma)
        )
        upos_for_lemma = None
        if not is_func:
            upos_for_lemma = next(
                (
                    words.upos_of(lemma).get(s.casefold())
                    for s in lemma_to_surfaces.get(lemma, set())
                    if s.casefold() in words.upos_of(lemma)
                ),
                None,
            )
        sent = lemma_to_sentence.get(lemma, "")
        # Cloze rows blank the surface as it appeared, not the dictionary lemma:
        # the lemmatizer may map an inflected surface to a different lemma (classla
        # "sem" → "biti") that isn't in the sentence. Store the cloze pre-built;
        # sync's idempotent make_cloze_text passes it through. (Phase 2b.)
        stored_sentence = make_cloze_text(lemma_to_first_surface.get(lemma, lemma), sent) if is_func else sent
        # Stanza can return a truncated fragment as the lemma (`trøtt` → `trø`).
        # When the fragment fails the language's plausibility check, key the card
        # on the surface as it appeared instead — the headword stays a real word,
        # and the surface key means the next listen resolves the same card rather
        # than spawning a duplicate (a `trø` lookup falls back to the `trøtt` row).
        first_surface = lemma_to_first_surface.get(lemma, lemma)
        card_lemma = _card_key_for_lemma(lemma, first_surface, is_func=is_func, lemma_plausible=lemma_plausible)
        unit = SyntacticUnit(
            text=format_vocab_headword(card_lemma, upos_for_lemma, lesson.language_code) if not is_func else lemma,
            translation=_resolve_gloss_translation(
                lemma,
                token_glosses,
                lemma_to_surfaces.get(lemma, set()),
                first_surface,
                language_code=lesson.language_code,
                surface_upos=words.upos_of(lemma),
                verb_base_glosses=verb_base_glosses,
            ),
            word_count=1,
            difficulty=1,
            source="llm",
            lemma=card_lemma,
            card_type="cloze" if is_func else "vocab",
            source_sentence=stored_sentence,
            source_sentence_translation=sentence_translations.get(sent, ""),
            # From the lemma, not a tagged gender: _LessonWords keeps none, and
            # prod's table lemmatizer tags none (tunatale-vvb6). Same answer on
            # every host, which is what a shared deck needs.
            article=get_gender_article(lesson.language_code, "", lemma=card_lemma) if upos_for_lemma == "NOUN" else "",
        )
        db.add_collocation(unit, language_code=lesson.language_code)
        if is_func:
            coll = db.get_collocation_by_lemma_with_id(card_lemma)
            new_id, _ = coll
            made.clozes.append((new_id, sent, lemma_to_first_surface.get(lemma, lemma), lemma))
        else:
            new_id, _ = db.get_collocation_by_lemma_with_id(card_lemma)
            made.vocab.append((new_id, unit, card_lemma))
            # The generator dropped this word from its whole-dialogue gloss
            # (_resolve_gloss_translation already warned). Retry it per word.
            if not unit.translation.strip():
                made.reglosses.append((new_id, db.get_collocation_by_id(new_id)[1].guid, card_lemma, stored_sentence))
        made.created += 1
    return made


def _record_study_pass(
    db, store, lesson, content_id: str, *, skip: frozenset[str] = frozenset()
) -> tuple[list, list, tuple[int, DrillCard] | None, bool]:
    """Mark *lesson* studied: mint its own card list and its pattern's affix drill card, then record the day's study.

    Returns the minted course rows, every row of the card list (whose takes the
    listen attaches: a card minted before the lesson was rendered, or whose take
    a correction dropped, gets its sound at the next listen; tunatale-adxy),
    the affix drill card, if one was minted, and whether the study counted (a
    second Save the same learner day counts none; tunatale-u3th, zkgh).
    The list mints all of it, NEW, outside the listen budget: the deck's
    new-card limit paces it, and the Anki writer's course region keeps the
    list's order (tunatale-h0q3.43). The affix drill card (tunatale-5i1p.6) is
    minted once per pattern, also outside the budget, and goes to the front of
    the new queue like every drill card. The listen row is TT-only and never syncs.
    *skip*: list card keys left unminted: the Grade page's drill cards turned off or
    past the budget (tunatale-5i1p.12), which there draw on the budget.
    """
    story = lesson.generation_metadata.get("story") or {}
    course = mint_lesson_cards(db, lesson.language_code, story, skip=skip)
    voiced = lesson_card_rows(db, story)
    affix = mint_affix_drill_card(db, store, lesson)
    counted = db.record_study(content_id)
    return course, voiced, affix, counted


def _schedule_listen_media(
    background_tasks: BackgroundTasks, request: Request, db, lesson, *, vocab, clozes, reglosses, course, affix=None
) -> None:
    """Queue the media work a listen or a Save found; Starlette runs it after the response."""
    llm = app_state.llm(request)
    if vocab or clozes or reglosses:
        background_tasks.add_task(
            app_state.background_work(request.app).track("listen_media", _complete_listen_media),
            db,
            llm,
            vocab=vocab,
            clozes=clozes,
            reglosses=reglosses,
            language_code=lesson.language_code,
        )
    if course:
        background_tasks.add_task(
            app_state.background_work(request.app).track("lesson_card_audio", attach_lesson_card_audio),
            db,
            course,
            lesson,
            get_language(lesson.language_code).tts_voice_map,
            cache_dir=settings.tts_cache_dir,
            media_dir=_MEDIA_DIR,
        )
    if affix is not None:
        affix_id, affix_card = affix
        background_tasks.add_task(
            app_state.background_work(request.app).track("affix_drill_card_audio", synthesize_drill_card_audio),
            db,
            affix_id,
            affix_card,
            lesson.language_code,
            tts=app_state.tts(request),
            cache_dir=settings.tts_cache_dir,
            media_dir=_MEDIA_DIR,
            model=lesson.gemini_model,
        )


@router.get("/listens", status_code=200, response_model=ListensResponse)
async def get_listens(request: Request):
    db = request.state.srs_db
    return {"lessons": db.get_listened_lessons()}


@router.post("/listens/import", status_code=200, response_model=ImportListensResponse)
async def import_listens(body: ImportListensRequest, request: Request):
    store = request.state.content_store
    db = request.state.srs_db
    seen: set[str] = set()
    imported: list[str] = []
    already_present: list[str] = []
    unknown: list[str] = []
    for lesson_id in body.lesson_ids:
        if lesson_id in seen:
            continue
        seen.add(lesson_id)
        if store.get_readable_content(lesson_id) is None:
            unknown.append(lesson_id)
        elif db.has_listen(lesson_id):
            already_present.append(lesson_id)
        else:
            db.record_listen(lesson_id, source="import")
            imported.append(lesson_id)
    return {"imported": imported, "already_present": already_present, "unknown": unknown}


def _apply_grade_now(
    db,
    collocation_id: int,
    dir_enum: Direction,
    rating_str: str,
    *,
    fsrs_params,
    col_crt,
    balancer,
    last_grade_ms: int,
    learn_steps,
    relearn_steps,
) -> tuple[datetime.datetime, int]:
    """Apply one grade for real: ``schedule`` → revlog → ``dirty_fsrs``.

    The single place a Grade-page grade is applied (``srs_grade``'s Save). It
    was shared with the retired listen popup's paths (tunatale-5i1p.16); keep
    it the one apply path, or two routes drift (the b0a4b8a
    inline-a-phase-subset class).

    Returns ``(now, last_grade_ms)`` so a batch can keep the monotonic grade
    clock: ``tt_revlog.id`` is a millisecond PK and ``append_revlog`` is INSERT
    OR IGNORE, so two grades landing in the same millisecond silently drop one.
    """
    _, item, _ = db.get_collocation_by_id(collocation_id)
    prev_dir = item.directions[dir_enum]
    rating = _WORD_RATING_MAP[rating_str]
    now, last_grade_ms = _bump_grade_clock(last_grade_ms)
    updated = schedule(
        item,
        rating,
        direction=dir_enum,
        params=fsrs_params,
        now=now,
        col_crt=col_crt,
        load_balancer=balancer,
        learn_steps=learn_steps,
        relearn_steps=relearn_steps,
    )
    db.update_direction_by_id(collocation_id, dir_enum, updated.directions[dir_enum])
    row = build_revlog_row(
        collocation_id,
        dir_enum,
        prev_dir,
        updated.directions[dir_enum],
        rating,
        0,
        now=now,
        col_crt=col_crt,
        review_kind=_review_ahead_kind(prev_dir),
        learn_steps=learn_steps,
        relearn_steps=relearn_steps,
    )
    db.append_revlog(row)
    _balancer_add(
        balancer,
        card_id=prev_dir.anki_card_id,
        note_id=item.anki_note_id,
        interval=row.interval,
        state=updated.directions[dir_enum].state,
    )
    return now, last_grade_ms


class _ListenPlan(NamedTuple):
    """What a Grade Save of a lesson would act on, read once: the plan's suggestions and the pieces the Save reuses.

    ``word_cards`` / ``phrase_cards`` are the lesson's tracked cards by id, kept
    BEFORE any grade-class filter (the Grade plan classifies every direction
    itself): a word card is one the word resolution settles on (not a dropped
    twin, not an undecided sense, not a cloze); a phrase card is a key phrase or
    matched phrase card with a card that is not a cloze.
    """

    #: One row per untracked lemma a Save may card, in rank order:
    #: ``{"lemma", "text", "translation", "will_create"}``. ``text`` is the
    #: headword the card is made on (``_card_key_for_lemma``), ``lemma`` the
    #: lemmatizer's key (bd tunatale-q5pl).
    creates: list[dict]
    affix_cards: list[dict]
    ranked: list[str]
    live_creates: list[str]
    offered: list
    word_cards: dict[int, SRSItem]
    phrase_cards: dict[int, SRSItem]
    #: The day's new-card cap, and what was left of it before this lesson took any.
    new_cap: int
    intro_budget: int
    # How many of the lesson's suggested sentence blanks (its pattern's forms, design § 8) the day's
    # budget still reaches, after the pool and the contrast cards: Grade turns that many on.
    sentence_budget: int = 0
    # Repairs a Save makes to the lesson's EXISTING cards, as every listen did
    # (owner, 2026-12-06, when /listen retired: tunatale-5i1p.16). Collected
    # here, read-only; ``srs_grade.grade_lesson`` applies them.
    #: ``(guid, sentence_translation)``: a cloze whose own sentence is in this
    #: lesson and whose translation is empty gets the lesson's (pushed to Anki).
    sentence_backfills: tuple[tuple[str, str], ...] = ()
    #: ``(collocation_id, sentence, surface, lemma)``: a cloze whose own sentence
    #: is in this lesson and that has no sentence audio, in ``made.clozes``' shape.
    cloze_audio: tuple[tuple[int, str, str, str], ...] = ()
    #: ``(collocation_id, guid, lemma, sentence)``: a card an earlier gloss left
    #: empty, retried, in ``made.reglosses``' shape.
    reglosses: tuple[tuple[int, str, str, str], ...] = ()


def _is_unintroduced(item: SRSItem) -> bool:
    """Whether *item*'s recognition card is NEW: an introduction, which spends the day's shared budget."""
    rec = item.directions.get(Direction.RECOGNITION)
    return rec is not None and rec.state == SRSState.NEW


def _build_listen_plan(
    db, store, lesson, content_id: str, words: _LessonWords, indexes: _DeckIndexes | None = None
) -> _ListenPlan:
    """The lesson's plan, shared by the Grade plan and the Grade Save.

    One computation for both is what keeps a suggestion's ``will_create`` and
    what a Save then creates in step (the 6a5c718 class). Read-only.

    The day's introduction budget is shared by three kinds, ranked together in
    ``_allocate_intro_pool``: the lesson's untracked lemmas (the creations), its
    tracked cards still NEW (an introduction the Grade page does not offer, but
    which still holds its place in the ranking, as it did when a listen
    introduced it), and after them the contrast cards and the drill and sentence
    suggestions. Only the NEW tracked cards are read here beyond what a Save
    touches: every other tracked card is Grade's to classify
    (``srs_grade._grade_class``).
    """
    listen_phrases = _listen_key_phrases(lesson, words, db)
    # An existing cloze is matched to THIS lesson by its own sentence, never by its
    # lemma: the lemma's first sentence here is some other line whenever the word
    # is frequent (`sa`, `ang`), and backfilling from it stamps an unrelated
    # translation onto the card (tunatale-u8nz.19). Both maps are keyed by the
    # normalized sentence: the lesson's raw sentence (for audio) and its
    # translation (which may be missing).
    sentence_translations = _lesson_sentence_translations(lesson)
    own_sentence_index = {normalize_sentence_key(k): k for k in sentence_translations}
    own_sentence_index.update({normalize_sentence_key(v): v for v in words.first_sentence.values()})
    own_translation_index = {normalize_sentence_key(k): v for k, v in sentence_translations.items()}
    sentence_backfills: list[tuple[str, str]] = []
    cloze_audio: list[tuple[int, str, str, str]] = []
    reglosses: list[tuple[int, str, str, str]] = []
    # Read here, above the word loop: the gloss is what picks among a spelling's
    # cards, and the create rows further down read the same map.
    token_glosses: dict[str, str] = (lesson.generation_metadata or {}).get("token_glosses", {})
    # The same predicate the Save's creation resolves (``_create_ranked_words``),
    # so a truncated lemma is never the name of a card the Save keys elsewhere.
    lemma_plausible = get_lemma_plausible(lesson.language_code)

    # Corpus-frequency ranker: the SAME callable stamps `will_create` here and
    # orders `ranked`, which the Save creates from (the 6a5c718 class).
    zipf = zipf_for(lesson.language_code)

    # The card-less ignore list.
    indexes = indexes or _DeckIndexes(db)
    ignored = card_free_lemmas(db, lesson, indexes)

    today = anki_today()
    today_start, today_end, _ = _listen_day_window()

    variant_index = indexes.variants(lesson.language_code)
    inflection_index = indexes.inflections(lesson.language_code)

    lemma_candidates: list[str] = []
    word_cards: dict[int, SRSItem] = {}
    phrase_cards: dict[int, SRSItem] = {}
    # lemma → the key a card is actually made on. Populated in the word loop so
    # the create rows below reuse the SAME decision (function-word status
    # included) instead of recomputing it with a guessed `is_func`.
    card_key_by_lemma: dict[str, str] = {}
    # (collocation id, created_today, ranking text, is_key_phrase) for every
    # NEW tracked card, the shape ``_allocate_intro_pool`` ranks.
    new_state_rows: list[tuple[int, bool, str, bool]] = []

    # ── Key phrases first: a phrase owns its card ───────────────────────
    # A single-word key phrase resolves to the SAME card as the lemma row for
    # the same word, which happens systematically in a review session, whose
    # key phrases are deck words (measured on the live ``no`` deck 2026-09-05:
    # ``dessuten`` and ``derimot``). The phrase keeps it, and the word loop
    # below stands down for it, so one introduction is not charged twice.
    # Identity is the collocation id, NEVER the text: ``ta hensyn`` and
    # ``hensyn`` are two cards.
    kp_new_ids: set[int] = set()
    for kp in listen_phrases:
        if kp.phrase.lower() in ignored:
            continue
        item = db.get_collocation(kp.phrase)
        if item is None:
            continue
        if item.syntactic_unit.card_type == "cloze":
            continue
        kp_id = db.get_collocation_id_by_guid(item.guid)
        phrase_cards[kp_id] = item
        # A NEW key phrase is an introduction too and draws on the same budget
        # (it leads the charged order, never frequency-ranked).
        if _is_unintroduced(item):
            kp_new_ids.add(kp_id)
            new_state_rows.append(
                (
                    kp_id,
                    _created_in_window(db.get_created_at_by_guid(item.guid), today_start, today_end),
                    kp.phrase,
                    True,
                )
            )

    # ── Two keys, one card: resolve first, then drop the losers ─────────
    # A pre-pass rather than a `seen_ids` guard inside the loop, because the
    # winner is not "whichever came first" — see _lemmas_losing_a_shared_card.
    choices: dict[str, LemmaCard] = {}
    card_keys: dict[str, str] = {}
    for lemma in words.first_sentence:
        _is_func = is_function_word_for(
            lemma, words.surfaces.get(lemma, set()), lesson.language_code, words.upos_of(lemma)
        )
        if _is_func and is_clozes_only_verb(lemma, lesson.language_code):
            continue
        _key = _card_key_for_lemma(
            lemma,
            words.first_surface.get(lemma, lemma),
            is_func=_is_func,
            lemma_plausible=lemma_plausible,
        )
        card_keys[lemma] = _key
        choices[lemma] = _choose_card_for_card_key(
            indexes,
            lemma,
            _key,
            words.surfaces.get(lemma, set()),
            variant_index,
            inflection_index,
            words.upos_of(lemma),
            _lemma_gloss(lemma, words.surfaces.get(lemma, set()), token_glosses),
            language_code=lesson.language_code,
        )
    dropped_lemmas = _lemmas_losing_a_shared_card({lemma: c.card for lemma, c in choices.items()}, card_keys)

    def _collect_cloze_repairs(existing_id: int, existing: SRSItem, lemma: str) -> None:
        """An existing cloze whose own sentence is in this lesson: its empty translation and missing audio."""
        own_key = normalize_sentence_key(existing.syntactic_unit.source_sentence)
        own = own_sentence_index.get(own_key)
        if own is None:
            return
        new_st = own_translation_index.get(own_key, "")
        if new_st and not existing.syntactic_unit.source_sentence_translation:
            sentence_backfills.append((existing.guid, new_st))
        if not db.get_sentence_audio_filename(existing_id):
            cloze_audio.append((existing_id, own, words.first_surface.get(lemma, lemma), lemma))

    # ── Words: tracked cards, and the untracked lemmas a Save may card ──
    for lemma in words.first_sentence:
        if lemma in dropped_lemmas:
            continue
        is_func = is_function_word_for(
            lemma, words.surfaces.get(lemma, set()), lesson.language_code, words.upos_of(lemma)
        )
        if is_func and is_clozes_only_verb(lemma, lesson.language_code):
            # No base card and no row, but its existing conjugation cloze still
            # gets the repairs, as on /listen, which skipped such a lemma only
            # when it had no card (PR #512 review F3).
            res, _ = _choose_card_for_lemma(
                indexes,
                lemma,
                words.surfaces.get(lemma, set()),
                variant_index,
                inflection_index,
                words.upos_of(lemma),
                _lemma_gloss(lemma, words.surfaces.get(lemma, set()), token_glosses),
                language_code=lesson.language_code,
            )
            if res is not None and res[1].syntactic_unit.card_type == "cloze":
                _collect_cloze_repairs(res[0], res[1], lemma)
            continue

        # The identity a Save would card this word under. `lemma` stays the key
        # for every LOOKUP (glosses, surfaces, occurrences are all keyed on the
        # lemmatizer's output); `card_key` is what a card is resolved and created
        # on. For a plausible lemma the two are the same string. bd tunatale-q5pl.
        card_key_by_lemma[lemma] = card_keys[lemma]

        res, sense_undecided = choices[lemma]
        if res is None:
            # The card-less ignore list suppresses CREATION only, so the check
            # belongs inside this branch: hoisted above the resolution it would
            # also hide a carded ignored lemma.
            if lemma.lower() in ignored:
                continue
            lemma_candidates.append(lemma)
            continue
        existing_id, existing = res
        if not sense_undecided and existing.syntactic_unit.card_type != "cloze":
            word_cards[existing_id] = existing
        # The repairs come BEFORE the key-phrase and sense checks below: a
        # claimed or ambiguous card still gets its fixes.
        if existing.syntactic_unit.card_type == "cloze":
            _collect_cloze_repairs(existing_id, existing, lemma)
            continue
        if not existing.syntactic_unit.translation.strip() and not existing.syntactic_unit.extras:
            # An earlier creation's gloss failed. The creation branch never
            # runs again for a tracked row, so this is its only retry.
            reglosses.append((existing_id, existing.guid, lemma, words.first_sentence.get(lemma, "")))
        # Owned by the key-phrase pass; and several cards with the lesson's
        # gloss naming none of them is no introduction either.
        if existing_id in kp_new_ids or sense_undecided or not _is_unintroduced(existing):
            continue
        new_state_rows.append(
            (
                existing_id,
                _created_in_window(db.get_created_at_by_guid(existing.guid), today_start, today_end),
                lemma,
                False,
            )
        )

    # ── ONE budget and one ranking pool (F-2): NEW tracked cards and
    # creations compete on corpus frequency together ─────────────────────
    new_cap, intro_budget = indexes.new_budget(today)
    live_new, _tail_new, ranked, live_creates = _allocate_intro_pool(
        new_state_rows, lemma_candidates, intro_budget, zipf=zipf, occurrences=words.occurrences
    )
    live_create_set = set(live_creates)
    # A create row has no card yet: its gloss comes from the lesson's own map,
    # resolved through the SAME helper the Save uses when it creates the card,
    # so the suggested gloss and the stored gloss are identical by construction.
    verb_base_glosses: dict[str, str] = (lesson.generation_metadata or {}).get("verb_base_glosses", {})
    creates = [
        {
            "lemma": lemma,
            "text": card_key_by_lemma.get(lemma, lemma),
            "translation": _resolve_gloss_translation(
                lemma,
                token_glosses,
                words.surfaces.get(lemma, set()),
                words.first_surface.get(lemma, lemma),
                language_code=lesson.language_code,
                warn_on_missing=False,
                surface_upos=words.upos_of(lemma),
                verb_base_glosses=verb_base_glosses,
            ),
            "will_create": lemma in live_create_set,
        }
        for lemma in ranked
    ]

    # Same call, same arguments as the Save's (``_add_contrast_cards`` reads ``offered``).
    offered = _due_contrast_cards(
        db,
        store,
        lesson,
        content_id,
        intro_budget=intro_budget,
        new_state_rows=new_state_rows,
        live_new=live_new,
        live_creates=live_creates,
    )
    affix_cards = [
        {
            "form": card.form,
            "english": card.prompt,
            "root": card.root,
            "model": list(card.model),
            "will_create": live,
        }
        for card, live in offered
    ]
    return _ListenPlan(
        creates=creates,
        affix_cards=affix_cards,
        ranked=ranked,
        live_creates=live_creates,
        offered=offered,
        word_cards=word_cards,
        phrase_cards=phrase_cards,
        new_cap=new_cap,
        intro_budget=intro_budget,
        sentence_budget=max(
            0,
            _budget_after_pool(intro_budget, new_state_rows, live_new, live_creates) - sum(live for _, live in offered),
        ),
        sentence_backfills=tuple(sentence_backfills),
        cloze_audio=tuple(cloze_audio),
        reglosses=tuple(reglosses),
    )


@router.get("/content/{content_id}/transcript", status_code=200, response_model=LessonTranscriptResponse)
async def get_lesson_transcript(content_id: str, request: Request):
    lesson = request.state.content_store.get_readable_content(content_id)
    if lesson is None:
        raise HTTPException(status_code=404, detail="Lesson not found")
    return await build_transcript_payload(content_id, lesson, request)


async def build_transcript_payload(content_id: str, lesson, request: Request) -> dict:
    """The transcript for a stored Lesson, whoever is holding it.

    ⚠️ THE ONLY LESSON-SPECIFIC THING ABOUT THE OLD HANDLER WAS ITS LOOKUP.
    Everything below operates on a ``Lesson`` object, and a review session is
    stored as exactly that — so it is the caller who knows which table to read,
    and this builds the payload either way (bd tunatale-9p9d). Splitting it here
    is what lets a session use the SAME reading UI as a lesson rather than a
    second, worse one.
    """
    db = request.state.srs_db
    # Anki-day rollover, not local midnight — feeds extract_transcript's is_due
    # bolding (verdict item 5): a card due "tomorrow" by real calendar date but
    # not yet due by Anki's still-active prior day must not bold early.
    today = anki_today()
    # extract_transcript runs the (classla) lemmatizer synchronously and can take
    # seconds — especially right after restart before the warm-up finishes. Offload it
    # to a worker thread so it doesn't block the event loop and stall every other
    # in-flight request (the lesson page fires several API calls at once).
    lemmatizer = get_lemmatizer(lesson.language_code)

    def extract() -> TranscriptData:
        # One connection for the whole transcript, in the worker thread that reads it: a
        # hold is per thread. Per query, a first open made 372-1042 connections (tunatale-ote1).
        with db.held_connection():
            return extract_transcript(lesson, db, lemmatizer, today)

    transcript = await anyio.to_thread.run_sync(extract)

    return {
        "lesson_id": content_id,
        "key_phrases": project_key_phrases(transcript.key_phrases),
        "dialogue_lines": [
            {
                "role": line.role,
                "character": line.character,
                "sentence": line.sentence,
                "words": [
                    {
                        "surface": w.surface,
                        "prefix_punct": w.prefix_punct,
                        "suffix_punct": w.suffix_punct,
                        "lemma": w.lemma,
                        "srs_state": w.srs_state,
                        "srs_item_id": w.srs_item_id,
                        "translation": w.translation,
                        "gloss": w.gloss,
                        "parts": w.parts,
                        "chart": None
                        if w.chart is None
                        else {"row": w.chart.row, "affixes": list(w.chart.affixes), "label": w.chart.label},
                        "collocation_span_id": w.collocation_span_id,
                        "collocation_start": w.collocation_start,
                        "collocation_srs_state": w.collocation_srs_state,
                        "collocation_lemma": w.collocation_lemma,
                        "collocation_translation": w.collocation_translation,
                        "collocation_progress": w.collocation_progress,
                        "card_type": w.card_type,
                        "active_state": w.active_state,
                        "active_direction": w.active_direction,
                        "is_due": w.is_due,
                        "progress": w.progress,
                        "inflectable": w.inflectable,
                        "inflection_feature": w.inflection_feature,
                        "known_marked": w.known_marked,
                        "recognition_reviewable": w.recognition_reviewable,
                        "recognition_state": w.recognition_state,
                        "recognition_is_due": w.recognition_is_due,
                        "production_due": w.production_due,
                        "well_known": w.well_known,
                        "understand_band": w.understand_band,
                        "produce_band": w.produce_band,
                        "understand_stability": w.understand_stability,
                        "produce_stability": w.produce_stability,
                        "understand_progress": w.understand_progress,
                        "produce_progress": w.produce_progress,
                        "overdue_ratio": w.overdue_ratio,
                        "due_in_days": w.due_in_days,
                        "collocation_understand_band": w.collocation_understand_band,
                        "collocation_produce_band": w.collocation_produce_band,
                        "production_request": w.production_request,
                    }
                    for w in line.words
                ],
            }
            for line in transcript.dialogue_lines
        ],
    }


_TRANSLATE_BATCH_SIZE = 50
_TRANSLATE_SYSTEM = "You are a translation assistant. Return ONLY valid JSON, no other text."


def _build_translate_prompt(words: list[str], language_name: str) -> str:
    word_list = "\n".join(f"- {w}" for w in words)
    return (
        f"Translate these {language_name} words/phrases to concise English.\n"
        f'Return a JSON object mapping each to its translation: {{"word": "translation", ...}}\n\n'
        f"Words:\n{word_list}"
    )


_VALID_LANGUAGE_CODES = known_language_codes()


@router.post("/translate", status_code=200, response_model=TranslateResponse)
async def translate(body: TranslateRequest, request: Request):
    if not body.text.strip():
        raise HTTPException(status_code=422, detail="text must not be empty")
    if body.language_code not in _VALID_LANGUAGE_CODES:
        raise HTTPException(
            status_code=422,
            detail=f"Invalid language_code: {body.language_code!r}. Must be one of {sorted(_VALID_LANGUAGE_CODES)}",
        )
    llm = app_state.llm(request)
    if llm is None:
        raise HTTPException(status_code=503, detail="LLM not configured")
    translation = await translate_term(llm, body.text, body.language_code)
    return {"translation": translation}


async def _load_cloze(request: Request, item_id: int):
    """Resolve a cloze item for both halves of the confirm-before-write pair.

    404 for an unknown id, 409 for an item that is not a cloze — the control
    that reaches these endpoints is only rendered on clozes, so a 409 means the
    caller is out of date rather than the learner mistyping.

    A lesson card's row (a sentence card, a mined blank, a drill card: every
    ``sent:`` key) is ``card_type = "cloze"`` as well, and is refused the same
    way. Its sentence is the lesson's line, held in ``card_data``, and its audio
    is the lesson's own takes; rewriting ``source_sentence`` changed nothing the
    learner sees, flagged the row for sync and synthesized two clips for it.
    """
    db = request.state.srs_db
    found = db.get_collocation_by_id(item_id)
    if found is None:
        raise HTTPException(status_code=404, detail="Item not found")
    row_id, item, language_code = found
    if item.syntactic_unit.card_type != "cloze":
        raise HTTPException(status_code=409, detail="Not a cloze card")
    if is_sentence_key(item.syntactic_unit.disambig_key):
        raise HTTPException(status_code=409, detail="A lesson card's sentence is the lesson's line")
    return db, row_id, item, language_code


@router.post("/items/{item_id}/cloze/propose", status_code=200, response_model=ProposeClozeResponse)
async def propose_cloze_sentence(item_id: int, request: Request):
    """Offer a replacement cloze sentence for a human to accept (tunatale-keb0).

    `choose_cloze_sentence` picked the first example containing the word and
    never asked whether the blank had one right answer — *har ___ hentet boka?*
    takes every pronoun, because Norwegian verbs do not inflect for person. This
    generates another sentence, judges it blind, and hands both to the caller.

    ⚠️ WRITES NOTHING, and that is the point. The first version of this control
    persisted on the single click that produced it: the row was marked dirty
    immediately, so a sync firing before the learner had read the new sentence
    had already rewritten the Anki note in place — guid, `sfld` and `csum` with
    it. There was nothing left to undo cheaply. The write now lives in
    ``PUT .../cloze/sentence``, behind a human.
    """
    db, _row_id, item, language_code = await _load_cloze(request, item_id)
    unit = item.syntactic_unit

    llm = app_state.llm(request)
    if llm is None:
        raise HTTPException(status_code=503, detail="LLM not configured")

    language = get_language(language_code)
    variants = card_surface_variants(language_code, unit.text)

    async def _verdict(sentence: str) -> ClozeVerdict:
        return await judge_cloze(
            llm,
            caller=CallSite.CALLER_API,
            sentence=sentence,
            surface=unit.text,
            language=language.name,
            also_accept=variants,
        )

    stored = unit.source_sentence or ""
    current_verdict = await _verdict(stored)
    current = {
        "sentence": stored,
        # The stored translation, NOT a fresh one: this pane shows what the card
        # says today, so re-translating it here would hide the very mismatch a
        # reader is being asked to judge.
        "translation": unit.source_sentence_translation or "",
        "status": current_verdict.status,
        "competitors": list(current_verdict.competitors),
    }

    # Two attempts, not one and not a loop. The generator is sampled at a
    # non-zero temperature so a second draw is a genuinely different sentence,
    # but the words that reach this endpoint are mostly ones NO short sentence
    # fully determines, so retrying until "determined" would spin on the common
    # case while the learner waits. Pressing "Suggest another" is the loop.
    best_sentence: str | None = None
    best: ClozeVerdict | None = None
    for _attempt in range(2):
        candidate = await generate_cloze_sentence(
            llm,
            caller=CallSite.CALLER_API,
            word=unit.text,
            gloss=unit.translation,
            pos=unit.grammar or "",
            language=language.name,
        )
        if candidate is None:
            continue
        verdict = await _verdict(candidate)
        if best is None or _is_better(verdict, best):
            best_sentence, best = candidate, verdict
        if verdict.status == "determined":
            break

    if best_sentence is None or best is None:
        return {"current": current, "candidate": None, "recommended": False}

    return {
        "current": current,
        "candidate": {
            "sentence": make_cloze_text(unit.text, best_sentence),
            # Translated HERE and not at apply time, so the human confirms the
            # English they were shown. `translate_term` is fail-soft (empty
            # string on any error), and an empty translation is honest where the
            # previous sentence's would be a lie.
            "translation": await translate_term(llm, best_sentence, language.name),
            "status": best.status,
            "competitors": list(best.competitors),
        },
        "recommended": _is_better(best, current_verdict),
    }


@router.put("/items/{item_id}/cloze/sentence", status_code=200, response_model=SetClozeSentenceResponse)
async def set_cloze_sentence(item_id: int, body: SetClozeSentenceRequest, request: Request):
    """Store a cloze sentence the human chose or typed (tunatale-keb0).

    The write half of the confirm-before-write pair. Takes the sentence as given
    — a proposal accepted verbatim, or one edited by hand — so a near-miss is
    fixable without re-rolling the generator.

    Three things move together, because a card whose parts describe different
    sentences is worse than one with a bad sentence:

    1. ``source_sentence`` — cloze-marked, via the idempotent ``make_cloze_text``.
    2. ``sentence_translation`` — regenerated for the sentence being stored, or
       ``""``. Never carried over: the stored English described the sentence
       being replaced.
    3. the ``audio_tts_sentence`` media row — the clip is named after
       ``sha256(sentence)``, so after a rewrite it speaks the OLD sentence. It is
       dropped and re-synthesized.

    ⚠️ Writes the TT row and STOPS. The Anki note is rewritten by the next sync's
    ``sync_push`` through ``OfflineWriter.update_cloze_text``; nothing on a
    request path may open the collection
    (``.claude/rules/anki-safety-core.md``). The card keeps its scheduling and
    revlog either way — that is why the sentence is rewritten in place rather
    than the note re-minted.
    """
    db, row_id, item, language_code = await _load_cloze(request, item_id)
    unit = item.syntactic_unit

    stored = make_cloze_text(unit.text, body.sentence.strip())
    if not stored or "{{c1::" not in stored:
        # A sentence the answer does not occur in blanks nothing: Anki would
        # call the note an empty card, and the learner would be shown the
        # answer as the question.
        raise HTTPException(status_code=422, detail=f"{unit.text!r} does not occur in that sentence")

    plain = uncloze_text(stored)
    llm = app_state.llm(request)
    # No 503 when the LLM is missing: the sentence is the thing the human
    # confirmed, and refusing to store it because the translator is down would
    # discard their decision. `translate_term` already fails soft to "".
    translation = await translate_term(llm, plain, get_language(language_code).name) if llm is not None else ""
    db.set_cloze_sentence(row_id, stored, translation)

    # Delete first, then synthesize. If TTS fails the card is left with no
    # sentence audio — the state `backfill_cloze_tts` exists to repair, and the
    # one the 3 skyv cards were already in. The alternative order would keep a
    # clip that reads a different sentence aloud, which is a wrong answer spoken
    # over the right one.
    db.delete_all_media_for_kind(row_id, "audio_tts_sentence")
    try:
        await synthesize_cloze_audios(db, row_id, plain, unit.text, voice=get_tts_voice(language_code))
    except Exception:
        # Fail-OPEN, like `_persist_new_card`: a TTS outage must not undo a
        # sentence the human accepted.
        _logger.warning(
            "CLOZE_REWRITE_NO_AUDIO text=%r cid=%d — TTS failed; sentence stored with no [sound:]",
            unit.text,
            row_id,
        )

    return {"sentence": stored, "translation": translation}


#: Fewer words that also fit is better, and a real verdict beats "unknown" —
#: which means the model said nothing usable, not that the sentence is fine.
_VERDICT_RANK = {"determined": 0, "underdetermined": 1, "unknown": 2}


def _is_better(candidate: ClozeVerdict, incumbent: ClozeVerdict) -> bool:
    """Is *candidate* a strictly better cloze sentence than *incumbent*?

    Ranked by verdict first, then by how many other words fit. The tie-break
    matters because most words here never reach "determined": going from ten
    competitors to one is the real improvement the learner feels, and a rule
    that only counted "determined" would report failure on it.

    Advisory since the confirm-before-write split: it decides which of two
    drafts is offered and whether the offer is flagged "recommended". It no
    longer decides what is stored — a human does.
    """
    cand = (_VERDICT_RANK[candidate.status], len(candidate.competitors))
    inc = (_VERDICT_RANK[incumbent.status], len(incumbent.competitors))
    return cand < inc


@router.post("/translate-missing", status_code=200, response_model=TranslateMissingResponse)
async def translate_missing(request: Request):
    """Call the LLM to fill in translations for every card that has none."""
    db = request.state.srs_db
    llm = request.app.state.llm
    language = request.state.language

    untranslated = db.get_untranslated_collocations()
    if not untranslated:
        return {"translated": 0, "skipped": 0}

    translated = 0
    skipped = 0
    words = [text for text, _ in untranslated]

    for i in range(0, len(words), _TRANSLATE_BATCH_SIZE):
        batch = words[i : i + _TRANSLATE_BATCH_SIZE]
        try:
            prompt = _build_translate_prompt(batch, language.name)
            raw = await llm.complete(
                prompt,
                system_prompt=_TRANSLATE_SYSTEM,
                temperature=0.1,
                max_tokens=2048,
                call_site=CallSite.SRS_TRANSLATE,
            )
            raw = re.sub(r"^```(?:json)?\s*\n?", "", raw.strip())
            raw = re.sub(r"\n?```\s*$", "", raw)
            glosses = json.loads(raw.strip())
        except Exception:
            _logger.warning("translate-missing: batch %d–%d failed", i, i + len(batch))
            skipped += len(batch)
            continue
        translated += db.backfill_translations(glosses)

    return {"translated": translated, "skipped": skipped}


@router.post("/backfill-translations", status_code=200, response_model=BackfillTranslationsResponse)
async def backfill_translations(request: Request):
    """One-time repair: fill empty translations from all stored lesson glosses."""
    store = request.state.content_store
    db = request.state.srs_db
    glosses = store.get_all_token_glosses()
    updated = db.backfill_translations(glosses)
    return {"updated": updated, "glosses_found": len(glosses)}


@router.get("/stats", status_code=200, response_model=SrsStatsResponse)
async def get_stats(request: Request):
    db = request.state.srs_db
    today = anki_today()
    return {"total": db.count_collocations(), "due_today": db.count_due_collocations(today)}


@router.get("/queue-stats", status_code=200, response_model=QueueStatsResponse)
async def get_queue_stats(request: Request, response: Response):
    # Live state; never cache. Without this, a normal browser refresh can be
    # served from heuristic disk cache and the badges go stale.
    response.headers["Cache-Control"] = "no-store"
    db = request.state.srs_db
    # One connection for the request: it runs after every grade (tunatale-xnv9.6).
    with db.held_connection():
        today = anki_today()
        db.unbury_if_needed(today)
        new_cap, new_cap_source = resolve_daily_new_cap(db)
        _, fsrs_source = resolve_fsrs_params(db)
        # "Introduced today" is counted from TT state: the `introduced_at` column,
        # stamped once on a direction's first NEW→non-NEW transition (Layer 26). It
        # captures TT-side grades immediately and synced Anki grades after the next
        # sync. No live `collection.anki2` read on the request path — sync is the
        # cross-app alignment moment.
        introduced_today = db.count_new_introduced_today(today)
        remaining_quota = max(0, new_cap - introduced_today)
        # Badge tracks TT's view directly so every TT grade visibly decrements
        # the count (the graded card's due_date moves into the future and drops
        # out of `count_review_due_collocations`). Cross-app catch-up happens at
        # sync time: sync_pull updates TT's due_dates from Anki, so after sync
        # the count reflects Anki's grades too. Tab-visibility refetch (added in
        # the same layer) keeps the badge fresh between syncs as TT state mutates.
        review_due_raw = db.count_review_due_collocations(today)
        review_cap, review_cap_source = resolve_daily_review_cap(db)
        reviews_today = db.count_reviews_completed_today(today)
        # Anki's "New cards ignore review limit" deck option (default OFF, synced from
        # `newCardsIgnoreReviewLimit` into the cache — brief #4a). When OFF, today's
        # new-card intros ALSO charge the review-per-day limit AND the review budget
        # caps the new count; when ON, both couplings are lifted.
        ignore_review_limit = resolve_new_cards_ignore_review_limit(db)
        # Anki charges today's new-card introductions against the review-per-day
        # limit too (Layer 76 — rslib/decks/limits.rs:104-108), unless the flag is ON.
        # Interday learning cards due today charge it as well (Layer 79 —
        # gathering.rs gathers queue=3 under LimitKind::Review), flag or no flag.
        review_budget = effective_review_budget(
            review_cap,
            reviews_today,
            introduced_today,
            interday_learning_due=db.count_interday_learning_due(today),
            new_cards_ignore_review_limit=ignore_review_limit,
        )
        review_remaining = min(review_due_raw, review_budget)
        # New-sibling bury (Anki's bury_new): a new card whose sibling is gathered
        # into today's queue (review-due-today / learning / graded-today) is buried
        # out of the new pool. `_compute_live_main` already applies this to the
        # served queue; the bury-aware count keeps the badge consistent with it.
        # Falls back to the raw count when bury_new is off (no regression).
        bury_new, _ = resolve_bury_new(db)
        new_available = db.count_new_available_collocations(today) if bury_new else db.count_new_available()
        new_badge = min(remaining_quota, new_available)
        # When "New cards ignore review limit" is OFF, the review limit also caps new
        # cards: when the day's review budget is consumed by due reviews, Anki shows 0
        # new even with new/day > 0 (e.g. review cap 50 + 194 due → 0 new). The served
        # queue applies the same cap (`_compute_live_main`, Layer 77). `review_budget`
        # already nets out reviews AND new intros done today (Layer 76), matching Anki's
        # `new = min(new_limit, review_limit - review_count)` after both are charged.
        # Brief #4a: skip this cap entirely when the flag is ON (new ignores the limit).
        if not ignore_review_limit:
            new_badge = min(new_badge, max(0, review_budget - review_remaining))
        return {
            "new": new_badge,
            "learning": db.count_learning(today),
            "review": review_remaining,
            "daily_new_cap": new_cap,
            "cap_source": new_cap_source,
            "daily_review_cap": review_cap,
            "review_cap_source": review_cap_source,
            "fsrs_source": fsrs_source,
        }


# ── Admin endpoints ────────────────────────────────────────────────────────────


_VALID_USER_STATES = {"new", "learning", "review", "known", "ignored"}
_STATE_MAP = {
    "new": SRSState.NEW,
    "learning": SRSState.LEARNING,
    # `set_state_by_id` only changes the state label, preserving stability /
    # difficulty / due_at / reps — so cycling a card back to `review` restores
    # its original FSRS schedule rather than fabricating one.
    "review": SRSState.REVIEW,
    "known": SRSState.KNOWN,
    "ignored": SRSState.SUSPENDED,
}


@router.post("/items", status_code=201, response_model=SrsItemResponse)
async def create_item(body: CreateItemRequest, request: Request):
    db = request.state.srs_db
    if body.word_count < 1:
        from fastapi import HTTPException as _HTTPException

        raise _HTTPException(status_code=422, detail="word_count must be >= 1")

    # LLM auto-translate if translation is empty
    translation = body.translation
    if translation == "":
        llm_client = app_state.llm(request)
        if llm_client is not None:
            translation = await translate_term(llm_client, body.text, body.language_code)

    unit = SyntacticUnit(
        text=body.text,
        translation=translation,
        word_count=body.word_count,
        difficulty=1,
        source="user",
        lemma=body.text.lower() if body.word_count == 1 else None,
        source_sentence=body.source_sentence,
        source_lesson_id=body.source_lesson_id,
        source_line_index=body.source_line_index,
    )
    existing = db.get_collocation(body.text)
    if existing is not None:
        raise HTTPException(status_code=409, detail=f"Item already exists: {body.text!r}")
    db.add_collocation(unit, language_code=body.language_code)
    # Exact guid lookup (like _persist_new_card) — the LIKE-search used before
    # could return a superstring row ("Dober dan" for "dan") and attach the new
    # card's media to it.
    guid = compute_guid(unit.text, body.language_code, unit.disambig_key or "")
    row_id = db.get_collocation_id_by_guid(guid)
    if row_id is None:  # pragma: no cover — defensive; add_collocation just inserted
        raise HTTPException(status_code=500, detail="Failed to retrieve created item")
    result = db.get_collocation_by_id(row_id)
    if result is None:  # pragma: no cover — defensive; id came from get_collocation_id_by_guid
        raise HTTPException(status_code=500, detail="Failed to retrieve created item")
    _, item, lang = result
    # Complete the card now (image + audio) so it renders in /review without a
    # sync — the user added it in TunaTale; it shouldn't depend on Anki.
    llm = app_state.llm(request)
    await _generate_add_time_media(db, llm, row_id, unit, language_code=body.language_code)
    img = db.get_image_filename(row_id)
    image_url = f"/api/srs/media/{img}" if img else None
    aud = db.get_audio_filename(row_id)
    audio_url = f"/api/srs/media/{aud}" if aud else None
    return _item_to_dict(row_id, item, lang, image_url, audio_url, db=db)


def _insert_card(db, unit: SyntacticUnit, language_code: str) -> tuple[int, bool]:
    """Add *unit* (idempotent by guid); its ``(collocation id, was_created)``."""
    was_created = db.add_collocation(unit, language_code=language_code)
    coll_id = db.get_collocation_id_by_guid(compute_guid(unit.text, language_code, unit.disambig_key or ""))
    if coll_id is None:  # pragma: no cover — defensive; add_collocation just inserted
        raise HTTPException(status_code=500, detail="Failed to create collocation")
    return coll_id, was_created


async def _persist_new_card(
    db,
    unit: SyntacticUnit,
    language_code: str,
    *,
    synthesize: bool,
    audio_sentence: str = "",
    audio_word: str = "",
    llm=None,
    media_word: str | None = None,
) -> dict:
    """Add a NEW collocation and return its ``{id, was_created, item}`` dict.

    Shared persistence tail for the card-creating endpoints that complete the card
    before they answer (``/items/sense`` and ``/inflection-clozes``): insert (idempotent by guid), look the id back up,
    best-effort synthesize cloze audio when ``synthesize`` and the row is newly
    created, then serialize. ``audio_sentence`` is the *raw* sentence (never the
    pre-clozed ``source_sentence``) and ``audio_word`` the surface to voice.
    ``media_word`` is forwarded to ``_generate_add_time_media`` as the word to
    fetch image/audio for — ``None`` (the default) falls back to ``unit.text``,
    so the /inflection-clozes caller needs no change. For a
    newly-created *vocab* card, fetch image + word audio inline so it's
    complete in /review without a sync (no-op for cloze / missing Pixabay key).
    """
    coll_id, was_created = _insert_card(db, unit, language_code)

    if synthesize and was_created:
        try:
            await synthesize_cloze_audios(db, coll_id, audio_sentence, audio_word, voice=get_tts_voice(language_code))
        except Exception:
            _logger.warning("Failed to synthesize cloze audio for %r", unit.text)

    if was_created:
        await _generate_add_time_media(db, llm, coll_id, unit, language_code=language_code, media_word=media_word)

    result = db.get_collocation_by_id(coll_id)
    if result is None:  # pragma: no cover — defensive; id came from get_collocation_id_by_guid
        raise HTTPException(status_code=500, detail="Failed to retrieve created collocation")
    return _card_response(db, coll_id, result[1], language_code, was_created=was_created)


def _card_response(db, coll_id: int, item: SRSItem, language_code: str, *, was_created: bool) -> dict:
    """The ``{id, was_created, item}`` body every card-creating endpoint answers with."""
    img = db.get_image_filename(coll_id)
    image_url = f"/api/srs/media/{img}" if img else None
    aud = db.get_audio_filename(coll_id)
    audio_url = f"/api/srs/media/{aud}" if aud else None
    return {
        "id": coll_id,
        "was_created": was_created,
        "item": _item_to_dict(coll_id, item, language_code, image_url, audio_url, db=db),
    }


async def _analyze_surface(db, language_code: str, sentence: str, surface: str):
    """The tagger's reading of *surface* as it stands in *sentence*, or ``None``.

    Shared by the card-creating endpoints, so they cannot disagree about a
    word's class. Offloads the (classla) lemmatizer off the event loop — see
    get_lesson_transcript.
    """
    lemmatizer = get_lemmatizer(language_code)
    mv = model_version_for(lemmatizer)
    analyses = await anyio.to_thread.run_sync(analyze_sentence_cached, db, lemmatizer, sentence, language_code, mv)
    return next((ta for ta in analyses if ta.surface.casefold() == surface.casefold()), None)


# Words that name nothing in an English gloss: a gloss made only of these ('we will')
# cannot be checked against another, and cannot vouch for one ('be').
_GLOSS_FUNCTION_WORDS = frozenset(
    [
        "i",
        "you",
        "he",
        "she",
        "it",
        "we",
        "they",
        "me",
        "him",
        "her",
        "us",
        "them",
        "my",
        "your",
        "his",
        "its",
        "our",
        "their",
        "will",
        "would",
        "shall",
        "be",
        "is",
        "are",
        "am",
        "was",
        "were",
        "been",
        "being",
        "to",
        "the",
        "a",
        "an",
        "of",
        "not",
        "do",
        "does",
        "did",
        "have",
        "has",
        "had",
        "can",
        "let",
        "let's",
        "s.o",
        "s.t",
    ]
)


def _content_words(gloss: str) -> set[str]:
    """*gloss*'s content words, each with its base forms (keeps -> keep)."""
    words = {w for w in re.findall(r"[a-z.']+", gloss.casefold()) if w not in _GLOSS_FUNCTION_WORDS}
    return words | {base for w in words for base in base_forms(w)}


def _gloss_fits(passed: str, model: str) -> bool:
    """Whether the model's gloss of a form can stand for the gloss passed in: it shares a
    content word with it, or the passed gloss has none to share."""
    need = _content_words(passed)
    return not need or bool(need & _content_words(model))


async def _dictionary_gloss(
    llm_client, *, surface: str, front: str, language_code: str, upos: str | None, sentence: str
) -> str:
    """The dictionary meaning of a vocab card's *front*, or "" to keep the gloss.

    The transcript gloss is the *in-context* meaning: a verb's conjugation
    ("pokazem" → "I will show"), a noun's number (Cebuano babaye → "girls" from
    a plural line), or a neighbour's meaning (uban → "let's accompany" from
    "Mag-uban ta", tunatale-jm3d). A card wants the dictionary sense, which only
    the LLM can produce; the sentence still picks WHICH sense. Gloss the card
    FRONT, in its sentence, not the bare lemma: a Tagalog lemma is a root
    ("punta"), which is also a Spanish loan meaning "point", and that is the
    sense the model picked for a "pumunta" card (live, 2026-09-24). "" with no
    model, or on an answer that is not a gloss.
    """
    if llm_client is None:
        return ""
    return await generate_word_gloss(
        llm_client, surface=surface, lemma=front, source_lang=language_code, pos=upos, sentence=sentence
    )


def _lesson_sentence_translation(lesson, sentence: str) -> str:
    """The English of *sentence* as *lesson* records it, or "".

    Shared by the two card-creating endpoints that mint clozes from a reader
    tap (``/items/base`` and ``/inflection-clozes``), so they cannot disagree
    about which line a sentence is.
    """
    from app.models.lesson import extract_sentence_translations_from_translated

    sentence_translations: dict[str, str] = dict(lesson.generation_metadata.get("sentence_translations", {}))
    for k, v in extract_sentence_translations_from_translated(lesson).items():
        sentence_translations.setdefault(k, v)
    found = sentence_translations.get(sentence, "")
    if not found:
        # The transcript passes a sentence reconstructed from surfaces, which
        # drops the lesson key's internal punctuation. Fall back to a
        # punctuation/case-insensitive match.
        match_index = {normalize_sentence_key(k): v for k, v in sentence_translations.items()}
        found = match_index.get(normalize_sentence_key(sentence), "")
    return found


def _backfill_sentence_translation(
    db, unit: SyntacticUnit, language_code: str, sentence_translation: str, result: dict
) -> None:
    """Self-healing backfill (mirrors /listen, srs.py:461). add_collocation is
    idempotent by guid and does NOT update an existing row, so a cloze first
    minted without lesson context (empty sentence_translation) would strand
    permanently — no Anki Back Extra <span class="st">. When a translation was
    resolved and the add re-hit an existing row that lacks one, stamp it dirty
    so the next sync rewrites Back Extra. (A freshly-created row already carries
    the translation from `unit`, so only the idempotent path needs this.)
    """
    if sentence_translation and not result["was_created"]:
        guid = compute_guid(unit.text, language_code, unit.disambig_key or "")
        stored = db.get_collocation_by_guid(guid)
        if not stored.syntactic_unit.source_sentence_translation:
            db.set_sentence_translation_dirty(guid, sentence_translation)


@router.post(
    "/items/base",
    status_code=200,
    response_model=CreateCardResponse,
)
async def create_base_card(
    body: CreateBaseCardRequest, request: Request, background_tasks: BackgroundTasks
) -> dict | JSONResponse:
    """Create a base card for an unknown clicked word (Phase 5, Part C / decision 8, C-a).

    Branches by word type (the word-learning state machine):
      - function word → production-only cloze (the *surface* blanked in the sentence)
      - content word  → vocab (recognition + production)
    Both created in NEW state. Idempotent by the base guid. Honors the
    add_collocation card-adding contract (no Anki ids; sync_create_new mints +
    links).

    Nothing here waits on a network (tunatale-v7c4.3: one tap took 38 s). The card
    is made with the meaning at hand, graded when the caller asks to ``start`` it,
    and answered; ``_complete_base_card`` then gets the model's gloss, the picture
    and the sound.
    """
    db = request.state.srs_db
    lang = body.language_code
    lemma = body.lemma.casefold()

    # Clozes-only verbs (e.g. biti) have no base card — only per-form conjugation
    # clozes via /inflection-clozes. Reject so a click can't mint a spurious base.
    if is_clozes_only_verb(lemma, lang):
        raise HTTPException(status_code=409, detail="Clozes-only verb has no base card")

    # POS-first function-word detection: read the active surface's UPOS from the
    # sentence (classla → AUX for biti forms etc.; LowercaseLemmatizer → "" so the
    # curated include-list is the sole signal). The surface is checked too — an
    # inflected function form (classla "sem" → lemma "biti") classifies via its
    # surface even when the dictionary lemma isn't itself a function word.
    analysis = await _analyze_surface(db, lang, body.sentence, body.surface)
    upos = analysis.upos if analysis else None
    gender = analysis.gender if analysis else ""
    # Check both lemma and surface with the surface's upos (a single-word click).
    upos_map = {lemma.casefold(): upos, body.surface.casefold(): upos} if upos else None
    is_func = is_function_word_for(lemma, {lemma, body.surface}, lang, upos_map)
    if is_func:
        # Blank the surface as it appeared, not the dictionary lemma (Phase 2b):
        # the cloze must reference the word present in the stored sentence.
        source_sentence = make_cloze_text(body.surface, body.sentence)
        card_type = "cloze"
    else:
        source_sentence = body.sentence
        card_type = "vocab"

    # Stanza can return a truncated fragment as the lemma (`trøtt` → `trø`). When
    # the fragment fails the language's plausibility check, front the card with the
    # surface as it appeared — the headword stays a real word, never a skipped card.
    lemma_plausible = get_lemma_plausible(lang)
    headword = lemma
    if card_type == "vocab" and lemma_plausible is not None and not lemma_plausible(body.surface, lemma):
        headword = body.surface.casefold()
    front = format_vocab_headword(headword, upos, lang) if card_type == "vocab" else lemma

    # A vocab card takes its dictionary meaning, not the lesson's in-context
    # gloss. A cloze keeps its gloss: it names a grammatical role, and the
    # curated ones (og, si) must not be re-glossed away.
    translation = body.translation
    settled = ""
    if card_type == "vocab":
        # A listed pronoun's gloss is the pronoun table's (kami is "we (not
        # including you)", not "we"), under the same tag gate as the pronoun veto:
        # a listed word the tagger read as something else is not that pronoun.
        if upos in (None, "", "PRON"):
            settled = pronoun_gloss(lemma, lang) or ""
        settled = spatial_gloss(lemma, lang) or settled
        # Any other word's is the model's, after the response. Until then, and for
        # good when there is no answer, the language's dictionary stands in, then
        # the lesson's gloss.
        translation = settled or dictionary_gloss(lang, front) or translation

    # A cloze shows its sentence, so it carries the sentence's English (Anki's
    # Back Extra). Before tunatale-0ycs this endpoint dropped it, and every
    # reader-added function-word cloze reached Anki with no translation. A vocab
    # card shows no sentence and takes none.
    sentence_translation = ""
    if card_type == "cloze" and body.lesson_id:
        lesson = request.state.content_store.get_readable_content(body.lesson_id)
        if lesson is not None:
            sentence_translation = _lesson_sentence_translation(lesson, body.sentence)

    unit = SyntacticUnit(
        text=front,
        translation=translation,
        word_count=1,
        difficulty=1,
        source="user",
        lemma=headword,
        card_type=card_type,
        source_sentence=source_sentence,
        source_sentence_translation=sentence_translation,
        # The tagger's in-context gender wins; a blank one (prod's table
        # lemmatizer) falls back to the lemma lookup (tunatale-vvb6).
        article=get_gender_article(lang, gender, lemma=headword) if upos == "NOUN" else "",
    )
    coll_id, was_created = _insert_card(db, unit, lang)
    if was_created:
        background_tasks.add_task(
            app_state.background_work(request.app).track("base_card", _complete_base_card),
            db,
            app_state.llm(request),
            coll_id,
            unit,
            language_code=lang,
            surface=body.surface,
            sentence=body.sentence,
            upos=upos,
            media_word=headword,
            settled=bool(settled),
        )
    if body.start:
        # Through the one grading path. No await reaches the event loop between the
        # insert and this, so nothing can read the card in between.
        directions = db.get_collocation_by_id(coll_id)[1].directions
        first = Direction.RECOGNITION if Direction.RECOGNITION in directions else Direction.PRODUCTION
        if directions[first].state is SRSState.NEW:
            try:
                await drill_feedback(coll_id, first.value, DrillRequest(rating="good"), request)
            except Exception:
                # Answered, not raised: a raised error drops the background work, and
                # the retry finds the card made and queues none (tunatale-v7c4.5).
                _logger.exception("base card %r: first grade failed", unit.text)
                return JSONResponse(
                    status_code=500,
                    content={"detail": "The card was added, but its first grade failed"},
                    background=background_tasks,
                )
    result = _card_response(db, coll_id, db.get_collocation_by_id(coll_id)[1], lang, was_created=was_created)
    _backfill_sentence_translation(db, unit, lang, sentence_translation, result)
    return result


async def _complete_base_card(
    db,
    llm,
    coll_id: int,
    unit: SyntacticUnit,
    *,
    language_code: str,
    surface: str,
    sentence: str,
    upos: str | None,
    media_word: str,
    settled: bool,
) -> None:
    """Give a card the reader just added its dictionary meaning, picture and sound, AFTER the response.

    The gloss comes first because the picture is looked up by it (as in
    ``_complete_listen_media``). It is written dirty, since a sync may have minted
    the note meanwhile, and only over the meaning the card was made with: an edit
    made while the model was thinking is kept. *settled*: the meaning is a
    curated table's and is not asked about.
    """
    if unit.card_type == "cloze":
        try:
            await synthesize_cloze_audios(db, coll_id, sentence, surface, voice=get_tts_voice(language_code))
        except Exception:
            _logger.warning("Failed to synthesize cloze audio for %r", unit.text)
        return
    if not settled:
        gloss = await _dictionary_gloss(
            llm, surface=surface, front=unit.text, language_code=language_code, upos=upos, sentence=sentence
        )
        if gloss:
            guid = compute_guid(unit.text, language_code, unit.disambig_key or "")
            db.set_translation_dirty(guid, gloss, unless_changed_from=unit.translation)
        else:
            # Said out loud: offline on 2026-10-21 the base card hibalo silently kept
            # nakahibalo's 'knew' (tunatale-iiwm.5).
            why = (
                "no gloss from the model; took the dictionary's"
                if dictionary_gloss(language_code, unit.text)
                else "no gloss from the model or the dictionary; kept the lesson's"
            )
            _logger.warning("base card %r: %s %r", unit.text, why, unit.translation)
    now = db.get_collocation_by_id(coll_id)
    if now is None:
        return  # Removed while the gloss was asked for.
    try:
        await _generate_add_time_media(
            db, llm, coll_id, now[1].syntactic_unit, language_code=language_code, media_word=media_word
        )
    except Exception:
        _logger.warning("base card %r: media failed", unit.text, exc_info=True)


@router.post("/items/sense", status_code=200, response_model=CreateCardResponse)
async def create_sense_card(body: CreateSenseCardRequest, request: Request) -> dict:
    """Give a spelling a second card, for a meaning its first card does not have.

    Norwegian ``gang`` is one card, "hall", and every lesson line that uses it
    means "time" (bd tunatale-ceuc). The reader shows the lesson's gloss over
    the card's translation; this is its "different meaning" action. The new
    card is the first card's word again — same front, lemma and article — told
    apart by a key made from the meaning (``sense_match.py::sense_label``), the
    shape the Slovene deck already uses for ``barva`` "color" / "paint".

    What it guarantees is that the mint changes what the learner sees: the
    gloss the card was made from resolves to it afterwards
    (``transcript.py::choose_lemma_card``). So a meaning one of the spelling's
    cards already has makes nothing and answers with that card, and a verb's
    dictionary re-gloss is used only while it still shares the gloss's meaning.
    That same check is what makes a second tap idempotent, which the key alone
    could not: the re-gloss is a model's answer and may differ next time.

    Single-word vocab cards only. ``choose_lemma_card`` picks among the VOCAB
    cards that share a LEMMA, so a sense card beside a cloze, or beside a
    phrase (which is found by its span and carries no lemma), could never be
    resolved to. NEW, no Anki ids: the card-adding contract, and
    ``sync_create_new`` mints the note.
    """
    db = request.state.srs_db
    lang = body.language_code
    found = db.get_collocation_by_id(body.item_id)
    if found is None:
        raise HTTPException(status_code=404, detail="Item not found")
    first = found[1].syntactic_unit
    if first.card_type != "vocab" or not first.lemma:
        raise HTTPException(status_code=409, detail="Only a single-word vocab card can have a second sense card")
    gloss = body.translation.strip()
    if not sense_label(gloss):
        raise HTTPException(status_code=422, detail="A second sense needs a meaning to name it by")

    for cid, item in db.get_collocations_by_lemma_with_id(first.lemma):
        unit = item.syntactic_unit
        if unit.card_type == "vocab" and names_same_sense(gloss, unit.translation or ""):
            return _card_response(db, cid, item, lang, was_created=False)

    listed = second_sense_for(first.text, lang, gloss)
    if listed is not None:
        # A sense the language's table lists is keyed and glossed as the table
        # says, or it is drawn and glossed as nothing (tunatale-y68q).
        return await _listed_sense_card(db, request, first, lang, listed, body.sentence)

    analysis = await _analyze_surface(db, lang, body.sentence, body.surface)
    regloss = await _dictionary_gloss(
        app_state.llm(request),
        surface=body.surface,
        front=first.text,
        language_code=lang,
        upos=analysis.upos if analysis else None,
        sentence=body.sentence,
    )
    translation = regloss if names_same_sense(gloss, regloss) else gloss
    key = sense_label(translation)
    # UNIQUE(text, disambig_key): a key that reads as a word class may BE the
    # first card's ("noun"), and would be resolved as a class besides.
    if upos_for_disambig(key) is not None:
        key = f"sense:{key}"
    return await _mint_sense_card(db, request, first, lang, translation, key, body.sentence)


async def _listed_sense_card(db, request: Request, first: SyntacticUnit, lang: str, key: str, sentence: str) -> dict:
    """The card for *first*'s listed second sense *key*: an existing one, its long word's, or a new one."""
    merged = merged_card(first.text, lang, key)
    if merged is not None:
        # Its meaning is the long word's card (tunatale-h0q3.71); a card of its own would undo the merge.
        cid = db.get_collocation_id_by_guid(compute_guid(merged[0], lang, merged[1]))
        if cid is None:
            raise HTTPException(
                status_code=409, detail=f"This meaning is the card for {merged[0]}, which is not in the deck"
            )
        return _card_response(db, cid, db.get_collocation_by_id(cid)[1], lang, was_created=False)
    cid = db.get_collocation_id_by_guid(compute_guid(first.text, lang, key))
    if cid is not None:
        return _card_response(db, cid, db.get_collocation_by_id(cid)[1], lang, was_created=False)
    translation = load_senses(lang)[(first.text.strip().casefold(), key)][2]
    return await _mint_sense_card(db, request, first, lang, translation, key, sentence)


async def _mint_sense_card(
    db, request: Request, first: SyntacticUnit, lang: str, translation: str, key: str, sentence: str
) -> dict:
    unit = SyntacticUnit(
        text=first.text,
        translation=translation,
        word_count=first.word_count,
        difficulty=1,
        source="user",
        lemma=first.lemma,
        card_type="vocab",
        disambig_key=key,
        # The line the meaning was met in, which is what tells the two cards
        # apart for a reader of either.
        source_sentence=sentence,
        article=first.article,
    )
    return await _persist_new_card(db, unit, lang, synthesize=False, llm=app_state.llm(request), media_word=first.lemma)


@router.get("/items", status_code=200, response_model=ListItemsResponse)
async def list_items(
    request: Request,
    search: str | None = None,
    state: str | None = None,
    sort: str = "text",
    order: str = "asc",
    limit: int = 50,
    offset: int = 0,
):
    db = request.state.srs_db
    state_enum = SRSState(state) if state else None
    try:
        rows, total = db.list_collocations(
            limit=limit,
            offset=offset,
            search=search,
            state=state_enum,
            order_by=sort,
            order_dir=order,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    image_map = db.get_image_filenames([rid for rid, _, _ in rows])
    # The Cards page's "Sounds wrong?" item needs it (tunatale-d4h5); without it the item never showed.
    audio_map = db.get_audio_filenames([rid for rid, _, _ in rows])
    return {
        "items": [
            _item_to_dict(
                rid,
                item,
                lang,
                image_url=f"/api/srs/media/{image_map[rid]}" if rid in image_map else None,
                audio_url=f"/api/srs/media/{audio_map[rid]}" if rid in audio_map else None,
                db=db,
            )
            for rid, item, lang in rows
        ],
        "total": total,
    }


@router.patch("/items/{item_id}", status_code=200, response_model=SrsItemResponse)
async def patch_item(item_id: int, body: UpdateItemRequest, request: Request):
    db = request.state.srs_db
    found = db.get_collocation_by_id(item_id)
    if found is None:
        raise HTTPException(status_code=404, detail="Item not found")
    if is_sentence_key(found[1].syntactic_unit.disambig_key):
        # A lesson card's row is found again by its guid, which is built from its
        # text: an edit here made the next mint add a second row under the same
        # key, which holds a sentence line at every sync and raised a drill row
        # out of it. The card shows the lesson's line either way, from card_data.
        raise HTTPException(status_code=409, detail="A lesson card is corrected in its lesson")
    try:
        db.update_collocation_fields(item_id, text=body.text, translation=body.translation)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    row_id, item, lang = db.get_collocation_by_id(item_id)
    return _item_to_dict(row_id, item, lang, db=db)


@router.delete("/items/{item_id}", status_code=200, response_model=StatusResponse)
async def delete_item(item_id: int, request: Request):
    db = request.state.srs_db
    if db.get_collocation_by_id(item_id) is None:
        raise HTTPException(status_code=404, detail="Item not found")
    db.delete_collocation(item_id)
    return {"status": "deleted"}


@router.post("/items/bulk-delete", status_code=200, response_model=BulkDeleteResponse)
async def bulk_delete_items(body: BulkDeleteRequest, request: Request):
    db = request.state.srs_db
    deleted = db.delete_collocations(body.ids)
    return {"deleted": deleted}


@router.post("/items/{item_id}/request-production", status_code=200, response_model=ProductionRequestResponse)
async def request_production(item_id: int, request: Request):
    """Ask for this word's production card; a sync mints it and brings the word forward (tunatale-dvdm.4).

    The reader's no-card produce rail offers it. Nothing is written to Anki here:
    a request path never opens the collection, so the ask is recorded and
    ``promote_production_cards`` serves it first.
    """
    status = request.state.srs_db.request_production(item_id)
    if status == "missing":
        raise HTTPException(status_code=404, detail="Item not found")
    if status == "ineligible":
        raise HTTPException(status_code=409, detail="This word already has a production card, or cannot carry one")
    return {"status": status}


@router.post("/items/{item_id}/reset", status_code=200, response_model=SrsItemResponse)
async def reset_item(item_id: int, request: Request):
    db = request.state.srs_db
    if db.get_collocation_by_id(item_id) is None:
        raise HTTPException(status_code=404, detail="Item not found")
    db.reset_collocation(item_id)
    row_id, item, lang = db.get_collocation_by_id(item_id)
    return _item_to_dict(row_id, item, lang, db=db)


@router.post(
    "/items/{item_id}/state",
    status_code=200,
    response_model=SrsItemResponse,
)
async def set_item_state(item_id: int, body: SetStateRequest, request: Request):
    if body.state not in _VALID_USER_STATES:
        raise HTTPException(
            status_code=422, detail=f"Invalid state: {body.state!r}. Must be one of {sorted(_VALID_USER_STATES)}"
        )
    db = request.state.srs_db
    if db.get_collocation_by_id(item_id) is None:
        raise HTTPException(status_code=404, detail="Item not found")
    if body.state == "learning":
        db.promote_to_learning(item_id)
    elif body.state == "known":
        from app.srs.anki_mirror.queue_stats import resolve_fsrs_params, resolve_maximum_review_interval
        from app.srs.fsrs import stability_for_interval

        max_ivl, _ = resolve_maximum_review_interval(db)
        params, _ = resolve_fsrs_params(db)
        dr = params.desired_retention
        stability = stability_for_interval(max_ivl, dr)
        due_date = anki_today() + timedelta(days=max_ivl)
        due_at = due_at_rollover_utc(due_date)
        db.mark_known(item_id, due_at=due_at, stability=stability)
    else:
        db.set_state_by_id(item_id, _STATE_MAP[body.state])
    row_id, item, lang = db.get_collocation_by_id(item_id)
    return _item_to_dict(row_id, item, lang, db=db)


@router.post(
    "/items/{item_id}/restore-known",
    status_code=200,
    response_model=SrsItemResponse,
)
async def restore_known_item(item_id: int, request: Request):
    """Reverse a "Mark known" — restore the snapshotted pre-known schedule.

    Dedicated rather than overloading set_item_state: the "review"/"new" state
    mappings there are label-only / full-reset and would be confusing here.
    No-op (still 200) when the item has no known snapshot.
    """
    db = request.state.srs_db
    if db.get_collocation_by_id(item_id) is None:
        raise HTTPException(status_code=404, detail="Item not found")
    db.restore_known(item_id)
    row_id, item, lang = db.get_collocation_by_id(item_id)
    return _item_to_dict(row_id, item, lang, db=db)


@router.post(
    "/items/{item_id}/untrack",
    status_code=200,
    response_model=UntrackItemResponse,
)
async def untrack_item(item_id: int, request: Request):
    db = request.state.srs_db
    if db.get_collocation_by_id(item_id) is None:
        raise HTTPException(status_code=404, detail="Item not found")
    result = db.untrack_collocation(item_id)
    if result["action"] == "deleted":
        return {"action": "deleted"}
    row_id, item, lang = db.get_collocation_by_id(item_id)
    return {"action": "suspended", "item": _item_to_dict(row_id, item, lang, db=db)}


@router.post(
    "/items/{item_id}/suspend",
    status_code=200,
    response_model=SrsItemResponse,
)
async def suspend_item(item_id: int, body: SuspendRequest, request: Request):
    db = request.state.srs_db
    if db.get_collocation_by_id(item_id) is None:
        raise HTTPException(status_code=404, detail="Item not found")
    dir_enum: Direction | None = None
    if body.direction is not None:
        try:
            dir_enum = Direction(body.direction)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=f"Invalid direction: {body.direction!r}") from exc
    db.set_suspended(item_id, body.suspended, direction=dir_enum)
    row_id, item, lang = db.get_collocation_by_id(item_id)
    return _item_to_dict(row_id, item, lang, db=db)


@router.post("/ignored-lemmas", status_code=200, response_model=StatusResponse)
async def add_ignored_lemma(body: IgnoreLemmaRequest, request: Request):
    db = request.state.srs_db
    db.add_ignored_lemma(body.language_code, body.lemma)
    return {"status": "ok"}


@router.delete("/ignored-lemmas", status_code=200, response_model=StatusResponse)
async def remove_ignored_lemma(lemma: str, language_code: str, request: Request):
    db = request.state.srs_db
    db.remove_ignored_lemma(language_code, lemma)
    return {"status": "ok"}


def _queue_item_to_dict(
    row_id: int,
    item: SRSItem,
    lang: str,
    direction: Direction,
    db,
    ambiguous_surfaces: set[str] | None = None,
    homograph_surfaces: set[str] | None = None,
    same_front_ids: frozenset[int] | set[int] = frozenset(),
    *,
    prefetched: _QueuePrefetch | None = None,
) -> dict:
    if prefetched is None:  # one card on its own: its own reads
        prefetched = _QueuePrefetch(db, [row_id])
    media = prefetched.media(row_id)
    img = media.get("image")
    image_url = f"/api/srs/media/{img}" if img else None
    aud = media.get("audio")
    if item.syntactic_unit.card_type == "cloze":
        sent_aud = media.get("sentence_audio")
        audio_url = f"/api/srs/media/{sent_aud}" if sent_aud else None
        word_audio_url = f"/api/srs/media/{aud}" if aud else None
    else:
        audio_url = f"/api/srs/media/{aud}" if aud else None
        word_audio_url = None
    base = _item_to_dict(
        row_id,
        item,
        lang,
        image_url,
        audio_url,
        ambiguous_surfaces,
        homograph_surfaces,
        same_front_ids,
        db=db,
        prefetched=prefetched,
    )
    base["direction"] = direction.value
    base["word_audio_url"] = word_audio_url
    base["audio_source"] = media.get("audio_source") if item.syntactic_unit.card_type == "vocab" else None
    base["sentence_note"] = review_note(db, row_id, item, _MEDIA_DIR)
    # `_item_to_dict` populates flat fields from recognition (or production for
    # cloze). For a queue item that's the OTHER direction, those values misrepresent
    # the actual card on screen: a production card due today + heavily-reviewed can
    # come back with recognition's untouched stats. Override every per-direction
    # field with the queued direction's authoritative value.
    ds = item.directions[direction]
    base["state"] = ds.state.value
    base["due_at"] = ds.due_at.isoformat()
    base["stability"] = ds.stability
    base["difficulty"] = ds.difficulty
    base["reps"] = ds.reps
    base["lapses"] = ds.lapses
    base["last_review"] = ds.last_review.isoformat() if ds.last_review else None
    base["due_day_level"] = _due_day_level(db, row_id, direction, ds, prefetched.day_level)
    return base


@router.post(
    "/inflection-clozes",
    status_code=200,
    response_model=CreateCardResponse,
)
async def create_inflection_cloze(body: InflectionClozeRequest, request: Request) -> dict:
    """Create one morphology cloze for an inflected surface (Phase 4a).

    Gated on the lemma's base production being in REVIEW or KNOWN.
    Idempotent by guid. Follows the add_collocation contract
    (card_type=cloze, no Anki ids).
    """
    db = request.state.srs_db
    language_code = body.language_code

    # 1. Eligibility gate — base word production must be REVIEW/KNOWN.
    #    Clozes-only verbs (e.g. biti) have no base card and are ungated.
    if not is_clozes_only_verb(body.lemma, language_code):
        resolved = db.get_collocation_by_lemma_with_id(body.lemma)
        if resolved is None:
            raise HTTPException(status_code=409, detail="Base word not yet learned")
        base_id, base = resolved
        prod = base.directions.get(Direction.PRODUCTION)
        if prod is None:
            # The word's production card may live on a separate Cloze note — that
            # is what happens to a word that cannot be pictured. Its collocation
            # is separate because sync maps one Anki note to one row, so the
            # production direction is genuinely absent HERE while the card very
            # much exists.
            covering = db.get_covering_cloze(base_id)
            if covering is not None:
                prod = covering[1].directions.get(Direction.PRODUCTION)
        # Two different facts, deliberately not one message. A production card
        # that does not exist at all is waiting on the sync's promotion phase
        # (tunatale-qf6.2, paced); one in NEW/learning is waiting on the learner.
        #
        # The "yet" is load-bearing and must not be said to a cloze-covered word:
        # the promotion phase excludes those by design, so no mint will ever
        # come, and the message would be a specific false promise rather than a
        # vague true one.
        if prod is None:
            raise HTTPException(status_code=409, detail="Base word has no production card yet")
        if prod.state not in (SRSState.REVIEW, SRSState.KNOWN):
            raise HTTPException(status_code=409, detail="Base word not yet learned")

    # 2. Degenerate guard — surface == lemma reveals the answer
    if body.lemma.casefold() == body.surface.casefold():
        raise HTTPException(status_code=422, detail="Surface equals lemma — nothing to cloze")

    # 3. Resolve word gloss + sentence translation from the lesson, mirroring
    #    /listen. The grammar hint lives in its own `grammar` field — never the
    #    translation — so it can't leak into the displayed L1 gloss.
    word_translation = body.translation
    sentence_translation = ""
    if body.lesson_id:
        lesson = request.state.content_store.get_readable_content(body.lesson_id)
        if lesson is not None:
            token_glosses: dict[str, str] = lesson.generation_metadata.get("token_glosses", {})
            sentence_translation = _lesson_sentence_translation(lesson, body.sentence)
            if not word_translation:
                word_translation = token_glosses.get(body.surface.lower()) or token_glosses.get(body.lemma) or ""

    # 3b. Prefer an LLM gloss of the specific inflected form — the token gloss is
    #     the *base* meaning and biti forms have only the grammar hint, so neither
    #     conveys the conjugation ("boste" → "you will be"). classla supplies the
    #     lemma/feature; the LLM supplies the English. Fail-soft: keep the
    #     resolved fallback when the LLM is absent or errors.
    llm_client = app_state.llm(request)
    if llm_client is not None:
        gloss = await generate_word_gloss(
            llm_client,
            surface=body.surface,
            lemma=body.lemma,
            source_lang=language_code,
            feature=body.feature,
            sentence=body.sentence,
        )
        # A gloss passed in that names something (Mobilar 'will keep vigil') vouches for
        # the word: the model's must share one of its content words, or it glossed a
        # neighbour ('we will', from the 'mi' after it; tunatale-yxeb). A passed gloss
        # with none ('be' for biti) vouches for nothing, and the model's form-gloss wins.
        if gloss and _gloss_fits(word_translation, gloss):
            word_translation = gloss
        elif gloss:
            _logger.warning(
                "inflection cloze %r: kept %r over the model's %r, which shares no word with it",
                body.surface,
                word_translation,
                gloss,
            )

    # 4. Build + create (mirrors /listen morphology-cloze block)
    disambig = f"morph:{body.feature.replace(':', '-')}"
    cloze_sent = make_morphology_cloze_text(body.surface, body.lemma, body.sentence)
    grammar_hint = inflection_cloze_grammar(body.surface, body.lemma, body.feature, language_code, word_translation)
    unit = SyntacticUnit(
        text=body.surface,
        translation=word_translation,
        word_count=1,
        difficulty=1,
        source="llm",
        lemma=body.lemma,
        disambig_key=disambig,
        card_type="cloze",
        source_sentence=cloze_sent,
        source_sentence_translation=sentence_translation,
        grammar=grammar_hint,
    )
    # 5. Persist + synthesize + serialize (always a cloze).
    result = await _persist_new_card(
        db, unit, language_code, synthesize=True, audio_sentence=body.sentence, audio_word=body.surface
    )

    # 6. Self-healing backfill: see _backfill_sentence_translation.
    _backfill_sentence_translation(db, unit, language_code, sentence_translation, result)
    return result


@router.get(
    "/review-queue",
    status_code=200,
    response_model=ReviewQueueResponse,
)
async def get_review_queue(
    request: Request, response: Response, background_tasks: BackgroundTasks, session_start: bool = False
) -> dict:
    """Return the entire ordered review queue in one shot.

    Implements Anki's queue construction: combined new-card cap across directions,
    sibling burying, and newSpread ordering.

    `session_start=1` is the deck-open analog: it advances `learning_cutoff` to
    `now` so any learning card whose timer has elapsed since the last grade jumps
    into `ready_learning`. Frontend passes it on page mount (= deck open). Other
    callers (per-grade refetch, polling) leave it false to preserve the frozen
    cutoff between grades. Mirrors Anki's `update_learning_cutoff_and_count`
    being called at queue build time (rslib scheduler/queue/builder/mod.rs:222).
    """
    # Live state; never cache. Without this, a normal browser refresh can serve
    # /review-queue from heuristic cache — the JS still runs onMount and sends
    # session_start=1, but the browser short-circuits with the cached body and
    # the rebuild never reaches the backend. Only hard-refresh (Cmd+Shift+R)
    # bypasses the cache, which is a bad UX.
    response.headers["Cache-Control"] = "no-store"

    db = request.state.srs_db
    # One connection for the request, which runs after every grade: each call opening
    # its own cost 74 of them on the live Cebuano deck (tunatale-xnv9.6). Nothing here
    # awaits, so the thread's hold covers this request alone.
    with db.held_connection():
        ordered = assemble_review_queue(db, session_start=session_start)

        # A deck open is the other moment to top up word audio (the first is the end
        # of a sync): it is the only one a learner without Anki ever has, and it
        # covers a card that came due between syncs. Not on the per-grade refetch —
        # once per session is enough, and the pass does nothing when no card lacks
        # audio. Never touches the Anki collection.
        if session_start and settings.prestage_audio_limit > 0:
            from app.cards.media.audio_prestage import prestage_card_audio

            background_tasks.add_task(
                app_state.background_work(request.app).track("prestage_audio", prestage_card_audio),
                db,
                language_code=request.state.language_code,
                limit=settings.prestage_audio_limit,
                # A lesson card's TTS follows its lesson's model pin (tunatale-tegj.5).
                store=getattr(request.state, "content_store", None),
            )

        # POS is a disambiguator: show it only where a surface spans >=2 word classes;
        # the context sentence, where a spelling has >=2 cards of any key.
        # Computed once per language present in the queue, then passed per item.
        ambiguous_by_lang: dict[str, set[str]] = {}
        homographs_by_lang: dict[str, set[str]] = {}
        same_fronts_by_lang: dict[str, set[int]] = {}
        for _rid, _item, qlang, _dir in ordered:
            if qlang not in ambiguous_by_lang:
                ambiguous_by_lang[qlang] = db.get_ambiguous_surfaces(qlang)
                homographs_by_lang[qlang] = db.get_homograph_surfaces(qlang)
                same_fronts_by_lang[qlang] = db.get_same_front_ids(qlang)
        prefetched = _QueuePrefetch(db, list({rid for rid, _it, _ql, _qd in ordered}))
        return {
            "queue": [
                _queue_item_to_dict(
                    rid,
                    it,
                    qlang,
                    qdir,
                    db,
                    ambiguous_by_lang[qlang],
                    homographs_by_lang[qlang],
                    same_fronts_by_lang[qlang],
                    prefetched=prefetched,
                )
                for rid, it, qlang, qdir in ordered
            ]
        }
