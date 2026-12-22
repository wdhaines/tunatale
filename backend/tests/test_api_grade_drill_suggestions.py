"""A lesson's drill cards are New cards suggestions on the Grade page (tunatale-5i1p.12).

Owner, 2026-12-05: "I think they can be optional. Default to on, but the user can
turn them off. And they should count against the new card limit."

They follow the rules the tab already has for word suggestions: on within the
day's new-card budget, off past it unless opted in (``over_cap``), and a card
turned off (``declined``) is not minted and stays off (a not-wanted mark, the one
the list's sentence cards use). They draw on the budget after the words and the
contrast cards, and the pattern's sentence blanks draw on what they leave.

Oracle rows (bead): (1) N drill cards named, a Save with all on creates N, with k
turned off creates N - k and not those k; (2) W words and N drill cards charge W + N
against one budget, and the budget left after the Save says so; (3) once the
study mark minted them, the plan names none.
"""

from __future__ import annotations

import pytest
from httpx import ASGITransport, AsyncClient

import app.api.srs as srs_mod
from app.main import app
from app.models.lesson import Lesson, Phrase, Section, SectionType
from app.models.srs_item import Direction, Rating
from app.models.syntactic_unit import SyntacticUnit
from app.srs.database import SRSDatabase
from app.srs.fsrs import schedule
from app.srs.lesson_cards import COURSE_SOURCE
from app.srs.ui_cards import UI_SOURCE
from app.storage.store import ContentStore
from tests._helpers.api_app_state import _clean_app_state  # noqa: F401
from tests._helpers.lemmatizer import StubLemmatizer
from tests.test_lesson_drill_cards import EXPECTED_KEYS, _keys
from tests.test_lesson_drill_cards import _story as _drill_story

PLAN_URL = "/api/srs/content/lesson-1/grade-plan"
GRADE_URL = "/api/srs/content/lesson-1/grade"
_WORDS = "hus bil katt hund bok"


@pytest.fixture(autouse=True)
def _stub_lemmatizer(monkeypatch):
    """Every lesson word is its own lemma: no stanza, the same answer on every host."""
    monkeypatch.setattr(srs_mod, "get_lemmatizer", lambda code: StubLemmatizer())


def _install(db: SRSDatabase, *, words: str = "", cap: int = 50) -> SRSDatabase:
    """A practice lesson (the drill story's five drill cards); with *words*, a line of them besides."""
    phrases = [Phrase(text=words, voice_id="female-1", language_code="no", role="female-1")] if words else []
    lesson = Lesson(
        title="Drills",
        language_code="no",
        sections=[Section(SectionType.NATURAL_SPEED, phrases)],
        key_phrases=[],
        generation_metadata={"story": _drill_story()},
    )
    store = ContentStore(":memory:")
    store.save_lesson("lesson-1", "curriculum-1", 1, lesson)
    db.set_anki_state_cache("daily_new_cap", str(cap))
    app.state.srs_db = db
    app.state.content_store = store
    return db


def _client() -> AsyncClient:
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


async def _plan() -> dict:
    async with _client() as c:
        r = await c.get(PLAN_URL)
    assert r.status_code == 200, r.text
    return r.json()


async def _save(body: dict | None = None) -> dict:
    async with _client() as c:
        r = await c.post(GRADE_URL, json=body or {})
    assert r.status_code == 200, r.text
    return r.json()


def _drills(plan: dict) -> list[tuple[str, bool]]:
    return [(d["key"], d["will_create"]) for d in plan["suggestions"]["drills"]]


def _offered(plan: dict) -> list[tuple[str, bool, bool]]:
    return [(d["key"], d["will_create"], d["turned_off"]) for d in plan["suggestions"]["drills"]]


def _ref(key: str) -> dict:
    return {"kind": "drill", "key": key}


class TestPlanNamesTheDrillCards:
    async def test_an_unstudied_practice_lesson_names_every_drill_card_on(self, srs_db):
        _install(srs_db)

        plan = await _plan()

        assert _drills(plan) == [(k, True) for k in EXPECTED_KEYS]


