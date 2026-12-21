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
from app.srs.drill_card import drill_card
from app.srs.fsrs import schedule
from app.srs.lesson_cards import lesson_cards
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

    async def test_a_drill_suggestion_shows_the_answer_and_english_its_card_opens_on(self, srs_db):
        _install(srs_db)
        first = next(drill_card(c.unit) for c in lesson_cards(_drill_story()))

        row = (await _plan())["suggestions"]["drills"][0]

        assert (row["text"], row["gloss"]) == (first.view(0).answer, first.view(0).english)
        assert row["text"]  # the fixture's drills carry no English, so the gloss is compared, not required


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
