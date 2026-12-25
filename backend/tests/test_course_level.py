"""The CEFR level follows the learner's place in the course, unless they set one (tunatale-ny9k).

Owner 2026-12-17: a lesson prompt takes its OWN day's course lesson, a review session the
furthest one studied, a Settings override per language wins everywhere until cleared, and a
plan whose days name no course lesson keeps its stored level.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from httpx import ASGITransport, AsyncClient

from app.common.guid import compute_guid
from app.generation.course_level import (
    EffectiveLevel,
    day_level,
    learner_level,
    plan_level,
    set_level_override,
)
from app.generation.planner import CurriculumPlanner
from app.generation.story import StoryGenerator
from app.languages import get_course_steps, get_language
from app.main import app
from app.models.curriculum import Curriculum, CurriculumDay
from app.models.lesson import Lesson
from app.models.srs_item import Direction, DirectionState, SRSState
from app.models.syntactic_unit import SyntacticUnit
from app.srs.database import SRSDatabase
from app.storage.store import ContentStore
from tests._helpers.api_app_state import _clean_app_state  # noqa: F401


def _day(n: int, group: str = "") -> CurriculumDay:
    return CurriculumDay(day=n, title=f"D{n}", focus="f", collocations=["balay"], learning_objective="o", group=group)


def _plan(cid: str, *groups: str, level: str = "B2", code: str = "ceb") -> Curriculum:
    days = [_day(n, g) for n, g in enumerate(groups, start=1)]
    return Curriculum(id=cid, topic=cid, language_code=code, cefr_level=level, days=days)


@pytest.fixture
def db():
    db = SRSDatabase(":memory:")
    yield db
    db.close()


@pytest.fixture
def store():
    store = ContentStore(":memory:")
    yield store
    store.close()


def _save(store: ContentStore, plan: Curriculum) -> Curriculum:
    store.save_curriculum(plan.id, plan)
    return plan


def _study(store: ContentStore, db: SRSDatabase, plan: Curriculum, day: int) -> None:
    lesson_id = f"{plan.id}-{day}"
    store.save_lesson(lesson_id, plan.id, day, Lesson(title="L", language_code=plan.language_code, sections=[]))
    db.record_listen(lesson_id)


class TestTheTable:
    @pytest.mark.parametrize(
        ("group", "level"), [("wolff-1", "A1"), ("wolff-5", "A1"), ("wolff-6", "A2"), ("wolff-9", "A2"),
                             ("wolff-10", "B1"), ("wolff-15", "B1")]
    )  # fmt: skip
    def test_a_wolff_lesson_has_its_level(self, group, level):
        step = get_course_steps("ceb")[group]
        assert (step.level, step.label) == (level, f"Wolff {group.removeprefix('wolff-')}")

    def test_part_two_is_not_guessed(self):
        """No source numbers its lessons, so a Part Two group has no level until it is added."""
        assert list(get_course_steps("ceb")) == [f"wolff-{n}" for n in range(1, 16)]

    @pytest.mark.parametrize("code", ["no", "sl", "tl", "xx"])
    def test_a_language_with_no_course_has_none(self, code):
        assert get_course_steps(code) == {}


class TestALessonPrompt:
    @pytest.mark.parametrize(("group", "level"), [("wolff-5", "A1"), ("wolff-6", "A2"), ("wolff-10", "B1")])
    def test_it_takes_its_own_days_lesson(self, store, db, group, level):
        plan = _save(store, _plan("w", "wolff-1", group))
        _study(store, db, plan, 1)
        assert day_level(plan, plan.days[1], store=store, srs_db=db).level == level

    def test_a_day_in_no_lesson_takes_the_learners_place_in_that_plan(self, store, db):
        """A planner-added day of a course plan has no group; the stored level would be the course's start."""
        plan = _save(store, _plan("w", "wolff-5", "wolff-6", ""))
        _study(store, db, plan, 2)
        assert day_level(plan, plan.days[2], store=store, srs_db=db) == EffectiveLevel("A2", "course", "Wolff 6")

    @pytest.mark.parametrize("code", ["ceb", "no"])
    def test_a_plan_with_no_map_keeps_its_stored_level(self, store, db, code):
        other = _save(store, _plan("w", "wolff-6"))
        _study(store, db, other, 1)
        plan = _save(store, _plan("funeral", "", "", level="B2", code=code))
        assert day_level(plan, plan.days[0], store=store, srs_db=db) == EffectiveLevel("B2", "plan", "")
        assert plan_level(plan, store=store, srs_db=db) == EffectiveLevel("B2", "plan", "")

    def test_no_srs_database_still_answers(self, store):
        plan = _plan("w", "wolff-6", "")
        assert day_level(plan, plan.days[0], store=store, srs_db=None).level == "A2"
        assert plan_level(plan, store=store, srs_db=None).level == "A2"


