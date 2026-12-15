"""Guard tests for the lesson plan behind the Grade page (``srs.py::_build_listen_plan``).

The plan offers the lesson's untracked words for creation and hands Grade the
lesson's cards; Grade classifies each direction itself
(``test_api_grade_page.py`` pins the classes, graded-today and the cloze rule).
What is pinned here is what the plan lets through: which words are suggested,
and which of a lesson's cards are never rows.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from httpx import ASGITransport, AsyncClient

from app.main import app
from app.models.lesson import KeyPhraseInfo, Lesson, Phrase, Section, SectionType
from app.models.srs_item import Direction, SRSState
from app.models.syntactic_unit import SyntacticUnit
from tests._helpers.api_app_state import _clean_app_state  # noqa: F401
from tests._helpers.listen_plan import card_texts, suggested_words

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


class TestLessonPlan:
    """What the plan suggests, and which of the lesson's cards it never hands Grade as a row."""

    async def test_plan_creates_first_for_untracked(self):
        """Untracked lemmas in the lesson appear as kind='create' entries,
        even when there are tracked cards too."""
        db = _setup_lesson("Banka riba novo mesto")
        _seed_review_due(db, "banka")
        _seed_review_due(db, "riba")

        assert {w["text"] for w in await suggested_words("lesson-1")} == {"novo", "mesto"}
        assert sorted(await card_texts("lesson-1")) == ["banka", "riba"]

    async def test_plan_skips_untracked_key_phrases(self):
        """Key phrases not in the DB are silently skipped (creation deferred)."""
        _setup_lesson("Banka riba", key_phrases=[KeyPhraseInfo(phrase="nasvidenje", translation="goodbye")])

        assert "nasvidenje" not in {w["text"] for w in await suggested_words("lesson-1")}, "a save never creates a kp"

    async def test_plan_excludes_cloze_cards(self):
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

        assert "kje" not in await card_texts("lesson-1"), "a function-word cloze is not a row"
        assert "kje" not in {w["text"] for w in await suggested_words("lesson-1")}, "and has a card: no suggestion"

    async def test_plan_excludes_cloze_key_phrases(self):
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

        assert "kje je" not in await card_texts("lesson-1"), "a cloze key phrase is not a row"

    async def test_plan_kp_no_recognition_direction(self):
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

        assert "hvala" not in await card_texts("lesson-1"), "a NEW production card is not a row"

    async def test_plan_skips_clozes_only_verb(self, monkeypatch):
        """Clozes-only verbs (e.g. biti) are excluded from creation candidates."""
        import app.api.srs as srs_mod

        def fake_is_func(lemma, surfaces, language_code, surface_upos=None):
            return lemma == "biti"

        def fake_is_clozes_only(lemma, language_code):
            return lemma == "biti"

        monkeypatch.setattr(srs_mod, "is_function_word_for", fake_is_func)
        monkeypatch.setattr(srs_mod, "is_clozes_only_verb", fake_is_clozes_only)

        # The analysis a lemmatizer producing "biti" for "sem" would give, handed
        # to the plan directly.
        words = srs_mod._LessonWords(
            occurrences={"biti": 1},
            first_sentence={"biti": "Sem doma."},
            surfaces={"biti": {"sem"}},
            first_surface={"biti": "sem"},
            upos={"biti": {"sem": "AUX"}},
            phrase_cards={},
        )
        db = _setup_lesson("Sem doma.")
        store = app.state.content_store
        plan = srs_mod._build_listen_plan(db, store, store.get_readable_content("lesson-1"), "lesson-1", words)
        assert plan.creates == [], "clozes-only verb is never suggested"
        assert plan.word_cards == {}

    async def test_plan_word_no_recognition_direction(self):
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

        assert "banka" not in await card_texts("lesson-1"), "a NEW production card is not a row"
        assert "banka" not in {w["text"] for w in await suggested_words("lesson-1")}, "it has a card"
