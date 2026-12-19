"""A lesson's transcript opens the deck file once, not once per query (tunatale-ote1 step 2).

Profiled 2026-12-18 on a scratch copy of the live data: one transcript opened 372-1042
SQLite connections on a first open and 342-505 on a repeat. Holding one connection per request (the #613 mechanism,
``SRSDatabase.held_connection``) took a first open of a-room-for-rent part 2 from 1.66 s to
0.80 s. Design: .beads-tasks/briefs/design-lexicon-off-heap-2026-12.md § Step 2.

``GET /api/ui-catalog/switched`` is not held: on a quiet process it opens 2 connections. The
design's 760 and 542 were the startup lemma warm-up's, counted while it ran beside the request.

The oracle counts ``sqlite3.connect`` calls on the deck file's path. Each test also runs the
request on a file DB with no hold around it, as a control that the counter sees connections.
"""

from __future__ import annotations

import sqlite3

import pytest
from httpx import ASGITransport, AsyncClient

import app.api.srs as srs_mod
from app.main import app
from app.srs.database import SRSDatabase
from tests._helpers.api_app_state import _clean_app_state  # noqa: F401
from tests._helpers.lemmatizer import StubLemmatizer
from tests.test_api_grade_page import _card, _install, _lesson

pytestmark = pytest.mark.asyncio

_WORDS = "Jeg har en bil og et hus og en katt og en hund"


@pytest.fixture
def opened(tmp_path, monkeypatch):
    """The deck file's path, and every connection opened on it from here on."""
    path = str(tmp_path / "tt.db")
    seen: list[str] = []
    real_connect = sqlite3.connect

    def counting_connect(target, *args, **kwargs):
        if str(target) == path:
            seen.append(path)
        return real_connect(target, *args, **kwargs)

    monkeypatch.setattr(sqlite3, "connect", counting_connect)
    return path, seen


async def _get(url: str):
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        return await client.get(url)


async def test_a_transcript_opens_the_deck_file_at_most_a_few_times(opened, monkeypatch):
    path, seen = opened
    monkeypatch.setattr(srs_mod, "get_lemmatizer", lambda code: StubLemmatizer())
    db = _install(SRSDatabase(f"sqlite:///{path}"), _lesson(_WORDS))
    for w in ("bil", "hus", "katt", "hund"):
        _card(db, w)
    before = len(seen)

    resp = await _get("/api/srs/content/lesson-1/transcript")

    assert resp.status_code == 200, resp.text
    assert {w["surface"] for line in resp.json()["dialogue_lines"] for w in line["words"]} >= {"bil", "hund"}
    assert len(seen) - before <= 5, f"{len(seen) - before} connections for one transcript"


async def test_control_the_counter_sees_per_call_connections(opened):
    """Without a hold the same db opens one connection per call, so a low count above is not a dead counter."""
    path, seen = opened
    db = SRSDatabase(f"sqlite:///{path}")
    for w in ("bil", "hus", "katt", "hund"):
        _card(db, w)
    before = len(seen)
    for w in ("bil", "hus", "katt", "hund"):
        db.get_collocation(w)
    assert len(seen) - before >= 4


@pytest.mark.parametrize("path_", ["review-queue", "review-queue?session_start=1", "queue-stats"])
async def test_the_requests_after_a_grade_open_the_deck_file_at_most_a_few_times(opened, path_):
    """Both run after every grade (tunatale-xnv9.6): a live Cebuano review-queue opened 74."""
    path, seen = opened
    db = _install(SRSDatabase(f"sqlite:///{path}"), _lesson(_WORDS))
    for w in ("bil", "hus", "katt", "hund"):
        _card(db, w)
    before = len(seen)

    resp = await _get(f"/api/srs/{path_}")

    assert resp.status_code == 200, resp.text
    assert len(seen) - before <= 3, f"{len(seen) - before} connections for one {path_}"
