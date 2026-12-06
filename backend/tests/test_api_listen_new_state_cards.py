"""NEW-state cards in a lesson's plan — 2026-08 brief, and the Grade page since tunatale-5i1p.16.

A carded-but-never-introduced lemma is not a suggestion (it has a card) and not
a Grade row (the page grades, it does not introduce): it is counted in
``waiting_new``. It still holds its place in the day's ONE introduction budget,
ranked with the creations on corpus frequency, with cards created earlier today
free (they already hold a slot via ``count_new_created_today``).
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from httpx import ASGITransport, AsyncClient

from app.main import app
from app.models.lesson import Lesson, Phrase, Section, SectionType
from app.models.srs_item import Direction, SRSState
from app.models.syntactic_unit import SyntacticUnit
from tests._helpers.api_app_state import _clean_app_state  # noqa: F401
from tests._helpers.listen_plan import grade_plan, suggested_words


def _setup_lesson(phrase_text: str, key_phrases=None):
    from app.srs.database import SRSDatabase
    from app.storage.store import ContentStore

    lesson = Lesson(
        title="Day 1",
        language_code="sl",
        sections=[
            Section(
                section_type=SectionType.NATURAL_SPEED,
                phrases=[
                    Phrase(text=phrase_text, voice_id="female-1", language_code="sl", role="female-1"),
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


def _seed_new_state(db, text: str, *, created_days_ago: int = 0) -> None:
    """A tracked vocab card whose recognition direction is still NEW.

    ``add_collocation`` already leaves recognition in NEW, so the only work
    here is optionally backdating ``collocations.created_at`` out of today's
    Anki-day window — a card created today is FREE against the shared
    introduction budget, so "charged" fixtures must be backdated.
    """
    unit = SyntacticUnit(text=text, translation=f"t-{text}", word_count=1, difficulty=1, source="test")
    db.add_collocation(unit, language_code="sl")
    if created_days_ago:
        stamp = (datetime.now(UTC) - timedelta(days=created_days_ago)).strftime("%Y-%m-%d %H:%M:%S")
        guid = db.get_collocation(text).guid
        with db._get_conn() as conn:
            conn.execute("UPDATE collocations SET created_at = ? WHERE guid = ?", (stamp, guid))


def _set_new_cap(db, cap: int) -> None:
    db.set_anki_state_cache("daily_new_cap", str(cap))


def test_review_ahead_kind_is_none_for_new_state():
    """An introduction is not a review-ahead, so kind stays None."""
    from app.api.srs import _review_ahead_kind
    from app.models.srs_item import DirectionState

    rec = DirectionState(direction=Direction.RECOGNITION, due_at=datetime.now(UTC), state=SRSState.NEW, reps=0)
    assert _review_ahead_kind(rec) is None


# `TestBudgetAllocator` lived here and unit-tested `_allocate_new_state_budget`
# (free-rows-first, charged rows overflow to the tail, remainder returned for
# creation). F-2 replaced that helper with `_allocate_intro_pool`, which ranks
# NEW-state rows and creation candidates in ONE pool and so has no "remainder"
# to return. Every behaviour those four tests pinned is re-pinned against the
# new helper in `test_api_listen_one_ranking_pool.py::TestAllocateIntroPool` —
# including the two rules that survived the merge unchanged ("created today is
# free" and key phrases never being frequency-ranked). Deleted rather than
# ported so there is one allocator oracle, not two that can disagree.


class TestCreatedInWindow:
    """`_created_in_window` — the 4 AM-rollover "created today" test."""

    def _window(self):
        from app.api.srs import _listen_day_window

        start, end, _ = _listen_day_window()
        return start, end

    def test_now_is_inside_the_window(self):
        from app.api.srs import _created_in_window

        start, end = self._window()
        assert _created_in_window(datetime.now(UTC).strftime("%Y-%m-%d %H:%M:%S"), start, end) is True

    def test_old_stamp_is_outside_the_window(self):
        from app.api.srs import _created_in_window

        start, end = self._window()
        stamp = (datetime.now(UTC) - timedelta(days=3)).strftime("%Y-%m-%d %H:%M:%S")
        assert _created_in_window(stamp, start, end) is False

    def test_missing_stamp_is_not_today(self):
        from app.api.srs import _created_in_window

        start, end = self._window()
        assert _created_in_window(None, start, end) is False

    def test_unparseable_stamp_is_not_today(self):
        """A legacy/garbage created_at must not 500 the Grade plan."""
        from app.api.srs import _created_in_window

        start, end = self._window()
        assert _created_in_window("not-a-timestamp", start, end) is False


def _all_texts(db):
    with db._get_conn() as conn:
        return conn.execute("SELECT text FROM collocations").fetchall()


class TestCreatedInWindowTimezoneAware:
    def test_timezone_aware_stamp_is_respected(self):
        """created_at is normally naive UTC, but an offset-carrying value must
        be compared in UTC rather than reinterpreted as naive."""
        from app.api.srs import _created_in_window, _listen_day_window

        start, end, _ = _listen_day_window()
        assert _created_in_window(datetime.now(UTC).isoformat(), start, end) is True
        assert _created_in_window((datetime.now(UTC) - timedelta(days=3)).isoformat(), start, end) is False


class TestANewStateCardIsWaitingNotSuggested:
    async def test_it_is_counted_as_waiting_and_never_suggested(self):
        db = _setup_lesson("Banka riba")
        _set_new_cap(db, 5)
        _seed_new_state(db, "banka", created_days_ago=3)

        plan = await grade_plan("lesson-1")
        assert [w["key"] for w in plan["suggestions"]["words"]] == ["riba"], "banka has a card: no suggestion"
        assert plan["cards"] == [], "a NEW card is not a Grade row"
        assert plan["waiting_new"] == len(db.get_collocation("banka").directions)


class TestNoNewStateRegression:
    async def test_lesson_without_new_state_cards_is_unchanged(self):
        """Guard: the pre-existing learning/due/create flow still behaves."""
        from app.srs.anki_mirror.rollover import anki_today, due_at_rollover_utc

        db = _setup_lesson("Banka riba novo")
        _set_new_cap(db, 5)

        unit = SyntacticUnit(text="banka", translation="bank", word_count=1, difficulty=1, source="test")
        db.add_collocation(unit, language_code="sl")
        banka = db.get_collocation("banka")
        banka.directions[Direction.RECOGNITION].state = SRSState.LEARNING
        banka.directions[Direction.RECOGNITION].reps = 1
        # A ripe step: an instant, not add_collocation's day-level default, which is
        # not yet ripe at the 04:00 rollover hour (backend-hostile-hour, PR #513).
        banka.directions[Direction.RECOGNITION].due_at = datetime.now(UTC) - timedelta(minutes=1)
        db.update_collocation(banka)

        unit2 = SyntacticUnit(text="riba", translation="fish", word_count=1, difficulty=1, source="test")
        db.add_collocation(unit2, language_code="sl")
        riba = db.get_collocation("riba")
        rec = riba.directions[Direction.RECOGNITION]
        rec.state = SRSState.REVIEW
        rec.reps = 5
        rec.last_review = datetime.now(UTC) - timedelta(days=5)
        rec.due_at = due_at_rollover_utc(anki_today() - timedelta(days=1))
        db.update_collocation(riba)

        plan = await grade_plan("lesson-1")
        by_text = {r["text"]: r["grade_class"] for r in plan["cards"] if r["direction"] == "recognition"}
        assert by_text == {"banka": "learning", "riba": "due"}
        assert [w["key"] for w in plan["suggestions"]["words"]] == ["novo"]
        assert plan["waiting_new"] == 2, "only the two production directions are NEW"


class TestSharedIntroductionBudget:
    async def test_a_commoner_creation_candidate_now_outranks_a_new_state_row(self):
        """⚠️ This test asserted the OPPOSITE until F-2 (2026-08-04).

        It used to be `test_new_state_takes_precedence_over_creation`, pinning
        "cards already in the deck get finished before more are added". The user
        retired that rule: NEW-state rows and creation candidates now compete in
        ONE pool ranked by corpus frequency, so a commoner untracked lemma takes
        the slot from a rarer carded-but-never-introduced one.

        The fixture had to change with it. The old one was "Banka riba", where
        banka (zipf 4.39) is commoner than riba (4.14) — under one pool banka
        wins on frequency, so the old assertions would still have passed while
        testing nothing. `delo` (5.85) beats `banka` and makes the inversion
        real.

        Full coverage of the one-pool semantics is in
        `test_api_listen_one_ranking_pool.py`; this stays here so a reader of
        the shared-budget file is not left with a retired rule.
        """
        db = _setup_lesson("Banka delo")
        _set_new_cap(db, 1)
        _seed_new_state(db, "banka", created_days_ago=3)  # carded, NEW, zipf 4.39
        # "delo" is untracked → a creation candidate, zipf 5.85, and it wins.

        assert await suggested_words("lesson-1") == [
            {"key": "delo", "text": "delo", "gloss": "", "will_create": True}
        ], "the commoner creation takes the slot from the rarer NEW-state card"

        before = {r[0] for r in _all_texts(db)}
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            resp = await client.post("/api/srs/content/lesson-1/grade", json={})
        assert resp.status_code == 200
        assert {r[0] for r in _all_texts(db)} - before == {"delo"}, "the create landed, and only it"
