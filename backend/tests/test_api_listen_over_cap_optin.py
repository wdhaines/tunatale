"""Opting a single over-budget row past the daily new-card cap — 2026-08 brief.

Orchestrator-authored oracle. ⚠️ DO NOT EDIT while implementing — this is the
oracle, not a test of your implementation. If an assertion looks wrong, STOP and
report with evidence.

An over-budget ("tail") row is a *system* state, not a user decision: nothing is
pre-marked, nothing is promoted, and the live/tail divider never slides. The one
way past the daily cap is a deliberate per-row opt-in, which is exactly Anki's
own Custom Study → "Increase today's new card limit". It is a user-initiated
limit increase, NOT a parity bug.

⚠️ Every test below re-derives the live/tail split from the plan before acting on
it. That is deliberate: a test whose opt-in target drifts OUT of the tail would
still pass while exercising nothing, which is precisely how two skip-consumes-slot
tests were silently neutered by the frequency-ranking change on 2026-08-03.
"""

from __future__ import annotations

from httpx import ASGITransport, AsyncClient

from app.main import app
from app.models.lesson import Lesson, Phrase, Section, SectionType
from tests._helpers.api_app_state import _clean_app_state  # noqa: F401
from tests._helpers.listen_plan import plan_view

GRADE_URL = "/api/srs/content/lesson-1/grade"

# Same fixture as test_api_listen_creation_skip_consumes_slot.py, and for the
# same reason — the ranking is corpus frequency (wordfreq zipf, commonest
# first), not in-lesson occurrence count:
#
#   occurrences: banka=3, kava=2, hotel=1, center=1, mesto=1
#   zipf(sl):    mesto=5.79, center=5.21, hotel=4.98, banka=4.39, kava=4.09
#
# With a cap of 2:  live = [mesto, center]   tail = [hotel, banka, kava]
#
# `kava` is therefore the LAST tail row, three ranks past the budget — the
# target that distinguishes a gated `continue` from the `break` this brief
# replaces. A `break` stops at `hotel` and never reaches it.
_SENTENCE = "hotel kava banka kava banka banka center mesto"
_EXPECTED_RANK = ["mesto", "center", "hotel", "banka", "kava"]
_EXPECTED_LIVE = ["mesto", "center"]
_EXPECTED_TAIL = ["hotel", "banka", "kava"]


