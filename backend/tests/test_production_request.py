"""Make a production card, per word (tunatale-dvdm.4; owner 2026-09-29, re-confirmed 2026-12-14).

The reader's dashed "no card" produce rail offers *Make a production card*. The tap
cannot write the card itself: the collection is read at sync time only, never on a
request path. So the tap records a REQUEST (``production_requests``, TT-only), and
the sync's existing production mint (``promote_production_cards``) serves it:

- a requested word is a mint candidate even when its recognition has not
  graduated (the forward trigger waits for graduation; the request is the
  learner saying "now");
- requested words head the mint queue, ahead of the deck-order backlog;
- everything else is the mint's own: the pre-staged image or the cloze route, the
  10-per-sync budget, a notetype that can carry the card. The card arrives NEW, and
  the Layer 65 gate still holds it until its recognition graduates.

Eligibility is the mint's own predicate minus the graduation clause, so a word the
button is offered for is exactly a word the mint would serve.
"""

from __future__ import annotations

from datetime import datetime

import pytest
from httpx import ASGITransport, AsyncClient

from app.common.guid import compute_guid
from app.languages import get_language
from app.main import app
from app.models.srs_item import Direction, DirectionState, SRSState
from app.models.syntactic_unit import SyntacticUnit
from app.plugins.anki_sync.sync_writer import _PRODUCTION_BAND_FLOOR
from app.srs.anki_mirror.rollover import anki_today, due_at_rollover_utc
from app.srs.database import SRSDatabase
from app.storage.store import ContentStore

LANG = "no"


def _word(
    db: SRSDatabase,
    word: str,
    *,
    note_id: int | None,
    state: SRSState = SRSState.NEW,
    with_production: bool = False,
) -> int:
    unit = SyntacticUnit(
        text=word, translation=word + "-en", word_count=1, difficulty=1, source="anki", frequency=0, disambig_key="noun"
    )
    directions = {
        Direction.RECOGNITION: DirectionState(
            direction=Direction.RECOGNITION,
            due_at=due_at_rollover_utc(anki_today()),
            state=state,
            reps=9 if state is SRSState.REVIEW else 0,
            anki_card_id=None if note_id is None else note_id // 1000,
            last_review=datetime.fromisoformat("2026-08-01T12:00:00+00:00") if state is SRSState.REVIEW else None,
        )
    }
    if with_production:
        directions[Direction.PRODUCTION] = DirectionState(
            direction=Direction.PRODUCTION, due_at=due_at_rollover_utc(anki_today()), state=SRSState.NEW
        )
    return db.upsert_by_guid(unit, LANG, directions, anki_note_id=note_id)


@pytest.fixture
def db() -> SRSDatabase:
    d = SRSDatabase(":memory:")
    yield d
    d.close()


def _queue(db: SRSDatabase) -> list[str]:
    return [c.item.syntactic_unit.text for c in db.list_words_awaiting_production(limit=50)]


