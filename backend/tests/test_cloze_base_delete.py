"""Deleting a word whose row is a cloze's base (tunatale-fwzc).

``collocations.base_collocation_id`` has no ON DELETE action, so such a delete
raised ``FOREIGN KEY constraint failed``. From a grave that broke every later
sync: the grave stays in the collection, and honouring it is a sync's first
step. The cloze is its own Anki note, so it outlives its word, unlinked.

Rows 1-4 and 8 run the real ``run_full_sync`` end to end: the first two syncs
promote the word to a cloze and mint its note, nothing is hand-linked.
"""

from __future__ import annotations

import sqlite3

import pytest
from httpx import ASGITransport, AsyncClient

from app.main import app
from app.models.syntactic_unit import SyntacticUnit
from app.plugins.anki_sync import sync as sync_mod
from app.plugins.anki_sync.migrate_number_clozes import grave_cloze_note
from app.plugins.anki_sync.sync import run_full_sync
from app.srs.database import SRSDatabase
from tests._helpers.ui_cards import ui_cards_already_released
from tests.test_anki_promote_production import (
    DECK_NAME,
    LANG,
    SEED_NOTETYPE,
    _add_note,
    _add_word,
    _cloze_id,
    _make_conn,
    _make_sync,
    _prod_cards,
)


def _row(db: SRSDatabase, coll_id: int) -> dict | None:
    with db._get_conn() as conn:
        row = conn.execute("SELECT * FROM collocations WHERE id = ?", (coll_id,)).fetchone()
    return None if row is None else dict(row)


def _snapshot(db: SRSDatabase, coll_id: int) -> tuple:
    """Everything a delete of its word must leave alone on a cloze: all but the link."""
    row = _row(db, coll_id)
    assert row is not None
    row.pop("base_collocation_id")
    with db._get_conn() as conn:
        directions = [
            dict(d)
            for d in conn.execute(
                "SELECT * FROM collocation_directions WHERE collocation_id = ? ORDER BY direction", (coll_id,)
            )
        ]
    return row, directions


def _anki_rows(conn: sqlite3.Connection, note_id: int) -> tuple:
    return (
        [tuple(r) for r in conn.execute("SELECT * FROM notes WHERE id = ?", (note_id,))],
        [tuple(r) for r in conn.execute("SELECT * FROM cards WHERE nid = ?", (note_id,))],
        [
            tuple(r)
            for r in conn.execute("SELECT * FROM revlog WHERE cid IN (SELECT id FROM cards WHERE nid = ?)", (note_id,))
        ],
    )


class _Synced:
    """A collection where 'valp' got its cloze by promotion, and is fully synced."""

    def __init__(self, tmp_path) -> None:
        self.log = tmp_path / "sync.log"
        self.conn = _make_conn()
        # real Anki's decks has it; the deck-config refreshes read it
        self.conn.execute("ALTER TABLE decks ADD COLUMN kind BLOB")
        self.conn.execute(
            "CREATE TABLE graves (oid INTEGER NOT NULL, type INTEGER NOT NULL, usn INTEGER NOT NULL,"
            " PRIMARY KEY (oid, type))"
        )
        self.db = SRSDatabase(":memory:")
        ui_cards_already_released(self.db, LANG)
        # Enough plain words that one deletion stays far from the orphan threshold.
        self.plain = []
        for n, word in enumerate(("bil", "hus", "katt", "bok", "fisk", "sol")):
            card = _add_note(self.conn, 2000 + n, word, f"w{n}")
            self.plain.append(_add_word(self.db, word, f"w{n}", note_id=2000 + n, card_id=card, with_production=True))
            self.conn.execute(
                "INSERT INTO cards SELECT id + 1, nid, did, 1, mod, usn, 0, 0, 1, 0, 0, 0, 0, 0, 0, 0, 0, ''"
                " FROM cards WHERE id = ?",
                (card,),
            )
        card = _add_note(
            self.conn, 1000, "valp", "puppy", examples="En valp er veldig leken (<i>A puppy is very playful</i>)"
        )
        self.base = _add_word(self.db, "valp", "puppy", note_id=1000, card_id=card, unpicturable=True)

    async def sync(self):
        sync = _make_sync(self.conn, self.db)
        return await run_full_sync(
            sync, self.conn, self.db, deck_name=DECK_NAME, model_name=SEED_NOTETYPE, sync_log_path=self.log
        )

    async def settle(self) -> None:
        await self.sync()  # promotes: the cloze row, linked
        await self.sync()  # mints its note
        await self.sync()
        self.cloze = _cloze_id(self.db, "valp")
        row = _row(self.db, self.cloze)
        assert row["base_collocation_id"] == self.base
        self.cloze_note = row["anki_note_id"]
        assert self.cloze_note is not None
        # A reviewed card with a revlog row, so "unchanged" has history to lose.
        card_id = self.conn.execute("SELECT id FROM cards WHERE nid = ?", (self.cloze_note,)).fetchone()[0]
        self.conn.execute(
            "UPDATE cards SET type = 2, queue = 2, due = 900, ivl = 30, factor = 2500, reps = 22 WHERE id = ?",
            (card_id,),
        )
        self.conn.execute("INSERT INTO revlog VALUES (1754000000000, ?, 0, 3, 30, 10, 2500, 4000, 1)", (card_id,))
        self.conn.commit()
        await self.sync()
        await self.sync()

    def grave(self, note_id: int) -> None:
        grave_cloze_note(self.conn, note_id)
        self.conn.commit()