def _setup(key_phrases=None, phrase_text: str = _SENTENCE):
    from app.srs.database import SRSDatabase
    from app.storage.store import ContentStore

    lesson = Lesson(
        title="Day 1",
        language_code="sl",
        sections=[
            Section(
                section_type=SectionType.NATURAL_SPEED,
                phrases=[Phrase(text=phrase_text, voice_id="female-1", language_code="sl", role="female-1")],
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


def _set_cap(db, cap: int) -> None:
    db.set_anki_state_cache("daily_new_cap", str(cap))


async def _post_grade(payload: dict) -> dict:
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.post(GRADE_URL, json=payload)
    assert resp.status_code == 200, resp.text
    return resp.json()


def _created(db, lemmas: list[str]) -> set[str]:
    return {lem for lem in lemmas if db.get_collocation_by_lemma(lem) is not None}


def _create_split() -> tuple[list[str], list[str]]:
    """(live, tail) create-row texts, in rank order, straight from the plan."""
    creates = [c for c in plan_view("lesson-1")["candidates"] if c["kind"] == "create"]
    return (
        [c["text"] for c in creates if c["will_create"]],
        [c["text"] for c in creates if not c["will_create"]],
    )


def _word_opt_ins(*keys: str) -> dict:
    return {"over_cap": [{"kind": "word", "key": key} for key in keys]}


class TestOverCapCreateRow:
    """An opted-in create row is created; its unnamed tail neighbours are not."""

    async def test_the_fixture_still_puts_three_rows_in_the_tail(self):
        """Guard for every test in this file: if the ranking moves, the opt-in
        targets below stop being tail rows and their tests silently pass while
        exercising nothing. Fail loudly here instead."""
        db = _setup()
        _set_cap(db, 2)

        live, tail = _create_split()
        assert live == _EXPECTED_LIVE
        assert tail == _EXPECTED_TAIL

    async def test_opting_in_one_tail_row_creates_it_and_only_it(self):
        db = _setup()
        _set_cap(db, 2)

        _live, tail = _create_split()
        assert tail[0] == "hotel"

        save = await _post_grade(_word_opt_ins("hotel"))

        assert save["created"] == 3
        assert _created(db, _EXPECTED_RANK) == {"mesto", "center", "hotel"}
        assert _created(db, ["banka", "kava"]) == set(), "unnamed tail neighbours must not be created"

    async def test_opting_in_the_LAST_tail_row_reaches_it(self):
        """The `break` → gated `continue` regression test, and the single most
        likely thing in this brief to get wrong.

        `kava` sits at rank index 4 with a creation budget of 2. A loop that
        `break`s at the first over-budget row stops at `hotel` (index 2) and
        never evaluates `kava` at all, so this test fails against a `break`
        implementation and passes against a gated `continue`. Do not omit it.
        """
        db = _setup()
        _set_cap(db, 2)

        _live, tail = _create_split()
        assert tail[-1] == "kava", "the opt-in target must be the LAST tail row"
        assert tail.index("kava") == 2, "…and several ranks past the budget"

        save = await _post_grade(_word_opt_ins("kava"))

        assert save["created"] == 3
        assert _created(db, _EXPECTED_RANK) == {"mesto", "center", "kava"}
        assert _created(db, ["hotel", "banka"]) == set(), "rows ranked between must stay uncreated"

    async def test_two_opt_ins_both_land(self):
        """Opting in is per-row and additive; nothing about it is one-shot."""
        db = _setup()
        _set_cap(db, 2)

        save = await _post_grade(_word_opt_ins("hotel", "kava"))

        assert save["created"] == 4
        assert _created(db, _EXPECTED_RANK) == {"mesto", "center", "hotel", "kava"}
        assert _created(db, ["banka"]) == set()


class TestSkipBeatsOptIn:
    async def test_skip_wins_when_a_lemma_is_named_in_both(self):
        """A row cannot honestly be both refused and demanded. `skip` is the
        explicit user decision, so it takes precedence — and, as ever, it
        consumes its slot and promotes nothing into it."""
        db = _setup()
        _set_cap(db, 2)

        save = await _post_grade({"declined": [{"kind": "word", "key": "hotel"}], **_word_opt_ins("hotel")})

        assert save["created"] == 2
        assert _created(db, _EXPECTED_RANK) == {"mesto", "center"}
        assert _created(db, ["hotel"]) == set(), "skip must beat the opt-in"


class TestValidation:
    """A name is honoured ONLY if it is genuinely a candidate genuinely past the
    budget. Without this a malformed payload creates unbounded cards."""

    async def test_an_unknown_lemma_is_ignored_silently(self):
        db = _setup()
        _set_cap(db, 2)

        save = await _post_grade(_word_opt_ins("zzzneobstojece", "kaviarna"))

        assert save["created"] == 2
        assert _created(db, _EXPECTED_RANK) == {"mesto", "center"}
        assert db.get_collocation_by_lemma("zzzneobstojece") is None
        assert db.get_collocation_by_lemma("kaviarna") is None

    async def test_an_already_in_budget_lemma_changes_nothing(self):
        """Naming a live row is inert — it was going to be created anyway, and
        it must not consume or shift anything."""
        db = _setup()
        _set_cap(db, 2)

        save = await _post_grade(_word_opt_ins("mesto"))

        assert save["created"] == 2
        assert _created(db, _EXPECTED_RANK) == {"mesto", "center"}


class TestEmptyPayloadIsTodaysBehaviour:
    async def test_no_opt_ins_reproduces_the_current_commit_exactly(self):
        db = _setup()
        _set_cap(db, 2)

        save = await _post_grade({})

        assert save["created"] == 2
        assert _created(db, _EXPECTED_RANK) == {"mesto", "center"}

    async def test_explicit_empty_lists_are_the_same_as_omitting_them(self):
        db = _setup()
        _set_cap(db, 2)

        save = await _post_grade({"over_cap": [], "declined": []})

        assert save["created"] == 2
        assert _created(db, _EXPECTED_RANK) == {"mesto", "center"}
