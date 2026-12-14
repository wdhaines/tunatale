"""The pipeline status poll's store cost does not grow with the curriculum (tunatale-xnv9.5).

``GET /api/curricula/{id}/pipeline`` runs ``LessonPipeline.reconcile`` then
``status_for`` every 2-10 s while a lesson, curriculum or plan page is open. Each
used to walk every day with a full ``get_latest_lesson_by_day`` (a whole
``Lesson.from_json``) and a ``list_audio_files_for_lesson`` (every cue blob),
only to learn one lesson id and one "has audio" boolean per day.

These tests pin the cost as a property (store round trips do not depend on the
number of days) and pin what must not change while the walk is replaced: which
lesson is a day's latest, and what has_audio says.
"""

from __future__ import annotations

import pytest

from app.generation.pipeline import LessonPipeline
from app.languages import get_language
from app.llm.activity import ActivityLog
from app.models.curriculum import Curriculum, CurriculumDay
from app.models.lesson import Lesson, Section, SectionType
from app.storage.store import ContentStore


class _NoGenerator:
    async def generate(self, *args, **kwargs):  # pragma: no cover - never called by a poll
        raise AssertionError("a status poll must not generate")


class _NoRenderer:
    async def render(self, *args, **kwargs):  # pragma: no cover - never called by a poll
        raise AssertionError("a status poll must not render")


class _LLM:
    last_429 = None
    last_rate_limits = None
    last_provider = None


def _pipeline(tmp_path, store: ContentStore) -> LessonPipeline:
    return LessonPipeline(
        story_generator=_NoGenerator(),
        renderer=_NoRenderer(),
        audio_dir=tmp_path,
        content_stores={"sl": store},
        languages={"sl": get_language("sl")},
        srs_dbs={},
        llm_client=_LLM(),
        activity_log=ActivityLog(maxlen=10),
    )


def _lesson(title: str) -> Lesson:
    return Lesson(title=title, language_code="sl", sections=[Section(section_type=SectionType.KEY_PHRASES, phrases=[])])


def _curriculum(cid: str, n_days: int) -> Curriculum:
    return Curriculum(
        id=cid,
        topic="t",
        language_code="sl",
        cefr_level="A2",
        days=[
            CurriculumDay(day=d, title=f"D{d}", focus="f", collocations=["c"], learning_objective="lo")
            for d in range(1, n_days + 1)
        ],
    )


def _seed(store: ContentStore, cid: str, n_days: int) -> None:
    """n_days days, each with a lesson that has audio (so a poll enqueues nothing)."""
    store.save_curriculum(cid, _curriculum(cid, n_days))
    for d in range(1, n_days + 1):
        store.save_lesson(f"l{d}", cid, d, _lesson(f"L{d}"))
        store.save_audio_file(f"a{d}", f"l{d}", f"x{d}.opus", cues_json="[]")


def _count_store_round_trips(monkeypatch, store: ContentStore) -> list[int]:
    calls = [0]
    real = store._get_conn

    def counting():
        calls[0] += 1
        return real()

    monkeypatch.setattr(store, "_get_conn", counting)
    return calls


def _poll(pipeline: LessonPipeline, cid: str) -> dict:
    pipeline.reconcile("sl", cid, user_id=None)
    return pipeline.status_for("sl", cid, user_id=None)


@pytest.mark.parametrize("with_job_records", [False, True])
def test_a_poll_costs_the_same_store_round_trips_for_one_day_and_for_twelve(tmp_path, monkeypatch, with_job_records):
    costs = {}
    for n_days in (1, 12):
        store = ContentStore(":memory:")
        _seed(store, "cur", n_days)
        pipeline = _pipeline(tmp_path, store)
        if with_job_records:
            for d in range(1, n_days + 1):
                pipeline._jobs[(None, "sl", "cur", d)] = {
                    "state": "ready",
                    "kind": "generate",
                    "force": False,
                    "lesson_id": f"l{d}",
                    "attempts": 0,
                    "updated_at": 0,
                }
        calls = _count_store_round_trips(monkeypatch, store)
        status = _poll(pipeline, "cur")
        assert [d["has_audio"] for d in status["days"]] == [True] * n_days
        costs[n_days] = calls[0]
    assert costs[12] == costs[1], f"store round trips grow with days: {costs}"


def test_a_days_latest_lesson_is_the_one_get_latest_lesson_by_day_names(tmp_path):
    """created_at, then rowid, decides a day's latest lesson, exactly as
    ``ContentStore.get_latest_lesson_by_day`` orders it. ``get_lesson_days`` orders
    by rowid alone, so a batch read built on it names the wrong lesson whenever an
    older created_at sits on a newer rowid."""
    store = ContentStore(":memory:")
    store.save_curriculum("cur", _curriculum("cur", 1))
    store.save_lesson("newer", "cur", 1, _lesson("Newer"))
    store.save_lesson("older-but-later-rowid", "cur", 1, _lesson("Older"))
    with store._get_conn() as conn:
        conn.execute("UPDATE lessons SET created_at = '2020-01-01 00:00:00' WHERE id = 'older-but-later-rowid'")
        conn.execute("UPDATE lessons SET created_at = '2030-01-01 00:00:00' WHERE id = 'newer'")
        conn.commit()
    store.save_audio_file("a", "newer", "x.opus", cues_json="[]")
    assert store.get_latest_lesson_by_day("cur", 1)[0] == "newer"  # control: the ordering this pins

    status = _poll(_pipeline(tmp_path, store), "cur")

    assert status["days"][0]["lesson_id"] == "newer"
    assert status["days"][0]["has_audio"] is True


def test_has_audio_is_per_lesson_not_per_day(tmp_path):
    """Audio on day 1's lesson says nothing about day 2's; a day with a lesson and
    no audio is enqueued for a render and reported has_audio False."""
    store = ContentStore(":memory:")
    store.save_curriculum("cur", _curriculum("cur", 2))
    store.save_lesson("l1", "cur", 1, _lesson("L1"))
    store.save_lesson("l2", "cur", 2, _lesson("L2"))
    store.save_audio_file("a1", "l1", "x1.opus", cues_json="[]")
    pipeline = _pipeline(tmp_path, store)

    pipeline.reconcile("sl", "cur", user_id=None)

    assert (None, "sl", "cur", 1) not in pipeline._jobs
    assert pipeline._jobs[(None, "sl", "cur", 2)]["kind"] == "render"
    pipeline._jobs.clear()
    days = pipeline.status_for("sl", "cur", user_id=None)["days"]
    assert [(d["lesson_id"], d["has_audio"]) for d in days] == [("l1", True), ("l2", False)]
