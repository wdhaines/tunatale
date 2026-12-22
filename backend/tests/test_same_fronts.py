"""The Also line stays on a front only where it tells two cards apart (tunatale-dqsl, owner 2026-12-21).

The live case: Cebuano ``ta`` is two cards, "we" (short for kitá) and "our; by us" (short for
nátò), whose fronts are otherwise the same. In Anki the sync marks the field; on the Review
card the API leaves the line in the headword tier.
"""

from __future__ import annotations

import sqlite3

import pytest
from httpx import ASGITransport, AsyncClient

from app.cards.vocab_notetype import CEBUANO_VOCAB, mark_same_front
from app.main import app
from app.models.srs_item import Direction, SRSState
from app.models.syntactic_unit import BackField, SyntacticUnit
from app.plugins.anki_sync.sync import AnkiSync, OfflineReader, OfflineWriter
from app.srs.database import SRSDatabase
from tests.anki_oracle.synthetic_collection import SyntheticCollection
from tests.test_anki_add_also_field import FREQ_FIELDS, FREQ_NAME

DECK, CEB_MID, FREQ_MID = "Deck", 1790361065576, 1694414741634
WE, OUR = "short for kitá", "short for nátò"


def _ceb(word: str, spelling: str, also: str) -> list[str]:
    values = {"Cebuano": word, "Spelling": spelling, "Also": also}
    return [values.get(name, "") for name in CEBUANO_VOCAB.field_names]


def _freq(word: str, word_class: str, also: str) -> list[str]:
    values = {"Norwegian word": word, "Word class": word_class, "Also": also}
    return [values.get(name, "") for name in (*FREQ_FIELDS, "Also")]


@pytest.fixture
def anki(tmp_path):
    """``anki({nid: fields}, mid)`` -> a connection to a collection holding those notes, one front card each."""
    opened = []

    def build(notes: dict[int, list[str]], mid: int = CEB_MID, suspended: tuple[int, ...] = ()) -> sqlite3.Connection:
        coll = SyntheticCollection(tmp_path / "collection.anki2")
        coll.set_deck(DECK, 1)
        coll.add_notetype(CEB_MID, CEBUANO_VOCAB.name, CEBUANO_VOCAB.field_names, template_count=2)
        coll.add_notetype(FREQ_MID, FREQ_NAME, (*FREQ_FIELDS, "Also"), template_count=2)
        for nid, fields in notes.items():
            coll.add_note(nid, f"g{nid}", fields, mid)
            coll.add_card(nid, nid, ord=0)
        coll.save()
        conn = sqlite3.connect(str(coll.path))
        conn.row_factory = sqlite3.Row
        conn.execute("UPDATE notes SET usn = 0")
        for nid in suspended:
            conn.execute("UPDATE cards SET queue = -1 WHERE nid = ?", (nid,))
        conn.commit()
        opened.append(conn)
        return conn

    yield build
    for conn in opened:
        conn.close()


def _sync(conn: sqlite3.Connection, code: str = "ceb") -> AnkiSync:
    return AnkiSync(
        db=SRSDatabase(":memory:"),
        _reader=OfflineReader(conn, DECK, language_code=code),
        _writer=OfflineWriter(conn),
        _anki_col_crt=0,
        language_code=code,
    )


def _also(conn: sqlite3.Connection) -> dict[int, str]:
    return {r[0]: r[1].split("\x1f")[-1] for r in conn.execute("SELECT id, flds FROM notes")}


class TestAnkiSide:
    def test_only_cards_with_the_same_front_are_marked(self, anki):
        conn = anki(
            {
                100: _ceb("ta", "", WE),
                200: _ceb("ta", "", OUR),
                300: _ceb("kita", "kitá", "short form: ta"),  # told apart by its accent
                400: _ceb("kita", "kítà", ""),
                500: _ceb("dili", "dílì", "short form: dì"),
            }
        )
        assert _sync(conn).mark_same_fronts() == 2
        assert _also(conn) == {
            100: mark_same_front(WE),
            200: mark_same_front(OUR),
            300: "short form: ta",
            400: "",
            500: "short form: dì",
        }
        assert {r[0] for r in conn.execute("SELECT id FROM notes WHERE usn = -1")} == {100, 200}
        assert _sync(conn).mark_same_fronts() == 0  # from state: nothing left to write

    def test_the_word_class_the_front_prints_tells_them_apart(self, anki):
        conn = anki({1: _freq("greie", "verb", "also: klare"), 2: _freq("greie", "noun", "also: ting")}, FREQ_MID)
        assert _sync(conn, "no").mark_same_fronts() == 0

    def test_a_suspended_partner_takes_the_mark_off(self, anki):
        conn = anki({1: _ceb("ta", "", mark_same_front(WE)), 2: _ceb("ta", "", OUR)}, suspended=(2,))
        assert _sync(conn).mark_same_fronts() == 1
        assert _also(conn) == {1: WE, 2: OUR}

    def test_a_dry_run_counts_and_writes_nothing(self, anki):
        conn = anki({1: _ceb("ta", "", WE), 2: _ceb("ta", "", OUR)})
        assert _sync(conn).mark_same_fronts(dry_run=True) == 2
        assert _also(conn) == {1: WE, 2: OUR}

    def test_another_languages_notes_and_older_notetypes_are_skipped(self, anki):
        conn = anki({1: _ceb("ta", "", WE), 2: _ceb("ta", "", OUR)})
        assert _sync(conn, "no").mark_same_fronts() == 0
        conn.execute("DELETE FROM fields WHERE name = 'Also'")
        assert _sync(conn).mark_same_fronts() == 0

    def test_the_reader_gives_tt_the_line_without_the_mark(self, anki):
        conn = anki({1: _ceb("ta", "", mark_same_front(WE))})
        [record] = OfflineReader(conn, DECK, language_code="ceb").get_note_records()
        assert [e.html for e in record.extras if e.label == "Also"] == [WE]


