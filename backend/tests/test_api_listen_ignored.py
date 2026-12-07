"""Item 3: cards must not be created for explicitly-ignored words.

Two independent mechanisms exist for ignoring words (see brief §Item 3):
card-less ignore (ignored_lemmas table, TT-only) and carded ignore
(SUSPENDED state, synced). This file tests only the card-less path.

The carded-ignore path (SUSPENDED) is a characterization test ensuring
it still works — not a new behavior.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from httpx import ASGITransport, AsyncClient

from app.main import app
from app.models.lesson import KeyPhraseInfo, Lesson, Phrase, Section, SectionType
from app.models.srs_item import Direction, SRSState
from app.models.syntactic_unit import SyntacticUnit
from app.srs.anki_mirror.rollover import anki_today, due_at_rollover_utc
from tests._helpers.api_app_state import _clean_app_state  # noqa: F401
from tests._helpers.listen_plan import card_texts, suggested_words

GRADE_URL = "/api/srs/content/lesson-1/grade"


def _setup(phrases: list[str], language_code: str = "sl", key_phrases: list[str] | None = None):
    from app.srs.database import SRSDatabase
    from app.storage.store import ContentStore

    lesson = Lesson(
        title="Day 1",
        language_code=language_code,
        sections=[
            Section(
                section_type=SectionType.NATURAL_SPEED,
                phrases=[
                    Phrase(text=t, voice_id="female-1", language_code=language_code, role="female-1") for t in phrases
                ],
            )
        ],
        key_phrases=[KeyPhraseInfo(phrase=kp, translation=f"t-{kp}") for kp in key_phrases or []],
    )
    db = SRSDatabase(":memory:")
    store = ContentStore(":memory:")
    store.save_lesson("lesson-1", "curriculum-1", 1, lesson)
    app.state.srs_db = db
    app.state.content_store = store
    return db


async def _suggested() -> set[str]:
    """The text of every word the Grade plan suggests creating."""
    return {w["text"] for w in await suggested_words("lesson-1")}


async def _post_grade(payload: dict) -> dict:
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.post(GRADE_URL, json=payload)
    assert resp.status_code == 200
    return resp.json()


class TestIgnoredLemmaPreviewAndCommit:
    """One test driving BOTH the plan read and the Save against one seeded DB:
    with an ignored lemma present in the lesson, the plan emits no create row
    for it and the Save creates no collocation for it."""

    async def test_ignored_lemma_absent_from_plan_and_save(self):
        db = _setup(["anna boris"])
        db.add_ignored_lemma("sl", "anna")

        assert await _suggested() == {"boris"}

        save = await _post_grade({})
        assert save["created"] == 1
        assert db.get_collocation_by_lemma("boris") is not None
        assert db.get_collocation_by_lemma("anna") is None


class TestIgnoredLemmaMixedCase:
    """Mixed-case seed: write 'Anna' (capitalized) to the table and assert
    the lemma 'anna' is still suppressed. Pins both-sides normalization."""

    async def test_capitalized_ignore_still_suppresses_lowercase_lemma(self):
        db = _setup(["anna boris"])
        # add_ignored_lemma lowercases on write; but we test the READ side
        # casefold — the brief says normalize on read.
        # Store "Anna" directly to test the read-side casefold:
        with db._get_conn() as conn:
            conn.execute(
                "INSERT OR IGNORE INTO ignored_lemmas (language_code, lemma) VALUES (?, ?)",
                ("sl", "Anna"),
            )
            db._commit(conn)

        assert await _suggested() == {"boris"}


class TestSuspendedCardStillExcluded:
    """A lemma with a SUSPENDED card (the carded-ignore path) is still
    absent from both the create rows and the graded rows — a
    characterization test for the behavior that already works."""

    async def test_suspended_card_excluded_from_the_plan(self):
        db = _setup(["anna boris"])
        # Create a card for "anna" then suspend it
        unit = SyntacticUnit(text="anna", translation="t-anna", word_count=1, difficulty=1, source="test")
        db.add_collocation(unit, language_code="sl")
        item = db.get_collocation("anna")
        rec = item.directions[Direction.RECOGNITION]
        rec.state = SRSState.REVIEW
        from datetime import UTC, datetime, timedelta

        from app.srs.anki_mirror.rollover import anki_today, due_at_rollover_utc

        rec.due_at = due_at_rollover_utc(anki_today() - timedelta(days=1))
        rec.last_review = datetime.now(UTC) - timedelta(days=5)
        db.update_collocation(item)
        colloc_id = db.get_collocation_id_by_guid(item.guid)
        db.set_suspended(colloc_id, True)

        assert await _suggested() == {"boris"}, "a suspended card is still a card: no suggestion"
        assert await card_texts("lesson-1") == [], "and not a Grade row (srs_grade._grade_class)"


class TestNorwegianProperNounIgnore:
    """Reproduction attempt for the 2026-07-29 field incident: three lemmas on
    the card-less ignore list ('hansen', 'lund', 'alibi') acquired vocab cards
    with ``source='llm'`` — the signature of ``mark_lesson_listened``'s staged
    creation loop — four days AFTER the ignore guard shipped (4df8cab).

    Difference from the tests above, and the only shape difference the field
    data shows: the language is Norwegian, and the lemmas are proper nouns that
    appear CAPITALIZED in the source text ('Hansen'), so the guard's
    ``lemma.lower() in ignored`` depends on what the lemmatizer emits for a
    capitalized token.
    """

    async def test_capitalized_proper_noun_is_not_created_in_norwegian(self):
        db = _setup(
            ["Hansen kom til Lund.", "Hansen fant et alibi."],
            language_code="no",
        )
        for lem in ("hansen", "lund", "alibi"):
            db.add_ignored_lemma("no", lem)

        preview_texts = {t.lower() for t in await _suggested()}
        assert "hansen" not in preview_texts, f"ignored lemma offered for creation: {preview_texts}"
        assert "lund" not in preview_texts, f"ignored lemma offered for creation: {preview_texts}"
        assert "alibi" not in preview_texts, f"ignored lemma offered for creation: {preview_texts}"

        await _post_grade({})
        for lem in ("hansen", "lund", "alibi"):
            assert db.get_collocation_by_lemma(lem) is None, f"card created for ignored lemma {lem!r}"


class TestIgnoredKeyPhrase:
    """An ignored key phrase is out of the plan even with a card due: no Grade row."""

    async def test_an_ignored_key_phrases_card_is_not_a_grade_row(self):
        from datetime import UTC, datetime, timedelta

        from app.srs.anki_mirror.rollover import anki_today, due_at_rollover_utc

        db = _setup(["dober dan"], key_phrases=["dober dan"])
        db.add_collocation(
            SyntacticUnit(text="dober dan", translation="good day", word_count=2, difficulty=1, source="test"),
            language_code="sl",
        )
        item = db.get_collocation("dober dan")
        rec = item.directions[Direction.RECOGNITION]
        rec.state, rec.reps = SRSState.REVIEW, 5
        rec.due_at = due_at_rollover_utc(anki_today() - timedelta(days=1))
        rec.last_review = datetime.now(UTC) - timedelta(days=5)
        db.update_collocation(item)
        assert await card_texts("lesson-1") == ["dober dan"], "premise: not ignored, it is a Grade row"

        db.add_ignored_lemma("sl", "dober dan")

        assert await card_texts("lesson-1") == []


# ── PR #512 review F11: a carded ignored lemma keeps its Grade row ──────────


class TestCardedIgnoredLemma:
    async def test_a_carded_ignored_lemma_is_still_shown_listed_and_the_ignore_list_only_stops_creation(self):
        """The ignore list stops creation; it neither hides nor ungrades an existing card."""
        db = _setup(["anna boris"])
        db.add_collocation(
            SyntacticUnit(text="anna", translation="t-anna", word_count=1, difficulty=1, source="test"),
            language_code="sl",
        )
        item = db.get_collocation("anna")
        rec = item.directions[Direction.RECOGNITION]
        rec.state, rec.reps = SRSState.REVIEW, 5
        rec.due_at = due_at_rollover_utc(anki_today() - timedelta(days=1))
        rec.last_review = datetime.now(UTC) - timedelta(days=5)
        db.update_collocation(item)
        anna_id = db.get_collocation_id_by_guid(item.guid)
        db.add_ignored_lemma("sl", "anna")

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            plan = (await client.get("/api/srs/content/lesson-1/grade-plan")).json()
            assert anna_id in {r["item_id"] for r in plan["cards"]}, "the ignore list hid a carded word from Grade"
            assert (await client.post("/api/srs/content/lesson-1/grade", json={})).status_code == 200
        assert db.get_collocation_by_lemma("boris") is not None
