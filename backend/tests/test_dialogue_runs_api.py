"""The dialogues of a course and how well the learner knows each (tunatale-h0q3.119).

``GET /api/curriculum/{id}/dialogues`` feeds the course page's "Listen to the
dialogues" card and the rounds the player follows; ``PUT .../dialogues/{day}``
stores the learner's answer. Design: design-dialogue-runs-2026-12-21.md § 2 and § 5.
"""

from __future__ import annotations

import json
import sqlite3

import pytest
from httpx import ASGITransport, AsyncClient

from app.main import app
from app.models.curriculum import Curriculum, CurriculumDay
from app.models.lesson import Lesson, Phrase, Section, SectionType
from app.srs.database import SRSDatabase
from app.storage.store import ContentStore

KP, NATURAL, SLOW, ENGLISH = (
    SectionType.KEY_PHRASES,
    SectionType.NATURAL_SPEED,
    SectionType.SLOW_SPEED,
    SectionType.TRANSLATED,
)
DRILL, ROLE = SectionType.AFFIX_DRILL, SectionType.TAKE_ROLE


def _lesson(title: str, sections: list[SectionType]) -> Lesson:
    phrase = Phrase(text="Hei.", voice_id="v", language_code="no")
    return Lesson(
        title=title, language_code="no", sections=[Section(section_type=s, phrases=[phrase]) for s in sections]
    )


def _day(day: int, order: int | None = None) -> CurriculumDay:
    return CurriculumDay(day=day, title=f"t{day}", focus="f", collocations=["hei"], learning_objective="o", order=order)


@pytest.fixture
def db():
    d = SRSDatabase(":memory:")
    yield d
    d.close()


@pytest.fixture
def store():
    s = ContentStore(":memory:")
    days = [_day(1, 1), _day(2, 2), _day(3, 4), _day(4, 3)]
    s.save_curriculum("c", Curriculum(id="c", topic="t", language_code="no", cefr_level="A1", days=days))
    yield s
    s.close()


def _save(store: ContentStore, lesson_id: str, day: int, ends: dict[SectionType, int | None], *, audio=True) -> None:
    """A lesson with one section per key of *ends*, each recorded up to that many ms (None: no cues)."""
    store.save_lesson(lesson_id, "c", day, _lesson(f"Title {lesson_id}", list(ends)))
    if not audio:
        return
    store.save_audio_file(f"{lesson_id}-full", lesson_id, None, cues_json="[]")
    for i, (kind, end) in enumerate(ends.items()):
        cues = None if end is None else json.dumps([{"end_ms": 10}, {"end_ms": end}])
        store.save_audio_file(
            f"{lesson_id}-{i}",
            lesson_id,
            f"{lesson_id}-{i}.opus",
            section_index=i,
            section_type=kind.value,
            cues_json=cues,
        )


DIALOGUE = {KP: 9000, NATURAL: 61000, SLOW: 90500, ENGLISH: 120000}


@pytest.fixture
async def client(db, store):
    app.state.srs_db = db
    app.state.content_store = store
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        yield c


async def _get(client) -> list[dict]:
    response = await client.get("/api/curriculum/c/dialogues")
    assert response.status_code == 200
    return response.json()


async def _put(client, day: int, familiarity: str):
    return await client.put(f"/api/curriculum/c/dialogues/{day}", json={"familiarity": familiarity})


@pytest.mark.asyncio
class TestDialogues:
    async def test_the_playable_dialogues_in_course_order(self, client, store, db):
        _save(store, "a", 1, DIALOGUE)
        _save(store, "drill", 2, {DRILL: 5000})
        _save(store, "late", 3, {NATURAL: 30000})
        _save(store, "early", 4, {**DIALOGUE, DRILL: 5000, ROLE: 5000})
        db.record_listen("a")

        assert await _get(client) == [
            {
                "day": 1,
                "lesson_id": "a",
                "title": "Title a",
                "learned": True,
                "familiarity": "learning",
                "seconds": {"natural": 61.0, "enunciated": 90.5, "english": 120.0},
            },
            {
                "day": 4,
                "lesson_id": "early",
                "title": "Title early",
                "learned": False,
                "familiarity": "learning",
                "seconds": {"natural": 61.0, "enunciated": 90.5, "english": 120.0},
            },
            {
                "day": 3,
                "lesson_id": "late",
                "title": "Title late",
                "learned": False,
                "familiarity": "learning",
                "seconds": {"natural": 30.0, "enunciated": None, "english": None},
            },
        ]

    @pytest.mark.parametrize(
        "ends",
        [
            {ROLE: 5000},  # a Take a Role lesson
            {KP: 5000, ROLE: 5000},  # reads as "dialogue" in the outline, but none of its three passes
            {KP: 5000},
            {DRILL: 5000},
        ],
    )
    async def test_a_lesson_without_a_dialogue_pass_is_not_one(self, client, store, ends):
        _save(store, "x", 1, ends)
        assert await _get(client) == []

    async def test_a_dialogue_without_audio_is_left_out(self, client, store):
        _save(store, "x", 1, DIALOGUE, audio=False)
        assert await _get(client) == []

    async def test_a_dialogue_the_player_cannot_switch_tracks_on_is_left_out(self, client, store):
        """One section without cues puts the player in its legacy full-track mode, which has no passes."""
        _save(store, "x", 1, {KP: None, NATURAL: 61000})
        assert await _get(client) == []

    async def test_a_corrected_lesson_is_still_learned_and_keeps_its_answer(self, client, store, db):
        _save(store, "old", 1, DIALOGUE)
        db.record_listen("old")
        assert (await _put(client, 1, "by_heart")).status_code == 200
        _save(store, "new", 1, DIALOGUE)

        [row] = await _get(client)
        assert (row["lesson_id"], row["learned"], row["familiarity"]) == ("new", True, "by_heart")

    async def test_a_listen_to_another_courses_same_day_teaches_nothing(self, client, store, db):
        _save(store, "a", 1, DIALOGUE)
        store.save_lesson("other", "c2", 1, _lesson("t", [NATURAL]))
        db.record_listen("other")
        assert [r["learned"] for r in await _get(client)] == [False]

    async def test_unknown_course_is_404(self, client):
        assert (await client.get("/api/curriculum/missing/dialogues")).status_code == 404


