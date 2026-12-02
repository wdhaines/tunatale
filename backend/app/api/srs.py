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
from typing import Literal, NamedTuple

import anyio
from fastapi import APIRouter, BackgroundTasks, HTTPException, Request, Response
from fastapi.responses import FileResponse

from app.api import app_state
from app.api.models import (
    BackfillTranslationsResponse,
    BulkDeleteRequest,
    BulkDeleteResponse,
    CommitPendingResponse,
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
    LessonReviewQueueResponse,
    LessonTranscriptResponse,
    ListenPreviewResponse,
    ListenRequest,
    ListenResponse,
    ListensResponse,
    ListItemsResponse,
    MarkLessonReviewedResponse,
    NewCollocationsResponse,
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
from app.cards.field_map import upos_for_disambig
from app.cards.media.langeek import base_forms
from app.cards.pronoun_picture import pronoun_gloss
from app.cards.spatial_picture import spatial_gloss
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
from app.models.lesson import KeyPhraseInfo, lesson_story, project_key_phrases, story_lemmas, story_people
from app.models.srs_item import Direction, DirectionState, SRSItem, SRSState
from app.models.syntactic_unit import SyntacticUnit
from app.srs.affix_drill_card import mint_affix_drill_card
from app.srs.anki_mirror.queue_engine import assemble_review_queue
from app.srs.anki_mirror.queue_stats import (
    advance_learning_cutoff,
    build_live_load_balancer,
    effective_review_budget,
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
from app.srs.drill_card import DrillCard, drill_card
from app.srs.feedback import rating_from_input
from app.srs.focus_card import FocusCard, focus
from app.srs.fsrs import Rating, build_revlog_row, schedule
from app.srs.function_words import (
    format_morphology_hint,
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
from app.srs.lemmatizer import analyze_sentence_cached, get_lemmatizer, lemmatize_surfaces_in_context, model_version_for
from app.srs.lesson_card_mint import attach_lesson_card_audio, lesson_card_rows, mint_lesson_cards
from app.srs.mastery import is_well_known
from app.srs.multiword import is_trapped_occurrence
from app.srs.sense_match import names_same_sense, sense_label
from app.srs.sentence_card import is_sentence_key, rich, sentence_card
from app.srs.tokenizer import tokenize
from app.srs.transcript import (
    LemmaCard,
    _build_inflection_index,
    _build_variant_index,
    build_phrase_index,
    choose_lemma_card,
    extract_transcript,
    phrase_span_keys,
    resolve_via_inflection_index,
)

_logger = logging.getLogger(__name__)


def _balancer_add(balancer: object | None, *, card_id: int | None, note_id: int | None, interval: int) -> None:
    """Feed a just-graded card back into the live load-balancer histogram (Layer 55).

    Mirrors Anki's per-answer ``load_balancer.add_card`` so later grades in the
    same request see this one. No-op when the balancer is absent (LB off / pre-sync).
    """
    if balancer is not None:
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

# Rating-word → Rating. /listen no longer consults this (it stores the raw word on
# the pending row); it is the string→Rating seam for the pending-grade APPLY path.
# Currently unreferenced — a module-level dict is invisible to both ruff and the
# coverage gate, so this note is the only thing marking it as deliberate.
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


def _sentence_dict(unit: SyntacticUnit, cue_audio_url: str | None = None) -> dict | None:
    """A sentence card's parts for the review screen (tunatale-h0q3.42), or ``None`` for every other card.

    The parts, not the Anki note's HTML: the screen draws the cue, the speaker
    and the blank itself. Glosses come as HTML through the same ``rich`` the
    note's back uses, so ``_word_`` reads as italics in both apps.
    """
    card = sentence_card(unit)
    if card is None:
        return None
    cue = card.cue
    return {
        "speaker": card.speaker,
        "text": card.text,
        "blank_start": card.blank[0] if card.blank else None,
        "blank_end": card.blank[1] if card.blank else None,
        "blank_gloss_html": rich(card.blank_gloss),
        "english": card.english,
        "glosses": [{"word": g.word, "gloss_html": rich(g.gloss)} for g in card.glosses],
        "picture_url": f"/api/srs/media/{card.picture}" if card.picture else None,
        "cue": None
        if cue is None
        else {
            "speaker": cue.speaker,
            "text": cue.text,
            "english": cue.english,
            "glosses": [{"word": g.word, "gloss_html": rich(g.gloss)} for g in cue.glosses],
            "audio_url": cue_audio_url,
        },
    }


def _drill_dict(unit: SyntacticUnit, db, row_id: int) -> dict | None:
    """A drill card's step view for the review screen (tunatale-5i1p.4), or ``None`` for every other card.

    Built on every request from the steps the card's answers have passed
    (``count_steps_passed``), never stored: a learning answer leaves the step where it
    is, the graduating one moves it on, and a missed step stays until a review of it
    is not Again (tunatale-h0q3.73). Each part carries its clip's URL.
    """
    card = drill_card(unit)
    if card is None:
        return None
    view = card.view(db.count_steps_passed(row_id))

    def url(kind: str | None) -> str | None:
        name = db.get_media_filename(row_id, kind) if kind is not None else None
        return f"/api/srs/media/{name}" if name else None

    return {
        "kind": view.kind,
        "step": view.step + 1,
        "of": view.of,
        "cue": view.cue,
        "answer": view.answer,
        "english": view.english,
        "before": view.before,
        "before_cue": view.before_cue,
        "cue_audio_url": url(view.cue_media),
        "answer_audio_url": url(view.answer_media),
        "before_audio_url": url(view.before_media),
        "before_cue_audio_url": url(view.before_cue_media),
        "parts": [{"text": part.text, "hidden": part.hidden} for part in view.parts],
        "choices": list(view.choices),
        "also": view.also,
        "who": view.who,
        "where": view.where,
        "picture_url": f"/api/srs/media/{view.picture}" if view.picture else None,
    }


def _item_to_dict(
    row_id: int,
    item: SRSItem,
    language_code: str,
    image_url: str | None = None,
    audio_url: str | None = None,
    ambiguous_surfaces: set[str] | None = None,
    homograph_surfaces: set[str] | None = None,
    *,
    db,
) -> dict:
    """Serialize an SRSItem to a response dict.

    Single-template Anki notes (e.g., Basic phonics) have no production
    direction after migration v15→v16 — emit `null` rather than fabricating
    one. Flat back-compat fields read from recognition for vocab cards and
    from production for cloze cards (which have no recognition direction).
    """
    rec = item.directions.get(Direction.RECOGNITION)
    prod = item.directions.get(Direction.PRODUCTION)
    flat_src = prod if item.syntactic_unit.card_type == "cloze" else rec
    flat: dict[str, object] = {
        "state": flat_src.state.value if flat_src else SRSState.NEW.value,
        "due_at": flat_src.due_at.isoformat() if flat_src else None,
        "stability": flat_src.stability if flat_src else 1.0,
        "difficulty": flat_src.difficulty if flat_src else 5.0,
        "reps": flat_src.reps if flat_src else 0,
        "lapses": flat_src.lapses if flat_src else 0,
        "last_review": flat_src.last_review.isoformat() if flat_src and flat_src.last_review else None,
    }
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
        "grammar": item.syntactic_unit.grammar,
        "paradigm": _paradigm_dict(language_code, item.syntactic_unit),
        "focus": _focus_dict(language_code, item.syntactic_unit),
        "sentence": _sentence_dict(item.syntactic_unit),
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
            {"label": e.label, "html": chart_card_html(language_code, e.html), "tier": e.tier}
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
    # Lesson "Check your work" re-grade of a card the listen already reviewed
    # today: keep the FSRS state change (an Again is a real same-day lapse) but
    # don't re-charge the daily review budget — the card was counted once already.
    # Guarded by has_counting_review_today so a genuine first review still counts.
    budget_neutral = body.lesson_review and db.has_counting_review_today(item_id, dir_enum, anki_today())
    # A not-due REVIEW card is Anki's review-ahead (kind 3, uncharged), whether or
    # not a staged listen grade is being released: a staged row was never a real
    # grade, so this is the card's first grade either way.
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
        budget_neutral=budget_neutral,
    )
    db.append_revlog(row)
    # Unconditional, not just on the lesson_review path: a real grade must never
    # leave a pending row behind, or the card stays hidden from the main queue
    # (count_review_due_collocations / _compute_live_main) indefinitely.
    db.clear_pending_grade(item_id, dir_enum.value)
    # Single-level undo: snapshot the verbatim pre-grade state so the popover's
    # "Got it ✓" can cycle back via "Undo ↩" (see app.srs.grade_undo).
    record_grade_snapshot(db, item_id=item_id, direction=dir_enum, prior=prev_dir, revlog_id=row.id)
    _balancer_add(balancer, card_id=prev_dir.anki_card_id, note_id=item.anki_note_id, interval=row.interval)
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
    """The focus cards a listen of *lesson* offers, each with whether the budget reaches it.

    A word pattern offers none (``grammar_lesson.contrast_cards``; tunatale-ve4p.36).

    Called with the same arguments by the preview and by the commit, which is
    what keeps a row's ``will_create`` and what the listen then does in step
    (the 6a5c718 class). The cards draw on the SAME introduction budget as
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
    """Fetch the media for cards ``/listen`` just created — AFTER the response.

    ``/listen`` had three inline network sites in one request: cloze audio for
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
    the create path and the listen preview must resolve the SAME gloss for the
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

    ``warn_on_missing=False`` for read-only callers. The listen preview resolves
    the same glosses to display them, but it creates nothing and re-runs every
    time the modal opens — warning there would repeat indefinitely and claim a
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
    """The (today_start, today_end, end_of_day_utc) triple ``_listen_grade_class`` needs.

    Anki-day rollover, NOT local midnight (a card graded in [midnight, 4 AM) is
    still "today" for Anki until rollover). ``end_of_day_utc`` is a naive
    local-date cutoff string, correct ONLY because REVIEW-state ``due_at`` is
    date-encoded at 04:00 UTC (``rollover.py::due_at_rollover_utc``) — the
    lexicographic compare is a due-DATE <= today check in disguise, and it must
    stay identical to ``count_review_due_collocations``'.

    Factored out because both callers of ``_listen_grade_class`` need it: /listen
    when it stages, and ``drill_feedback`` when it re-classifies at release time.
    Two hand-rolled copies of this window is how the two sides drift apart.
    """
    today = anki_today()
    today_start, today_end = anki_day_bounds_utc_dt(today)
    return today_start, today_end, datetime.datetime.combine(today, datetime.time.max).isoformat()


def _listen_grade_class(
    rec: DirectionState | None,
    today_start: datetime.datetime,
    today_end: datetime.datetime,
    *,
    end_of_day_utc: str,
) -> str | None:
    """Classify a recognition direction for /listen grading.

    Returns one of ``"new"``, ``"learning"``, ``"due"``, ``"ahead"``, or
    ``None`` (not eligible).  A NEW-state direction classifies as ``"new"``:
    the card exists but has never been introduced, and hearing the word is
    allowed to introduce it (subject to the shared introduction budget — see
    ``_allocate_intro_pool``).  ``last_review`` gates ONLY the once-per-day window
    (already-graded-today returns ``None`` for both due and ahead); a missing
    or legacy non-datetime ``last_review`` means "not graded today" and falls
    through to the dueness check.  The REVIEW-state dueness boundary matches
    ``count_review_due_collocations`` (``due_at <= end_of_day_utc``; a NULL
    ``due_at`` is not counted as due there, so it classifies as ``"ahead"``).
    """
    if rec is None:
        return None
    if rec.state == SRSState.NEW:
        return "new"
    if rec.state in (SRSState.LEARNING, SRSState.RELEARNING):
        return "learning"
    if rec.state != SRSState.REVIEW:
        return None
    lr = rec.last_review
    if isinstance(lr, datetime.datetime) and today_start <= lr.astimezone(datetime.UTC) < today_end:
        return None
    return "due" if _review_is_due(rec, end_of_day_utc) else "ahead"


def _review_is_due(rec: DirectionState, end_of_day_utc: str) -> bool:
    """Whether a REVIEW direction is due by the end of today's Anki day.

    The boundary ``count_review_due_collocations`` uses (``due_at <= end_of_day_utc``);
    a NULL ``due_at`` is not counted as due there, so it is not due here.
    """
    if rec.due_at is None:
        return False
    due_str = rec.due_at.isoformat() if isinstance(rec.due_at, datetime.datetime) else str(rec.due_at)
    return due_str <= end_of_day_utc


def _listen_deferred_reason(
    rec: DirectionState,
    grade_cls: str,
    today: datetime.date,
) -> Literal["known", "learning"] | None:
    """Why a listen defers this row instead of staging it by default.

    Returns ``"known"``, ``"learning"``, or ``None``. A deferred row is still
    fully visible in the preview — it is rated ``skip`` by default and staged
    only when the client sends an explicit rating for it. That is the opt-in
    the well-known population has always used; ``"learning"`` joins it under
    the 2026-08-04 decision, because the learning step exists to test recall at
    a specific interval and a listen is not that test (``hage`` was introduced
    at 10:09, due at 10:20, and rated "good" by a listen in between).

    ONE function, called by BOTH the preview (which stamps the reason) and both
    commit loops (which skip on it). The preview and the commit disagreeing
    about which rows a listen acts on is the ``6a5c718`` bug class; sharing the
    predicate makes them agree by construction instead of by review. The
    learning arm needs no stability clause — state alone decides. The ``"known"``
    arm is a DUE-DATE horizon (``is_well_known``: next review >= 90 days out,
    bd tunatale-38z9) and applies only while the card is not yet due: a due card
    is always offered, however far out it was once scheduled. ``today`` is
    passed in rather than read from the clock so the preview and both commit
    loops cannot land on opposite sides of a rollover mid-request.
    """
    if grade_cls == "learning":
        return "learning"
    if grade_cls == "ahead" and is_well_known(rec, today):
        return "known"
    return None


def _kp_claimed_collocation_ids(
    db,
    key_phrases: list[KeyPhraseInfo],
    ignored: set[str],
    today_start: datetime.datetime,
    today_end: datetime.datetime,
    end_of_day_utc: str,
) -> set[int]:
    """Collocation ids the key-phrase pass owns, so the word pass can stand down.

    A single-word key phrase resolves to the SAME card as the lemma row for the
    same word. That cannot happen in a curriculum lesson, whose key phrases are
    multi-word (``spor i snøen``), and happens systematically in a review
    session, whose key phrases are not phrases at all but individual vocabulary
    items drawn from the deck (measured on the live ``no`` deck 2026-09-05:
    ``dessuten`` and ``derimot`` each rendered twice, same ``item_id``, once as
    ``kind: "word"`` and once as ``kind: "kp"``).

    Two rows for one card is a duplicate on screen and a lost grade underneath:
    the client sends them in separate maps (``word_ratings`` / ``kp_ratings``)
    and both passes write one ``pending_listen_grades`` row, whose
    ``ON CONFLICT … DO UPDATE`` makes the later write win silently — or, when
    the word row is *confirmed*, applies a real review and leaves the key-phrase
    pass to find the card already graded today and drop it. **The key-phrase row
    survives**: it carries the better label and it is what a review session is
    about.

    Identity is the collocation id, NEVER the text — ``ta hensyn`` and
    ``hensyn`` are two cards and must stay two rows.

    Gated on exactly the conditions both key-phrase loops skip on, and on
    nothing else. A key phrase that yields no row claims nothing, so the word
    row survives; and the deferred/opt-in gate is deliberately absent, because
    a deferred key phrase still RENDERS in the preview (inside its collapsed
    group) and so still owns the card. Called by ``get_listen_preview`` and
    ``mark_lesson_listened`` alike — the same reason ``_listen_deferred_reason``
    is one function, and the same bug class (``6a5c718``) if it were two.
    """
    claimed: set[int] = set()
    for kp in key_phrases:
        if kp.phrase.lower() in ignored:
            continue
        item = db.get_collocation(kp.phrase)
        if item is None:
            continue
        if item.syntactic_unit.card_type == "cloze":
            continue
        rec = item.directions.get(Direction.RECOGNITION)
        if rec is None:
            continue
        if _listen_grade_class(rec, today_start, today_end, end_of_day_utc=end_of_day_utc) is None:
            continue
        kp_id = db.get_collocation_id_by_guid(item.guid)
        # The row was just read back by guid, so its id exists — asserted rather
        # than branched on, mirroring the commit loop's own `assert`.
        assert kp_id is not None
        claimed.add(kp_id)
    return claimed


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
    the preview.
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

    Releasing a staged grade on a NEW-state card *introduces* it, so
    introductions and creations draw on one budget — otherwise a lesson with 40
    NEW-state words would introduce 40 cards in a single listen.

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
    via ``zipf_for``) or preview and commit diverge — the 6a5c718 bug class.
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

    /listen was the original caller; under the pending-bucket model it stages
    rather than grades, so this has NO app-side caller right now — only its own
    unit test, which is why the coverage gate can't flag it. It is retained for
    the bulk pending-apply path ("Sync it"), which reinstates exactly the
    many-grades-in-one-request shape it was written for.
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
    """Rank untracked creation candidates for a staged listen (plan D2).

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
    surface_upos: dict[str, str]
    # Ids of the phrase cards the lesson's lines matched, in first-appearance
    # order (a dict used as an ordered set). An occurrence inside one of these
    # is counted HERE and in none of the lemma maps above.
    phrase_cards: dict[int, None]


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


def card_free_lemmas(db, lesson) -> set[str]:
    """The lemmas a listen or Grade never makes a card for: the ignore list, and the people the lesson names."""
    ignored = {lem.lower() for lem in db.get_ignored_lemmas(lesson.language_code)}
    return ignored | story_people(lesson_story(lesson))


def _analyze_lesson_words(lesson, db, indexes: _DeckIndexes | None = None) -> _LessonWords:
    """Run the lemmatizer over the lesson's L2 NATURAL_SPEED phrases.

    Blocking (classla under the hood) — callers offload via
    ``anyio.to_thread.run_sync``. Cheap after the first listen thanks to
    ``db_lemma_cache``. ``surface_upos`` maps casefolded surface → UPOS for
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
    # A course word's host, from the book's build-up rows: the reader reads it the same way.
    hosts = story_lemmas(lesson_story(lesson))
    for phrase in natural_speed.phrases:
        if phrase.language_code != lesson.language_code:
            continue
        surfaces = tokenize(phrase.text)
        phrase_lemmas = lemmatize_surfaces_in_context(
            surfaces, phrase.text, lemmatizer, lesson.language_code, db, model_version
        )
        for ta in analyze_sentence_cached(db, lemmatizer, phrase.text, lesson.language_code, model_version):
            words.surface_upos.setdefault(ta.surface.casefold(), ta.upos)
        # Spans first: a phrase card's key is the lemmatizer's, not the lesson's own reading (tunatale-h08n).
        spans = match_spans(phrase_span_keys(surfaces, phrase_lemmas, exact_form), phrase_index)
        phrase_lemmas = [hosts.get(s.casefold(), lem) for s, lem in zip(surfaces, phrase_lemmas, strict=True)]
        previous_surface = ""
        for (surface, lemma), (span_id, _) in zip(zip(surfaces, phrase_lemmas, strict=True), spans, strict=True):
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
            words.occurrences[lemma] += 1
            if lemma not in words.first_sentence:
                words.first_sentence[lemma] = phrase.text
                words.first_surface[lemma] = surface
            words.surfaces.setdefault(lemma, set()).add(surface)
    return words


def _listen_key_phrases(lesson, words: _LessonWords, db) -> list[KeyPhraseInfo]:
    """The phrases a listen grades: the lesson's key phrases, then every phrase
    card its lines matched.

    A matched phrase card rides the key-phrase rails — same gates, same budget,
    same ``kp_ratings`` keyed by the row's text — rather than a third pass that
    would have to re-derive all of them. Before this a listen graded a phrase
    card only when the lesson happened to name it a key phrase, which on the
    live decks was never (0 of 75 Norwegian key phrases had a card, 2026-10-06).

    Called by ``get_listen_preview`` and ``mark_lesson_listened`` alike, and its
    result is what ``_kp_claimed_collocation_ids`` reads: one list, three
    readers, so the preview cannot show a phrase row the commit will not stage
    (the 6a5c718 class).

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

    ⚠️ Called by ``mark_lesson_listened`` AND by the listen preview, so the two
    cannot disagree about a word's identity — the same "by construction rather
    than by coincidence" the preview's gloss lookup already gets by reusing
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
    the lesson's gloss singled out none. The word loops of the preview and the
    commit both skip such a lemma — it is tracked, so it is not a creation
    candidate, and it is not graded, because nothing says which card heard it.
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
    """The preview's resolution: by *card_key*, then exactly as the commit resolves.

    The preview names a row by its card key and looks the card up on it (bd
    tunatale-q5pl); ``mark_lesson_listened`` looks it up on the lemmatizer's raw
    *lemma*. The two agree except for a card whose stored ``lemma`` IS the
    rejected fragment (`text='trøtt'`, `lemma='trø'`): the key is the surface
    `trøtt`, the lemma lookup on it misses, and the surface fallback skips a
    surface equal to the key. The commit and the reader found that card and the
    preview offered the word as a card to create (bd tunatale-706z).

    Falling back to the commit's own call — same arguments, raw lemma — makes
    the miss impossible by construction: the preview calls a word untracked only
    when the commit would too. The key lookup stays first, so nothing that
    resolved before resolves differently.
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
    ``gangen`` glossed "the time" both speak for the same card. Sorted, so the
    preview and the commit read the same string.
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
    """Which lemmas must NOT get a row, because another lemma owns the same card.

    ⚠️ Identity is the collocation id, NEVER the text. That sentence is already
    in ``_claimed_by_key_phrases``' docstring, where it reconciles the WORD pass
    against the KEY-PHRASE pass. Nothing reconciled the word pass against
    **itself**, and two keys for one card is the same defect on a second axis
    (bd ``tunatale-og4d``).

    Two keys arise from a lemmatizer defect plus a fallback working as designed:
    Stanza over-strips ``mappen`` to ``mapp``, ``_card_key_for_lemma`` rejects
    the fragment against NST and keys the card on the surface ``mappen``, and
    that surface resolves — through the deck's own Inflections table — to the
    card ``mappe`` already has a row for. The fallback is load-bearing (bd
    ``tunatale-q5pl``) and is NOT the thing to remove.

    **The winner is the lemma whose card key equals the card's own stored
    lemma** — the headword the deck itself uses — so the surviving row is named
    with a real word rather than whichever surface the dialogue happened to use
    first. When no key matches, first-in-candidate-order wins; ``resolved`` is
    insertion-ordered by the caller's candidate order, which the preview and the
    commit share.

    Pure function over an already-resolved map: the two call sites resolve by
    different keys (the preview by card key, falling back to the commit's lemma
    lookup — ``_choose_card_for_card_key``; the commit by lemma), so what is
    shared here is the TIE-BREAK, which is the half that must not drift.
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
    same ``_allocate_intro_pool`` call the preview made. Shared by
    ``mark_lesson_listened`` and ``grade_lesson``.
    """
    made = _Created()
    token_glosses: dict[str, str] = lesson.generation_metadata.get("token_glosses", {})
    sentence_translations = _lesson_sentence_translations(lesson)
    verb_base_glosses: dict[str, str] = lesson.generation_metadata.get("verb_base_glosses", {})
    lemma_plausible = get_lemma_plausible(lesson.language_code)
    lemma_to_surfaces = words.surfaces
    surface_to_upos = words.surface_upos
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
            lemma, lemma_to_surfaces.get(lemma, set()), lesson.language_code, surface_to_upos
        )
        upos_for_lemma = None
        if not is_func:
            upos_for_lemma = next(
                (
                    surface_to_upos.get(s.casefold())
                    for s in lemma_to_surfaces.get(lemma, set())
                    if s.casefold() in surface_to_upos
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
                surface_upos=surface_to_upos,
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


def _record_study_pass(db, store, lesson, content_id: str) -> tuple[list, list, tuple[int, DrillCard] | None]:
    """Mark *lesson* studied: mint its own card list and its pattern's affix drill card, then record one listen.

    Returns the minted course rows, every row of the card list (whose takes the
    listen attaches: a card minted before the lesson was rendered, or whose take
    a correction dropped, gets its sound at the next listen; tunatale-adxy), and
    the affix drill card, if one was minted.
    The list mints all of it, NEW, outside the listen budget: the deck's
    new-card limit paces it, and the Anki writer's course region keeps the
    list's order (tunatale-h0q3.43). The affix drill card (tunatale-5i1p.6) is
    minted once per pattern, also outside the budget, and goes to the front of
    the new queue like every drill card. The listen row is TT-only and never syncs.
    """
    story = lesson.generation_metadata.get("story") or {}
    course = mint_lesson_cards(db, lesson.language_code, story)
    voiced = lesson_card_rows(db, story)
    affix = mint_affix_drill_card(db, store, lesson)
    db.record_listen(content_id)
    return course, voiced, affix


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
        )


@router.post("/listen", status_code=200, response_model=ListenResponse)
async def mark_lesson_listened(body: ListenRequest, request: Request, background_tasks: BackgroundTasks):
    store = request.state.content_store
    lesson = store.get_readable_content(body.content_id)
    if lesson is None:
        raise HTTPException(status_code=404, detail="Lesson not found")

    db = request.state.srs_db
    # Media work found while building cards, executed after the response by
    # _complete_listen_media. Collected rather than awaited so the request does
    # not pay for a TTS/Pixabay round trip per new word (tunatale-byw's shape).
    pending_vocab: list = []
    pending_cloze: list = []
    # (collocation_id, guid, word, sentence) for cards with no gloss yet —
    # created just now, or left unglossed by an earlier listen's failed retry.
    pending_regloss: list = []

    # ── Word-level tracking from NATURAL_SPEED section ──────────────────
    token_glosses: dict[str, str] = lesson.generation_metadata.get("token_glosses", {})
    # Pre-Layer-N lessons have no `sentence_translations` in metadata: recovered
    # from the TRANSLATED section so old lessons still fill a cloze's Back Extra.
    sentence_translations = _lesson_sentence_translations(lesson)

    # Lemma analysis shared verbatim with /lesson/{id}/review-queue — the
    # blocking (classla) pass runs on a worker thread so the event loop
    # doesn't stall; the await means no concurrent access to the maps.
    words = await anyio.to_thread.run_sync(_analyze_lesson_words, lesson, db)
    listen_phrases = _listen_key_phrases(lesson, words, db)
    lemma_occurrences = words.occurrences
    lemma_to_sentence = words.first_sentence
    # An existing cloze is matched to THIS lesson by its own sentence, never by its
    # lemma: the lemma's first sentence here is some other line whenever the word
    # is frequent (`sa`, `ang`), and backfilling from it stamps an unrelated
    # translation onto the card (tunatale-u8nz.19). Both maps are keyed by the
    # normalized sentence: the lesson's raw sentence (for audio) and its
    # translation (which may be missing).
    own_sentence_index = {normalize_sentence_key(k): k for k in sentence_translations}
    own_sentence_index.update({normalize_sentence_key(v): v for v in lemma_to_sentence.values()})
    own_translation_index = {normalize_sentence_key(k): v for k, v in sentence_translations.items()}
    lemma_to_surfaces = words.surfaces
    lemma_to_first_surface = words.first_surface
    surface_to_upos = words.surface_upos
    # Corpus-frequency ranker for creation candidates — None when the language
    # has no wordfreq code, which falls back to in-lesson occurrence ranking.
    # Resolved once per request; the preview passes the SAME callable so the
    # two orderings cannot drift (the 6a5c718 bug class).
    zipf = zipf_for(lesson.language_code)

    # Card-less ignore list: lemmas the user explicitly opted out of.
    # Fetched once per request; both-sides casefolded so a capitalized stored
    # entry (ex. "Hansen") still matches the lowercase lemma the lemmatizer emits.
    ignored = card_free_lemmas(db, lesson)

    # Today window (Anki-day rollover, not local midnight) — see _listen_day_window.
    today = anki_today()
    today_start, today_end, end_of_day_utc = _listen_day_window()

    # This listen IS the lesson's current assessment, not an addition to the
    # last one. Reset the bucket first, then stage fresh below: without this
    # "skip" (a bare `continue`) left the previous listen's autograde queued,
    # so re-listening and skipping everything still offered the old rows in
    # "Check your work". Lesson-scoped — another lesson's rows are not this
    # listen's to discard.
    db.clear_pending_grades_for_lesson(body.content_id)

    created_count = 0
    staged_count = 0

    # ── Confirmed grades: applied here, not staged ──────────────────────
    # A grade the user picked in the preview is a review they performed, so
    # making them answer it again in "Check your work" asks the same question
    # twice. Only the auto-rated remainder goes to the pending bucket.
    confirmed_words = set(body.confirmed_words)
    confirmed_kps = set(body.confirmed_kps)
    # Opt-ins past the daily new-card cap — one deliberate, per-row action per
    # over-budget row (Anki's own "Increase today's new card limit"). Kept
    # separate from the ratings maps: presence in `word_ratings` is overloaded
    # (absent = default "good" = create), so it cannot carry the opt-in signal.
    over_cap_words = set(body.over_cap_words)
    over_cap_creates = set(body.over_cap_creates)
    over_cap_kps = set(body.over_cap_kps)
    # Built on first use: most listens confirm nothing, and the load-balancer
    # histogram is not free. The shared balancer + monotonic grade clock across
    # the batch mirror commit-pending exactly.
    grade_ctx: dict = {
        "applied": 0,
        "now": None,
        "last_ms": 0,
        "params": None,
        "learn_steps": None,
        "relearn_steps": None,
        "col_crt": None,
        "balancer": None,
    }

    def _apply_confirmed(collocation_id: int, rating_str: str) -> None:
        if grade_ctx["params"] is None:
            grade_ctx["params"], _ = resolve_fsrs_params(db)
            grade_ctx["learn_steps"], _ = resolve_learning_steps(db)
            grade_ctx["relearn_steps"], _ = resolve_relearning_steps(db)
            grade_ctx["col_crt"] = resolve_col_crt(db)
            grade_ctx["balancer"] = build_live_load_balancer(
                db, now=datetime.datetime.now(datetime.UTC), col_crt=grade_ctx["col_crt"]
            )
        now, last_ms = _apply_grade_now(
            db,
            collocation_id,
            Direction.RECOGNITION,
            rating_str,
            fsrs_params=grade_ctx["params"],
            col_crt=grade_ctx["col_crt"],
            balancer=grade_ctx["balancer"],
            last_grade_ms=grade_ctx["last_ms"],
            learn_steps=grade_ctx["learn_steps"],
            relearn_steps=grade_ctx["relearn_steps"],
        )
        grade_ctx["now"] = now
        grade_ctx["last_ms"] = last_ms
        grade_ctx["applied"] += 1
        # The card has just been graded for real, so any pending row for it is
        # stale — releasing it later would grade the same assessment a SECOND
        # time (another schedule() off the advanced state, another revlog row).
        # Not lesson-scoped: a row another lesson staged is equally stale now.
        # Mirrors drill_feedback's release, which has always cleared here.
        db.clear_pending_grade(collocation_id, Direction.RECOGNITION.value)

    # ── Per-listen creation budget (plan D1) ────────────────────────────
    # One listen queues at most one Anki-day's worth of new cards, net of
    # today's introductions and of still-NEW cards created earlier today
    # (a same-day re-listen therefore creates ~0 more; refills next Anki
    # day). Deliberately does NOT subtract the whole-deck NEW backlog —
    # the queue engine's new-quota remains the real flow limiter.
    new_cap, _ = resolve_daily_new_cap(db)
    intro_budget = max(0, new_cap - db.count_new_introduced_today(today) - db.count_new_created_today(today))
    # ((collocation_id, rating, is_confirmed, opted_past_cap), created_today)
    # for every NEW-state candidate, in the same candidate order the preview
    # uses. The over-cap flag is resolved AT APPEND TIME — the payload carries
    # no text, and each loop already knows whether it is looking at a word or a
    # key phrase, so matching there makes it structurally impossible to honour a
    # key phrase named in `over_cap_words`.
    new_state_pending: list[tuple[tuple[int, str, bool, bool], bool, str, bool]] = []
    lemma_candidates: list[str] = []
    # Lemmas the user rated "skip" this listen. They stay in `lemma_candidates`
    # (so they hold their rank position) but the staged-creation loop below
    # consumes their slot instead of creating a card — a skip is "not today",
    # not the ignore list, so the lemma is still offered on the next listen.
    skipped_lemmas: set[str] = set()

    # Resolved BEFORE the word loop although the key-phrase loop runs after it:
    # the word pass has to know which cards it must not touch, and pass order is
    # what made the pre-fix behaviour so quiet (last writer won the upsert).
    kp_claimed_ids = _kp_claimed_collocation_ids(db, listen_phrases, ignored, today_start, today_end, end_of_day_utc)

    # Build variant index once for this listen request — mirrors the transcript's
    # _build_variant_index usage so /listen resolves the same cards the transcript
    # shows as tracked.
    variant_index = _build_variant_index(db, lesson.language_code)
    inflection_index = _build_inflection_index(db, lesson.language_code)

    # Resolved once per request: the lemma-plausibility predicate (or None —
    # "cannot tell", keep the lemma as-is). Hoisted above the word loop because
    # the dedupe pre-pass below needs it to compute card keys; the creation pass
    # further down is its other consumer.
    lemma_plausible = get_lemma_plausible(lesson.language_code)

    # Two keys, one card — the commit's half of bd tunatale-og4d. MUST drop the
    # same rows the preview dropped: a row the user never saw must not be
    # auto-rated and staged behind their back, which is the 6a5c718
    # preview↔commit class. Only ever drops TRACKED lemmas (an unresolved lemma
    # has no card to share), so creation is untouched.
    _commit_resolved: dict[str, tuple[int, SRSItem] | None] = {}
    _commit_card_keys: dict[str, str] = {}
    for _lem in lemma_to_sentence:
        _is_func = is_function_word_for(_lem, lemma_to_surfaces.get(_lem, set()), lesson.language_code, surface_to_upos)
        _commit_card_keys[_lem] = _card_key_for_lemma(
            _lem,
            lemma_to_first_surface.get(_lem, _lem),
            is_func=_is_func,
            lemma_plausible=lemma_plausible,
        )
        _commit_resolved[_lem] = _resolve_card_for_lemma(
            db,
            _lem,
            lemma_to_surfaces.get(_lem, set()),
            variant_index,
            inflection_index,
            surface_to_upos,
            _lemma_gloss(_lem, lemma_to_surfaces.get(_lem, set()), token_glosses),
            language_code=lesson.language_code,
        )
    dropped_lemmas = _lemmas_losing_a_shared_card(_commit_resolved, _commit_card_keys)

    for lemma in lemma_to_sentence:
        if lemma in dropped_lemmas:
            continue
        # Cloze cards are always on, for every language (no feature flag, no
        # language gate — see ~/.claude/plans/word-learning-state-machine.md
        # Phase 1). Whether a cloze is actually created is capability-driven:
        # `is_func` is only true where a function-word config exists for the
        # language, so non-Slovene content words still fall through to vocab.
        # POS-first: each surface carries its UPOS (when an analyzer is present).
        is_func = is_function_word_for(
            lemma, lemma_to_surfaces.get(lemma, set()), lesson.language_code, surface_to_upos
        )

        res, sense_undecided = _choose_card_for_lemma(
            db,
            lemma,
            lemma_to_surfaces.get(lemma, set()),
            variant_index,
            inflection_index,
            surface_to_upos,
            _lemma_gloss(lemma, lemma_to_surfaces.get(lemma, set()), token_glosses),
            language_code=lesson.language_code,
        )
        existing_id, existing = res if res is not None else (None, None)

        if existing is None:
            # ── Untracked → staged-creation candidate (created below, budget permitting) ──
            # Clozes-only verbs (e.g. biti) get no base card — only per-form
            # conjugation clozes created by click. Skip entirely.
            if is_func and is_clozes_only_verb(lemma, lesson.language_code):
                continue
            # Explicitly ignored lemmas: card-less ignore list (see
            # db.get_ignored_lemmas). Casefolded to match the lemmatizer output.
            if lemma.lower() in ignored:
                continue
            # "skip" on an untracked lemma consumes its rank slot rather than
            # freeing it for the next-ranked lemma to be promoted into.
            # `create_ratings`, not `word_ratings`: this branch is the CREATE
            # population, which has no card and therefore no id to be keyed by.
            if body.create_ratings.get(lemma, "good") == "skip":
                skipped_lemmas.add(lemma)
            lemma_candidates.append(lemma)
        else:
            # ── Existing row — skip cloze, grade recognition for eligible vocab ──
            if existing.syntactic_unit.card_type == "cloze":
                # Backfill an existing cloze's empty sentence_translation and
                # missing audio — but only when ITS OWN sentence is in this
                # lesson. The stored source_sentence is pre-clozed (Phase 2b), so
                # match it normalized and take the lesson's raw key: translations
                # and audio are keyed by the raw sentence.
                own_key = normalize_sentence_key(existing.syntactic_unit.source_sentence)
                own = own_sentence_index.get(own_key)
                if own is None:
                    continue
                new_st = own_translation_index.get(own_key, "")
                if new_st and not existing.syntactic_unit.source_sentence_translation:
                    # Mark dirty so sync_push picks it up and rewrites Back Extra.
                    db.set_sentence_translation_dirty(existing.guid, new_st)
                if not db.get_sentence_audio_filename(existing_id):
                    pending_cloze.append((existing_id, own, lemma_to_first_surface.get(lemma, lemma), lemma))
                continue

            # An earlier listen created this card but its gloss retry failed.
            # The creation branch never runs again for a tracked row, so this is
            # the only place a permanently-unglossed card gets another attempt.
            if not existing.syntactic_unit.translation.strip() and not existing.syntactic_unit.extras:
                pending_regloss.append((existing_id, existing.guid, lemma, lemma_to_sentence.get(lemma, "")))

            # Owned by the key-phrase pass below — one card, one row, and that
            # row is the key phrase. Placed AFTER the cloze backfill and the
            # gloss retry above (which the key-phrase pass does not do, and
            # which a claimed card should not lose) and before anything that
            # grades.
            if existing_id in kp_claimed_ids:
                continue
            # The spelling has several cards and the lesson's gloss names none
            # of them: grading `existing` would be grading a guess (bd
            # tunatale-ceuc). Same place and same reason in the preview.
            if sense_undecided:
                continue

            rec = existing.directions.get(Direction.RECOGNITION)
            if rec is None:
                continue

            grade_cls = _listen_grade_class(rec, today_start, today_end, end_of_day_utc=end_of_day_utc)
            if grade_cls is None:
                continue
            # Resolved BEFORE the ratings are consulted: the tracked maps are
            # keyed by collocation id (bd tunatale-og4d), so the id is the lookup
            # key, not just something stamped on the staged row afterwards.
            listen_coll_id = db.get_collocation_id_by_guid(existing.guid)
            assert listen_coll_id is not None
            # Deferred opt-in: a known or learning row is never staged silently.
            # Membership in word_ratings is the opt-in — an explicit "skip" is
            # still a skip, handled by the shared rating check below.
            if _listen_deferred_reason(rec, grade_cls, today) is not None and listen_coll_id not in body.word_ratings:
                continue
            rating_str = body.word_ratings.get(listen_coll_id, "good")
            if grade_cls == "new":
                # Deferred to the shared introduction budget below. Allocation
                # is rating-independent — the preview has no ratings to consult,
                # so consulting them here would let the two sides disagree about
                # which rows are live (the 6a5c718 preview↔commit bug class).
                # The skip filter is applied when the allocated rows are staged.
                new_state_pending.append(
                    (
                        (
                            listen_coll_id,
                            rating_str,
                            listen_coll_id in confirmed_words,
                            listen_coll_id in over_cap_words,
                        ),
                        _created_in_window(db.get_created_at_by_guid(existing.guid), today_start, today_end),
                        lemma,
                        False,
                    )
                )
                continue
            if rating_str == "skip":
                continue
            if listen_coll_id in confirmed_words:
                _apply_confirmed(listen_coll_id, rating_str)
            else:
                db.stage_pending_grade(
                    body.content_id,
                    listen_coll_id,
                    Direction.RECOGNITION.value,
                    rating_str,
                    grade_cls,
                )
                staged_count += 1

    # ── Key phrase staging (existing cards only; creation deferred) ─────
    for kp in listen_phrases:
        if kp.phrase.lower() in ignored:
            continue
        existing = db.get_collocation(kp.phrase)
        if existing is None:
            continue
        if existing.syntactic_unit.card_type == "cloze":
            continue
        rec = existing.directions.get(Direction.RECOGNITION)
        if rec is None:
            continue
        grade_cls = _listen_grade_class(rec, today_start, today_end, end_of_day_utc=end_of_day_utc)
        if grade_cls is None:
            continue
        # Deferred opt-in — the SAME predicate as the word loop above. This
        # loop having its own hand-rolled copy is what 9af858e recorded going
        # wrong; sharing the function is what stops it recurring.
        if _listen_deferred_reason(rec, grade_cls, today) is not None and kp.phrase not in body.kp_ratings:
            continue
        rating_str = body.kp_ratings.get(kp.phrase, "good")
        kp_coll_id = db.get_collocation_id_by_guid(existing.guid)
        assert kp_coll_id is not None
        if grade_cls == "new":
            # Same shared budget as NEW-state words — mirrors the preview.
            new_state_pending.append(
                (
                    (kp_coll_id, rating_str, kp.phrase in confirmed_kps, kp.phrase in over_cap_kps),
                    _created_in_window(db.get_created_at_by_guid(existing.guid), today_start, today_end),
                    kp.phrase,
                    True,
                )
            )
            continue
        if rating_str == "skip":
            continue
        if kp.phrase in confirmed_kps:
            _apply_confirmed(kp_coll_id, rating_str)
        else:
            db.stage_pending_grade(
                body.content_id,
                kp_coll_id,
                Direction.RECOGNITION.value,
                rating_str,
                grade_cls,
            )
            staged_count += 1

    # ── Staged creation over ranked candidates, truncated to budget (D2/D3) ──
    # No persisted cursor: each listen recomputes lesson-word-set minus tracked
    # cards and takes the top of the ranking; cards created by this listen are
    # "existing" for the next one.
    # ── One introduction budget, one ranking pool ─────────────────────────
    # NEW-state rows and creation candidates compete on corpus frequency
    # together (F-2). Mirrors get_listen_preview exactly: same call, same
    # arguments, the same `zipf` object resolved once per request.
    live_new, tail_new, ranked, live_creates = _allocate_intro_pool(
        new_state_pending, lemma_candidates, intro_budget, zipf=zipf, occurrences=lemma_occurrences
    )
    # Opting in a tail NEW-state row stages it exactly as a live one is — the
    # two lists differ only in that the allocation cut `tail_new` at the shared
    # introduction budget. The live-create set is deliberately NOT re-reduced
    # for opt-ins: the allocation already priced these rows, and shrinking it
    # here would let the opt-in slide the live/tail divider (promote-on-uncheck,
    # rejected 2026-07-31).
    opted_in_tail = [row for row in tail_new if row[3]]
    for _coll_id, _rating, _confirmed, _over_cap in live_new + opted_in_tail:
        if _rating == "skip":
            continue
        if _confirmed:
            _apply_confirmed(_coll_id, _rating)
        else:
            db.stage_pending_grade(body.content_id, _coll_id, Direction.RECOGNITION.value, _rating, "new")
            staged_count += 1

    made = _create_ranked_words(
        db, lesson, words, ranked, live_creates, opted_in=over_cap_creates, skipped=skipped_lemmas
    )
    created_count += made.created
    pending_vocab += made.vocab
    pending_cloze += made.clozes
    pending_regloss += made.reglosses
    remaining_candidates = len(ranked) - created_count

    # ── Contrast cards for the lesson's affix drill (tunatale-ve4p.6) ────
    offered = _due_contrast_cards(
        db,
        store,
        lesson,
        body.content_id,
        intro_budget=intro_budget,
        new_state_rows=new_state_pending,
        live_new=live_new,
        live_creates=live_creates,
    )
    contrast = _add_contrast_cards(
        db,
        lesson.language_code,
        offered,
        skipped=set(body.skipped_affix_cards),
        over_cap=set(body.over_cap_affix_cards),
    )
    pending_cloze += contrast
    created_count += len(contrast)

    course, voiced, affix = _record_study_pass(db, store, lesson, body.content_id)
    created_count += len(course) + (affix is not None)
    pending_vocab += [(cid, card.unit, card.unit.lemma) for cid, card in course if card.unit.card_type == "vocab"]

    # Anki parity: grading advances the learning cutoff. A batch of confirmed
    # grades is still one grade event, so advance once at the end.
    if grade_ctx["applied"]:
        advance_learning_cutoff(db, grade_ctx["now"])

    _schedule_listen_media(
        background_tasks,
        request,
        db,
        lesson,
        vocab=pending_vocab,
        clozes=pending_cloze,
        reglosses=pending_regloss,
        course=voiced,
        affix=affix,
    )

    return {
        "status": "ok",
        "staged": staged_count,
        "applied": grade_ctx["applied"],
        "created": created_count,
        "remaining_candidates": remaining_candidates,
        "listen_count": db.count_listens(body.content_id),
    }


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


def _has_unreviewed_listen(latest_listen: str | None, latest_review: str | None) -> bool:
    """True when there is a listen strictly newer than the last completed review.

    Gates the lesson page's "Check your work" link to one-shot-per-listen.
    ISO-8601 UTC timestamps compare correctly as strings.
    """
    return latest_listen is not None and (latest_review is None or latest_listen > latest_review)


@router.get(
    "/content/{content_id}/review-queue",
    status_code=200,
    response_model=LessonReviewQueueResponse,
)
async def get_lesson_review_queue(content_id: str, request: Request, response: Response) -> dict:
    """Lesson-scoped "Check your work" queue: exactly the listen's autograded cards.

    Items share ``_queue_item_to_dict``'s shape with /review-queue; grading a
    served item goes through the normal per-item feedback endpoint (an Again
    on an auto-Good'ed card is an ordinary same-day lapse). Strictly
    read-only w.r.t. parity state: no learning-cutoff advance, no
    session_main_queue write, no unbury sweep, no queue-engine involvement —
    the frozen main-queue order must survive this endpoint unchanged (pinned
    by the parity-guard test).

    Inclusion is now exactly this lesson's ``pending_listen_grades`` rows, so
    the served queue and what "Sync it" (``commit-pending``) would release are
    the same set by construction — they are read from the same query. Scoping
    narrowed here 2026-07-27; the endpoint used to be a lesson-scoped *study*
    queue (D6 buckets: learning, tracked NEW in D2 rank order, REVIEW
    touched-today or due). After the confirmed/staged split that produced two
    visible wrongs: cards the user had just confirmed in the preview came back
    (applied immediately, so no pending row, but re-admitted by "touched
    today" — the double-question the split existed to remove), and due *cloze*
    cards appeared that a listen can never autograde, since staging is
    RECOGNITION-only and cloze is production-only. Everything dropped stays
    reachable from the main queue, which serves a due card whether or not it
    has a pending row (the Layer 81 exclusion that once held staged cards back
    is retired).

    Consequences worth knowing: a NEW card CAN appear here (since 2026-08
    ``_listen_grade_class`` returns ``"new"`` for a NEW-state direction, so a
    listen stages carded-but-never-introduced words), but only up to the shared
    introduction budget — releasing such a row *introduces* the card, spending
    Anki's daily new-card allowance, so ``_allocate_intro_pool`` caps how
    many a single listen can arm. A cloze still can never appear: staging is
    RECOGNITION-only and cloze is production-only. Release by any path —
    per-card grade, ``commit-pending``, or an Anki-side grade arriving via
    ``sync_pull`` — clears the row, which is what drops the card from this
    queue; no separate "graded since the arming listen" filter is needed.
    """
    response.headers["Cache-Control"] = "no-store"
    store = request.state.content_store
    lesson = store.get_readable_content(content_id)
    if lesson is None:
        raise HTTPException(status_code=404, detail="Lesson not found")
    db = request.state.srs_db

    # Learning/relearning first, then by dueness — the surviving half of the old
    # bucket order (the NEW bucket is unreachable now, see the docstring).
    learning: list[tuple[datetime.datetime, int, SRSItem, Direction, str]] = []
    review: list[tuple[datetime.datetime, int, SRSItem, Direction, str]] = []
    for pending in db.get_pending_grades(content_id):
        rid = pending["collocation_id"]
        got = db.get_collocation_by_id(rid)
        if got is None:
            # Orphaned row (card deleted after staging). commit-pending clears
            # these as it goes; the queue just skips them rather than 500ing.
            continue
        _, item, _ = got
        direction = Direction(pending["direction"])
        ds = item.directions.get(direction)
        if ds is None:
            # Single-template row (no recognition direction after v15→v16).
            # Nothing to serve — skip rather than 500 the whole page.
            continue
        bucket = learning if ds.state in (SRSState.LEARNING, SRSState.RELEARNING) else review
        bucket.append((ds.due_at, rid, item, direction, pending["rating"]))

    learning.sort(key=lambda t: (t[0], t[1]))
    review.sort(key=lambda t: (t[0], t[1]))

    ambiguous = db.get_ambiguous_surfaces(lesson.language_code)
    homographs = db.get_homograph_surfaces(lesson.language_code)
    has_unreviewed_listen = _has_unreviewed_listen(db.latest_listen_at(content_id), db.latest_review_at(content_id))
    queue = []
    for _, rid, item, d, rating in learning + review:
        entry = _queue_item_to_dict(rid, item, lesson.language_code, d, db, ambiguous, homographs)
        # Provisional rating per card, so the UI can pre-fill what the listen staged.
        entry["pending_rating"] = rating
        queue.append(entry)
    return {"queue": queue, "has_unreviewed_listen": has_unreviewed_listen}


@router.post("/content/{content_id}/reviewed", status_code=200, response_model=MarkLessonReviewedResponse)
async def mark_lesson_reviewed(content_id: str, request: Request) -> dict:
    """Record completion of a lesson-scoped 'Check your work' review.

    Gates the lesson page's "Check your work" link to one-shot-per-listen:
    a completed review clears the link until the next listen re-arms it
    (has_unreviewed_listen on the review-queue response). TT-only; touches
    no parity/FSRS state.
    """
    store = request.state.content_store
    if store.get_readable_content(content_id) is None:
        raise HTTPException(status_code=404, detail="Lesson not found")
    db = request.state.srs_db
    db.record_review(content_id)
    return {"ok": True}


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

    The single place a listen-originated grade is actually applied, shared by
    the pending-release paths (``commit-pending``, per-card review) and by the
    listen's own confirmed grades. Sharing it is the point: a grade the user
    picked in the preview must land byte-identically to the same grade released
    later, or the two routes drift (the b0a4b8a inline-a-phase-subset class).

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
    )
    db.append_revlog(row)
    _balancer_add(balancer, card_id=prev_dir.anki_card_id, note_id=item.anki_note_id, interval=row.interval)
    return now, last_grade_ms


