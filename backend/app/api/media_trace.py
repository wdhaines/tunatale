"""The phone's media-button log, sent from the Settings page in one tap.

WHY. The log of what the car, a headset or "Hey Google" sends to the player
lives in the phone's localStorage (frontend ``mediaTrace.ts``), because a phone
in a car often cannot reach the server. Reading it used to mean Copy on the
phone and a paste into a chat; the owner asked for one tap (2026-12-20). A sent
trace lands in ``settings.media_trace_log``, where it is read off the machine.

Always on, unlike ``/api/client-log``: it writes only when the learner taps
Send, never as a stream. It is still a write endpoint fed by a browser, so a
line is one log line (whitespace collapsed, so a page cannot forge a header),
lines and the source are cut short, and a send is capped at the phone's own
500-line buffer.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime

from fastapi import APIRouter

from app.api.models import MediaTraceRequest, MediaTraceResponse
from app.config import settings

router = APIRouter(tags=["media-trace"])

#: The phone keeps its newest 500 lines (mediaTrace.ts MAX_ENTRIES): one send.
MAX_LINES = 500
MAX_LINE_CHARS = 300
MAX_SOURCE_CHARS = 32


def _one_line(text: str) -> str:
    return " ".join(text.split())[:MAX_LINE_CHARS]


@router.post("/api/media-trace", status_code=200, response_model=MediaTraceResponse)
async def media_trace(body: MediaTraceRequest) -> dict:
    """Append a header (time, source, line count) and the sent lines to the media-trace log."""
    lines = [_one_line(line) for line in body.lines[:MAX_LINES]]
    if not lines:
        return {"accepted": 0}
    source = re.sub(r"[^a-z0-9-]+", "-", body.source.lower()).strip("-")[:MAX_SOURCE_CHARS] or "unknown"
    path = settings.media_trace_log
    path.parent.mkdir(parents=True, exist_ok=True)
    # UTC with a Z, like the phone's own lines, so the two read on one clock.
    ts = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    with path.open("a", encoding="utf-8") as fh:
        fh.write(f"{ts} SEND source={source} lines={len(lines)}\n")
        for line in lines:
            fh.write(f"{line}\n")
    return {"accepted": len(lines)}