class TestThePlan:
    def test_it_shows_the_furthest_lesson_studied_whatever_the_order(self, store, db):
        plan = _save(store, _plan("w", "wolff-10", "wolff-6", "wolff-1"))
        _study(store, db, plan, 2)
        _study(store, db, plan, 3)
        assert plan_level(plan, store=store, srs_db=db) == EffectiveLevel("A2", "course", "Wolff 6")

    def test_before_anything_is_studied_it_is_the_plans_first_lesson(self, store, db):
        plan = _save(store, _plan("w", "wolff-10", "wolff-6"))
        assert plan_level(plan, store=store, srs_db=db) == EffectiveLevel("A2", "course", "Wolff 6")


class TestTheLearner:
    def test_the_furthest_lesson_studied_wins_over_the_newest_plan(self, store, db):
        course = _save(store, _plan("w", "wolff-5", "wolff-6", "wolff-10", level="A1"))
        _study(store, db, course, 1)
        _study(store, db, course, 2)
        _save(store, _plan("funeral", "", level="B2"))
        assert learner_level("ceb", store=store, srs_db=db) == EffectiveLevel("A2", "course", "Wolff 6")

    def test_with_no_course_studied_it_is_the_newest_plans_as_before(self, store, db):
        _save(store, _plan("old", "", level="A1"))
        _save(store, _plan("new", "", level="B2"))
        assert learner_level("ceb", store=store, srs_db=db) == EffectiveLevel("B2", "plan", "")

    def test_a_course_not_started_is_read_as_its_plan_shows_it(self, store, db):
        _save(store, _plan("w", "wolff-1", level="B2"))
        assert learner_level("ceb", store=store, srs_db=db) == EffectiveLevel("A1", "course", "Wolff 1")

    def test_with_no_plan_at_all_it_is_a2_and_no_plans(self, store, db):
        """Settings printed "latest plan" for a learner who has none (tunatale-3qfx)."""
        assert learner_level("ceb", store=store, srs_db=db) == EffectiveLevel("A2", "default", "")

    def test_a_studied_lesson_whose_plan_is_gone_is_passed_over(self, store, db):
        db.record_listen("deleted")
        assert learner_level("ceb", store=store, srs_db=db).level == "A2"


class TestTheOverride:
    def test_it_wins_everywhere_and_clearing_it_returns_to_auto(self, store, db):
        plan = _save(store, _plan("w", "wolff-1", "wolff-6"))
        _study(store, db, plan, 1)

        def levels():
            return [
                day_level(plan, plan.days[1], store=store, srs_db=db),
                plan_level(plan, store=store, srs_db=db),
                learner_level("ceb", store=store, srs_db=db),
            ]

        auto = levels()
        assert [each.level for each in auto] == ["A2", "A1", "A1"]
        set_level_override(db, "B1")
        assert levels() == [EffectiveLevel("B1", "override", "")] * 3
        set_level_override(db, None)
        assert levels() == auto

    def test_it_wins_over_a_plan_with_no_map(self, store, db):
        plan = _save(store, _plan("funeral", "", level="A2"))
        set_level_override(db, "B1")
        assert day_level(plan, plan.days[0], store=store, srs_db=db).level == "B1"


