"""The lesson plan the Grade page reads, through its route (tunatale-5i1p.19).

The retired listen preview's tests pinned ``srs.py::_build_listen_plan`` through
the preview's JSON. What of it survives is what ``GET .../grade-plan`` serves:
the creation suggestions (``suggestions.words``), the contrast cards
(``suggestions.contrast``), and which tracked cards are the lesson's (``cards``,
one row per gradable direction, and ``waiting_new``). The preview's tracked-row
fields (grade class, deferral, bands, sort order) retired with it.
"""

from __future__ import annotations

from httpx import ASGITransport, AsyncClient

from app.main import app


async def grade_plan(content_id: str = "lesson-1") -> dict:
    """``GET /api/srs/content/{content_id}/grade-plan``'s JSON, over the app in ``app.state``."""
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.get(f"/api/srs/content/{content_id}/grade-plan")
    assert response.status_code == 200, response.text
    return response.json()


async def suggested_words(content_id: str = "lesson-1") -> list[dict]:
    """The plan's creation suggestions, in rank order: ``{"key", "text", "gloss", "will_create"}``."""
    return (await grade_plan(content_id))["suggestions"]["words"]


async def card_texts(content_id: str = "lesson-1") -> list[str]:
    """The text of every Grade row (a card shows once per gradable direction)."""
    return [row["text"] for row in (await grade_plan(content_id))["cards"]]
