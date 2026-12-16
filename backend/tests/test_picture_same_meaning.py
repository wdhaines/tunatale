"""The picture editor asks: same meaning, or a different use? (tunatale-fau0.5).

A picture another card already shows is no longer saved with a warning you can
click past (#418, tunatale-iiwm.10). The editor refuses it with the card it is on,
and the learner answers the design's question (same-answer words, § Keeping new
pairs from forming):

- **Same meaning**: the picture is saved, the pair is recorded in TT's own
  ``same_meaning_pairs`` table (owner 2026-12-15: a new DB table, read by the mint
  rule beside ``same_meaning.tsv``), both notes carry ``also: <other>``, and ONE
  production card is suspended through TT's normal suspend. Which one: the card
  with more production reviews keeps it, then the commoner word (the design's
  appendix rule), then the card that already showed the picture.
- **Different use**: nothing is written; the editor asks for another picture.
"""

from __future__ import annotations

import io
from unittest.mock import MagicMock

import httpx
import pytest
import respx
from httpx import ASGITransport, AsyncClient

from app.cards.vocab_notetype import ALSO_FIELD, NORWEGIAN_VOCAB
from app.common.guid import compute_guid
from app.languages import same_meaning_partners
from app.main import app
from app.models.srs_item import Direction, SRSState
from app.models.syntactic_unit import SyntacticUnit
from app.plugins.anki_sync.sync import AnkiSync, OfflineWriter
from app.srs.database import SRSDatabase
from tests._helpers.anki_sync_create_new import FakeReader, _make_dual_collection_conn
from tests._helpers.col_crt import col_crt_of

_JPG = b"\xff\xd8\xff" + b"\x00" * 100
_JPG2 = b"\xff\xd8\xff" + b"\x01" * 100
_NO_DECK, _NO_DECK_ID, _NO_MID = "0. Norwegian", 66661, 1000077


def _add(db: SRSDatabase, text: str, gloss: str, code: str = "no") -> int:
    unit = SyntacticUnit(text=text, translation=gloss, word_count=1, difficulty=1, source="user")
    db.add_collocation(unit, language_code=code)
    return db.get_collocation_id_by_guid(compute_guid(text, code, ""))


def _states(db: SRSDatabase, cid: int) -> dict[str, tuple[str, bool]]:
    item = db.get_collocation_by_id(cid)[1]
    return {d.value: (s.state.value, s.dirty_fsrs) for d, s in item.directions.items()}


def _also(db: SRSDatabase, cid: int) -> str | None:
    extras = db.get_collocation_by_id(cid)[1].syntactic_unit.extras
    return next((f.html for f in extras if f.label == ALSO_FIELD), None)


def _pairs(db: SRSDatabase) -> list[tuple[str, str, str]]:
    with db._get_conn() as conn:
        rows = conn.execute("SELECT language_code, kept, other FROM same_meaning_pairs ORDER BY kept").fetchall()
    return [tuple(r) for r in rows]


def _set_production_reps(db: SRSDatabase, cid: int, reps: int) -> None:
    with db._get_conn() as conn:
        conn.execute(
            "UPDATE collocation_directions SET reps = ?, state = 'review' WHERE collocation_id = ? AND direction = ?",
            (reps, cid, "production"),
        )
        conn.commit()


_NEW = {"recognition": ("new", False), "production": ("new", False)}
_PRODUCTION_SUSPENDED = {"recognition": ("new", False), "production": ("suspended", True)}


def test_the_words_used_here_are_in_no_shipped_table():
    """The control for the mint tests: these pairs come from the app's table alone."""
    for word in ("bil", "vogn", "veldig", "meget"):
        assert same_meaning_partners("no", word) == ()


# ── the record: which card keeps its production card ─────────────────────────


def test_the_card_with_more_production_reviews_keeps_its_production_card():
    db = SRSDatabase(":memory:")
    bil, vogn = _add(db, "bil", "car"), _add(db, "vogn", "car, wagon")
    _set_production_reps(db, bil, 3)

    suspended = db.record_same_meaning(vogn, bil)

    assert suspended == vogn
    assert _states(db, vogn) == _PRODUCTION_SUSPENDED
    assert _states(db, bil)["production"] == ("review", False)
    assert _pairs(db) == [("no", "bil", "vogn")]
    assert _also(db, bil) == "also: vogn"
    assert _also(db, vogn) == "also: bil"