@pytest.fixture
async def synced(tmp_path, monkeypatch):
    monkeypatch.setattr(sync_mod.settings, "target_language", LANG)
    s = _Synced(tmp_path)
    await s.settle()
    yield s
    s.db.close()
    s.conn.close()


class TestGraveSync:
    async def test_row1_the_word_goes_and_its_cloze_stays_unlinked(self, synced) -> None:
        before, anki_before = _snapshot(synced.db, synced.cloze), _anki_rows(synced.conn, synced.cloze_note)
        assert before[1][0]["reps"] == 22 and anki_before[2], "the cloze must have history to lose"
        synced.grave(1000)

        await synced.sync()

        assert _row(synced.db, synced.base) is None
        assert _row(synced.db, synced.cloze)["base_collocation_id"] is None
        assert _snapshot(synced.db, synced.cloze) == before
        assert not before[0]["dirty_fields"] and not any(d["dirty_fsrs"] for d in before[1])
        assert _anki_rows(synced.conn, synced.cloze_note) == anki_before

    async def test_row2_word_and_cloze_both_graved(self, synced) -> None:
        synced.grave(1000)
        synced.grave(synced.cloze_note)
        await synced.sync()
        assert _row(synced.db, synced.base) is None
        assert _row(synced.db, synced.cloze) is None

    async def test_row3_only_the_cloze_graved(self, synced) -> None:
        before = _row(synced.db, synced.base)
        synced.grave(synced.cloze_note)
        # Not a whole sync: its promotion phase would give the word a new cloze.
        _make_sync(synced.conn, synced.db).detect_and_reset_orphans()
        assert _row(synced.db, synced.cloze) is None
        assert _row(synced.db, synced.base) == before

    async def test_row4_a_word_without_a_cloze(self, synced) -> None:
        before = _row(synced.db, synced.cloze)
        synced.grave(2000)
        await synced.sync()
        assert _row(synced.db, synced.plain[0]) is None
        assert _row(synced.db, synced.cloze) == before

    async def test_row8_later_syncs_mint_for_others_and_never_a_second_cloze(self, synced) -> None:
        """Two other words wait, one for a picture and one for a cloze, so promotion
        demonstrably runs. The kept cloze is neither orphaned nor minted again."""
        before, anki_before = _snapshot(synced.db, synced.cloze), _anki_rows(synced.conn, synced.cloze_note)
        synced.grave(1000)
        await synced.sync()
        card = _add_note(synced.conn, 3000, "hest", "horse")
        _add_word(synced.db, "hest", "horse", note_id=3000, card_id=card)
        card = _add_note(synced.conn, 3001, "ku", "cow", examples="En ku spiser gress (<i>A cow eats grass</i>)")
        ku = _add_word(synced.db, "ku", "cow", note_id=3001, card_id=card, unpicturable=True)

        *_, promotion = await synced.sync()
        assert (promotion.minted, promotion.clozed, promotion.adopted) == (1, 1, 0)
        create, *_ = await synced.sync()
        await synced.sync()

        assert len(_prod_cards(synced.conn, 3000)) == 1
        with synced.db._get_conn() as conn:
            clozes = conn.execute(
                "SELECT text, base_collocation_id FROM collocations WHERE card_type = 'cloze' ORDER BY text"
            ).fetchall()
        assert [tuple(r) for r in clozes] == [("ku", ku), ("valp", None)]
        assert create.created == 1
        assert _snapshot(synced.db, synced.cloze) == before
        assert _anki_rows(synced.conn, synced.cloze_note) == anki_before

    async def test_row8_a_re_added_word_takes_its_kept_cloze_back(self, synced) -> None:
        synced.grave(1000)
        await synced.sync()
        card = _add_note(
            synced.conn, 3000, "valp", "puppy", examples="En valp er veldig leken (<i>A puppy is very playful</i>)"
        )
        again = _add_word(synced.db, "valp", "puppy", note_id=3000, card_id=card, unpicturable=True)

        *_, promotion = await synced.sync()

        assert (promotion.adopted, promotion.clozed) == (1, 0)
        assert _row(synced.db, synced.cloze)["base_collocation_id"] == again


