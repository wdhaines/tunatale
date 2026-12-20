"""Admin endpoints — refresh-media and other operations."""

from __future__ import annotations

import asyncio
from dataclasses import asdict
from datetime import UTC

from fastapi import APIRouter, HTTPException, Request
from pydantic import AwareDatetime, BaseModel, Field

from app.api import app_state
from app.api.models import (
    BackgroundWorkResponse,
    RefreshMediaResponse,
    TakeRecheckResponse,
    TtsCacheStatsResponse,
    UncheckedTakesResponse,
)
from app.audio.render_service import rerender_lesson_audio
from app.audio.take_recheck import Deck, backfill, recheck
from app.audio.unchecked_takes import DIR_NAME, UncheckedTakes
from app.cards.media.normalize import normalize_audio
from app.config import settings

router = APIRouter(prefix="/api/admin", tags=["admin"])


@router.get("/tts-cache", status_code=200, response_model=TtsCacheStatsResponse)
async def tts_cache_stats() -> dict:
    """Report TTS cache size: ``*.mp3`` count and total bytes.

    Readout only — no eviction lives here (tunatale-rm6v). A missing or
    non-directory cache path is the fresh-install case and reports as absent,
    never an error.
    """
    cache_dir = settings.tts_cache_dir
    if not cache_dir.is_dir():
        return {"present": False, "file_count": 0, "total_bytes": 0}
    clips = list(cache_dir.glob("*.mp3"))
    return {
        "present": True,
        "file_count": len(clips),
        "total_bytes": sum(clip.stat().st_size for clip in clips),
    }


def _unchecked() -> UncheckedTakes:
    return UncheckedTakes(settings.tts_cache_dir / DIR_NAME)


def _every_deck(request: Request) -> list[Deck]:
    """The owner's decks, then every other learner's: a clip is shared by all who were given it."""
    stores = app_state.content_stores(request) or {}
    decks = [Deck(code, db, stores[code], owner=True) for code, db in (app_state.srs_dbs(request) or {}).items()]
    others = app_state.user_dbs(request)
    if others is not None:
        for user_id, code in others.every_deck():
            srs_db, store = others.get(user_id, code)
            decks.append(Deck(code, srs_db, store, owner=False))
    return decks


class _RecheckBody(BaseModel):
    # What drawing the bad takes again may cost at most; 0 hears them all and draws nothing.
    max_usd: float = Field(default=0.0, ge=0)
    # Also list every card word voiced since this moment (takes from before the list existed).
    since: AwareDatetime | None = None


@router.get("/unchecked-takes", status_code=200, response_model=UncheckedTakesResponse)
async def unchecked_takes() -> dict:
    """The takes drawn where the take checks could not run, which no check has heard yet (tunatale-bcrf)."""
    takes = _unchecked().all()
    return {"waiting": len(takes), "takes": [{"text": t.text, "lesson": t.lesson, "drawn_at": t.at} for t in takes]}


@router.post("/unchecked-takes/check", status_code=200, response_model=TakeRecheckResponse)
async def check_unchecked_takes(body: _RecheckBody, request: Request) -> dict:
    """Hear every listed take and replace the bad ones within *max_usd* (``take_recheck.recheck``).

    Hearing is free. One run at a time. The caller syncs the languages the
    answer names: the new clips are flagged, not pushed.
    """
    tts, renderer = app_state.tts(request), app_state.renderer(request)
    audio_dir = app_state.audio_dir(request)
    if tts is None or renderer is None or audio_dir is None:
        raise HTTPException(status_code=503, detail="No voice service is configured")
    renders = app_state.lesson_renders(request.app)
    if DIR_NAME in renders:
        raise HTTPException(status_code=409, detail="The unchecked takes are already being heard")

    async def render(deck: Deck, lesson_id: str, lesson) -> None:
        if lesson_id in renders:
            raise RuntimeError("a render is already in progress for this lesson")
        renders.add(lesson_id)
        try:
            await rerender_lesson_audio(
                store=deck.store,
                renderer=renderer,
                tts=tts,
                audio_dir=audio_dir,
                lesson_id=lesson_id,
                lesson=lesson,
                section_types=None,
            )
        finally:
            renders.discard(lesson_id)

    log = _unchecked()
    renders.add(DIR_NAME)
    try:
        decks = _every_deck(request)
        listed = 0
        if body.since is not None:
            since = body.since.astimezone(UTC).strftime("%Y-%m-%d %H:%M:%S")
            listed = await asyncio.to_thread(backfill, log, decks, since)
        report = await recheck(
            log,
            tts,
            decks,
            cache_dir=settings.tts_cache_dir,
            media_dir=settings.media_dir,
            max_usd=body.max_usd,
            render_lesson=render,
            normalize=normalize_audio,
        )
    finally:
        renders.discard(DIR_NAME)
    return {"listed": listed, **asdict(report)}


@router.get("/background-work", status_code=200, response_model=BackgroundWorkResponse)
async def background_work_status(request: Request) -> dict:
    """Report background jobs still running after their request returned.

    A sync's prestage and a Grade Save's media fetches outlive the response by
    design (tunatale-rwkz.6). ``idle`` is the signal to wait on before measuring
    anything on the box; inferring it from log volume failed twice.
    """
    return app_state.background_work(request.app).snapshot()


@router.post("/refresh-media", status_code=200, response_model=RefreshMediaResponse)
async def refresh_media() -> dict:
    """Re-import media from Anki, updating changed files (SHA-aware).

    Returns counts: {updated, unchanged, new, errors}.
    """
    try:
        from app.plugins.anki_sync.import_seed import import_seed
    except ImportError as exc:
        raise HTTPException(status_code=503, detail="Anki sync plugin not available") from exc

    try:
        result = import_seed()
    except RuntimeError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc

    return {
        "updated": result.get("updated_media", 0),
        "unchanged": result.get("unchanged_media", 0),
        "new": result.get("new_media", 0),
        "errors": result.get("skipped_guid_collisions", 0),
    }