class TestEachRowSaysWhatItsDrillAsks:
    """tunatale-h0q3.116, oracle P1-P2: the row carries the card's first step and the lesson's own instruction."""

    @staticmethod
    def _install_story(db: SRSDatabase, story: dict) -> None:
        _install(db)
        lesson = app.state.content_store.get_lesson("lesson-1")
        lesson.generation_metadata["story"] = story
        app.state.content_store.update_lesson_data("lesson-1", lesson)

    async def test_p1_the_drill_is_the_view_a_say_it_row_gives_the_same_card(self, srs_db):
        story = _drill_story()
        story["cards"]["items"].append({"kind": "drill", "drill": 3, "role": "female-1"})  # true or false
        self._install_story(srs_db, story)
        offered = {d["key"]: d["drill"] for d in (await _plan())["suggestions"]["drills"]}
        await _save()
        with srs_db._get_conn() as conn:  # due for review: a Say it row, still on its first step
            conn.execute("UPDATE collocation_directions SET state = 'review', due_at = '2026-01-02T04:00:00+00:00'")

        rows = {c["item_id"]: c["drill"] for c in (await _plan())["cards"]}

        said = {key: rows[srs_db.get_collocation_ids_by_disambig_key(key)[0]] for key in offered}
        assert offered == said
        assert {d["kind"] for d in offered.values()} == {
            "substitution",
            "transformation",
            "true_false",
            "question_answer",
        }

    async def test_p1_the_instruction_is_the_lessons_without_its_braces(self, srs_db):
        story = _drill_story()
        story["drills"][0]["instruction"] = "Say it with {may} and {wala}."
        self._install_story(srs_db, story)

        rows = {d["key"]: d["instruction"] for d in (await _plan())["suggestions"]["drills"]}

        assert rows[EXPECTED_KEYS[0]] == "Say it with may and wala."
        assert rows[EXPECTED_KEYS[2]] == ""  # the fixture's question drill has none

    async def test_p2_a_drill_and_an_exercise_with_one_number_keep_their_own_instructions(self, srs_db):
        story = _drill_story()
        story["drills"][0]["instruction"] = "The drill's."
        story["exercises"] = [
            {
                "kind": "choice",
                "title": "Bok 1",
                "grammar": "1 A",
                "instruction": "The exercise's.",
                "choices": ["her", "der"],
                "steps": [{"answer": "Hun er [her]."}],
            }
        ]
        story["cards"]["items"].insert(0, {"kind": "exercise", "exercise": 1, "role": "male-1"})
        self._install_story(srs_db, story)

        rows = {d["key"]: d for d in (await _plan())["suggestions"]["drills"]}

        assert rows["sent:test-01:ex-1"]["instruction"] == "The exercise's."
        assert rows["sent:test-01:ex-1"]["drill"]["kind"] == "choice"
        assert rows["sent:test-01:drill-1"]["instruction"] == "The drill's."


def _add(db: SRSDatabase, text: str, *, source: str, lesson: str | None = None) -> int:
    unit = SyntacticUnit(
        text=text, translation=f"{text} (en)", word_count=1, difficulty=1, source=source, source_lesson_id=lesson
    )
    db.add_collocation(unit, language_code="no")
    return db.get_collocation_id_by_guid(db.get_collocation(text).guid)


def _introduce(db: SRSDatabase, text: str) -> None:
    item = db.get_collocation(text)
    graded = schedule(item, Rating.GOOD).directions[Direction.RECOGNITION]
    db.update_direction(item.guid, Direction.RECOGNITION, graded)


def _created_last_week(db: SRSDatabase, cid: int) -> None:
    with db._get_conn() as conn:
        conn.execute("UPDATE collocations SET created_at = datetime('now', '-7 days') WHERE id = ?", (cid,))


def _save_other_lesson(lesson_id: str, title: str, card_set: str) -> None:
    story = {"title": title, "drills": [], "cards": {"set": card_set, "items": []}}
    lesson = Lesson(title=title, language_code="no", sections=[], key_phrases=[], generation_metadata={"story": story})
    app.state.content_store.save_lesson(lesson_id, "curriculum-1", 2, lesson)