@router.post("/content/{content_id}/commit-pending", status_code=200)
async def commit_pending_grades(content_id: str, request: Request) -> CommitPendingResponse:
    """Bulk "Sync it": release every staged grade for a lesson without reviewing it.

    Applies each pending row at its provisional rating through the SAME path a
    per-card release takes (``schedule`` → revlog → ``dirty_fsrs``), then clears
    it. Afterwards these are ordinary dirty grades and the next normal "Sync to
    AnkiWeb" pushes them — this endpoint deliberately does NOT sync by itself.

    One shared balancer and a monotonic grade clock across the batch, exactly as
    the pre-staging /listen grade loop had: ``tt_revlog.id`` is a millisecond PK
    and ``append_revlog`` is INSERT OR IGNORE, so two grades in the same
    millisecond would silently drop one.
    """
    store = request.state.content_store
    if store.get_readable_content(content_id) is None:
        raise HTTPException(status_code=404, detail="Lesson not found")
    db = request.state.srs_db

    fsrs_params, _ = resolve_fsrs_params(db)
    learn_steps, _ = resolve_learning_steps(db)
    relearn_steps, _ = resolve_relearning_steps(db)
    col_crt = resolve_col_crt(db)
    now = datetime.datetime.now(datetime.UTC)
    balancer = build_live_load_balancer(db, now=now, col_crt=col_crt)
    last_grade_ms = 0
    applied = 0

    for pending in db.get_pending_grades(content_id):
        collocation_id = pending["collocation_id"]
        dir_enum = Direction(pending["direction"])
        if db.get_collocation_by_id(collocation_id) is None:
            # Orphaned row (the card was deleted after staging). Nothing to
            # apply, but the row must still go or it lingers forever.
            db.clear_pending_grade(collocation_id, dir_enum.value)
            continue
        now, last_grade_ms = _apply_grade_now(
            db,
            collocation_id,
            dir_enum,
            pending["rating"],
            fsrs_params=fsrs_params,
            col_crt=col_crt,
            balancer=balancer,
            last_grade_ms=last_grade_ms,
            learn_steps=learn_steps,
            relearn_steps=relearn_steps,
        )
        db.clear_pending_grade(collocation_id, dir_enum.value)
        applied += 1

    # Anki parity: grading advances the learning cutoff. A batch is still a grade
    # event, so advance once at the end rather than per card.
    if applied:
        advance_learning_cutoff(db, now)
    return {"status": "ok", "applied": applied}


