"""GET/PUT /api/cefr-level: the level content is written at, and the learner's own choice of it (tunatale-ny9k)."""

from __future__ import annotations

from fastapi import APIRouter, Request

from app.api.models import EffectiveLevelResponse, SetCefrLevelRequest
from app.generation.course_level import learner_level, set_level_override

router = APIRouter()


def _current(request: Request) -> dict:
    state = request.state
    return learner_level(state.language_code, store=state.content_store, srs_db=state.srs_db)._asdict()


@router.get("/api/cefr-level", response_model=EffectiveLevelResponse)
async def get_cefr_level(request: Request):
    """The active language's level now, and where it came from."""
    return _current(request)


@router.put("/api/cefr-level", response_model=EffectiveLevelResponse)
async def set_cefr_level(body: SetCefrLevelRequest, request: Request):
    """Set the level for the active language, or clear it (``null``) to follow the course again."""
    set_level_override(request.state.srs_db, body.override)
    return _current(request)
