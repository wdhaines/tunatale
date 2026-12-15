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

    def test_an_unknown_id_is_missing(self, db) -> None:
        assert db.request_production(424242) == "missing"

    def test_request_states_name_only_eligible_words(self, db) -> None:
        asked = _word(db, "hus", note_id=1_000_000)
        open_ = _word(db, "bil", note_id=2_000_000)
        has_prod = _word(db, "katt", note_id=3_000_000, with_production=True)
        db.request_production(asked)

        assert db.production_request_states() == {asked: True, open_: False}
        assert has_prod not in db.production_request_states()


async def test_a_requested_unstarted_word_is_minted_new_by_the_sync(tmp_path) -> None:
    """The request reaches Anki through the existing mint: a NEW production card on the word's note."""
    from tests.test_anki_promote_production import _add_note, _add_word, _make_conn, _make_sync, _prod_cards

    conn = _make_conn()
    card_id = _add_note(conn, 1000, "hus", "house")
    db = SRSDatabase(":memory:")
    coll_id = _add_word(db, "hus", "house", note_id=1000, card_id=card_id, state=SRSState.NEW)
    media = tmp_path / "collection.media"
    media.mkdir()

    before = await _make_sync(conn, db, media).promote_production_cards()
    assert (before.awaiting, before.minted) == (0, 0)  # control: unstarted words wait for graduation

    db.request_production(coll_id)
    report = await _make_sync(conn, db, media).promote_production_cards()

    assert (report.awaiting, report.minted) == (1, 1)
    cards = _prod_cards(conn, 1000)
    assert len(cards) == 1
    assert cards[0]["usn"] == -1
    prod = db.get_collocation_by_id(coll_id)[1].directions[Direction.PRODUCTION]
    assert prod.state is SRSState.NEW
    assert prod.anki_card_id == cards[0]["id"]
    # Served now: no longer eligible, no longer requested, and a rerun mints nothing.
    assert db.production_request_states() == {}
    again = await _make_sync(conn, db, media).promote_production_cards()
    assert (again.awaiting, again.minted) == (0, 0)
    assert len(_prod_cards(conn, 1000)) == 1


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
