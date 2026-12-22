"""The reader calls a learning word due when its step is, not by the UTC date of the step (tunatale-v7c4.6).

A review card's ``due_at`` names a day. An intraday learning step's is an instant, and after
19:00 in New York its UTC date is already tomorrow. The reader compared dates for both, so a
word graded at 20:00 and due at 20:10 said "Not Due · in 1d", and was still not due at 20:15.
The rule is the queue's own (``queue_engine._learning_ripe``), read at the present moment as
the Grade page reads it.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

import pytest
from httpx import ASGITransport, AsyncClient

from app.main import app
from app.models.srs_item import Direction, SRSState
from app.srs.lemmatizer import LowercaseLemmatizer
from app.srs.transcript import WordToken, extract_transcript
from app.storage.store import ContentStore
from tests._helpers.api_app_state import _clean_app_state  # noqa: F401
from tests.test_day_level_dues import _rep, _seed
from tests.test_transcript import _make_lesson

_TODAY = date(2026, 6, 1)
#: 20:00 and 20:10 on June 1 in New York; both are June 2 in UTC.
_GRADED = datetime(2026, 6, 2, 0, 0, tzinfo=UTC)
_STEP_DUE = _GRADED + timedelta(minutes=10)


def _word(db, now: datetime, text: str = "hus") -> WordToken:
    lesson = _make_lesson([("female-1", text)], lang="no")
    return extract_transcript(lesson, db, LowercaseLemmatizer(), _TODAY, now).dialogue_lines[0].words[0]


def _step(db, state: SRSState = SRSState.LEARNING, text: str = "hus") -> int:
    return _seed(db, text, due_at=_STEP_DUE, answers=[(_GRADED, -600, 0)], state=state)


@pytest.mark.parametrize("state", [SRSState.LEARNING, SRSState.RELEARNING])
class TestAnEveningStep:
    def test_before_its_time_it_is_not_due_and_names_no_day(self, srs_db, state):
        _step(srs_db, state)
        word = _word(srs_db, _GRADED)
        assert (word.is_due, word.recognition_is_due, word.due_in_days) == (False, False, None)

    def test_once_its_time_has_come_it_is_due(self, srs_db, state):
        _step(srs_db, state)
        word = _word(srs_db, _STEP_DUE + timedelta(minutes=5))
        assert (word.is_due, word.recognition_is_due, word.due_in_days) == (True, True, None)

    def test_it_is_never_less_than_zero_days_overdue(self, srs_db, state):
        """Its UTC date is tomorrow, so the days since it are -1."""
        _step(srs_db, state)
        with srs_db._get_conn() as conn:
            conn.execute("UPDATE collocation_directions SET stability = 5.0")
            srs_db._commit(conn)
        assert _word(srs_db, _STEP_DUE + timedelta(minutes=5)).overdue_ratio == 0.0


def test_a_daytime_step_waits_for_its_time_too(srs_db):
    due = datetime(2026, 6, 1, 14, 10, tzinfo=UTC)
    _seed(srs_db, "hus", due_at=due, answers=[(due - timedelta(minutes=10), -600, 0)])
    assert _word(srs_db, due - timedelta(minutes=5)).is_due is False
    assert _word(srs_db, due).is_due is True


def test_a_phrase_follows_the_same_rule(srs_db):
    _step(srs_db, text="hus og hjem")
    with srs_db._get_conn() as conn:
        conn.execute("UPDATE collocations SET word_count = 3")
        srs_db._commit(conn)
    assert _word(srs_db, _GRADED, "hus og hjem").collocation_is_due is False
    assert _word(srs_db, _STEP_DUE, "hus og hjem").collocation_is_due is True


def test_a_production_step_blurs_only_when_it_is_due(srs_db):
    cid = _seed(srs_db, "hus", due_at=_rep(date(2026, 7, 1)), answers=[], state=SRSState.REVIEW)
    guid = srs_db.get_collocation_by_id(cid)[1].guid
    production = srs_db.get_collocation_by_id(cid)[1].directions[Direction.PRODUCTION]
    production.state, production.due_at = SRSState.LEARNING, _STEP_DUE
    srs_db.update_direction(guid, Direction.PRODUCTION, production)
    assert _word(srs_db, _GRADED).production_due is False
    assert _word(srs_db, _STEP_DUE).production_due is True


@pytest.mark.parametrize(("day", "due", "in_days"), [(1, True, None), (2, False, 1), (3, False, 2)])
def test_a_step_of_a_day_or_more_is_read_by_its_date(srs_db, day, due, in_days):
    """Anki's queue 3: due the whole Anki day, so its day count is true and stays."""
    at = _rep(date(2026, 6, day))
    _seed(srs_db, "hus", due_at=at, answers=[(at - timedelta(days=1), 1, 0)])
    # An hour before June 1's representative 04:00 UTC: read as an instant, it would not be due yet.
    word = _word(srs_db, datetime(2026, 6, 1, 3, 0, tzinfo=UTC))
    assert (word.is_due, word.due_in_days) == (due, in_days)


def test_a_review_card_due_tomorrow_still_says_one_day(srs_db):
    """The control: a review's due is a day, whatever the hour."""
    _seed(srs_db, "hus", due_at=_rep(date(2026, 6, 2)), answers=[], state=SRSState.REVIEW)
    word = _word(srs_db, _GRADED)
    assert (word.is_due, word.due_in_days) == (False, 1)


async def test_the_page_reads_the_clock(srs_db):
    now = datetime.now(UTC)
    for text, due in (("hus", now + timedelta(minutes=9)), ("katt", now - timedelta(minutes=1))):
        _seed(srs_db, text, due_at=due, answers=[(due - timedelta(minutes=10), -600, 0)])
    store = ContentStore(":memory:")
    store.save_lesson("lesson-1", "c-1", 1, _make_lesson([("female-1", "hus katt")], lang="no"))
    app.state.srs_db, app.state.content_store = srs_db, store
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        data = (await client.get("/api/srs/content/lesson-1/transcript")).json()
    hus, katt = data["dialogue_lines"][0]["words"]
    assert (hus["is_due"], hus["due_in_days"]) == (False, None)
    assert katt["is_due"] is True