@pytest.mark.asyncio
class TestFamiliarity:
    async def test_the_latest_answer_is_kept(self, client, store):
        _save(store, "a", 1, DIALOGUE)
        for answer in ("well", "by_heart", "learning", "well"):
            response = await _put(client, 1, answer)
            assert response.json() == {"day": 1, "familiarity": answer}
            assert [r["familiarity"] for r in await _get(client)] == [answer]

    async def test_answering_records_no_study(self, client, store, db):
        _save(store, "a", 1, DIALOGUE)
        await _put(client, 1, "well")
        assert db.get_listens() == []

    async def test_an_unknown_answer_is_refused(self, client, store):
        _save(store, "a", 1, DIALOGUE)
        assert (await _put(client, 1, "forgotten")).status_code == 422

    async def test_a_day_without_a_dialogue_is_404(self, client, store):
        _save(store, "drill", 2, {DRILL: 5000})
        assert (await _put(client, 2, "well")).status_code == 404
        assert (await _put(client, 99, "well")).status_code == 404

    async def test_an_unknown_course_is_404(self, client):
        response = await client.put("/api/curriculum/missing/dialogues/1", json={"familiarity": "well"})
        assert response.status_code == 404

    async def test_deleting_the_day_deletes_its_answer(self, client, store, db):
        """A later day may take the number."""
        _save(store, "a", 1, DIALOGUE)
        _save(store, "b", 4, DIALOGUE)
        await _put(client, 1, "by_heart")
        await _put(client, 4, "well")
        assert (await client.delete("/api/curriculum/c/days/1")).status_code == 200
        assert db.dialogue_familiarity("c") == {4: "well"}

    async def test_deleting_the_course_deletes_its_answers(self, client, store, db):
        db.set_dialogue_familiarity("c", 1, "by_heart")
        db.set_dialogue_familiarity("c2", 1, "well")
        assert (await client.delete("/api/curriculum/c")).status_code == 200
        assert db.dialogue_familiarity("c") == {}
        assert db.dialogue_familiarity("c2") == {1: "well"}

    async def test_the_table_refuses_an_unknown_answer(self, db):
        with pytest.raises(sqlite3.IntegrityError):
            db.set_dialogue_familiarity("c", 1, "forgotten")


@pytest.mark.asyncio
class TestTheGradePageAsks:
    """Screen row S9 (tunatale-h0q3.121): the grade plan says which dialogue it is and the stored answer."""

    async def _dialogue(self, client, content_id: str):
        response = await client.get(f"/api/srs/content/{content_id}/grade-plan")
        assert response.status_code == 200
        return response.json()["dialogue"]

    async def test_a_dialogue_lesson_carries_its_stored_answer(self, client, store):
        _save(store, "a", 1, DIALOGUE)
        assert await self._dialogue(client, "a") == {"curriculum_id": "c", "day": 1, "familiarity": "learning"}
        await _put(client, 1, "by_heart")
        assert await self._dialogue(client, "a") == {"curriculum_id": "c", "day": 1, "familiarity": "by_heart"}

    @pytest.mark.parametrize("ends", [{DRILL: 5000}, {ROLE: 5000}])
    async def test_a_drill_or_a_take_a_role_is_not_asked_about(self, client, store, ends):
        _save(store, "x", 2, ends)
        assert await self._dialogue(client, "x") is None

    async def test_a_review_session_is_not_asked_about(self, client, store):
        store.save_review_session("rs", "no", "2026-12-22", _lesson("Session", [NATURAL]))
        assert await self._dialogue(client, "rs") is None
