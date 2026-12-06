"""Guard tests for the listen plan (Stage 4, pending-bucket model).

Contract: the plan behind a listen is a read-only classification of what a save
would stage, ordered creations-first then tracked by mastery ascending. No side
effects (the lemma-cache write is exempt). No budget concept — staging is
budget-free.

These tests define the API contract via ``tests._helpers.listen_plan.plan_view``,
the same JSON the retired preview route returned.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from httpx import ASGITransport, AsyncClient

from app.main import app
from app.models.lesson import KeyPhraseInfo, Lesson, Phrase, Section, SectionType
from app.models.srs_item import Direction, SRSState
from app.models.syntactic_unit import SyntacticUnit
from tests._helpers.api_app_state import _clean_app_state  # noqa: F401
from tests._helpers.listen_plan import plan_view

GRADE_URL = "/api/srs/content/lesson-1/grade"


def _setup_lesson(phrase_text: str, key_phrases: list[KeyPhraseInfo] | None = None):
    from app.srs.database import SRSDatabase
    from app.storage.store import ContentStore

    lesson = Lesson(
        title="Day 1",
        language_code="sl",
        sections=[
            Section(
                section_type=SectionType.NATURAL_SPEED,
                phrases=[
                    Phrase(
                        text=phrase_text,
                        voice_id="female-1",
                        language_code="sl",
                        role="female-1",
                    ),
                ],
            )
        ],
        key_phrases=key_phrases or [],
    )
    db = SRSDatabase(":memory:")
    store = ContentStore(":memory:")
    store.save_lesson("lesson-1", "curriculum-1", 1, lesson)
    app.state.srs_db = db
    app.state.content_store = store
    return db


def _seed_review_due(db, text: str, *, days_overdue: int = 1) -> None:
    """Create a tracked vocab card whose recognition is REVIEW and past due.

    Seeds due_at via the day-level 04:00-UTC convention (rollover.py::
    due_at_rollover_utc) — instant-flavored seeds (now - Nh) cross the UTC
    date line past 20:00 local and misread as "ahead".
    """
    from app.srs.anki_mirror.rollover import anki_today, due_at_rollover_utc

    unit = SyntacticUnit(text=text, translation=f"t-{text}", word_count=1, difficulty=1, source="test")
    db.add_collocation(unit, language_code="sl")
    item = db.get_collocation(text)
    rec = item.directions[Direction.RECOGNITION]
    rec.state = SRSState.REVIEW
    rec.last_review = datetime.now(UTC) - timedelta(days=5)
    rec.due_at = due_at_rollover_utc(anki_today() - timedelta(days=days_overdue))
    rec.reps = 5
    db.update_collocation(item)


async def _post_grade(payload: dict) -> dict:
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.post(GRADE_URL, json=payload)
    assert resp.status_code == 200
    return resp.json()


class TestSkipRating:
    """A3: word_ratings["skip"] — must be handled BEFORE the rating-map lookup
    (the current `.get(..., Rating.GOOD)` silently converts it to GOOD)."""

    async def test_a3_skip_untracked_lemma_not_created(self):
        """A3: "skip" on an untracked lemma suppresses card creation for it —
        without suppressing creation of the lesson's other new words."""
        db = _setup_lesson("Banka riba")

        await _post_grade({"declined": [{"kind": "word", "key": "banka"}]})

        assert db.get_collocation_by_lemma("banka") is None, "skip must suppress creation"
        assert db.get_collocation_by_lemma("riba") is not None, "skip must not leak to other words"


