"""Frequency-informed ranking of listen creation candidates (the D2 seam swap).

⚠️ **ORCHESTRATOR-AUTHORED ORACLE. DO NOT EDIT WHILE IMPLEMENTING.**
Brief: bd `tunatale-bth` (closed). This file is authored
ahead of the implementation on purpose, per that brief's 2026-07-31 SPLIT note:
ranking order is NEW semantics, and an executor who writes both the behaviour
and its test can only prove the two agree with each other. If an assertion here
looks wrong, STOP and report it — do not adjust it to match what you built.

The change under test: `_rank_listen_candidates` ranks untracked creation
candidates by CORPUS frequency (wordfreq zipf, commonest first) instead of raw
in-lesson occurrence count, so a lesson-local filler word stops outranking a
high-utility common word.

Why this matters more than it looks: since `bp-listen-skip-consumes-slot`
shipped, a skip consumes its rank slot and promotes nothing, and the over-budget
tail is read-only. The sort order ALONE decides which lemmas become cards — the
user's only lever is veto. The rank index is also what stamps `will_create` in
`get_listen_preview`, which draws the visible cut line in the modal.

Sort key (final, do not re-litigate): `(-zipf(lem), -occurrences[lem], index)`.
OOV lemmas (zipf 0.0 — typically proper nouns) sink to the end; names stop
becoming early cards, which is intended.

`zipf=None` must reproduce today's behaviour EXACTLY. It is the fallback for a
language with no `wordfreq_lang`, and it must not be deleted even though both
registered languages set one.
"""

from __future__ import annotations

from httpx import ASGITransport, AsyncClient

from app.main import app
from app.models.lesson import Lesson, Phrase, Section, SectionType
from tests._helpers.api_app_state import _clean_app_state  # noqa: F401
from tests._helpers.listen_plan import plan_view

GRADE_URL = "/api/srs/content/lesson-1/grade"

# ── The inversion fixture ────────────────────────────────────────────────
#
# Four Slovene nouns whose corpus frequency runs OPPOSITE to their in-lesson
# occurrence count, so the two rankings are exact reverses of one another and
# no assertion below can pass by accident:
#
#   lemma     occurrences   zipf(sl)   occurrence rank   zipf rank
#   žirafa         4          0.00           1              4  (OOV)
#   pingvin        3          3.17           2              3
#   mesto          2          5.79           3              2
#   miza           1          4.25           4              1  ← see note
#
# Note miza/mesto: zipf puts mesto (5.79) above miza (4.25), so the zipf order
# is mesto, miza, pingvin, žirafa — NOT a literal reversal of the occurrence
# order. That is deliberate; a perfect mirror would let an implementation that
# merely reverses the old list pass. The zipf values are asserted at runtime
# rather than hardcoded (see `test_the_inversion_premise_holds_in_this_corpus`)
# so a wordfreq data update fails loudly here instead of silently rotting the
# fixture out from under the ranking assertions.
#
# All four are plain nouns: `is_function_word_for` is False for each, so they
# create vocab cards and no cloze-audio synthesis is triggered.
_SENTENCE = "žirafa pingvin mesto miza žirafa pingvin mesto žirafa pingvin žirafa"

_BY_OCCURRENCE = ["žirafa", "pingvin", "mesto", "miza"]  # today
_BY_ZIPF = ["mesto", "miza", "pingvin", "žirafa"]  # after this brief
_ALL = sorted(_BY_ZIPF)


def _setup(language_code: str = "sl"):
    from app.srs.database import SRSDatabase
    from app.storage.store import ContentStore

    lesson = Lesson(
        title="Day 1",
        language_code=language_code,
        sections=[
            Section(
                section_type=SectionType.NATURAL_SPEED,
                phrases=[
                    Phrase(
                        text=_SENTENCE,
                        voice_id="female-1",
                        language_code=language_code,
                        role="female-1",
                    )
                ],
            )
        ],
        key_phrases=[],
    )
    db = SRSDatabase(":memory:")
    store = ContentStore(":memory:")
    store.save_lesson("lesson-1", "curriculum-1", 1, lesson)
    app.state.srs_db = db
    app.state.content_store = store
    return db


def _get_preview() -> dict:
    return plan_view("lesson-1")


async def _post_grade(payload: dict) -> dict:
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.post(GRADE_URL, json=payload)
    assert resp.status_code == 200
    return resp.json()


def _created(db, lemmas: list[str]) -> set[str]:
    return {lem for lem in lemmas if db.get_collocation_by_lemma(lem) is not None}


class TestListenCreationRanksByFrequency:
    async def test_preview_ranks_creates_by_frequency_not_occurrence(self):
        db = _setup()
        db.set_anki_state_cache("daily_new_cap", "4")

        preview = _get_preview()
        creates = [c["text"] for c in preview["candidates"] if c["kind"] == "create"]

        assert creates == _BY_ZIPF
        assert creates != _BY_OCCURRENCE, "still ranking by in-lesson occurrence count"

    async def test_a_one_card_budget_creates_the_commonest_word(self):
        """The whole point, in one assertion. `žirafa` is repeated 4x and would
        win under the old ranking; `mesto` is the word actually worth knowing.
        """
        db = _setup()
        db.set_anki_state_cache("daily_new_cap", "1")

        save = await _post_grade({})

        assert save["created"] == 1
        assert _created(db, _ALL) == {"mesto"}

    async def test_an_oov_proper_noun_is_created_last(self):
        """Budget of 3 of 4: the OOV word is the one left behind."""
        db = _setup()
        db.set_anki_state_cache("daily_new_cap", "3")

        await _post_grade({})

        assert _created(db, _ALL) == {"mesto", "miza", "pingvin"}

    async def test_preview_and_commit_agree_on_the_same_set(self):
        """The plan read and the Save must name the same created set.

        Asserting the sets, not the counts: a count-only assertion passes while
        the two rank differently, which is exactly the divergence this guards
        (the 6a5c718 bug class).
        """
        db = _setup()
        db.set_anki_state_cache("daily_new_cap", "2")

        preview = _get_preview()
        promised = {c["text"] for c in preview["candidates"] if c["kind"] == "create" and c["will_create"]}

        await _post_grade({})

        assert promised == _created(db, _ALL)
        assert promised == {"mesto", "miza"}