def _tracked_sort_key(c: dict) -> tuple[int, str, float]:
    """Within-group order for the listen preview's tracked rows (F-4).

    Group rank stays primary. The secondary key differs by group because the
    two groups carry different information in ``due_at``:

    * **learning / relearning** (rank 0) — ``due_at`` at FULL precision, the
      ripening order. These cards come up in minutes and carry real sub-day
      times, so truncating them to a day would order ripening cards by
      something else entirely. Their mastery is uninformative anyway
      (``component_mastery`` pins every in-steps component at a fixed floor).
    * **due / ahead** (ranks 1 and 2) — the due DAY, then mastery ascending
      (least-known first), which is what the docstring always promised and what
      the red→green colour ramp is showing. Day-truncation costs nothing here
      because a REVIEW ``due_at`` is date-encoded at 04:00 UTC already
      (``rollover.py::due_at_rollover_utc``) — which is precisely why the old
      ``(rank, due_at)`` key left all same-day cards EXACTLY tied and fell back
      to lesson-appearance order, i.e. to no order at all.

    NEW-state rows (rank -1) carry ``due_at: None`` and ``progress: None``, so
    they all tie and the stable sort preserves the introduction pool's
    frequency ranking (F-2). Do not give them a tie-break — the pool order is
    the contract ``mark_lesson_listened`` mirrors.
    """
    rank = c["_group_rank"]
    due = c["due_at"] or "￿"
    if rank <= 0:
        return (rank, due, 0.0)
    progress = c["progress"]
    return (rank, due[:10], progress if progress is not None else 0.0)


