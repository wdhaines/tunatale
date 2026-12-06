"""One ranking pool: NEW-state rows and creation candidates compete on zipf (F-2).

⚠️ **ORCHESTRATOR-AUTHORED ORACLE. DO NOT EDIT WHILE IMPLEMENTING.**
Brief: bd `tunatale-9c0`, source `.beads-tasks/briefs/findings-listen-preview-2026-08.md`
§ F-2. Authored ahead of the implementation on purpose: the ranking order is NEW
semantics, and an executor who writes both the behaviour and its test can only
prove the two agree with each other. If an assertion here looks wrong, STOP and
report it — do not adjust it to match what you built.

**What changed.** `_allocate_new_state_budget` used to run first and hand the
whole introduction budget to NEW-state rows, returning `max(0, budget - charged)`
as the creation budget. With >= cap NEW-state rows that is always 0, so **a
creation candidate could never outrank a NEW-state row however common it was** —
the frequency ranking shipped in `9e42b83` was dead code against real lesson
data. NEW-state rows were not ranked at all either; they landed in first-
appearance order, so dialogue position decided which existing cards got
introduced.

**The decision (user, 2026-08-04): one pool, ranked by corpus frequency across
both kinds.** This deliberately abandons the "finish the cards already in the
deck before adding more" rule that `_allocate_new_state_budget`'s docstring
stated. `test_new_state_takes_precedence_over_creation` in
`test_api_listen_new_state_cards.py` encoded that rule and is inverted by this
file's `test_a_common_create_outranks_a_rarer_new_state_row`.

**Two things the one pool does NOT touch, both asserted below:**

* *Created today is free.* A card created earlier today already holds a slot via
  `count_new_created_today`, which is subtracted when the budget is computed;
  charging it again double-counts the same card. Free rows stay live regardless
  of frequency and never enter the pool.
* *Key phrases are never frequency-ranked.* `_rank_listen_candidates` has always
  held key phrases ahead of the lemmas in lesson order — they are the lesson's
  pedagogical core. A multi-word phrase is OOV in wordfreq (zipf 0.0), so
  ranking them in the pool would sink every key phrase below every word and they
  would stop being introduced at all. Charged key phrases therefore lead the
  charged order, and only NEW-state *words* compete with creates.

**The mirror risk this file also pins.** One pool means NEW-state rows can now be
*starved* instead — a lesson full of high-frequency untracked lemmas could push
every existing NEW card below the cut, which is F-2's own complaint pointed the
other way. `test_both_kinds_appear_above_the_cut` is the guard.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from httpx import ASGITransport, AsyncClient

from app.main import app
from app.models.lesson import Lesson, Phrase, Section, SectionType
from app.models.syntactic_unit import SyntacticUnit
from tests._helpers.api_app_state import _clean_app_state  # noqa: F401
from tests._helpers.listen_plan import plan_view

GRADE_URL = "/api/srs/content/lesson-1/grade"

# ── The interleaving fixture ─────────────────────────────────────────────
#
# Four Slovene nouns, alternating kind down the frequency ranking, so no
# assertion below can pass under an implementation that keeps the two kinds in
# separate budgets:
#
#   lemma   zipf(sl)   kind        zipf rank   under the OLD split
#   delo      5.85     create          1       never live (budget exhausted)
#   voda      5.12     NEW-state       2       live
#   okno      4.54     create          3       never live
#   riba      4.14     NEW-state       4       live
#
# Old behaviour with budget 2: {voda, riba} — both NEW-state, no create.
# New behaviour with budget 2: {delo, voda} — one of each.
# The two sets are disjoint except for `voda`, so a half-done implementation
# fails rather than passes weakly.
#
# All four are plain nouns: `is_function_word_for` is False for each, so they
# create vocab cards and no cloze-audio synthesis is triggered.
_SENTENCE = "delo voda okno riba"

_CREATES = ["delo", "okno"]
_NEW_STATE = ["voda", "riba"]
_ALL = _CREATES + _NEW_STATE
_BY_ZIPF = ["delo", "voda", "okno", "riba"]


def _setup(*, key_phrases=None, sentence: str = _SENTENCE, language_code: str = "sl"):
    from app.srs.database import SRSDatabase
    from app.storage.store import ContentStore

    lesson = Lesson(
        title="Day 1",
        language_code=language_code,
        sections=[
            Section(
                section_type=SectionType.NATURAL_SPEED,
                phrases=[Phrase(text=sentence, voice_id="female-1", language_code=language_code, role="female-1")],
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


def _seed_new_state(db, text: str, *, created_days_ago: int = 3) -> None:
    """A tracked vocab card whose recognition direction is still NEW.

    Backdated by default: a card created today is FREE against the shared
    introduction budget, so a fixture that means to be *charged* must be old.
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


async def _post_grade(payload: dict) -> dict:
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.post(GRADE_URL, json=payload)
    assert resp.status_code == 200
    return resp.json()


def _live_texts(preview: dict) -> set[str]:
    """Every row above the cut, both kinds — what the modal shows as checked."""
    return {c["text"] for c in preview["candidates"] if c.get("will_create") is True}