class TestTheBudgetSaysWhoUsedIt:
    """tunatale-h0q3.116, oracle P3-P5: ``used_by`` names what took today's new cards, each card once."""

    async def _budget(self) -> dict:
        return (await _plan())["suggestions"]["budget"]

    async def test_a_fresh_day_has_the_whole_budget_and_nobody_used_it(self, srs_db):
        _install(srs_db, cap=7)

        assert await self._budget() == {"cap": 7, "left": 7, "used_by": []}

    async def test_p3_labels_and_another_lessons_cards_are_named_largest_first(self, srs_db):
        db = _install(srs_db, cap=7)
        _save_other_lesson("other-1", "Where Is He (Wolff 1, part 1)", "other-01")
        for text in ("sol", "vind", "regn"):
            _add(db, text, source=UI_SOURCE)
        for text in ("en", "to", "tre", "fire"):
            _add(db, text, source=COURSE_SOURCE, lesson="other-01")

        assert await self._budget() == {
            "cap": 7,
            "left": 0,
            "used_by": [
                {"kind": "lesson", "title": "Where Is He", "count": 4},
                {"kind": "labels", "title": None, "count": 3},
            ],
        }

    async def test_p4_a_lesson_imported_again_is_named_by_its_current_title(self, srs_db):
        db = _install(srs_db, cap=7)
        _save_other_lesson("other-1", "Old Name", "other-01")
        _save_other_lesson("other-2", "New Name", "other-01")
        _add(db, "en", source=COURSE_SOURCE, lesson="other-01")

        assert (await self._budget())["used_by"] == [{"kind": "lesson", "title": "New Name", "count": 1}]

    async def test_p5_each_card_is_in_one_kind_and_the_counts_add_up(self, srs_db):
        db = _install(srs_db, cap=7)
        _add(db, "sol", source=UI_SOURCE)
        _introduce(db, "sol")  # created and introduced today: a label, once
        _created_last_week(db, _add(db, "vind", source=UI_SOURCE))
        _introduce(db, "vind")

        budget = await self._budget()

        assert budget["used_by"] == [
            {"kind": "labels", "title": None, "count": 1},
            {"kind": "review", "title": None, "count": 1},
        ]
        assert sum(u["count"] for u in budget["used_by"]) == 7 - budget["left"]

    async def test_a_word_from_a_save_and_a_card_whose_lesson_is_gone_are_other(self, srs_db):
        db = _install(srs_db, cap=7)
        _add(db, "sol", source="llm")
        _add(db, "en", source=COURSE_SOURCE, lesson="deleted-01")

        assert (await self._budget())["used_by"] == [{"kind": "other", "title": None, "count": 2}]

    async def test_a_list_minted_past_the_budget_is_counted_in_full(self, srs_db):
        db = _install(srs_db, cap=2)
        _save_other_lesson("other-1", "Taking Leave", "other-01")
        for text in ("en", "to", "tre"):
            _add(db, text, source=COURSE_SOURCE, lesson="other-01")

        assert await self._budget() == {
            "cap": 2,
            "left": 0,
            "used_by": [{"kind": "lesson", "title": "Taking Leave", "count": 3}],
        }


class TestSaveMintsTheSelection:
    async def test_all_on_creates_every_drill_card(self, srs_db):
        db = _install(srs_db)

        result = await _save()

        assert result["created"] == len(EXPECTED_KEYS)
        assert _keys(db) == EXPECTED_KEYS

    async def test_k_turned_off_are_not_minted(self, srs_db):
        db = _install(srs_db)
        off = [EXPECTED_KEYS[1], EXPECTED_KEYS[3]]

        result = await _save({"declined": [_ref(k) for k in off]})

        assert result["created"] == len(EXPECTED_KEYS) - len(off)
        assert _keys(db) == [k for k in EXPECTED_KEYS if k not in off]

    async def test_after_the_study_mark_the_plan_names_none(self, srs_db):
        _install(srs_db)
        assert _drills(await _plan())

        await _save()

        assert _drills(await _plan()) == []


class TestATurnedOffDrillComesBack:
    """Owner 2026-12-06 (tunatale-5i1p.17): "I'd like to be able to turn a drill card back on on the next grade."

    Off is remembered (a not-wanted mark), so the next Grade shows the card OFF rather
    than dropping it; turned on, the mark goes and the card is minted; left off, it stays
    marked and is offered again. Off draws on no budget, so it shifts no other row.
    """

    async def test_r1_declined_comes_back_on_the_next_plan_shown_off(self, srs_db):
        db = _install(srs_db)
        off = EXPECTED_KEYS[0]
        await _save({"declined": [_ref(off)]})

        assert _offered(await _plan()) == [(off, False, True)]
        assert off in db.sentence_card_marks()

    async def test_r2_turned_back_on_clears_the_mark_and_mints_it(self, srs_db):
        db = _install(srs_db)
        off = EXPECTED_KEYS[0]
        await _save({"declined": [_ref(off)]})

        result = await _save({"over_cap": [_ref(off)]})

        assert result["created"] == 1
        assert off not in db.sentence_card_marks()
        assert sorted(_keys(db)) == sorted(EXPECTED_KEYS)  # minted last, so last in creation order
        assert _drills(await _plan()) == []

    async def test_r3_left_off_stays_marked_unminted_and_offered_again(self, srs_db):
        db = _install(srs_db)
        off = EXPECTED_KEYS[0]
        await _save({"declined": [_ref(off)]})

        result = await _save()

        assert result["created"] == 0
        assert off in db.sentence_card_marks()
        assert off not in _keys(db)
        assert _offered(await _plan()) == [(off, False, True)]

    async def test_r4_an_off_drill_shifts_no_other_rows_budget(self, srs_db):
        """Budget 3: Save 1 turns the first drill off and mints the next two, leaving 1 for the rest.

        The returning off drill sits first in list order; were it charged, the next
        waiting drill would lose the one slot left.
        """
        _install(srs_db, cap=3)
        await _save({"declined": [_ref(EXPECTED_KEYS[0])]})

        plan = await _plan()

        assert _offered(plan) == [
            (EXPECTED_KEYS[0], False, True),
            (EXPECTED_KEYS[3], True, False),
            (EXPECTED_KEYS[4], False, False),
        ]