@router.get("/content/{content_id}/listen-preview", status_code=200)
async def get_listen_preview(content_id: str, request: Request) -> ListenPreviewResponse:
    """Read-only classification of what a listen would stage for a lesson.

    The ``create`` rows are every untracked lemma, flagged with ``will_create``
    against the same per-listen introduction budget ``mark_lesson_listened``
    uses (``resolve_daily_new_cap`` minus today's introductions and still-NEW
    same-day creations): rows within budget are True (live), the over-budget
    tail is False. Without the flag the preview and the commit disagree — a
    same-day re-listen has ~0 budget left and would create nothing even though
    the preview showed every untracked lemma as checked.

    Creations do **not** get their own budget. ``_allocate_intro_pool`` ranks
    them in ONE pool with the NEW-state rows, by corpus frequency across both
    kinds (F-2), so a common untracked lemma can outrank a rarer card that is
    already in the deck. Cards created earlier today are free and always live;
    NEW-state key phrases lead the charged order and are never
    frequency-ranked (a phrase is OOV, so ranking it would sink every key
    phrase below every word).

    Tracked word/kp candidates follow the creations, grouped (new → learning →
    due → ahead) and then ordered by ``_tracked_sort_key``: ripening time for
    the learning group, due DAY then mastery ascending (least-known first) for
    the two review groups. Strictly read-only — no pending
    writes, no card creation, no side effects beyond the
    ``_analyze_lesson_words`` lemma-cache warm-up. The response informs the
    frontend preview modal without committing anything.

    Array order (frontend contract): create rows come first, in rank order,
    live rows (``will_create`` True) before tail rows (``will_create`` False);
    then the tracked rows sorted as today. Do not reorder or interleave. Live
    creates stay a prefix of the create list even though the pool interleaves
    the two kinds, because the live cut is a prefix of the ranked pool and the
    creates keep their relative order inside it. The preview and commit agree
    because both make the SAME ``_allocate_intro_pool`` call with the same
    ``zipf`` callable (resolved once per request via ``zipf_for``), so the
    first N live create rows are exactly what ``mark_lesson_listened`` will
    create. Un-checking one does NOT promote the next-ranked tail row: a skip
    consumes its slot server-side (``1535071``), which is why ``will_create``
    is a static flag on the response rather than something the frontend
    re-derives from the current ratings.
    """
    store = request.state.content_store
    lesson = store.get_readable_content(content_id)
    if lesson is None:
        raise HTTPException(status_code=404, detail="Lesson not found")
    db = request.state.srs_db

    words = await anyio.to_thread.run_sync(_analyze_lesson_words, lesson, db)
    plan = _build_listen_plan(db, store, lesson, content_id, words)
    return {"candidates": plan.candidates, "affix_cards": plan.affix_cards}