def _unit(text: str, **kw) -> SyntacticUnit:
    return SyntacticUnit(text=text, translation=text, word_count=1, difficulty=1, source="t", **kw)


@pytest.fixture
def rows(monkeypatch):
    """(db, base, cloze, unrelated) behind the API."""
    db = SRSDatabase(":memory:")
    monkeypatch.setattr(app.state, "srs_db", db, raising=False)
    db.add_collocation(_unit("valp", disambig_key="noun"), language_code=LANG)
    db.add_collocation(_unit("valp", card_type="cloze", source_sentence="En {{c1::valp}}."), language_code=LANG)
    db.add_collocation(_unit("hus", disambig_key="noun"), language_code=LANG)
    ids = {(i.syntactic_unit.text, i.syntactic_unit.card_type): cid for cid, i, *_ in db.list_collocations()[0]}
    base, cloze, other = ids["valp", "vocab"], ids["valp", "cloze"], ids["hus", "vocab"]
    db.set_base_collocation_id(cloze, base)
    yield db, base, cloze, other
    db.close()


async def _call(method: str, path: str, **kw):
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        return await client.request(method, f"/api/srs/items/{path}", **kw)


class TestApiDeletes:
    async def test_row5_delete_the_word(self, rows) -> None:
        db, base, cloze, _ = rows
        before = _snapshot(db, cloze)
        response = await _call("DELETE", str(base))
        assert response.status_code == 200
        assert _row(db, base) is None
        assert _row(db, cloze)["base_collocation_id"] is None
        assert _snapshot(db, cloze) == before

    async def test_row6_bulk_delete_word_and_an_unrelated_one(self, rows) -> None:
        db, base, cloze, other = rows
        before = _snapshot(db, cloze)
        response = await _call("POST", "bulk-delete", json={"ids": [base, other]})
        assert (response.status_code, response.json()) == (200, {"deleted": 2})
        assert _row(db, cloze)["base_collocation_id"] is None
        assert _snapshot(db, cloze) == before

    @pytest.mark.parametrize("cloze_first", [False, True])
    async def test_row7_bulk_delete_word_and_its_cloze(self, rows, cloze_first) -> None:
        db, base, cloze, other = rows
        ids = [cloze, base] if cloze_first else [base, cloze]
        response = await _call("POST", "bulk-delete", json={"ids": ids})
        assert (response.status_code, response.json()) == (200, {"deleted": 2})
        assert db.count_collocations() == 1 and _row(db, other) is not None

    async def test_untrack_of_a_never_pushed_word(self, rows) -> None:
        """The fourth delete: untrack removes a row outright when it has no Anki note."""
        db, base, cloze, _ = rows
        response = await _call("POST", f"{base}/untrack")
        assert response.status_code == 200
        assert _row(db, base) is None
        assert _row(db, cloze)["base_collocation_id"] is None

    async def test_deleting_the_cloze_leaves_the_word(self, rows) -> None:
        db, base, cloze, _ = rows
        before = _row(db, base)
        assert (await _call("DELETE", str(cloze))).status_code == 200
        assert _row(db, cloze) is None
        assert _row(db, base) == before