class TestDrillCardsChargeTheBudget:
    async def test_words_and_drill_cards_draw_on_one_budget_words_first(self, srs_db):
        _install(srs_db, words=_WORDS, cap=7)

        plan = await _plan()

        assert sum(w["will_create"] for w in plan["suggestions"]["words"]) == 5
        assert _drills(plan) == [(k, i < 2) for i, k in enumerate(EXPECTED_KEYS)]
        assert plan["suggestions"]["sentence_budget"] == 0

    async def test_words_added_and_reviewed_today_leave_the_rest_of_the_day(self, srs_db):
        """Three words added and first reviewed today take three of seven slots, not six (tunatale-h0q3.115)."""
        db = _install(srs_db, cap=7)
        for text in ("sol", "vind", "regn"):
            unit = SyntacticUnit(text=text, translation=f"{text} (en)", word_count=1, difficulty=1, source="user")
            db.add_collocation(unit, language_code="no")
            item = db.get_collocation(text)
            graded = schedule(item, Rating.GOOD).directions[Direction.RECOGNITION]
            db.update_direction(item.guid, Direction.RECOGNITION, graded)

        plan = await _plan()

        assert _drills(plan) == [(k, i < 4) for i, k in enumerate(EXPECTED_KEYS)]

    async def test_the_pattern_blanks_get_what_the_drill_cards_leave(self, srs_db):
        _install(srs_db, words=_WORDS, cap=12)

        plan = await _plan()

        assert all(on for _, on in _drills(plan))
        assert plan["suggestions"]["sentence_budget"] == 12 - 5 - len(EXPECTED_KEYS)

    async def test_a_save_charges_words_plus_drill_cards_and_the_rest_wait(self, srs_db):
        db = _install(srs_db, words=_WORDS, cap=7)

        result = await _save()

        assert result["created"] == 7
        assert _keys(db)[-2:] == EXPECTED_KEYS[:2]
        # The budget left says so: nothing fits now, and the three past it are still named, off.
        after = await _plan()
        assert _drills(after) == [(k, False) for k in EXPECTED_KEYS[2:]]

    async def test_a_drill_card_past_the_budget_is_made_when_opted_in(self, srs_db):
        db = _install(srs_db, cap=2)

        result = await _save({"over_cap": [_ref(EXPECTED_KEYS[4])]})

        assert result["created"] == 3
        assert _keys(db) == [EXPECTED_KEYS[0], EXPECTED_KEYS[1], EXPECTED_KEYS[4]]

    async def test_a_later_save_mints_a_waiting_drill_card_opted_in(self, srs_db):
        """After the study mark, a card the budget left behind is made by a later Save."""
        db = _install(srs_db, cap=2)
        await _save()
        assert _keys(db) == EXPECTED_KEYS[:2]

        result = await _save({"over_cap": [_ref(EXPECTED_KEYS[2])]})

        assert result["created"] == 1
        assert result["listen_count"] == 1  # one study a day (tunatale-u3th)
        assert _keys(db) == EXPECTED_KEYS[:3]
        assert _drills(await _plan()) == [(k, False) for k in EXPECTED_KEYS[3:]]

    async def test_a_later_save_does_not_mint_the_waiting_cards_left_off(self, srs_db):
        db = _install(srs_db, cap=2)
        await _save()

        result = await _save()

        assert result["created"] == 0
        assert _keys(db) == EXPECTED_KEYS[:2]
