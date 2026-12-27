"""The learner's taps and the wait that followed each, sent in batches (tunatale-xnv9.7).

Always on, so what it takes is narrow: SvelteKit route ids, numbers and fixed words, all
checked by ``TapTiming``. A body with anything else is refused, never cleaned up. The line
format and the reader are ``app/timing_log.py``.
"""

from __future__ import annotations

import logging

from fastapi import APIRouter, Request

from app import timing_log
from app.api.models import TapLogRequest, TapLogResponse
from app.config import settings

logger = logging.getLogger(__name__)

router = APIRouter(tags=["tap-log"])


@router.post("/api/tap-log", status_code=200, response_model=TapLogResponse)
async def tap_log(body: TapLogRequest, request: Request) -> dict:
    """Append the sent taps to the timing log."""
    lines = [
        timing_log.tap_line(
            when=timing_log.from_epoch_ms(tap.at),
            tap=tap.id,
            action=tap.action,
            screen=tap.screen,
            to=tap.to,
            ms=tap.ms,
            requests=tap.requests,
            end=tap.end,
            freeze=tap.freeze,
            coarse=tap.coarse,
            language=getattr(request.state, "language_code", None),
            user_id=getattr(request.state, "user_id", None),
        )
        for tap in body.taps
    ]
    if lines:
        try:
            timing_log.append(settings.timing_log, lines)
        except OSError:
            logger.warning("TIMING_LOG_WRITE_FAILED path=%s", settings.timing_log, exc_info=True)
    return {"accepted": len(lines)}
