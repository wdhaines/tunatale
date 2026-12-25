"""A listen grades the PHRASE card a word sits inside, not the word's own card.

bd tunatale-ceuc, slice 2. The live case: Norwegian ``gang`` is one card,
"hall", and ``med en gang`` ("at once") is another. The reader has always shown
``med en gang`` as one span carrying the phrase card. A listen did not look at
spans at all: it counted lemmas across the lesson, so every ``med en gang``
graded the "hall" card, and the phrase card — the one the line is actually
about — was never graded by a listen unless the lesson named it a key phrase.
Measured on the live decks 2026-10-06: 0 of 75 Norwegian key phrases have a
card, while 5 of 11 lessons use ``gang`` only inside a phrase card.

The rule, decided with the user:
- An occurrence inside a matched phrase card is not an occurrence of the single
  word. A word the lesson uses ONLY that way is neither graded nor offered for
  creation; a word it also uses on its own is graded as before.
- The phrase card is graded instead, and when phrases nest it is the OUTERMOST
  one — which is what the reader's span already is (``match_spans`` is greedy
  longest-first).

Assertions read both the Grade plan and the Save, so what the page shows and
what a Save does cannot drift apart (the 6a5c718 class).
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from httpx import ASGITransport, AsyncClient

from app.main import app
from app.models.lesson import KeyPhraseInfo, Lesson, Phrase, Section, SectionType
from app.models.srs_item import Direction, SRSState
from app.models.syntactic_unit import SyntacticUnit
from app.srs.anki_mirror.rollover import anki_today, due_at_rollover_utc
from tests._helpers.api_app_state import _clean_app_state  # noqa: F401
from tests._helpers.listen_plan import grade_plan, suggested_words


def _setup_lesson(lines: list[str], key_phrases: list[KeyPhraseInfo] | None = None):
    from app.srs.database import SRSDatabase
    from app.storage.store import ContentStore

    lesson = Lesson(
        title="Day 1",
        language_code="no",
        sections=[
            Section(
                section_type=SectionType.NATURAL_SPEED,
                phrases=[Phrase(text=t, voice_id="female-1", language_code="no", role="female-1") for t in lines],
            )
        ],
        key_phrases=key_phrases or [],
    )
    db = SRSDatabase(":memory:")
    store = ContentStore(":memory:")
    store.save_lesson("lesson-1", "curriculum-1", 1, lesson)
    app.state.srs_db = db
    app.state.content_store = store
    # No creations unless a test asks: the cards under test are all tracked.
    db.set_anki_state_cache("daily_new_cap", "0")
    db.set_anki_state_cache("daily_review_cap", "50")
    return db


def _seed_review_due(db, text: str, translation: str) -> int:
    """A tracked card whose recognition is REVIEW and past due; returns its id.

    due_at follows the 04:00-UTC day convention (rollover.py::
    due_at_rollover_utc) — an instant-flavoured seed misreads near midnight.
    """
    unit = SyntacticUnit(
        text=text, translation=translation, word_count=len(text.split()), difficulty=1, source="test", lemma=text
    )
    db.add_collocation(unit, language_code="no")
    item = db.get_collocation(text)
    rec = item.directions[Direction.RECOGNITION]
    rec.state = SRSState.REVIEW
    rec.last_review = datetime.now(UTC) - timedelta(days=5)
    rec.due_at = due_at_rollover_utc(anki_today() - timedelta(days=1))
    rec.reps = 5
    db.update_collocation(item)
    coll_id = db.get_collocation_id_by_guid(item.guid)
    assert coll_id is not None
    return coll_id


async def _grade_rows() -> list[dict]:
    return (await grade_plan("lesson-1"))["cards"]


async def _save(payload: dict | None = None) -> dict:
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.post("/api/srs/content/lesson-1/grade", json=payload or {})
    assert resp.status_code == 200
    return resp.json()


class TestWordInsideAPhraseCard:
    async def test_premise_the_reader_shows_the_phrase_as_one_span(self):
        """If THIS fails the seed is wrong — fix the setup, not the rule."""
        db = _setup_lesson(["Kom med en gang"])
        _seed_review_due(db, "gang", "hall")
        phrase_id = _seed_review_due(db, "med en gang", "at once")

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            resp = await client.get("/api/srs/content/lesson-1/transcript")
        words = resp.json()["dialogue_lines"][0]["words"]
        assert [w["collocation_span_id"] for w in words] == [None, phrase_id, phrase_id, phrase_id]

    async def test_the_grade_page_shows_the_phrase_row_and_not_the_word_row(self):
        db = _setup_lesson(["Kom med en gang"])
        _seed_review_due(db, "gang", "hall")
        phrase_id = _seed_review_due(db, "med en gang", "at once")

        rows = [(r["item_id"], r["kind"], r["text"], r["gloss"]) for r in await _grade_rows()]
        assert rows == [(phrase_id, "phrase", "med en gang", "at once")]


class TestCreationInsideAPhraseCard:
    async def test_an_untracked_word_used_only_inside_a_phrase_is_not_offered_for_creation(self):
        db = _setup_lesson(["Kom med en gang"])
        _seed_review_due(db, "med en gang", "at once")
        db.set_anki_state_cache("daily_new_cap", "10")

        creates = {w["text"] for w in await suggested_words("lesson-1")}
        data = await _save()

        assert creates == {"kom"}, "only the word outside the phrase is a creation candidate"
        assert data["created"] == 1
        assert db.get_collocation("gang") is None
        assert db.get_collocation("kom") is not None


class TestANewPhraseCardIsNotIntroducedByAListen:
    """A save reviews a matched phrase; it does not introduce one.

    On the key-phrase rails a NEW row LEADS the daily introduction budget, ahead
    of every frequency-ranked word. That is right for the few phrases a lesson
    is built around and wrong for any deck phrase a line happens to contain.
    """

    # "til slutt", NOT "i dag": the latter is in the plugin's multiword_traps
    # list, which already suppresses `dag` after `i` — the word test below
    # passed against the pre-change code for that reason alone.
    def _seed_new_phrase(self, db, text: str) -> int:
        unit = SyntacticUnit(text=text, translation="finally", word_count=2, difficulty=1, source="anki")
        db.add_collocation(unit, language_code="no")
        item = db.get_collocation(text)
        assert item.directions[Direction.RECOGNITION].state == SRSState.NEW
        # Backdated out of today's window: a card created today already holds a
        # budget slot and is introduced for free, which would make every budget
        # assertion below true whatever the code did.
        stamp = (datetime.now(UTC) - timedelta(days=3)).strftime("%Y-%m-%d %H:%M:%S")
        with db._get_conn() as conn:
            conn.execute("UPDATE collocations SET created_at = ? WHERE guid = ?", (stamp, item.guid))
            conn.commit()
        return db.get_collocation_id_by_guid(item.guid)

    async def test_a_new_matched_phrase_has_no_row_and_takes_no_budget(self):
        db = _setup_lesson(["Jeg kom til slutt"])
        phrase_id = self._seed_new_phrase(db, "til slutt")
        db.set_anki_state_cache("daily_new_cap", "1")

        live = [w["key"] for w in await suggested_words("lesson-1") if w["will_create"]]
        data = await _save()

        assert len(live) == 1, "the one slot goes to a word, not to the phrase"
        assert phrase_id not in {r["item_id"] for r in await _grade_rows()}
        assert data["created"] == 1
        assert db.get_collocation("til slutt").directions[Direction.RECOGNITION].state == SRSState.NEW

    async def test_a_lessons_own_new_key_phrase_still_leads_the_budget(self):
        """THE CONTROL: the exclusion is for matched phrases only."""
        db = _setup_lesson(["Jeg kom til slutt"], [KeyPhraseInfo(phrase="til slutt", translation="finally")])
        self._seed_new_phrase(db, "til slutt")
        db.set_anki_state_cache("daily_new_cap", "1")

        live = [w["key"] for w in await suggested_words("lesson-1") if w["will_create"]]
        data = await _save()

        assert live == [], "the key phrase took the one slot"
        assert data["created"] == 0
        assert db.get_collocation("til slutt").directions[Direction.RECOGNITION].state == SRSState.NEW, (
            "the slot is held, not spent: a Save does not introduce it"
        )


class TestASentenceCardIsNotAPhraseCard:
    """A sentence card's words are used in their own meanings, so it takes no span.

    The phrase rule is for `med en gang`, whose `gang` is not "hall". A drill card for the whole
    line `Unsa may ato?` hid each word's own marks in the reader and left the words out of the
    Grade page (owner, 2026-12-25: "I really want to see the individual words").
    """

    @staticmethod
    def _seed_sentence_card(db, text: str) -> None:
        unit = SyntacticUnit(
            text=text,
            translation="",
            word_count=len(text.split()),
            difficulty=1,
            source="course",
            card_type="cloze",
            source_sentence="{{c1::" + text + "}}",
            disambig_key="sent:wolff-01c:drill-2:2",
        )
        db.add_collocation(unit, language_code="no")

    async def test_the_reader_gives_each_word_its_own_marks(self):
        db = _setup_lesson(["Kom med en gang"])
        self._seed_sentence_card(db, "Kom med en gang")
        gang_id = _seed_review_due(db, "gang", "hall")

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            resp = await client.get("/api/srs/content/lesson-1/transcript")
        words = resp.json()["dialogue_lines"][0]["words"]
        assert [w["collocation_span_id"] for w in words] == [None] * 4
        assert words[3]["srs_item_id"] == gang_id

    async def test_a_phrase_card_inside_the_sentence_still_takes_its_span(self):
        db = _setup_lesson(["Kom med en gang"])
        self._seed_sentence_card(db, "Kom med en gang")
        phrase_id = _seed_review_due(db, "med en gang", "at once")

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            resp = await client.get("/api/srs/content/lesson-1/transcript")
        words = resp.json()["dialogue_lines"][0]["words"]
        assert [w["collocation_span_id"] for w in words] == [None, phrase_id, phrase_id, phrase_id]

    async def test_the_grade_page_counts_its_words(self):
        db = _setup_lesson(["Kom med en gang"])
        self._seed_sentence_card(db, "Kom med en gang")
        gang_id = _seed_review_due(db, "gang", "hall")
        db.set_anki_state_cache("daily_new_cap", "10")

        assert gang_id in {r["item_id"] for r in await _grade_rows()}
        assert "kom" in {w["text"] for w in await suggested_words("lesson-1")}

    async def test_a_phrase_card_with_a_key_of_another_kind_keeps_its_span(self):
        """Only a sentence card's key counts: 9 Norwegian and 327 Tagalog phrase cards carry a word class there."""
        db = _setup_lesson(["Kom med en gang"])
        phrase_id = _seed_review_due(db, "med en gang", "at once")
        with db._get_conn() as conn:
            conn.execute("UPDATE collocations SET disambig_key = 'adverb' WHERE id = ?", (phrase_id,))
            conn.commit()

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            resp = await client.get("/api/srs/content/lesson-1/transcript")
        words = resp.json()["dialogue_lines"][0]["words"]
        assert [w["collocation_span_id"] for w in words] == [None, phrase_id, phrase_id, phrase_id]