class _ListenPlan(NamedTuple):
    """What a listen of a lesson would act on, read once: the preview's rows and the pieces its writers reuse.

    ``word_cards`` / ``phrase_cards`` are the lesson's tracked cards by id, kept
    BEFORE any grade-class filter (the Grade plan classifies every direction
    itself): a word card is one the preview's resolution settles on (not a
    dropped twin, not an undecided sense, not a cloze); a phrase card is a key
    phrase or matched phrase card with a card that is not a cloze.
    """

    candidates: list[dict]
    affix_cards: list[dict]
    ranked: list[str]
    live_creates: list[str]
    offered: list
    word_cards: dict[int, tuple[str, SRSItem]]
    phrase_cards: dict[int, tuple[str, SRSItem]]
    # How many of the lesson's suggested sentence blanks (its pattern's forms, design § 8) the day's
    # budget still reaches, after the pool and the contrast cards: Grade turns that many on.
    sentence_budget: int = 0


def _build_listen_plan(
    db, store, lesson, content_id: str, words: _LessonWords, indexes: _DeckIndexes | None = None
) -> _ListenPlan:
    """The listen preview's read, shared by the preview, the Grade plan and the Grade Save.

    One computation for all three is what keeps a suggestion's ``will_create``
    and what a Save then creates in step (the 6a5c718 class). Read-only.
    """
    listen_phrases = _listen_key_phrases(lesson, words, db)
    # Read here, above the word loop: the gloss is what picks among a spelling's
    # cards, and the create rows further down read the same map.
    token_glosses: dict[str, str] = (lesson.generation_metadata or {}).get("token_glosses", {})
    # Same predicate mark_lesson_listened resolves, for the same reason: a
    # truncated lemma must not be the name on a row the commit path would key
    # somewhere else.
    lemma_plausible = get_lemma_plausible(lesson.language_code)

    # Corpus-frequency ranker for creation candidates — mirrors
    # mark_lesson_listened: the SAME callable must stamp `will_create` here and
    # drive creation there, or preview↔commit diverge (the 6a5c718 bug class).
    zipf = zipf_for(lesson.language_code)

    # Card-less ignore list — mirrored from mark_lesson_listened.
    ignored = card_free_lemmas(db, lesson)

    today = anki_today()
    today_start, today_end, end_of_day_utc = _listen_day_window()

    indexes = indexes or _DeckIndexes(db)
    variant_index = indexes.variants(lesson.language_code)
    inflection_index = indexes.inflections(lesson.language_code)

    # Same call, same arguments as mark_lesson_listened — a single-word key
    # phrase owns its card and the word pass below stands down for it.
    kp_claimed_ids = _kp_claimed_collocation_ids(db, listen_phrases, ignored, today_start, today_end, end_of_day_utc)

    from app.srs.mastery import band_stability, compute_mastery_progress, direction_band

    def _sides(directions: dict) -> dict:
        """The row's two sides, read the way the reader reads a word's rails."""
        rec = directions.get(Direction.RECOGNITION)
        prod = directions.get(Direction.PRODUCTION)
        understand, produce = direction_band(rec), direction_band(prod)
        return {
            "understand_band": understand,
            "produce_band": produce,
            "understand_stability": band_stability(understand, rec),
            "produce_stability": band_stability(produce, prod),
        }

    # NEW-state rows are introductions, so they sort with the creations that
    # share their budget — ahead of "learning" (0). -1 is the create rank.
    _GROUP_RANK = {"new": -1, "learning": 0, "due": 1, "ahead": 2}

    candidates: list[dict] = []
    lemma_candidates: list[str] = []
    word_cards: dict[int, tuple[str, SRSItem]] = {}
    phrase_cards: dict[int, tuple[str, SRSItem]] = {}
    # lemma → the key a card is actually made on. Populated in the word loop so
    # the create rows below reuse the SAME decision (function-word status
    # included) instead of recomputing it with a guessed `is_func`.
    card_key_by_lemma: dict[str, str] = {}
    # (row, created_today, ranking text, is_key_phrase) for every NEW-state
    # candidate, in candidate order. Held back from `candidates` until the
    # shared introduction budget is allocated below, which is what stamps their
    # `will_create`.
    new_state_rows: list[tuple[dict, bool, str, bool]] = []

    # ── Two keys, one card: resolve first, then drop the losers ─────────
    # A pre-pass rather than a `seen_ids` guard inside the loop, because the
    # winner is not "whichever came first" — see _lemmas_losing_a_shared_card.
    # The resolution is repeated below rather than cached: these are indexed
    # lookups on an in-process SQLite, and threading a cache through both call
    # sites would couple the preview and the commit far more tightly than the
    # tie-break they actually need to share.
    _preview_resolved: dict[str, tuple[int, SRSItem] | None] = {}
    _preview_card_keys: dict[str, str] = {}
    for lemma in words.first_sentence:
        _is_func = is_function_word_for(
            lemma, words.surfaces.get(lemma, set()), lesson.language_code, words.surface_upos
        )
        if _is_func and is_clozes_only_verb(lemma, lesson.language_code):
            continue
        _key = _card_key_for_lemma(
            lemma,
            words.first_surface.get(lemma, lemma),
            is_func=_is_func,
            lemma_plausible=lemma_plausible,
        )
        _preview_card_keys[lemma] = _key
        _preview_resolved[lemma] = _choose_card_for_card_key(
            db,
            lemma,
            _key,
            words.surfaces.get(lemma, set()),
            variant_index,
            inflection_index,
            words.surface_upos,
            _lemma_gloss(lemma, words.surfaces.get(lemma, set()), token_glosses),
            language_code=lesson.language_code,
        ).card
    dropped_lemmas = _lemmas_losing_a_shared_card(_preview_resolved, _preview_card_keys)

    # ── Word-level candidates (tracked + untracked) ─────────────────────
    for lemma in words.first_sentence:
        if lemma in dropped_lemmas:
            continue
        is_func = is_function_word_for(
            lemma, words.surfaces.get(lemma, set()), lesson.language_code, words.surface_upos
        )
        if is_func and is_clozes_only_verb(lemma, lesson.language_code):
            continue

        # The identity a listen would card this word under. `lemma` stays the key
        # for every LOOKUP below (glosses, surfaces, occurrences are all keyed on
        # the lemmatizer's output); `card_key` is what the row is NAMED, and what
        # a card is resolved and created on — exactly the split mark_lesson_listened
        # makes. For a plausible lemma the two are the same string and nothing
        # changes. bd tunatale-q5pl.
        card_key = _card_key_for_lemma(
            lemma,
            words.first_surface.get(lemma, lemma),
            is_func=is_func,
            lemma_plausible=lemma_plausible,
        )
        card_key_by_lemma[lemma] = card_key

        res, sense_undecided = _choose_card_for_card_key(
            db,
            lemma,
            card_key,
            words.surfaces.get(lemma, set()),
            variant_index,
            inflection_index,
            words.surface_upos,
            _lemma_gloss(lemma, words.surfaces.get(lemma, set()), token_glosses),
            language_code=lesson.language_code,
        )
        if res is None:
            # Untracked → ranked/budget-truncated below, mirroring
            # mark_lesson_listened exactly.
            # The card-less ignore list suppresses CREATION only, so the check
            # belongs inside this branch — mark_lesson_listened applies it in
            # the same place. Hoisting it above _resolve_card_for_lemma hides a
            # carded ignored lemma from the preview while the commit still
            # stages it: preview↔commit divergence, the 6a5c718 bug class.
            if lemma.lower() in ignored:
                continue
            lemma_candidates.append(lemma)
        else:
            existing_id, existing = res
            if not sense_undecided and existing.syntactic_unit.card_type != "cloze":
                word_cards[existing_id] = (card_key, existing)
            # Owned by the key-phrase pass below. Dropping the row here rather
            # than after assembly matters: a NEW-state row spends a slot of the
            # shared introduction budget, and budgeting a row that then vanishes
            # would make the preview's own "N now / N later" split wrong.
            if existing_id in kp_claimed_ids:
                continue
            # Several cards, and the lesson's gloss names none of them — the
            # commit will not grade it, so the preview must not offer it.
            if sense_undecided:
                continue
            if existing.syntactic_unit.card_type == "cloze":
                continue
            rec = existing.directions.get(Direction.RECOGNITION)
            if rec is None:
                continue
            grade_cls = _listen_grade_class(rec, today_start, today_end, end_of_day_utc=end_of_day_utc)
            if grade_cls is None:
                continue
            progress = compute_mastery_progress(existing.directions.values())
            due_at_str = (
                (rec.due_at.isoformat() if isinstance(rec.due_at, datetime.datetime) else str(rec.due_at))
                if rec.due_at is not None
                else None
            )
            # Why (if at all) a listen defers this row — the SAME predicate
            # mark_lesson_listened skips on, so preview and commit cannot
            # disagree about it. `well_known` is derived, never computed twice.
            deferred = _listen_deferred_reason(rec, grade_cls, today)
            row = {
                "kind": "word",
                "text": card_key,
                "item_id": existing_id,
                "grade_class": grade_cls,
                "rating": "good",
                "translation": existing.syntactic_unit.translation or "",
                # A NEW-state card has no schedule yet: `progress: None` renders
                # it in the unknown colour like a create row, rather than a
                # misleading red-for-0%.
                "progress": None if grade_cls == "new" else progress,
                "deferred_reason": deferred,
                "well_known": deferred == "known",
                # `deferred` is about RECOGNITION; production is a separate
                # direction with its own schedule, so "well known" here says
                # nothing about whether the word can be produced.
                "production_unpractised": deferred == "known"
                and not is_well_known(existing.directions.get(Direction.PRODUCTION), today),
                "due_at": None if grade_cls == "new" else due_at_str,
                **_sides(existing.directions),
                "_group_rank": _GROUP_RANK.get(grade_cls, 3),
            }
            if grade_cls == "new":
                new_state_rows.append(
                    (
                        row,
                        _created_in_window(db.get_created_at_by_guid(existing.guid), today_start, today_end),
                        lemma,
                        False,
                    )
                )
            else:
                candidates.append(row)

    # ── Key phrase candidates (tracked only; creation deferred) ──────────
    for kp in listen_phrases:
        if kp.phrase.lower() in ignored:
            continue
        item = db.get_collocation(kp.phrase)
        if item is None:
            continue
        if item.syntactic_unit.card_type == "cloze":
            continue
        kp_id = db.get_collocation_id_by_guid(item.guid)
        phrase_cards[kp_id] = (kp.phrase, item)
        rec = item.directions.get(Direction.RECOGNITION)
        if rec is None:
            continue
        grade_cls = _listen_grade_class(rec, today_start, today_end, end_of_day_utc=end_of_day_utc)
        if grade_cls is None:
            continue
        progress = compute_mastery_progress(item.directions.values())
        due_at_str = (
            (rec.due_at.isoformat() if isinstance(rec.due_at, datetime.datetime) else str(rec.due_at))
            if rec.due_at is not None
            else None
        )
        deferred = _listen_deferred_reason(rec, grade_cls, today)
        kp_row = {
            "kind": "kp",
            "text": kp.phrase,
            "item_id": kp_id,
            "grade_class": grade_cls,
            "rating": "good",
            "translation": item.syntactic_unit.translation or kp.translation or "",
            "progress": None if grade_cls == "new" else progress,
            "deferred_reason": deferred,
            "well_known": deferred == "known",
            # Same predicate as the word rows above, over the key phrase's own
            # production direction.
            "production_unpractised": deferred == "known"
            and not is_well_known(item.directions.get(Direction.PRODUCTION), today),
            "due_at": None if grade_cls == "new" else due_at_str,
            **_sides(item.directions),
            "_group_rank": _GROUP_RANK.get(grade_cls, 3),
        }
        # A NEW-state key phrase is an introduction too — it draws on the same
        # budget as NEW-state words and creations. Leaving it out would let a
        # lesson introduce key phrases without limit, and (worse) would stage
        # in the commit a row the preview never budgeted.
        if grade_cls == "new":
            new_state_rows.append(
                (
                    kp_row,
                    _created_in_window(db.get_created_at_by_guid(item.guid), today_start, today_end),
                    kp.phrase,
                    True,
                )
            )
        else:
            candidates.append(kp_row)

    # ── Ranked, budget-truncated creation candidates (mirrors
    # mark_lesson_listened's staged-creation loop exactly, D2/D3) ──────────
    new_cap, _ = resolve_daily_new_cap(db)
    intro_budget = max(0, new_cap - db.count_new_introduced_today(today) - db.count_new_created_today(today))
    # ONE budget AND one ranking pool: NEW-state rows and creation candidates
    # compete on corpus frequency together (F-2). Same call, same arguments as
    # mark_lesson_listened — that is what keeps preview and commit in step.
    live_new, tail_new, ranked, live_creates = _allocate_intro_pool(
        new_state_rows, lemma_candidates, intro_budget, zipf=zipf, occurrences=words.occurrences
    )
    for _row in live_new:
        _row["will_create"] = True
    for _row in tail_new:
        # Past the budget → the existing collapsed "N more — next listen" tail,
        # the same mechanism over-budget creations already use.
        _row["will_create"] = False
    candidates.extend(live_new)
    candidates.extend(tail_new)
    live_create_set = set(live_creates)
    # A create row has no card yet, so there is no stored translation to read —
    # the gloss comes from the lesson's own map, resolved through the SAME
    # helper mark_lesson_listened uses when it creates the card. Reusing it (as
    # opposed to a second lookup here) is what makes the previewed gloss and the
    # stored gloss identical by construction rather than by coincidence.
    verb_base_glosses: dict[str, str] = (lesson.generation_metadata or {}).get("verb_base_glosses", {})
    creates = [
        {
            "kind": "create",
            # The headword a listen would actually mint, not the lemmatizer's raw
            # output — the create row and the card it promises must agree.
            # `lemma` stays the key for the gloss lookup below, exactly as
            # mark_lesson_listened does it. bd tunatale-q5pl.
            "text": card_key_by_lemma.get(lemma, lemma),
            "lemma": lemma,
            "item_id": None,
            "grade_class": "create",
            "rating": "good",
            "translation": _resolve_gloss_translation(
                lemma,
                token_glosses,
                words.surfaces.get(lemma, set()),
                words.first_surface.get(lemma, lemma),
                language_code=lesson.language_code,
                warn_on_missing=False,
                surface_upos=words.surface_upos,
                verb_base_glosses=verb_base_glosses,
            ),
            "progress": None,
            # A create is the most-wanted row in the list; it is never deferred.
            "deferred_reason": None,
            "well_known": False,
            "production_unpractised": False,
            "will_create": lemma in live_create_set,
            "due_at": None,
            **_sides({}),
            "_group_rank": -1,
        }
        for lemma in ranked
    ]

    # ── Ordering: creations first, then tracked by group, then per
    # _tracked_sort_key within the group. Stable sort. ─────────────────────
    tracked = candidates
    tracked.sort(key=_tracked_sort_key)
    # Strip internal sort key before returning
    for c in creates + tracked:
        c.pop("_group_rank", None)

    # Same call, same arguments as mark_lesson_listened.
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
        candidates=creates + tracked,
        affix_cards=affix_cards,
        ranked=ranked,
        live_creates=live_creates,
        offered=offered,
        word_cards=word_cards,
        phrase_cards=phrase_cards,
        sentence_budget=max(
            0,
            _budget_after_pool(intro_budget, new_state_rows, live_new, live_creates) - sum(live for _, live in offered),
        ),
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
    transcript = await anyio.to_thread.run_sync(extract_transcript, lesson, db, lemmatizer, today)

    return {
        "lesson_id": content_id,
        "key_phrases": project_key_phrases(transcript.key_phrases),
        "dialogue_lines": [
            {
                "role": line.role,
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
                        "collocation_understand_band": w.collocation_understand_band,
                        "collocation_produce_band": w.collocation_produce_band,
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
        "learning": db.count_learning(),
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

    Shared persistence tail for the card-creating endpoints (``/items/base`` and
    ``/inflection-clozes``): insert (idempotent by guid), look the id back up,
    best-effort synthesize cloze audio when ``synthesize`` and the row is newly
    created, then serialize. ``audio_sentence`` is the *raw* sentence (never the
    pre-clozed ``source_sentence``) and ``audio_word`` the surface to voice.
    ``media_word`` is forwarded to ``_generate_add_time_media`` as the word to
    fetch image/audio for — ``None`` (the default) falls back to ``unit.text``,
    so the /inflection-clozes caller needs no change. For a
    newly-created *vocab* base card, fetch image + word audio inline so it's
    complete in /review without a sync (no-op for cloze / missing Pixabay key).
    """
    was_created = db.add_collocation(unit, language_code=language_code)
    guid = compute_guid(unit.text, language_code, unit.disambig_key or "")
    coll_id = db.get_collocation_id_by_guid(guid)
    if coll_id is None:  # pragma: no cover — defensive; add_collocation just inserted
        raise HTTPException(status_code=500, detail="Failed to create collocation")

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
    request: Request, *, surface: str, front: str, language_code: str, upos: str | None, sentence: str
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
    llm_client = app_state.llm(request)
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
async def create_base_card(body: CreateBaseCardRequest, request: Request) -> dict:
    """Create a base card for an unknown clicked word (Phase 5, Part C / decision 8, C-a).

    Branches by word type (the word-learning state machine):
      - function word → production-only cloze (the *surface* blanked in the sentence)
      - content word  → vocab (recognition + production)
    Both created in NEW state. Idempotent by the base guid. Honors the
    add_collocation card-adding contract (no Anki ids; sync_create_new mints +
    links). No LLM auto-translate here — the caller passes the transcript gloss.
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
    if card_type == "vocab":
        gloss = await _dictionary_gloss(
            request, surface=body.surface, front=front, language_code=lang, upos=upos, sentence=body.sentence
        )
        # No model (offline, 2026-10-21) used to keep the lesson's in-context gloss
        # silently, and the base card hibalo kept nakahibalo's 'knew' (tunatale-iiwm.5).
        # The language's dictionary stands in, and either fallback says so.
        if not gloss and (gloss := dictionary_gloss(lang, front)):
            _logger.warning("base card %r: no gloss from the model; took the dictionary's %r", front, gloss)
        elif not gloss:
            _logger.warning(
                "base card %r: no gloss from the model or the dictionary; kept the lesson's %r", front, translation
            )
        translation = gloss or translation
        # A listed pronoun's gloss is the pronoun table's (kami is "we (not
        # including you)", not "we"), under the same tag gate as the pronoun veto:
        # a listed word the tagger read as something else is not that pronoun.
        if upos in (None, "", "PRON"):
            translation = pronoun_gloss(lemma, lang) or translation
        translation = spatial_gloss(lemma, lang) or translation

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
    result = await _persist_new_card(
        db,
        unit,
        lang,
        synthesize=is_func,
        audio_sentence=body.sentence,
        audio_word=body.surface,
        llm=app_state.llm(request),
        media_word=headword,
    )
    _backfill_sentence_translation(db, unit, lang, sentence_translation, result)
    return result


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

    analysis = await _analyze_surface(db, lang, body.sentence, body.surface)
    regloss = await _dictionary_gloss(
        request,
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
        source_sentence=body.sentence,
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
    return {
        "items": [
            _item_to_dict(
                rid, item, lang, image_url=f"/api/srs/media/{image_map[rid]}" if rid in image_map else None, db=db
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
) -> dict:
    img = db.get_image_filename(row_id)
    image_url = f"/api/srs/media/{img}" if img else None
    if item.syntactic_unit.card_type == "cloze":
        sent_aud = db.get_sentence_audio_filename(row_id)
        audio_url = f"/api/srs/media/{sent_aud}" if sent_aud else None
        word_aud = db.get_audio_filename(row_id)
        word_audio_url = f"/api/srs/media/{word_aud}" if word_aud else None
    else:
        aud = db.get_audio_filename(row_id)
        audio_url = f"/api/srs/media/{aud}" if aud else None
        word_audio_url = None
    base = _item_to_dict(row_id, item, lang, image_url, audio_url, ambiguous_surfaces, homograph_surfaces, db=db)
    base["direction"] = direction.value
    base["word_audio_url"] = word_audio_url
    if base["sentence"] is not None and (cue_aud := db.get_media_filename(row_id, "audio_cue")):
        base["sentence"] = _sentence_dict(item.syntactic_unit, f"/api/srs/media/{cue_aud}")
    if base["drill"] is not None:
        base["drill"] = _drill_dict(item.syntactic_unit, db, row_id)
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
    grammar_hint = format_morphology_hint(body.lemma, body.feature, language_code)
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
        )

    # POS is a disambiguator: show it only where a surface spans >=2 word classes;
    # the context sentence, where a spelling has >=2 cards of any key.
    # Computed once per language present in the queue, then passed per item.
    ambiguous_by_lang: dict[str, set[str]] = {}
    homographs_by_lang: dict[str, set[str]] = {}
    for _rid, _item, qlang, _dir in ordered:
        if qlang not in ambiguous_by_lang:
            ambiguous_by_lang[qlang] = db.get_ambiguous_surfaces(qlang)
            homographs_by_lang[qlang] = db.get_homograph_surfaces(qlang)
    return {
        "queue": [
            _queue_item_to_dict(rid, it, qlang, qdir, db, ambiguous_by_lang[qlang], homographs_by_lang[qlang])
            for rid, it, qlang, qdir in ordered
        ]
    }