def test_reviews_outweigh_which_card_showed_the_picture_first():
    db = SRSDatabase(":memory:")
    bil, vogn = _add(db, "bil", "car"), _add(db, "vogn", "car, wagon")
    _set_production_reps(db, vogn, 2)

    assert db.record_same_meaning(vogn, bil) == bil
    assert _states(db, bil)["production"] == ("suspended", True)
    assert _states(db, vogn)["production"] == ("review", False)
    assert _pairs(db) == [("no", "vogn", "bil")]


def test_a_review_tie_goes_to_the_commoner_word():
    """veldig (zipf 5.9) keeps over meget (5.1), though meget showed the picture first."""
    db = SRSDatabase(":memory:")
    meget, veldig = _add(db, "meget", "very"), _add(db, "veldig", "very")

    assert db.record_same_meaning(veldig, meget) == meget
    assert _states(db, veldig) == _NEW


def test_a_full_tie_keeps_the_card_that_showed_the_picture_first():
    db = SRSDatabase(":memory:")
    first, second = _add(db, "vogn", "car"), _add(db, "vogn2", "car")

    assert db.record_same_meaning(second, first) == second


def test_a_language_with_no_frequency_source_falls_to_the_card_that_showed_it_first():
    """A code the registry does not know has no ``zipf_for``: the tie goes straight to the first card."""
    db = SRSDatabase(":memory:")
    shown, new = _add(db, "kotse", "car", code="xx"), _add(db, "awto", "car", code="xx")

    assert db.record_same_meaning(new, shown) == new
    assert _pairs(db) == [("xx", "kotse", "awto")]


def test_a_pair_with_a_production_card_already_suspended_suspends_nothing_more():
    db = SRSDatabase(":memory:")
    bil, vogn = _add(db, "bil", "car"), _add(db, "vogn", "car, wagon")
    db.set_suspended(bil, True, direction=Direction.PRODUCTION)

    assert db.record_same_meaning(vogn, bil) is None
    assert _states(db, vogn) == _NEW
    assert len(_pairs(db)) == 1


def test_a_card_with_no_production_card_leaves_the_other_its_own():
    """A single-template note has no production direction: the pair already has one answer."""
    db = SRSDatabase(":memory:")
    bil, vogn = _add(db, "bil", "car"), _add(db, "vogn", "car, wagon")
    with db._get_conn() as conn:
        conn.execute("DELETE FROM collocation_directions WHERE collocation_id = ? AND direction = 'production'", (bil,))
        conn.commit()

    assert db.record_same_meaning(vogn, bil) is None
    assert _states(db, vogn) == _NEW
    assert _pairs(db) == [("no", "vogn", "bil")]


def test_recording_it_twice_writes_one_row_and_suspends_one_card():
    db = SRSDatabase(":memory:")
    bil, vogn = _add(db, "bil", "car"), _add(db, "vogn", "car, wagon")
    db.record_same_meaning(vogn, bil)
    db.record_same_meaning(vogn, bil)
    db.record_same_meaning(bil, vogn)

    assert len(_pairs(db)) == 1
    suspended = [cid for cid in (bil, vogn) if _states(db, cid)["production"][0] == "suspended"]
    assert len(suspended) == 1
    assert _also(db, bil) == "also: vogn"


# ── the mint rule reads the app's pairs beside the shipped table ─────────────


def test_a_recorded_pair_suspends_a_re_minted_cards_production():
    db = SRSDatabase(":memory:")
    bil, vogn = _add(db, "bil", "car"), _add(db, "vogn", "car, wagon")
    _set_production_reps(db, bil, 3)
    db.record_same_meaning(vogn, bil)
    db.delete_collocation(vogn)

    again = _add(db, "vogn", "car, wagon")

    assert _states(db, again) == _PRODUCTION_SUSPENDED


def test_without_a_recorded_pair_the_same_mint_is_normal():
    """The control: identical cards and glosses, no pair recorded."""
    db = SRSDatabase(":memory:")
    _add(db, "bil", "car")

    assert _states(db, _add(db, "vogn", "car, wagon")) == _NEW