class TestListenPreview:
    """Stage 4: the listen plan — read-only, ordered, no budget."""

    async def test_preview_shape_and_ordering(self):
        """Creations first, then tracked candidates with non-decreasing
        progress; required keys present; grade_class correct."""
        db = _setup_lesson("Banka riba novo")
        # banka: learning; riba: overdue review; novo: untracked → creation.
        unit = SyntacticUnit(text="banka", translation="bank", word_count=1, difficulty=1, source="test")
        db.add_collocation(unit, language_code="sl")
        banka = db.get_collocation("banka")
        rec = banka.directions[Direction.RECOGNITION]
        rec.state = SRSState.LEARNING
        rec.reps = 1
        db.update_collocation(banka)
        _seed_review_due(db, "riba")

        data = plan_view("lesson-1")

        cands = data["candidates"]
        assert cands, "no candidates returned"
        for c in cands:
            assert set(c) >= {"kind", "text", "grade_class", "rating", "translation"}

        by_text = {c["text"]: c for c in cands}
        assert by_text["novo"]["grade_class"] == "create"
        assert by_text["banka"]["grade_class"] == "learning"
        assert by_text["riba"]["grade_class"] == "due"

        # Ordering: every creation before every tracked candidate; tracked
        # tail sorted by group rank (learning < due < ahead) then due_at.
        kinds = [c["grade_class"] for c in cands]
        first_tracked = next(i for i, k in enumerate(kinds) if k != "create")
        assert all(k == "create" for k in kinds[:first_tracked])
        tracked_grades = [c["grade_class"] for c in cands[first_tracked:]]
        group_order = {"learning": 0, "due": 1, "ahead": 2}
        tracked_ranks = [group_order[g] for g in tracked_grades]
        assert tracked_ranks == sorted(tracked_ranks)

    async def test_preview_ahead_class_for_future_due(self):
        """A card in REVIEW state with due_at in the future classifies as
        'ahead' (would be staged but is not yet due)."""
        from app.srs.anki_mirror.rollover import anki_today, due_at_rollover_utc

        db = _setup_lesson("Banka riba")
        unit = SyntacticUnit(text="banka", translation="bank", word_count=1, difficulty=1, source="test")
        db.add_collocation(unit, language_code="sl")
        banka = db.get_collocation("banka")
        rec = banka.directions[Direction.RECOGNITION]
        rec.state = SRSState.REVIEW
        rec.last_review = datetime.now(UTC) - timedelta(days=5)
        rec.due_at = due_at_rollover_utc(anki_today() + timedelta(days=2))
        rec.reps = 5
        db.update_collocation(banka)

        cands = plan_view("lesson-1")["candidates"]
        by_text = {c["text"]: c for c in cands}
        assert by_text["banka"]["grade_class"] == "ahead"

    async def test_preview_creates_first_for_untracked(self):
        """Untracked lemmas in the lesson appear as kind='create' entries,
        even when there are tracked cards too."""
        db = _setup_lesson("Banka riba novo mesto")
        _seed_review_due(db, "banka")
        _seed_review_due(db, "riba")

        cands = plan_view("lesson-1")["candidates"]
        creates = [c for c in cands if c["kind"] == "create"]
        assert len(creates) >= 2, "should have at least 2 creation candidates"
        assert {c["text"] for c in creates} >= {"novo", "mesto"}

    async def test_preview_default_rating_is_good(self):
        """Every candidate's default rating is 'good' when no override is
        specified."""
        db = _setup_lesson("Banka riba novo")
        _seed_review_due(db, "banka")

        for c in plan_view("lesson-1")["candidates"]:
            assert c["rating"] == "good", f"candidate {c['text']} should default to 'good' rating"

    async def test_preview_excludes_already_graded_today(self):
        """A card already graded today (_listen_grade_class returns None) must
        not appear as a candidate."""
        db = _setup_lesson("Banka riba")
        _seed_review_due(db, "banka")
        # Grade banka today so _listen_grade_class returns None
        item = db.get_collocation("banka")
        rec = item.directions[Direction.RECOGNITION]
        rec.last_review = datetime.now(UTC)
        db.update_collocation(item)

        cands = plan_view("lesson-1")["candidates"]
        assert all(c["text"] != "banka" for c in cands), "already-graded card should be excluded"

    async def test_preview_includes_key_phrases(self):
        """Tracked key phrases appear as kind='kp' candidates with the
        correct grade_class and translation."""
        db = _setup_lesson("Banka riba", key_phrases=[KeyPhraseInfo(phrase="dober dan", translation="good day")])
        _seed_review_due(db, "dober dan")

        cands = plan_view("lesson-1")["candidates"]
        by_text = {c["text"]: c for c in cands}
        assert "dober dan" in by_text
        kp_cand = by_text["dober dan"]
        assert kp_cand["kind"] == "kp"
        assert kp_cand["grade_class"] == "due"
        assert kp_cand["rating"] == "good"
        assert kp_cand["translation"] == "t-dober dan"  # seeded card's translation

    async def test_preview_skips_untracked_key_phrases(self):
        """Key phrases not in the DB are silently skipped (creation deferred)."""
        _setup_lesson("Banka riba", key_phrases=[KeyPhraseInfo(phrase="nasvidenje", translation="goodbye")])

        cands = plan_view("lesson-1")["candidates"]
        assert all(c["text"] != "nasvidenje" for c in cands), "untracked kp should not appear"

    async def test_preview_excludes_cloze_cards(self):
        """Existing cloze cards (card_type='cloze') are excluded from the
        preview candidates — only vocab cards are staged."""
        db = _setup_lesson("Kje je banka?")
        # Create a cloze card manually
        from app.srs.function_words import make_cloze_text

        sent = "Kje je banka?"
        cloze_text = make_cloze_text("kje", sent)
        unit = SyntacticUnit(
            text="kje",
            translation="where",
            word_count=1,
            difficulty=1,
            source="test",
            card_type="cloze",
            source_sentence=cloze_text,
        )
        db.add_collocation(unit, language_code="sl")
        item = db.get_collocation("kje")
        rec = item.directions[Direction.PRODUCTION]
        rec.state = SRSState.REVIEW
        rec.reps = 3
        db.update_collocation(item)

        cands = plan_view("lesson-1")["candidates"]
        assert all(c["text"] != "kje" for c in cands), "cloze card should be excluded from preview"

    async def test_preview_excludes_cloze_key_phrases(self):
        """Key phrases with card_type='cloze' are excluded from preview."""
        db = _setup_lesson(
            "Banka riba",
            key_phrases=[KeyPhraseInfo(phrase="kje je", translation="where is")],
        )
        from app.srs.function_words import make_cloze_text

        unit = SyntacticUnit(
            text="kje je",
            translation="where is",
            word_count=2,
            difficulty=1,
            source="test",
            card_type="cloze",
            source_sentence=make_cloze_text("kje je", "Kje je banka?"),
        )
        db.add_collocation(unit, language_code="sl")
        item = db.get_collocation("kje je")
        prod = item.directions[Direction.PRODUCTION]
        prod.state = SRSState.REVIEW
        prod.reps = 3
        db.update_collocation(item)

        cands = plan_view("lesson-1")["candidates"]
        assert all(c["text"] != "kje je" for c in cands), "cloze KP should be excluded"

    async def test_preview_kp_already_graded_today_excluded(self):
        """Key phrases already graded today are excluded (grade_class=None)."""
        db = _setup_lesson(
            "Banka riba",
            key_phrases=[KeyPhraseInfo(phrase="dober dan", translation="good day")],
        )
        _seed_review_due(db, "dober dan")
        item = db.get_collocation("dober dan")
        rec = item.directions[Direction.RECOGNITION]
        rec.last_review = datetime.now(UTC)
        db.update_collocation(item)

        cands = plan_view("lesson-1")["candidates"]
        assert all(c["text"] != "dober dan" for c in cands), "already-graded KP should be excluded"

    async def test_preview_kp_no_recognition_direction(self):
        """Key phrases with no recognition direction are excluded."""
        db = _setup_lesson(
            "Banka riba",
            key_phrases=[KeyPhraseInfo(phrase="hvala", translation="thank you")],
        )
        unit = SyntacticUnit(text="hvala", translation="thank you", word_count=1, difficulty=1, source="test")
        db.add_collocation(unit, language_code="sl")
        item = db.get_collocation("hvala")
        coll_id = db.get_collocation_id_by_guid(item.guid)
        # Delete the recognition direction from DB so only production remains
        with db._get_conn() as conn:
            conn.execute(
                "DELETE FROM collocation_directions WHERE collocation_id = ? AND direction = 'recognition'",
                (coll_id,),
            )
            db._commit(conn)

        cands = plan_view("lesson-1")["candidates"]
        assert all(c["text"] != "hvala" for c in cands), "KP without recognition should be excluded"

    async def test_preview_skips_clozes_only_verb(self, monkeypatch):
        """Clozes-only verbs (e.g. biti) are excluded from creation candidates."""
        import app.api.srs as srs_mod

        def fake_is_func(lemma, surfaces, language_code, surface_upos=None):
            return lemma == "biti"

        def fake_is_clozes_only(lemma, language_code):
            return lemma == "biti"

        monkeypatch.setattr(srs_mod, "is_function_word_for", fake_is_func)
        monkeypatch.setattr(srs_mod, "is_clozes_only_verb", fake_is_clozes_only)

        # Use a lesson where the lemmatizer would produce "biti" as a lemma.
        # We monkeypatch _analyze_lesson_words to return "biti" directly.
        def fake_analyze(lesson, db):
            return srs_mod._LessonWords(
                occurrences={"biti": 1},
                first_sentence={"biti": "Sem doma."},
                surfaces={"biti": {"sem"}},
                first_surface={"biti": "sem"},
                surface_upos={"sem": "AUX"},
                phrase_cards={},
            )

        monkeypatch.setattr(srs_mod, "_analyze_lesson_words", fake_analyze)

        _setup_lesson("Sem doma.")
        cands = plan_view("lesson-1")["candidates"]
        assert all(c["text"] != "biti" for c in cands), "clozes-only verb should be excluded"

    async def test_preview_word_no_recognition_direction(self):
        """Tracked vocab cards with no recognition direction are excluded."""
        db = _setup_lesson("Banka riba")
        _seed_review_due(db, "banka")
        item = db.get_collocation("banka")
        coll_id = db.get_collocation_id_by_guid(item.guid)
        with db._get_conn() as conn:
            conn.execute(
                "DELETE FROM collocation_directions WHERE collocation_id = ? AND direction = 'recognition'",
                (coll_id,),
            )
            db._commit(conn)

        cands = plan_view("lesson-1")["candidates"]
        assert all(c["text"] != "banka" for c in cands), "word without recognition should be excluded"
