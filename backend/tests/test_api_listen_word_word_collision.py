"""Two surface forms of one lemma are ONE card, not two.

Contract file for bd `tunatale-og4d`. The sibling of
``test_api_listen_kp_word_collision.py``: that one reconciled the WORD pass
against the KEY-PHRASE pass, and its docstring already states the invariant
this file extends — *"Identity is the resolved collocation id, never the
text."* Nothing reconciled the word pass against **itself**.

Live repro 2026-09-13 (Norwegian deck, review session
``the-file-that-was-moved-b90b7e14``): the preview returned 150 candidates, of
which ``mappe`` and ``mappen`` were two rows sharing ``item_id`` 1302 — the only
duplicated id in the whole response. The lesson page then asked the user to
"Check your work — review 1 word: mappe" for a card they had already graded.

The two keys arise from a lemmatizer defect plus a fallback that is working as
designed. The cached analysis is the evidence::

    {"surface": "mappe",  "lemma": "mappe"}   x6
    {"surface": "mappen", "lemma": "mapp"}    x9
    {"surface": "Mappen", "lemma": "mapp"}    x3

Stanza over-strips ``mappen`` to ``mapp`` (the ``snømenn`` -> ``snøm`` class), so
``_card_key_for_lemma`` correctly rejects the fragment against NST and keys the
card on the surface instead — ``mappen``. That fallback is load-bearing (bd
``tunatale-q5pl``) and is not the bug. The bug is that the resulting second key
resolves to a card that ALREADY has a row, and nothing dedupes by the resolved
id.

The half that loses data is the commit. ``word_ratings`` is keyed by lemma
STRING, so confirming ``mappe`` leaves ``mappen`` unconfirmed; the unconfirmed
twin falls into the auto-rated remainder that ``mark_lesson_listened`` stages
into ``pending_listen_grades``, and the user is re-asked a card they just
reviewed. Exactly one pending row existed in the live database and it was
``(1302, recognition, good, 'ahead')``.

These tests do not depend on Stanza — CI installs no language groups. The suite's
deterministic ``lowercase`` lemmatizer pin reproduces the production SHAPE via
the deck's own Inflections table instead: ``mappe`` resolves directly and
``mappen`` resolves through ``resolve_via_inflection_index``. Two keys, one card,
which is the only property under test.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from app.main import app
from app.models.lesson import Lesson, Phrase, Section, SectionType
from app.models.srs_item import Direction, SRSState
from app.models.syntactic_unit import BackField, SyntacticUnit
from app.srs.anki_mirror.rollover import anki_today, due_at_rollover_utc
from tests._helpers.api_app_state import _clean_app_state  # noqa: F401
from tests._helpers.listen_plan import grade_plan


def _noun_inflections(*forms: str) -> str:
    """A noun table whose <tbody> carries a gender LABEL cell beside the forms."""
    cells = "".join(f"<td>{f}</td>" for f in forms)
    return (
        '<table class="tg"><thead><tr><th>entall</th><th>flertall</th></tr></thead>'
        f"<tbody><tr><td>hankjønn</td>{cells}</tr></tbody></table>"
    )


def _setup_no_lesson(phrase_text: str):
    from app.srs.database import SRSDatabase
    from app.storage.store import ContentStore

    lesson = Lesson(
        title="Day 1",
        language_code="no",
        sections=[
            Section(
                section_type=SectionType.NATURAL_SPEED,
                phrases=[
                    Phrase(text=phrase_text, voice_id="female-1", language_code="no", role="female-1"),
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


def _seed_review_card(db, text: str, translation: str, inflections_html: str, *, new: bool = False) -> None:
    """An imported-deck vocab card in REVIEW state, due yesterday; or *new*, never introduced (made a week ago)."""
    unit = SyntacticUnit(
        text=text,
        translation=translation,
        word_count=1,
        difficulty=1,
        source="test",
        lemma=text,
        extras=(BackField(label="Inflections", html=inflections_html, tier="details"),),
    )
    db.add_collocation(unit, language_code="no")
    item = db.get_collocation(text)
    if new:
        stamp = (datetime.now(UTC) - timedelta(days=7)).strftime("%Y-%m-%d %H:%M:%S")
        with db._get_conn() as conn:
            conn.execute("UPDATE collocations SET created_at = ? WHERE guid = ?", (stamp, item.guid))
        return
    rec = item.directions[Direction.RECOGNITION]
    rec.state = SRSState.REVIEW
    rec.last_review = datetime.now(UTC) - timedelta(days=5)
    rec.due_at = due_at_rollover_utc(anki_today() - timedelta(days=1))
    rec.reps = 5
    db.update_collocation(item)


def _id_of(db, text: str) -> int:
    with db._get_conn() as conn:
        return conn.execute("SELECT id FROM collocations WHERE text = ?", (text,)).fetchone()[0]


def _caps(db, *, new_cap: int = 0, review_cap: int = 10) -> None:
    db.set_anki_state_cache("daily_new_cap", str(new_cap))
    db.set_anki_state_cache("daily_review_cap", str(review_cap))


#: One sentence carrying BOTH surfaces of the same card — the production shape.
BOTH_SURFACES = "Jeg fant en mappe og mappen var tom"


class TestTwoSurfacesOfOneCardAreOneCard:
    """The `mappe`/`mappen` incident, pinned end to end."""

    async def test_the_grade_page_shows_the_card_once(self):
        """The visible half: the duplicated row on screen."""
        db = _setup_no_lesson(BOTH_SURFACES)
        _seed_review_card(db, "mappe", "folder", _noun_inflections("mappe", "mappen"))
        _caps(db)
        card_id = _id_of(db, "mappe")

        rows = [r for r in (await grade_plan("lesson-1"))["cards"] if r["item_id"] == card_id]
        assert [(r["text"], r["direction"]) for r in rows] == [("mappe", "recognition")]

    async def test_a_new_card_under_two_surfaces_spends_one_introduction(self):
        """The budget half. Read twice, a NEW card would be charged twice.

        The cap is large enough that every candidate is live, so what the pool
        charged is exactly what it leaves the sentence suggestions: one slot
        for each creation and one for `mappe`.
        """
        db = _setup_no_lesson(BOTH_SURFACES)
        _seed_review_card(db, "mappe", "folder", _noun_inflections("mappe", "mappen"), new=True)
        _caps(db, new_cap=20)

        plan = await grade_plan("lesson-1")
        words = plan["suggestions"]["words"]
        assert all(w["will_create"] for w in words), "premise: the cap reaches every candidate"
        assert not {"mappe", "mappen"} & {w["key"] for w in words}, "the card is not a suggestion"
        assert plan["suggestions"]["sentence_budget"] == 20 - len(words) - 1


class TestTheStoredLemmaWins:
    """WHICH of the two keys wins — the user's explicit call, 2026-09-15.

    With the sentence inverted, ``mappen`` is seen first, so "first in
    candidate order" and "the key matching the card's stored lemma" disagree,
    which is the only arrangement that can tell them apart. The stored lemma
    must win: ``mappe`` is the headword the deck itself uses, and it is the
    word whose frequency ranks the card in the day's introduction pool.
    """

    def test_the_stored_lemma_wins_even_when_it_appears_second(self):
        from app.api.srs import _lemmas_losing_a_shared_card
        from app.srs.database import SRSDatabase

        db = SRSDatabase(":memory:")
        _seed_review_card(db, "mappe", "folder", _noun_inflections("mappe", "mappen"))
        card = (_id_of(db, "mappe"), db.get_collocation("mappe"))
        resolved = {"mappen": card, "mappe": card}  # first-seen order: mappen

        assert _lemmas_losing_a_shared_card(resolved, {"mappen": "mappen", "mappe": "mappe"}) == {"mappen"}
        # Control: with no key naming the stored lemma, first-seen wins.
        assert _lemmas_losing_a_shared_card(resolved, {"mappen": "mappen", "mappe": "mapp"}) == {"mappe"}
