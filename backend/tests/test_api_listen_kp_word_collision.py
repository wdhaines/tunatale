"""A single-word key phrase and its lemma row are ONE card, not two.

Today the Grade page reads ``_build_listen_plan``, whose key-phrase pass claims
a card before the word pass, and ``srs_grade._lesson_cards``, where a phrase wins
a shared card: one Grade row, and a NEW card charged one introduction. The
history below is the retired listen preview's.

`get_listen_preview` built its rows in two independent passes — one over the
lesson's lemmas, one over ``lesson.key_phrases`` — and nothing reconciled them.
They cannot normally collide, because a curriculum lesson's key phrases are
multi-word (``spor i snøen``) and a lemma row is a single word. **A review
session breaks that assumption**: its key phrases are not phrases at all, they
are individual vocabulary items drawn from the deck, so every single-word key
phrase that is also a tracked lemma in the dialogue produced two rows for the
same card (measured on the live `no` deck 2026-09-05: ``dessuten`` and
``derimot``, both `item_id` 1570 / 1526, once as ``kind: "word"`` and once as
``kind: "kp"``).

The visible half is a duplicated row. The half that loses data is the commit:
both rows are sent — `word_ratings` and `kp_ratings` are separate maps — and
`mark_lesson_listened` runs the word pass before the key-phrase pass, both
staging against one ``pending_listen_grades`` row whose
``ON CONFLICT … DO UPDATE`` (db_pending_grades.py) makes the later write win
silently. Worse, a *confirmed* word row is APPLIED while the key-phrase row is
then STAGED: one card both reviewed and re-asked, which is exactly the
double-question the pending bucket exists to remove.

**The key-phrase row survives** (user's call, 2026-09-05): it carries the
better label, and it is the row a review session is actually about.

Identity is the resolved collocation id, never the text — see
``test_multi_word_key_phrase_does_not_swallow_its_own_words``, which is the
control that fails if the dedupe is ever rewritten as a text/substring match.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from app.main import app
from app.models.lesson import KeyPhraseInfo, Lesson, Phrase, Section, SectionType
from app.models.srs_item import Direction, SRSState
from app.models.syntactic_unit import SyntacticUnit
from tests._helpers.api_app_state import _clean_app_state  # noqa: F401
from tests._helpers.listen_plan import grade_plan


def _setup_lesson(phrase_text: str, key_phrases: list[KeyPhraseInfo]):
    from app.srs.database import SRSDatabase
    from app.storage.store import ContentStore

    lesson = Lesson(
        title="Review session",
        language_code="sl",
        sections=[
            Section(
                section_type=SectionType.NATURAL_SPEED,
                phrases=[
                    Phrase(
                        text=phrase_text,
                        voice_id="female-1",
                        language_code="sl",
                        role="female-1",
                    ),
                ],
            )
        ],
        key_phrases=key_phrases,
    )
    db = SRSDatabase(":memory:")
    store = ContentStore(":memory:")
    store.save_lesson("lesson-1", "curriculum-1", 1, lesson)
    app.state.srs_db = db
    app.state.content_store = store
    return db


def _seed_review_due(db, text: str, *, days_overdue: int = 1) -> None:
    """A tracked vocab card whose recognition is REVIEW and past due.

    due_at follows the day-level 04:00-UTC convention (rollover.py::
    due_at_rollover_utc); an instant-flavored seed (now - Nh) crosses the UTC
    date line past 20:00 local and misreads as "ahead".
    """
    from app.srs.anki_mirror.rollover import anki_today, due_at_rollover_utc

    unit = SyntacticUnit(
        text=text,
        translation=f"t-{text}",
        word_count=len(text.split()),
        difficulty=1,
        source="test",
    )
    db.add_collocation(unit, language_code="sl")
    item = db.get_collocation(text)
    rec = item.directions[Direction.RECOGNITION]
    rec.state = SRSState.REVIEW
    rec.last_review = datetime.now(UTC) - timedelta(days=5)
    rec.due_at = due_at_rollover_utc(anki_today() - timedelta(days=days_overdue))
    rec.reps = 5
    db.update_collocation(item)


def _kinds(cards: list[dict], text: str) -> list[str]:
    """The kind of every Grade row for *text* (one per gradable direction)."""
    return [r["kind"] for r in cards if r["text"] == text]


class TestOneCardOneRow:
    async def test_single_word_key_phrase_renders_once_as_a_phrase(self):
        """The whole bug, at the row the learner sees."""
        db = _setup_lesson("Ampak derimot je bilo drugace", [KeyPhraseInfo(phrase="derimot", translation="however")])
        _seed_review_due(db, "derimot")

        assert _kinds((await grade_plan("lesson-1"))["cards"], "derimot") == ["phrase"]

    async def test_multi_word_key_phrase_does_not_swallow_its_own_words(self):
        """THE CONTROL. Identity is the collocation id, not the text.

        `ta hensyn` and `hensyn` are two cards and two rows. A dedupe written as
        a text or substring match passes every other test in this file and fails
        this one.
        """
        db = _setup_lesson(
            "Moramo ta hensyn in hensyn",
            [KeyPhraseInfo(phrase="ta hensyn", translation="take into account")],
        )
        _seed_review_due(db, "ta hensyn")
        _seed_review_due(db, "hensyn")

        cards = (await grade_plan("lesson-1"))["cards"]
        assert _kinds(cards, "ta hensyn") == ["phrase"]
        assert _kinds(cards, "hensyn") == ["word"]

    async def test_untracked_word_still_offers_a_create_row(self):
        """A key phrase with no card claims nothing.

        `get_collocation` returns None, so the key-phrase pass claims nothing;
        the lemma must still be offered for creation. Guards the dedupe against
        suppressing a suggestion for a card that does not exist.
        """
        _setup_lesson("Ampak derimot je bilo drugace", [KeyPhraseInfo(phrase="derimot", translation="however")])

        words = (await grade_plan("lesson-1"))["suggestions"]["words"]
        assert "derimot" in {w["key"] for w in words}

    async def test_a_new_shared_card_spends_one_introduction(self):
        """Claimed by the phrase, a NEW card is charged once, not once per pass.

        The cap reaches every candidate, so what the pool charged is what it
        leaves the sentence suggestions: one slot per creation and one for
        `derimot`.
        """
        db = _setup_lesson("Ampak derimot je bilo drugace", [KeyPhraseInfo(phrase="derimot", translation="however")])
        unit = SyntacticUnit(text="derimot", translation="however", word_count=1, difficulty=1, source="test")
        db.add_collocation(unit, language_code="sl")
        stamp = (datetime.now(UTC) - timedelta(days=7)).strftime("%Y-%m-%d %H:%M:%S")
        with db._get_conn() as conn:
            conn.execute("UPDATE collocations SET created_at = ?", (stamp,))
        db.set_anki_state_cache("daily_new_cap", "20")

        plan = await grade_plan("lesson-1")
        words = plan["suggestions"]["words"]
        assert all(w["will_create"] for w in words), "premise: the cap reaches every candidate"
        assert "derimot" not in {w["key"] for w in words}
        assert plan["suggestions"]["sentence_budget"] == 20 - len(words) - 1