# ── every place that reads the level ─────────────────────────────────────────


@pytest.fixture
def running(store, db):
    app.state.srs_db = db
    app.state.content_store = store
    app.state.language = get_language("ceb")
    return store


async def _call(method: str, path: str, **kw):
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        return await client.request(method, path, headers={"X-TT-Language": "ceb"}, **kw)


class TestTheRoutes:
    async def test_the_setting_is_read_set_and_cleared(self, running, db):
        plan = _save(running, _plan("w", "wolff-6"))
        _study(running, db, plan, 1)
        auto = {"level": "A2", "source": "course", "label": "Wolff 6"}

        assert (await _call("GET", "/api/cefr-level")).json() == auto
        put = await _call("PUT", "/api/cefr-level", json={"override": "B1"})
        assert put.json() == {"level": "B1", "source": "override", "label": ""}
        assert (await _call("GET", "/api/cefr-level")).json() == put.json()
        assert (await _call("PUT", "/api/cefr-level", json={"override": None})).json() == auto

    @pytest.mark.parametrize("body", [{"override": "C9"}, {"override": ""}, {}])
    async def test_a_level_that_is_not_one_is_refused(self, running, db, body):
        assert (await _call("PUT", "/api/cefr-level", json=body)).status_code == 422
        assert db.get_anki_state_cache("cefr_level_override") is None

    async def test_the_plan_page_gets_the_level_and_its_source(self, running, db):
        _save(running, _plan("w", "wolff-6", level="A1"))
        body = (await _call("GET", "/api/curriculum/w")).json()
        assert body["effective_level"] == {"level": "A2", "source": "course", "label": "Wolff 6"}
        assert body["cefr_level"] == "A1"

    async def test_the_story_prompt(self, running, db):
        _save(running, _plan("w", "wolff-1", "wolff-6", level="B2"))

        async def prompt(day):
            resp = await _call("GET", f"/api/story/prompt?curriculum_id=w&day={day}")
            return resp.json()["user_prompt"]

        assert "**CEFR Level:** A1" in await prompt(1)
        assert "**CEFR Level:** A2" in await prompt(2)
        set_level_override(db, "B1")
        assert "**CEFR Level:** B1" in await prompt(2)

    async def test_the_planner_prompt(self, running, db, monkeypatch):
        plan = _save(running, _plan("w", "wolff-1", "wolff-6", level="B2"))
        _study(running, db, plan, 2)
        monkeypatch.setattr(app.state, "curriculum_planner", None, raising=False)
        resp = await _call("POST", "/api/curriculum/w/plan/turn/prompt", json={"message": "more"})
        assert "CEFR Level: A2" in resp.json()["user_prompt"]

    async def test_a_review_session_takes_the_furthest_lesson_not_the_newest_plan(self, running, db):
        course = _save(running, _plan("w", "wolff-6", level="A1"))
        _study(running, db, course, 1)
        _save(running, _plan("funeral", "", level="B2"))
        running.save_review_session(
            "s1",
            "ceb",
            session_date="2026-12-01",
            lesson=Lesson(title="S", language_code="ceb", sections=[]),
            review_requested=["balay"],
            review_used=[],
        )
        resp = await _call("GET", "/api/review-sessions/s1/prompt")
        assert "**CEFR Level:** A2" in resp.json()["user_prompt"]
        set_level_override(db, "B1")  # A2 is the fallback too, so the setting tells a real read from none
        resp = await _call("GET", "/api/review-sessions/s1/prompt")
        assert "**CEFR Level:** B1" in resp.json()["user_prompt"]