class TestRequest:
    def test_an_unstarted_word_is_not_awaiting_until_requested(self, db) -> None:
        """Control first: the forward trigger waits for a graduated recognition."""
        cid = _word(db, "hus", note_id=1_000_000)
        assert _queue(db) == []
        assert db.count_words_awaiting_production() == 0

        assert db.request_production(cid) == "requested"

        assert _queue(db) == ["hus"]
        assert db.count_words_awaiting_production() == 1

    def test_a_requested_word_heads_the_queue_ahead_of_deck_order(self, db) -> None:
        _word(db, "være", note_id=1_000_000, state=SRSState.REVIEW)
        _word(db, "og", note_id=2_000_000, state=SRSState.REVIEW)
        late = _word(db, "bokhylle", note_id=9_000_000)
        assert _queue(db) == ["være", "og"]

        db.request_production(late)

        assert _queue(db) == ["bokhylle", "være", "og"]

    def test_requests_are_served_in_the_order_they_were_made(self, db) -> None:
        a = _word(db, "aa", note_id=1_000_000)
        b = _word(db, "bb", note_id=2_000_000)
        db.request_production(b)
        db.request_production(a)
        assert _queue(db) == ["bb", "aa"]

    def test_a_second_tap_records_nothing_new(self, db) -> None:
        cid = _word(db, "hus", note_id=1_000_000)
        assert db.request_production(cid) == "requested"
        assert db.request_production(cid) == "already_requested"
        with db._get_conn() as conn:
            assert conn.execute("SELECT COUNT(*) FROM production_requests").fetchone()[0] == 1
        assert _queue(db) == ["hus"]

    def test_a_word_with_a_production_card_is_not_eligible(self, db) -> None:
        cid = _word(db, "hus", note_id=1_000_000, with_production=True)
        assert db.request_production(cid) == "ineligible"
        with db._get_conn() as conn:
            assert conn.execute("SELECT COUNT(*) FROM production_requests").fetchone()[0] == 0

    def test_a_word_with_no_anki_note_is_not_eligible(self, db) -> None:
        """The mint adds a card to the word's note; with no note there is nothing to add to."""
        cid = _word(db, "hus", note_id=None)
        assert db.request_production(cid) == "ineligible"

    def test_a_word_a_live_cloze_already_serves_is_not_eligible(self, db) -> None:
        cid = _word(db, "til", note_id=1_000_000)
        db.add_collocation(
            SyntacticUnit(
                text="til",
                translation="to",
                word_count=1,
                difficulty=1,
                source="listen",
                lemma="til",
                card_type="cloze",
                source_sentence="Jeg går til butikken.",
            ),
            language_code=LANG,
        )
        cloze_id = db.get_collocation_id_by_guid(compute_guid("til", LANG, ""))
        db.set_base_collocation_id(cloze_id, cid)
        assert db.request_production(cid) == "ineligible"

    @pytest.mark.parametrize("state", [SRSState.SUSPENDED, SRSState.BURIED])
    def test_a_suspended_or_buried_word_is_not_offered(self, db, state) -> None:
        """Owner 2026-12-14 (F4): a word set aside or hidden for today gets no button."""
        cid = _word(db, "hus", note_id=1_000_000, state=state)
        assert cid not in db.production_request_states()
        assert db.request_production(cid) == "ineligible"

    @pytest.mark.parametrize("state", [SRSState.KNOWN, SRSState.LEARNING, SRSState.REVIEW])
    def test_a_known_learning_or_review_word_is_offered(self, db, state) -> None:
        cid = _word(db, "hus", note_id=1_000_000, state=state)
        assert db.production_request_states() == {cid: False}

    def test_a_declined_request_is_neither_offered_nor_a_candidate(self, db) -> None:
        """A request the mint can never serve (no production template) ends; it does not stay 'asked'."""
        cid = _word(db, "hus", note_id=1_000_000)
        db.request_production(cid)
        db.decline_production_request(cid)
        assert db.production_request_states() == {}
        assert _queue(db) == []
        assert db.request_production(cid) == "ineligible"

    def test_an_unknown_id_is_missing(self, db) -> None:
        assert db.request_production(424242) == "missing"

    def test_request_states_name_only_eligible_words(self, db) -> None:
        asked = _word(db, "hus", note_id=1_000_000)
        open_ = _word(db, "bil", note_id=2_000_000)
        has_prod = _word(db, "katt", note_id=3_000_000, with_production=True)
        db.request_production(asked)

        assert db.production_request_states() == {asked: True, open_: False}
        assert has_prod not in db.production_request_states()


def _sync_fixture(tmp_path):
    from tests.test_anki_promote_production import _make_conn

    conn = _make_conn()
    db = SRSDatabase(":memory:")
    media = tmp_path / "collection.media"
    media.mkdir()
    return conn, db, media


def _new_recognition(conn, note_id: int) -> None:
    """Make the note's recognition card NEW in the collection, at a deck position."""
    conn.execute("UPDATE cards SET type = 0, queue = 0, due = 2259, ivl = 0, reps = 0 WHERE nid = ?", (note_id,))
    conn.commit()


def _min_new_due(conn, exclude_nid: int) -> int:
    return conn.execute("SELECT MIN(due) FROM cards WHERE type = 0 AND nid != ?", (exclude_nid,)).fetchone()[0]


def _request_rows(db: SRSDatabase) -> int:
    with db._get_conn() as conn:
        return conn.execute("SELECT COUNT(*) FROM production_requests").fetchone()[0]


