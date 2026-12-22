"""The Also line, from an Anki note to the Review card's payload (tunatale-fau0.1, oracle O4's backend half).

A Norwegian note whose ``Also`` says ``also: sein`` must reach TT as a
extra the review route serves in the ``answer`` tier, which ``DrillCard.svelte`` draws on
the two backs and never on the recognition front (tunatale-dqsl; the component half is in
``DrillCard.test.ts``, "the Also line"). The path is the real one: an on-disk
collection, the real reader, the real pull, the real review route.

TT's own Norwegian notetype had no profile before this, so the reader guessed its
word and carried no extras. The profile must not cost what the guess got right:
the article TT set at mint (en/ei/et) is not on the note, and the pull must not
read a missing field as "Anki says blank" and wipe it.
"""

from __future__ import annotations

import sqlite3

import pytest
from httpx import ASGITransport, AsyncClient

from app.cards.vocab_notetype import NORWEGIAN_VOCAB
from app.main import app
from app.models.srs_item import Direction
from app.models.syntactic_unit import BackField, SyntacticUnit
from app.plugins.anki_sync.sync import AnkiSync, OfflineReader
from app.srs.database import SRSDatabase
from tests._helpers.anki_sync_pull import FakeWriter
from tests.anki_oracle.synthetic_collection import SyntheticCollection
from tests.test_anki_add_also_field import FREQ_FIELDS, FREQ_NAME

DECK = "0. 6000 Most Frequent Norwegian Words [Part 1]"
NO_MID, FREQ_MID = 1782678240500, 1694414741634
TT_NOTE, FREQ_NOTE = 1782678240600, 1694414741700
SEIN = BackField(label="Also", html="also: sein", tier="headword")
TRETT = BackField(label="Also", html="also: trett", tier="headword")


def _collection(tmp_path) -> SyntheticCollection:
    coll = SyntheticCollection(tmp_path / "collection.anki2")
    coll.set_deck(DECK, 1)
    coll.add_notetype(NO_MID, NORWEGIAN_VOCAB.name, NORWEGIAN_VOCAB.field_names, template_count=2)
    coll.add_notetype(FREQ_MID, FREQ_NAME, (*FREQ_FIELDS, "Also"), template_count=2)
    return coll


def _add(db: SRSDatabase, text: str, translation: str, article: str = "") -> str:
    unit = SyntacticUnit(text=text, translation=translation, word_count=1, difficulty=1, source="test", article=article)
    db.add_collocation(unit, language_code="no")
    return db.get_collocation(text).guid


def _seed(tmp_path, db: SRSDatabase, *, tt_also: str, freq_also: str) -> sqlite3.Connection:
    """TT's own note for 'trøtt' (an article TT set at mint) and a frequency-deck note for 'sen'."""
    tt_guid = _add(db, "trøtt", "tired", article="en")
    freq_guid = _add(db, "sen", "late")
    coll = _collection(tmp_path)
    coll.add_note(TT_NOTE, tt_guid, ["trøtt", "tired", "", "", "", "", "", tt_also], NO_MID)
    freq = ["3022", "sen", "adjective", "", "", "", "", "", "", "late", *[""] * 8, freq_also]
    coll.add_note(FREQ_NOTE, freq_guid, freq, FREQ_MID)
    for nid in (TT_NOTE, FREQ_NOTE):
        coll.add_card(nid, nid, ord=0)
        coll.add_card(nid + 1, nid, ord=1)
    coll.save()
    for guid, nid in ((tt_guid, TT_NOTE), (freq_guid, FREQ_NOTE)):
        db.set_anki_ids(guid, note_id=nid, card_ids={Direction.RECOGNITION: nid, Direction.PRODUCTION: nid + 1})
    conn = sqlite3.connect(str(coll.path))
    conn.row_factory = sqlite3.Row
    return conn


def _pull(db: SRSDatabase, conn: sqlite3.Connection) -> None:
    AnkiSync(
        db=db,
        _reader=OfflineReader(conn, DECK, language_code="no"),
        _writer=FakeWriter(),
        _anki_col_crt=conn.execute("SELECT crt FROM col").fetchone()[0],
        language_code="no",
    ).sync_pull()


def test_the_reader_carries_the_line_from_both_norwegian_notetypes(tmp_path):
    db = SRSDatabase(":memory:")
    conn = _seed(tmp_path, db, tt_also="also: trett", freq_also="also: sein")
    records = {r.anki_note_id: r for r in OfflineReader(conn, DECK, language_code="no").get_note_records()}
    assert records[TT_NOTE].extras == (TRETT,)
    assert SEIN in records[FREQ_NOTE].extras
    # TT's own note read by name gives what the guess gave: the word, its English, its key.
    assert (records[TT_NOTE].l2_text, records[TT_NOTE].translation) == ("trøtt", "tired")
    # Its notetype has no Article field, so the reader has no opinion about the article.
    assert records[TT_NOTE].article is None


def test_the_pull_keeps_the_article_tt_set_at_mint(tmp_path):
    """Before the fix the profile reported "" and the pull wiped en/ei/et off 25 live cards."""
    db = SRSDatabase(":memory:")
    conn = _seed(tmp_path, db, tt_also="", freq_also="")
    _pull(db, conn)
    item = db.get_collocation("trøtt")
    assert item.syntactic_unit.article == "en"
    assert item.syntactic_unit.extras == ()  # an empty Also adds nothing


@pytest.mark.asyncio
async def test_the_line_reaches_the_review_cards_payload(tmp_path, api_app_state):
    db = api_app_state
    conn = _seed(tmp_path, db, tt_also="also: trett", freq_also="also: sein")
    _pull(db, conn)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        data = (await client.get("/api/srs/review-queue?session_start=1")).json()
    served = {q["text"]: q for q in data["queue"]}
    assert {"label": "Also", "html": "also: trett", "tier": "answer"} in served["trøtt"]["extras"]
    assert {"label": "Also", "html": "also: sein", "tier": "answer"} in served["sen"]["extras"]
    assert served["trøtt"]["article"] == "en"