def test_a_pair_recorded_in_another_language_does_not_count():
    db = SRSDatabase(":memory:")
    bil, vogn = _add(db, "bil", "car"), _add(db, "vogn", "car, wagon")
    _set_production_reps(db, bil, 3)
    db.record_same_meaning(vogn, bil)
    db.delete_collocation(vogn)
    db.delete_collocation(bil)
    _add(db, "bil", "car", code="sl")  # a live production card under the other language's same word

    assert _states(db, _add(db, "vogn", "car, wagon", code="sl")) == _NEW


def test_the_same_steps_in_the_pairs_language_do_suspend():
    """The control for the test above: only the language differs."""
    db = SRSDatabase(":memory:")
    bil, vogn = _add(db, "bil", "car"), _add(db, "vogn", "car, wagon")
    _set_production_reps(db, bil, 3)
    db.record_same_meaning(vogn, bil)
    db.delete_collocation(vogn)
    db.delete_collocation(bil)
    _add(db, "bil", "car")

    assert _states(db, _add(db, "vogn", "car, wagon")) == _PRODUCTION_SUSPENDED


# ── the endpoint: refuse, or share on the learner's word ─────────────────────


@pytest.fixture
def api(monkeypatch, tmp_path):
    from app.languages import get_language

    monkeypatch.setattr("app.cards.media.vocab_media._MEDIA_DIR", tmp_path)
    db = SRSDatabase(":memory:")
    app.state.srs_db = db
    app.state.content_store = MagicMock()
    app.state.language = get_language("no")
    try:
        yield db
    finally:
        for attr in ("srs_db", "content_store", "language"):
            if hasattr(app.state, attr):
                delattr(app.state, attr)


async def _upload(c, cid: int, data: bytes, same_meaning: bool = False):
    url = f"/api/srs/items/{cid}/image/upload" + ("?same_meaning=true" if same_meaning else "")
    return await c.put(url, files={"file": ("p.jpg", io.BytesIO(data), "image/jpeg")})


def _no_writes(db: SRSDatabase, cid: int) -> None:
    assert db.get_image_filename(cid) is None
    assert "image" not in db.get_dirty_fields(db.get_collocation_by_id(cid)[1].guid)
    assert _states(db, cid) == _NEW
    assert _pairs(db) == []


async def test_a_picture_another_card_shows_is_refused_with_that_card(api):
    bil, vogn = _add(api, "bil", "car"), _add(api, "vogn", "car, wagon")
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        await _upload(c, bil, _JPG)
        resp = await _upload(c, vogn, _JPG)

    assert resp.status_code == 409
    assert resp.json()["detail"] == {"code": "picture_shown", "shared_with": {"id": bil, "text": "bil"}}
    _no_writes(api, vogn)
    assert _states(api, bil) == _NEW


async def test_same_meaning_saves_it_records_the_pair_and_suspends_one_production_card(api):
    bil, vogn = _add(api, "bil", "car"), _add(api, "vogn", "car, wagon")
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        await _upload(c, bil, _JPG)
        resp = await _upload(c, vogn, _JPG, same_meaning=True)

    assert resp.status_code == 200
    body = resp.json()
    assert body["shared_with"] == {"id": bil, "text": "bil"}
    assert body["production_suspended"] == {"id": vogn, "text": "vogn"}
    assert api.get_image_filename(vogn) is not None
    assert _pairs(api) == [("no", "bil", "vogn")]
    assert _states(api, vogn) == _PRODUCTION_SUSPENDED
    assert _states(api, bil) == _NEW


async def test_a_picture_shown_nowhere_else_saves_as_it_did(api):
    bil, vogn = _add(api, "bil", "car"), _add(api, "vogn", "car, wagon")
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        await _upload(c, bil, _JPG)
        plain = await _upload(c, vogn, _JPG2)
        flagged = await _upload(c, vogn, _JPG2, same_meaning=True)  # the flag alone pairs nothing

    for resp in (plain, flagged):
        assert resp.status_code == 200
        assert resp.json()["shared_with"] is None
        assert resp.json()["production_suspended"] is None
    assert api.get_image_filename(vogn) is not None
    assert _pairs(api) == []
    assert _states(api, vogn) == _NEW


async def test_re_storing_a_cards_own_picture_is_not_refused(api):
    bil = _add(api, "bil", "car")
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        await _upload(c, bil, _JPG)
        resp = await _upload(c, bil, _JPG)

    assert resp.status_code == 200