class TestSyncServesARequest:
    """Owner 2026-12-14 after the PR #582 review: a tap BRINGS THE WORD FORWARD.

    The sync moves the word's recognition card to the front of the new queue and
    mints its production card right behind it (``base + ord``, the shape every
    TT-added note has), never into the reserved band, which would put a card for a
    never-seen word ahead of the deck in Anki while TT's Layer 65 gate holds it
    (review F1), and behind 1,199 band cards in both apps (F2).
    """

    async def test_a_new_word_comes_to_the_front_with_its_production_card_behind_it(self, tmp_path) -> None:
        from tests.test_anki_promote_production import _add_note, _add_word, _make_sync, _prod_cards

        conn, db, media = _sync_fixture(tmp_path)
        # Control population: a graduated word, minted by deck order into the band.
        grad_card = _add_note(conn, 900, "bil", "car")
        _add_word(db, "bil", "car", note_id=900, card_id=grad_card)
        card_id = _add_note(conn, 1000, "hus", "house")
        _new_recognition(conn, 1000)
        coll_id = _add_word(db, "hus", "house", note_id=1000, card_id=card_id, state=SRSState.NEW)
        db.request_production(coll_id)

        report = await _make_sync(conn, db, media).promote_production_cards()

        assert report.minted == 2
        band_due = _prod_cards(conn, 900)[0]["due"]
        assert _PRODUCTION_BAND_FLOOR <= band_due < 0  # the control went into the band
        rec_due = conn.execute("SELECT due FROM cards WHERE id = ?", (card_id,)).fetchone()[0]
        prod = _prod_cards(conn, 1000)[0]
        assert rec_due < band_due, "the requested word's recognition is not at the front"
        assert rec_due < _min_new_due(conn, exclude_nid=1000)
        assert prod["due"] == rec_due + prod["ord"], "production does not sit right behind recognition"
        assert prod["usn"] == -1
        rec_row = conn.execute("SELECT usn FROM cards WHERE id = ?", (card_id,)).fetchone()
        assert rec_row[0] == -1
        # TT mirrors both positions at once, and the request is served.
        item = db.get_collocation_by_id(coll_id)[1]
        assert item.directions[Direction.RECOGNITION].anki_due == rec_due
        assert item.directions[Direction.PRODUCTION].anki_due == prod["due"]
        assert item.directions[Direction.PRODUCTION].state is SRSState.NEW
        assert _request_rows(db) == 0
        assert db.production_request_states() == {}

    async def test_a_graduated_word_gets_its_production_card_at_the_front(self, tmp_path) -> None:
        from tests.test_anki_promote_production import _add_note, _add_word, _make_sync, _prod_cards

        conn, db, media = _sync_fixture(tmp_path)
        other = _add_note(conn, 900, "bil", "car")
        _add_word(db, "bil", "car", note_id=900, card_id=other)
        card_id = _add_note(conn, 1000, "hus", "house")
        coll_id = _add_word(db, "hus", "house", note_id=1000, card_id=card_id)  # recognition REVIEW
        db.request_production(coll_id)

        await _make_sync(conn, db, media).promote_production_cards()

        prod_due = _prod_cards(conn, 1000)[0]["due"]
        assert prod_due < _PRODUCTION_BAND_FLOOR, "the requested card went into the band"
        assert prod_due < _min_new_due(conn, exclude_nid=1000)
        # A graduated recognition card keeps its schedule: no position is written to it.
        assert conn.execute("SELECT type, due FROM cards WHERE id = ?", (card_id,)).fetchone()[:] == (2, 900)

    async def test_a_word_with_no_staged_picture_waits_a_sync_and_stays_asked(self, tmp_path) -> None:
        """The 1,384-of-1,388 shape (review F3): no picture yet, so the first sync cannot mint it."""
        from app.cards.media.vocab_media import store_tt_media
        from tests.test_anki_promote_production import _add_note, _add_word, _make_sync, _prod_cards, _staged_image

        conn, db, media = _sync_fixture(tmp_path)
        card_id = _add_note(conn, 1000, "hus", "house")
        _new_recognition(conn, 1000)
        coll_id = _add_word(db, "hus", "house", note_id=1000, card_id=card_id, state=SRSState.NEW, image=False)
        db.request_production(coll_id)

        first = await _make_sync(conn, db, media).promote_production_cards()
        assert (first.minted, first.awaiting_image) == (0, 1)
        assert _prod_cards(conn, 1000) == []
        assert db.production_request_states() == {coll_id: True}
        # The rec card is not moved until the card can be made: bringing the word
        # forward without its production card would serve only half the ask.
        assert conn.execute("SELECT due FROM cards WHERE id = ?", (card_id,)).fetchone()[0] == 2259

        filename, data = _staged_image("hus", "house")
        store_tt_media(db, coll_id, "image", filename, data)  # what the pre-stage does after the sync
        second = await _make_sync(conn, db, media).promote_production_cards()
        assert second.minted == 1
        assert len(_prod_cards(conn, 1000)) == 1

    async def test_a_request_the_notetype_cannot_carry_is_declined(self, tmp_path) -> None:
        from tests.test_anki_promote_production import BASIC_MID, _add_note, _add_word, _make_sync

        conn, db, media = _sync_fixture(tmp_path)
        card_id = _add_note(conn, 1000, "hus", "house", mid=BASIC_MID)
        coll_id = _add_word(db, "hus", "house", note_id=1000, card_id=card_id, state=SRSState.NEW)
        db.request_production(coll_id)

        report = await _make_sync(conn, db, media).promote_production_cards()

        assert report.no_template == 1
        assert db.production_request_states() == {}
        assert db.count_words_awaiting_production() == 0

    async def test_a_word_routed_to_a_cloze_clears_its_request_and_comes_forward(self, tmp_path) -> None:
        """The cloze route serves the ask too; the row must not revive when that cloze is retired (F5)."""
        from tests.test_anki_promote_production import NOUN_TABLE, _add_note, _add_word, _make_sync

        conn, db, media = _sync_fixture(tmp_path)
        _add_note(conn, 900, "bil", "car")
        conn.execute("UPDATE cards SET type = 0, queue = 0, due = 1518 WHERE nid = 900")  # a deck word, new
        card_id = _add_note(
            conn,
            1000,
            "valp",
            "puppy",
            examples="Valpen er veldig leken (<i>The puppy is very playful</i>)",
            inflections=NOUN_TABLE,
        )
        _new_recognition(conn, 1000)
        coll_id = _add_word(db, "valp", "puppy", note_id=1000, card_id=card_id, state=SRSState.NEW, unpicturable=True)
        db.request_production(coll_id)

        report = await _make_sync(conn, db, media).promote_production_cards()

        assert report.clozed == 1
        assert _request_rows(db) == 0
        rec_due = conn.execute("SELECT due FROM cards WHERE id = ?", (card_id,)).fetchone()[0]
        assert rec_due < _min_new_due(conn, exclude_nid=1000)
        assert db.get_collocation_by_id(coll_id)[1].directions[Direction.RECOGNITION].anki_due == rec_due

    async def test_a_graduated_word_routed_to_a_cloze_keeps_its_recognition_schedule(self, tmp_path) -> None:
        """A recognition card that is not new is never given a position (due is a schedule there)."""
        from tests.test_anki_promote_production import NOUN_TABLE, _add_note, _add_word, _make_sync

        conn, db, media = _sync_fixture(tmp_path)
        card_id = _add_note(
            conn,
            1000,
            "valp",
            "puppy",
            examples="Valpen er veldig leken (<i>The puppy is very playful</i>)",
            inflections=NOUN_TABLE,
        )
        coll_id = _add_word(db, "valp", "puppy", note_id=1000, card_id=card_id, unpicturable=True)
        db.request_production(coll_id)

        report = await _make_sync(conn, db, media).promote_production_cards()

        assert report.clozed == 1
        assert _request_rows(db) == 0
        assert conn.execute("SELECT type, due FROM cards WHERE id = ?", (card_id,)).fetchone()[:] == (2, 900)

    async def test_a_cloze_served_word_with_no_recognition_card_id_moves_nothing(self, tmp_path) -> None:
        from tests.test_anki_promote_production import NOUN_TABLE, _add_note, _add_word, _make_sync

        conn, db, media = _sync_fixture(tmp_path)
        _add_note(
            conn,
            1000,
            "valp",
            "puppy",
            examples="Valpen er veldig leken (<i>The puppy is very playful</i>)",
            inflections=NOUN_TABLE,
        )
        coll_id = _add_word(db, "valp", "puppy", note_id=1000, card_id=None, state=SRSState.NEW, unpicturable=True)
        db.request_production(coll_id)

        report = await _make_sync(conn, db, media).promote_production_cards()

        assert report.clozed == 1
        assert _request_rows(db) == 0
        assert conn.execute("SELECT due FROM cards WHERE nid = 1000").fetchone()[0] == 900


class TestApi:
    @pytest.fixture(autouse=True)
    def _app(self):
        self.db = SRSDatabase(":memory:")
        store = ContentStore(":memory:")
        app.state.srs_db = self.db
        app.state.content_store = store
        app.state.language = get_language(LANG)
        yield
        self.db.close()
        store.close()
        for attr in ("srs_db", "content_store", "language"):
            if hasattr(app.state, attr):
                delattr(app.state, attr)

    async def _post(self, item_id: int):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            return await client.post(f"/api/srs/items/{item_id}/request-production")

    async def test_requests_then_reports_already_requested(self) -> None:
        cid = _word(self.db, "hus", note_id=1_000_000)
        first = await self._post(cid)
        assert first.status_code == 200
        assert first.json() == {"status": "requested"}
        second = await self._post(cid)
        assert second.status_code == 200
        assert second.json() == {"status": "already_requested"}

    async def test_refuses_a_word_that_has_a_production_card(self) -> None:
        cid = _word(self.db, "hus", note_id=1_000_000, with_production=True)
        response = await self._post(cid)
        assert response.status_code == 409

    async def test_unknown_item_is_404(self) -> None:
        response = await self._post(99999)
        assert response.status_code == 404