def _tail_texts(preview: dict) -> set[str]:
    return {c["text"] for c in preview["candidates"] if c.get("will_create") is False}


def _created(db, lemmas: list[str]) -> set[str]:
    return {lem for lem in lemmas if db.get_collocation_by_lemma(lem) is not None}


def _new_state_fixture(cap: int):
    """The interleaving fixture: two creates and two charged NEW-state rows."""
    db = _setup()
    _set_new_cap(db, cap)
    for w in _NEW_STATE:
        _seed_new_state(db, w)
    return db


# ── API: both call sites, against real wordfreq ──────────────────────────


class TestOnePoolAtTheApi:
    async def test_a_common_create_outranks_a_rarer_new_state_row(self):
        """The finding, in one assertion.

        `delo` (5.85, untracked) beats `voda` (5.12, already carded and NEW).
        Under the old split this was structurally impossible: NEW-state rows
        took the whole budget first, so `creation_budget` was 0 and NO create
        could ever be live while any charged NEW-state row existed.
        """
        db = _new_state_fixture(cap=1)

        preview = plan_view("lesson-1")

        assert _live_texts(preview) == {"delo"}
        await _post_grade({})
        assert _created(db, _CREATES) == {"delo"}

    async def test_both_kinds_appear_above_the_cut(self):
        """The mirror risk: one pool must not starve NEW-state rows either.

        Budget 2 over the interleaved ranking → the top create AND the top
        NEW-state row. An implementation that merely swapped the priority order
        (creates first, then introductions) would put {delo, okno} here and fail.
        """
        db = _new_state_fixture(cap=2)

        preview = plan_view("lesson-1")
        live = _live_texts(preview)

        assert live == {"delo", "voda"}
        assert live & set(_CREATES), "creates starved"
        assert live & set(_NEW_STATE), "NEW-state rows starved"

        await _post_grade({})
        assert _created(db, _CREATES) == {"delo"}

    async def test_preview_and_commit_agree_across_both_kinds(self):
        """Preview↔commit parity, the 6a5c718 divergence class.

        Asserting the SET the preview promised against what the commit actually
        did, for the creation half — a count-only assertion passes while the
        two sides rank differently, which is exactly what this guards.
        """
        db = _new_state_fixture(cap=3)

        preview = plan_view("lesson-1")
        promised = _live_texts(preview)
        assert promised == {"delo", "voda", "okno"}

        await _post_grade({})

        assert _created(db, _CREATES) == promised & set(_CREATES)

    async def test_the_full_tail_is_still_disclosed(self):
        """Every candidate of both kinds is returned; only the flag differs."""
        _db = _new_state_fixture(cap=1)

        preview = plan_view("lesson-1")

        assert _live_texts(preview) | _tail_texts(preview) == set(_ALL)
        assert _tail_texts(preview) == {"voda", "okno", "riba"}

    async def test_a_card_created_today_is_still_free(self):
        """Regression guard on the rule the one pool must not break.

        `riba` is the RAREST lemma in the fixture, so under a pure ranking it
        would be last and — at budget 0 — never live. Created today, it holds a
        slot already subtracted from the budget, so it stays live regardless.
        """
        db = _setup()
        _set_new_cap(db, 0)
        _seed_new_state(db, "riba", created_days_ago=0)  # created today → free

        preview = plan_view("lesson-1")

        assert "riba" in _live_texts(preview)
        assert _live_texts(preview) == {"riba"}, "nothing else may be live at zero budget"

        await _post_grade({})
        assert _created(db, _CREATES) == set(), "zero budget creates nothing"

    async def test_a_new_state_key_phrase_leads_the_pool_despite_being_oov(self):
        """A phrase is OOV in wordfreq. Ranked in the pool it would sink below
        every word; it must keep its slot ahead of them."""
        from app.models.lesson import KeyPhraseInfo

        db = _setup(key_phrases=[KeyPhraseInfo(phrase="dober dan", translation="good day")])
        _set_new_cap(db, 1)
        _seed_new_state(db, "dober dan")

        preview = plan_view("lesson-1")

        assert _live_texts(preview) == {"dober dan"}
        await _post_grade({})
        assert _created(db, _CREATES) == set()


class TestSkipAndOptInSurviveTheOnePool:
    async def test_a_skipped_create_still_consumes_its_slot(self):
        """`bp-listen-skip-consumes-slot`: a skip promotes nothing. The gated
        `continue` in the creation loop must stay a `continue`, never a `break`
        (`25f2cab`) — a `break` here would also stop the opt-in test below."""
        db = _new_state_fixture(cap=1)

        await _post_grade({"declined": [{"kind": "word", "key": "delo"}]})

        assert _created(db, _CREATES) == set(), "the slot was consumed, not promoted"

    async def test_an_over_cap_opt_in_reaches_a_create_below_the_cut(self):
        """`okno` ranks third; at budget 1 it is deep in the tail. Naming it
        must still create it — which only works if the loop `continue`s past
        the over-budget rows instead of breaking out at the first one."""
        db = _new_state_fixture(cap=1)

        await _post_grade({"over_cap": [{"kind": "word", "key": "okno"}]})

        assert "okno" in _created(db, _CREATES)
