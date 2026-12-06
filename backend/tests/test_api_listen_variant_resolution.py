"""Guardrail: the Grade save must resolve variant cards (bd `tunatale-87f`).

The transcript resolves comma-variant imported cards ('mot, imot'), and the
save's creation branch must not mint a second card for a word a variant front
already tracks.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from httpx import ASGITransport, AsyncClient

from app.main import app
from app.models.lesson import Lesson, Phrase, Section, SectionType
from app.models.srs_item import Direction, SRSState
from app.models.syntactic_unit import SyntacticUnit
from app.srs.anki_mirror.rollover import anki_today, due_at_rollover_utc
from tests._helpers.api_app_state import _clean_app_state  # noqa: F401


def _setup_no_lesson(phrase_text: str):
    """Norwegian lesson (the only language with a variant separator today)."""
    from app.srs.database import SRSDatabase
    from app.storage.store import ContentStore

    lesson = Lesson(
        title="Day 1",
        language_code="no",
        sections=[
            Section(
                section_type=SectionType.NATURAL_SPEED,
                phrases=[
                    Phrase(text=phrase_text, voice_id="female-1", language_code="no", role="female-1"),
                ],
            )
        ],
        key_phrases=[],
    )
    db = SRSDatabase(":memory:")
    store = ContentStore(":memory:")
    store.save_lesson("lesson-1", "curriculum-1", 1, lesson)
    app.state.srs_db = db
    app.state.content_store = store
    return db


def _seed_variant_card_review_due(db) -> None:
    """Imported-deck shape: comma-variant front, no lemma key, review overdue.

    due_at uses the 04:00-UTC day convention (rollover.py::due_at_rollover_utc)
    — never seed instants (see test_kp_arm_budget_skip's 2026-07-18 fix).
    """
    unit = SyntacticUnit(text="mot, imot", translation="against", word_count=1, difficulty=1, source="test")
    db.add_collocation(unit, language_code="no")
    item = db.get_collocation("mot, imot")
    rec = item.directions[Direction.RECOGNITION]
    rec.state = SRSState.REVIEW
    rec.last_review = datetime.now(UTC) - timedelta(days=5)
    rec.due_at = due_at_rollover_utc(anki_today() - timedelta(days=1))
    rec.reps = 5
    db.update_collocation(item)


class TestVariantCardResolutionConservation:
    """One resolver outcome: the save must not create a card for a word a
    variant front already tracks."""

    async def test_listen_does_not_duplicate_variant_card(self):
        """The untracked-word branch must not create a second card for a word
        already tracked by a variant front (creation budget available)."""
        db = _setup_no_lesson("Han gikk mot huset")
        _seed_variant_card_review_due(db)
        db.set_anki_state_cache("daily_new_cap", "10")
        db.set_anki_state_cache("daily_review_cap", "10")

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            await client.post("/api/srs/content/lesson-1/grade", json={})

        with db._get_conn() as conn:
            n = conn.execute("SELECT COUNT(*) FROM collocations WHERE text = 'mot' OR lemma = 'mot'").fetchone()[0]
        assert n == 0, "the save created a duplicate card for a variant-tracked word"