def _add(db: SRSDatabase, text: str, key: str, *extras: tuple[str, str]) -> None:
    unit = SyntacticUnit(
        text=text,
        translation=key or text,
        word_count=1,
        difficulty=1,
        source="test",
        disambig_key=key,
        extras=tuple(BackField(label, html, "headword") for label, html in extras),
    )
    db.add_collocation(unit, language_code="ceb")


@pytest.mark.asyncio
class TestReviewCard:
    async def _tiers(self) -> dict[str, dict[str, str]]:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            queue = (await client.get("/api/srs/review-queue?session_start=1")).json()["queue"]
        return {c["translation"]: {e["label"]: e["tier"] for e in c["extras"]} for c in queue}

    async def test_the_line_waits_for_the_answer(self, api_app_state):
        _add(api_app_state, "dili", "", ("Spelling", "dílì"), ("Also", "short form: dì"))
        assert await self._tiers() == {"dili": {"Spelling": "headword", "Also": "answer"}}

    async def test_it_stays_on_two_cards_with_one_front(self, api_app_state):
        _add(api_app_state, "ta", "we", ("Also", WE))
        _add(api_app_state, "ta", "our", ("Also", OUR))
        _add(api_app_state, "kita", "see", ("Spelling", "kítà"))
        _add(api_app_state, "kita", "us", ("Spelling", "kitá"), ("Also", "short form: ta"))
        tiers = await self._tiers()
        assert (tiers["we"]["Also"], tiers["our"]["Also"], tiers["us"]["Also"]) == ("headword", "headword", "answer")

    async def test_a_suspended_partner_does_not_count(self, api_app_state):
        db = api_app_state
        _add(db, "ta", "we", ("Also", WE))
        _add(db, "ta", "our", ("Also", OUR))
        with db._get_conn() as conn:
            conn.execute(
                "UPDATE collocation_directions SET state = ? WHERE direction = ? AND collocation_id ="
                " (SELECT id FROM collocations WHERE translation = 'our')",
                (SRSState.SUSPENDED.value, Direction.RECOGNITION.value),
            )
        assert db.get_same_front_ids("ceb") == set()

    async def test_a_known_partner_does_not_count(self, api_app_state):
        db = api_app_state
        _add(db, "ta", "we", ("Also", WE))
        _add(db, "ta", "our", ("Also", OUR))
        assert len(db.get_same_front_ids("ceb")) == 2  # control
        with db._get_conn() as conn:
            conn.execute(
                "UPDATE collocation_directions SET state = ? WHERE direction = ? AND collocation_id ="
                " (SELECT id FROM collocations WHERE translation = 'our')",
                (SRSState.KNOWN.value, Direction.RECOGNITION.value),
            )
        assert db.get_same_front_ids("ceb") == set()

    @pytest.mark.parametrize(("article", "shared"), [("en", 0), ("et", 2)])
    async def test_the_article_tells_two_cards_apart(self, api_app_state, article, shared):
        """Norwegian greie and vis: "en" and "et" are printed on the front."""
        db = api_app_state
        _add(db, "vis", "way", ("Also", "also: måte"))
        _add(db, "vis", "manner", ("Also", "also: sett"))
        with db._get_conn() as conn:
            conn.execute("UPDATE collocations SET article = 'et' WHERE translation = 'way'")
            conn.execute("UPDATE collocations SET article = ? WHERE translation = 'manner'", (article,))
        assert len(db.get_same_front_ids("ceb")) == shared