class _ModelCall:
    """An LLM client that keeps what it was sent and answers with prose, which no caller can use."""

    def __init__(self):
        self.sent: list[str] = []

    async def complete(self, prompt, *, system_prompt="", **_):
        self.sent.append(f"{system_prompt}\n{prompt}")
        return "Let me think about that."


class TestTheOverrideReachesTheModelCall:
    """The prompt each route really sends, or hands over to copy, with a Settings override on (tunatale-3qfx).

    The review of #650 put each of these sites back to its old level and no test noticed.
    Each plan's stored level and its course's level differ from the override, so either shows.
    """

    @pytest.fixture
    def model(self, running, db):
        model = _ModelCall()
        app.state.curriculum_planner = CurriculumPlanner(model)
        app.state.story_generator = StoryGenerator(model)
        plan = _save(running, _plan("w", "wolff-1", "wolff-6", level="B2"))
        _study(running, db, plan, 2)
        db.add_collocation(
            SyntacticUnit(text="balay", translation="house", word_count=1, difficulty=1, source="test"),
            language_code="ceb",
        )
        due = datetime.now(UTC) - timedelta(days=20)
        db.update_direction(
            compute_guid("balay", "ceb", ""),
            Direction.RECOGNITION,
            DirectionState(
                direction=Direction.RECOGNITION,
                state=SRSState.REVIEW,
                due_at=due,
                stability=2.0,
                last_review=due - timedelta(hours=3),
                reps=4,
            ),
        )
        set_level_override(db, "B1")
        return model

    async def test_a_planner_turn(self, model):
        resp = await _call("POST", "/api/curriculum/w/plan/turn", json={"message": "more"})
        assert resp.status_code == 200
        assert "CEFR Level: B1" in model.sent[0]

    async def test_the_planner_passes_on_the_level_it_is_given(self, model, running):
        await CurriculumPlanner(model).turn(
            curriculum=running.get_curriculum("w"),
            user_message="more",
            batch_size=1,
            learner_snapshot="",
            language=get_language("ceb"),
            cefr_level="A1",
        )
        assert "CEFR Level: A1" in model.sent[0]

    async def test_a_story_generated_now(self, model):
        resp = await _call("POST", "/api/story/generate", json={"curriculum_id": "w", "day": 2, "strategy": "WIDER"})
        assert resp.status_code == 502  # prose is no story; the call was made
        assert "**CEFR Level:** B1" in model.sent[0]

    async def test_a_review_session_generated_now(self, model):
        assert (await _call("POST", "/api/review-sessions", json={})).status_code == 502
        assert "**CEFR Level:** B1" in model.sent[0]

    async def test_the_prompt_for_a_review_session_not_made_yet(self, model):
        resp = await _call("GET", "/api/review-sessions/prompt")
        assert "**CEFR Level:** B1" in resp.json()["user_prompt"]
        assert model.sent == []


@pytest.mark.parametrize(("override", "level"), [(None, "A2"), ("B1", "B1")])
async def test_the_pipeline_writes_a_day_at_its_own_level_or_the_settings(store, db, tmp_path, override, level):
    from app.generation.pipeline import LessonPipeline
    from app.llm.activity import ActivityLog
    from tests.test_pipeline import FakeLLMClient, FakeRenderer, FakeStoryGenerator

    _save(store, _plan("w", "wolff-1", "wolff-6", level="B2"))
    set_level_override(db, override)
    generator = FakeStoryGenerator()
    pipeline = LessonPipeline(
        story_generator=generator,
        renderer=FakeRenderer(),
        llm_client=FakeLLMClient(),
        content_stores={"ceb": store},
        srs_dbs={"ceb": db},
        languages={"ceb": get_language("ceb")},
        audio_dir=tmp_path,
        activity_log=ActivityLog(),
    )
    record = {"state": "queued", "strategy": "WIDER", "attempts": 0, "force": False}
    await pipeline._generate(record, store, db, (None, "ceb", "w", 2))
    assert generator.calls[0]["cefr_level"] == level