@respx.mock
async def test_a_url_pick_is_refused_and_shared_the_same_way(api):
    bil, vogn = _add(api, "bil", "car"), _add(api, "vogn", "car, wagon")
    respx.get("http://img.test/car.jpg").mock(
        return_value=httpx.Response(200, content=_JPG, headers={"content-type": "image/jpeg"})
    )
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        await _upload(c, bil, _JPG)
        refused = await c.put(f"/api/srs/items/{vogn}/image", json={"url": "http://img.test/car.jpg"})
        _no_writes(api, vogn)
        shared = await c.put(
            f"/api/srs/items/{vogn}/image", params={"same_meaning": "true"}, json={"url": "http://img.test/car.jpg"}
        )

    assert refused.status_code == 409
    assert refused.json()["detail"]["shared_with"] == {"id": bil, "text": "bil"}
    assert shared.status_code == 200
    assert shared.json()["production_suspended"] == {"id": vogn, "text": "vogn"}


# ── through the real writer: the push suspends it in Anki ────────────────────


def _norwegian_collection():
    conn = _make_dual_collection_conn()
    conn.execute("INSERT INTO decks VALUES (?, ?, 0, 0, x'')", (_NO_DECK_ID, _NO_DECK))
    conn.execute("INSERT INTO notetypes VALUES (?, ?, 0, 0, x'')", (_NO_MID, NORWEGIAN_VOCAB.name))
    conn.executemany(
        "INSERT INTO fields VALUES (?, ?, ?, x'')", [(_NO_MID, i, n) for i, n in enumerate(NORWEGIAN_VOCAB.field_names)]
    )
    conn.executemany(
        "INSERT INTO templates VALUES (?, ?, ?, 0, 0, x'')", [(_NO_MID, 0, "Recognition"), (_NO_MID, 1, "Production")]
    )
    conn.commit()
    return conn


def _anki(conn, db: SRSDatabase, cid: int) -> tuple[dict[str, str], dict[int, tuple[int, int, int]]]:
    nid = db.get_collocation_by_id(cid)[1].anki_note_id
    flds = conn.execute("SELECT flds FROM notes WHERE id = ?", (nid,)).fetchone()[0]
    cards = {
        r["ord"]: (r["queue"], r["usn"], r["mod"])
        for r in conn.execute("SELECT ord, queue, usn, mod FROM cards WHERE nid = ?", (nid,))
    }
    return dict(zip(NORWEGIAN_VOCAB.field_names, flds.split("\x1f"), strict=True)), cards


async def test_the_push_suspends_exactly_one_production_card_in_anki(api):
    conn = _norwegian_collection()
    sync = AnkiSync(
        _anki_col_crt=col_crt_of(conn), db=api, _reader=FakeReader(), _writer=OfflineWriter(conn), language_code="no"
    )
    bil, vogn = _add(api, "bil", "car"), _add(api, "vogn", "car, wagon")
    await sync.sync_create_new(deck_name=_NO_DECK, model_name=NORWEGIAN_VOCAB.name)
    conn.execute("UPDATE cards SET usn = 7, mod = 1")  # as a clean sync leaves them
    conn.commit()

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        await _upload(c, bil, _JPG)
        resp = await _upload(c, vogn, _JPG, same_meaning=True)
    assert resp.status_code == 200
    sync.sync_push()

    vogn_fields, vogn_cards = _anki(conn, api, vogn)
    bil_fields, bil_cards = _anki(conn, api, bil)
    queue, usn, mod = vogn_cards[1]
    assert (queue, usn) == (-1, -1)
    assert mod > 1
    assert vogn_cards[0][:2] == (0, 7)  # its recognition card untouched
    assert {o: c[0] for o, c in bil_cards.items()} == {0: 0, 1: 0}
    assert vogn_fields[ALSO_FIELD] == "also: bil"
    assert bil_fields[ALSO_FIELD] == "also: vogn"
    assert api.get_collocation_by_id(vogn)[1].directions[Direction.PRODUCTION].state == SRSState.SUSPENDED
    assert api.get_collocation_by_id(vogn)[1].directions[Direction.PRODUCTION].dirty_fsrs is False
