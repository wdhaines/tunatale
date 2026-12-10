"""Tests for DbListensMixin (lesson_listens table)."""

from datetime import UTC, datetime

import pytest

from app.srs.database import SRSDatabase
from tests._helpers.localtz import local_timezone


@pytest.fixture
def db():
    d = SRSDatabase(":memory:")
    yield d
    d.close()


class TestRecordListen:
    def test_single_listen(self, db):
        db.record_listen("lesson-1")
        assert db.has_listen("lesson-1")
        assert db.count_listens("lesson-1") == 1

    def test_two_listens_increment_count(self, db):
        db.record_listen("lesson-1")
        db.record_listen("lesson-1")
        assert db.count_listens("lesson-1") == 2

    def test_source_default_listen(self, db):
        db.record_listen("lesson-1")
        with db._get_conn() as conn:
            row = conn.execute("SELECT source FROM lesson_listens WHERE lesson_id = 'lesson-1'").fetchone()
        assert row["source"] == "listen"

    def test_source_import_stored_verbatim(self, db):
        db.record_listen("lesson-1", source="import")
        with db._get_conn() as conn:
            row = conn.execute("SELECT source FROM lesson_listens WHERE lesson_id = 'lesson-1'").fetchone()
        assert row["source"] == "import"

    def test_listened_at_is_isoformat(self, db):
        before = datetime.now(UTC).isoformat()
        db.record_listen("lesson-1")
        after = datetime.now(UTC).isoformat()
        with db._get_conn() as conn:
            row = conn.execute("SELECT listened_at FROM lesson_listens WHERE lesson_id = 'lesson-1'").fetchone()
        assert before <= row["listened_at"] <= after


class TestHasListen:
    def test_false_when_empty(self, db):
        assert not db.has_listen("nonexistent")

    def test_true_after_record(self, db):
        db.record_listen("lesson-1")
        assert db.has_listen("lesson-1")

    def test_false_for_different_lesson(self, db):
        db.record_listen("lesson-1")
        assert not db.has_listen("lesson-2")


class TestCountListens:
    def test_zero_when_empty(self, db):
        assert db.count_listens("lesson-1") == 0

    def test_counts_per_lesson(self, db):
        db.record_listen("a")
        db.record_listen("a")
        db.record_listen("b")
        assert db.count_listens("a") == 2
        assert db.count_listens("b") == 1


class TestGetListenedLessons:
    def test_empty_when_no_listens(self, db):
        assert db.get_listened_lessons() == []

    def test_single_lesson(self, db):
        db.record_listen("lesson-1")
        result = db.get_listened_lessons()
        assert len(result) == 1
        assert result[0]["lesson_id"] == "lesson-1"
        assert result[0]["listen_count"] == 1
        assert "last_listened_at" in result[0]

    def test_aggregation_across_lessons(self, db):
        db.record_listen("a")
        db.record_listen("a")
        db.record_listen("b")
        result = db.get_listened_lessons()
        by_id = {r["lesson_id"]: r for r in result}
        assert by_id["a"]["listen_count"] == 2
        assert by_id["b"]["listen_count"] == 1

    def test_sorted_by_last_listened_at_desc(self, db):
        db.record_listen("old-lesson")
        db.record_listen("new-lesson")
        result = db.get_listened_lessons()
        assert result[0]["lesson_id"] == "new-lesson"
        assert result[1]["lesson_id"] == "old-lesson"


def _utc(day: int, hour: int, minute: int = 0) -> datetime:
    return datetime(2026, 12, day, hour, minute, tzinfo=UTC)


class TestRecordStudy:
    """A study counts once per lesson per learner day (tunatale-u3th, owner 2026-12-10).

    Pinned to UTC+2 (``Etc/GMT-2``): the learner day turns at 04:00 local, 02:00 UTC.
    """

    @pytest.fixture(autouse=True)
    def _zone(self):
        with local_timezone("Etc/GMT-2"):
            yield

    def test_the_first_study_of_a_day_is_recorded(self, db):
        assert db.record_study("lesson-1", at=_utc(10, 8)) is True
        assert db.count_listens("lesson-1") == 1

    def test_a_second_study_the_same_day_is_not(self, db):
        db.record_study("lesson-1", at=_utc(10, 8))
        assert db.record_study("lesson-1", at=_utc(10, 20)) is False
        assert db.count_listens("lesson-1") == 1
        assert db.last_listen_at("lesson-1") == _utc(10, 8).isoformat()

    def test_a_study_the_next_day_is(self, db):
        db.record_study("lesson-1", at=_utc(10, 8))
        assert db.record_study("lesson-1", at=_utc(11, 8)) is True
        assert db.count_listens("lesson-1") == 2

    def test_the_day_turns_at_the_local_rollover(self, db):
        db.record_study("lesson-1", at=_utc(10, 1, 59))  # 03:59 local: still 9 December
        assert db.record_study("lesson-1", at=_utc(10, 2, 1)) is True  # 04:01 local
        assert db.count_listens("lesson-1") == 2

    def test_past_midnight_before_the_rollover_is_the_same_day(self, db):
        db.record_study("lesson-1", at=_utc(9, 21))  # 23:00 local, 9 December
        assert db.record_study("lesson-1", at=_utc(10, 0, 30)) is False  # 02:30 local, still 9 December
        assert db.count_listens("lesson-1") == 1

    def test_each_lesson_counts_its_own_day(self, db):
        db.record_study("lesson-1", at=_utc(10, 8))
        assert db.record_study("lesson-2", at=_utc(10, 9)) is True
        assert db.count_listens("lesson-2") == 1

    def test_an_imported_listen_that_day_counts_as_its_study(self, db):
        db.record_listen("lesson-1", source="import", at=_utc(10, 8))
        assert db.record_study("lesson-1", at=_utc(10, 9)) is False
        assert db.count_listens("lesson-1") == 1

    def test_studied_today_follows_the_learner_day(self, db):
        """tunatale-zkgh: the Grade page says whether today's study is already counted."""
        assert db.studied_today("lesson-1", at=_utc(10, 8)) is False
        db.record_study("lesson-1", at=_utc(10, 1, 59))  # 03:59 local: 9 December
        assert db.studied_today("lesson-1", at=_utc(10, 1, 59)) is True
        assert db.studied_today("lesson-1", at=_utc(10, 2, 1)) is False  # 04:01 local: 10 December
        db.record_study("lesson-1", at=_utc(10, 8))
        assert db.studied_today("lesson-1", at=_utc(10, 21)) is True  # 23:00 local
        assert db.studied_today("lesson-1", at=_utc(11, 0, 30)) is True  # 02:30 local, still 10 December
        assert db.studied_today("lesson-2", at=_utc(10, 21)) is False

    def test_studied_today_defaults_to_now(self, db):
        assert db.studied_today("lesson-1") is False
        db.record_study("lesson-1")
        assert db.studied_today("lesson-1") is True

    def test_defaults_to_now(self, db):
        assert db.record_study("lesson-1") is True
        assert db.record_study("lesson-1") is False
        assert db.count_listens("lesson-1") == 1
