"""Same-meaning words: a new synonym mints with its production card suspended (tunatale-fau0.2, O9).

A production front is a picture alone, so two words with one meaning give it two
right answers. The rule (owner 2026-12-02, design same-answer-words): when a
listed partner already has a live production card, the new word's production
direction starts SUSPENDED, and both notes carry ``also: <the other>``, which the
Anki mint and the next push write to the Also field.
"""

from __future__ import annotations

import pytest

from app.cards.vocab_notetype import ALSO_FIELD, NORWEGIAN_VOCAB
from app.common.guid import compute_guid
from app.languages import same_meaning_partners
from app.models.srs_item import Direction, SRSState
from app.models.syntactic_unit import BackField, SyntacticUnit
from app.plugins.anki_sync.sync import AnkiSync, OfflineWriter
from app.srs.database import SRSDatabase
from tests._helpers.anki_sync_create_new import FakeReader, _make_dual_collection_conn

_NO_DECK, _NO_DECK_ID, _NO_MID = "0. Norwegian", 66661, 1000077


def _add(db: SRSDatabase, text: str, gloss: str, code: str = "no", extras: tuple[BackField, ...] = ()) -> int:
    unit = SyntacticUnit(text=text, translation=gloss, word_count=1, difficulty=1, source="user", extras=extras)
    db.add_collocation(unit, language_code=code)
    return db.get_collocation_id_by_guid(compute_guid(text, code, ""))


def _states(db: SRSDatabase, cid: int) -> dict[str, tuple[str, bool]]:
    item = db.get_collocation_by_id(cid)[1]
    return {d.value: (s.state.value, s.dirty_fsrs) for d, s in item.directions.items()}


def _also(db: SRSDatabase, cid: int) -> str | None:
    extras = db.get_collocation_by_id(cid)[1].syntactic_unit.extras
    return next((f.html for f in extras if f.label == ALSO_FIELD), None)


def _dirty(db: SRSDatabase, cid: int) -> set[str]:
    item = db.get_collocation_by_id(cid)[1]
    return {f for f in db.get_dirty_fields(item.guid).split(",") if f}


# ── the tables ───────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("code", "word", "partner"),
    [("no", "synes", "mene"), ("no", "mene", "synes"), ("ceb", "serbesa", "bir"), ("ceb", "diin", "asa")],
)
def test_the_tables_list_the_designs_pairs_both_ways(code, word, partner):
    assert partner in same_meaning_partners(code, word)


def test_a_word_in_no_pair_and_a_language_with_no_table_have_no_partners():
    assert same_meaning_partners("no", "hus") == ()
    assert same_meaning_partners("sl", "synes") == ()


@pytest.mark.parametrize("code", ["no", "ceb"])
def test_every_pair_is_one_word_each_and_no_word_is_its_own_partner(code):
    from app.languages import _facet

    table = _facet(code, "same_meaning_fn", None)()
    assert len(table) >= 10
    for word, partners in table.items():
        assert " " not in word and word not in partners and all(word in table[p] for p in partners)


# ── the mint rule, in TT ─────────────────────────────────────────────────────


def test_a_new_synonym_of_a_live_card_mints_with_production_suspended():
    db = SRSDatabase(":memory:")
    mene = _add(db, "mene", "think, believe")
    synes = _add(db, "synes", "think")

    assert _states(db, synes) == {"recognition": ("new", False), "production": ("suspended", True)}
    assert _states(db, mene) == {"recognition": ("new", False), "production": ("new", False)}
    assert _also(db, synes) == "also: mene"
    assert _also(db, mene) == "also: synes"
    assert _dirty(db, mene) == set()  # unminted: its own mint writes the line, so no flag to strand
    assert _dirty(db, synes) == set()


def test_a_partner_with_an_anki_note_is_flagged_for_the_push():
    db = SRSDatabase(":memory:")
    mene = _add(db, "mene", "think, believe")
    db.set_anki_ids(db.get_collocation_by_id(mene)[1].guid, 5001, {})
    _add(db, "synes", "think")
    assert _dirty(db, mene) == {"also"}


def test_with_no_partner_card_the_mint_is_normal():
    db = SRSDatabase(":memory:")
    synes = _add(db, "synes", "think")
    assert _states(db, synes) == {"recognition": ("new", False), "production": ("new", False)}
    assert _also(db, synes) is None


def test_a_partner_whose_production_is_suspended_is_not_live():
    db = SRSDatabase(":memory:")
    mene = _add(db, "mene", "think, believe")
    db.set_suspended(mene, True, Direction.PRODUCTION)
    synes = _add(db, "synes", "think")
    assert _states(db, synes)["production"] == ("new", False)
    assert _also(db, synes) is None


def test_a_partner_in_another_language_does_not_count():
    db = SRSDatabase(":memory:")
    _add(db, "mene", "think", code="sl")
    synes = _add(db, "synes", "think")
    assert _states(db, synes)["production"] == ("new", False)


def test_adding_an_existing_card_again_changes_nothing():
    db = SRSDatabase(":memory:")
    synes = _add(db, "synes", "think")
    _add(db, "mene", "think, believe")  # mene is the new one now: ITS production suspends
    _add(db, "synes", "think")
    assert _states(db, synes)["production"] == ("new", False)
    assert _also(db, synes) == "also: mene"  # written once, as the partner of mene


def test_an_existing_line_is_kept_and_the_new_one_added_once():
    db = SRSDatabase(":memory:")
    bir = _add(db, "bir", "beer", code="ceb", extras=(BackField(ALSO_FIELD, "short form: bi", "headword"),))
    _add(db, "serbesa", "beer", code="ceb")
    assert _also(db, bir) == "short form: bi; also: serbésa"


def test_cebuano_lines_use_wolffs_marks():
    """The design's line: bir (also: serbésa), serbesa (also: bir), from the Spelling field."""
    db = SRSDatabase(":memory:")
    bir = _add(db, "bir", "beer", code="ceb")
    serbesa = _add(db, "serbesa", "beer", code="ceb")
    assert _also(db, bir) == "also: serbésa"
    assert _also(db, serbesa) == "also: bir"
    assert _states(db, serbesa)["production"] == ("suspended", True)


# ── through the real writer: the mint and the push ───────────────────────────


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


def _note(conn, db: SRSDatabase, cid: int) -> tuple[dict[str, str], dict[int, int], int]:
    nid = db.get_collocation_by_id(cid)[1].anki_note_id
    flds, usn = conn.execute("SELECT flds, usn FROM notes WHERE id = ?", (nid,)).fetchone()
    queues = {r["ord"]: r["queue"] for r in conn.execute("SELECT ord, queue FROM cards WHERE nid = ?", (nid,))}
    return dict(zip(NORWEGIAN_VOCAB.field_names, flds.split("\x1f"), strict=True)), queues, usn


async def test_the_mint_suspends_it_in_anki_and_the_push_writes_the_partners_line():
    db = SRSDatabase(":memory:")
    conn = _norwegian_collection()
    sync = AnkiSync(db=db, _reader=FakeReader(), _writer=OfflineWriter(conn), language_code="no")

    mene = _add(db, "mene", "think, believe")
    await sync.sync_create_new(deck_name=_NO_DECK, model_name=NORWEGIAN_VOCAB.name)
    assert _note(conn, db, mene)[0][ALSO_FIELD] == ""  # the control: no line before the pair forms

    synes = _add(db, "synes", "think")
    report = await sync.sync_create_new(deck_name=_NO_DECK, model_name=NORWEGIAN_VOCAB.name)
    assert report.created == 1
    sync.sync_push()

    synes_fields, synes_queues, _ = _note(conn, db, synes)
    assert synes_fields[ALSO_FIELD] == "also: mene"
    assert synes_queues == {0: 0, 1: -1}
    mene_fields, mene_queues, mene_usn = _note(conn, db, mene)
    assert mene_fields[ALSO_FIELD] == "also: synes"
    assert mene_queues == {0: 0, 1: 0}
    assert mene_usn == -1
    assert _dirty(db, mene) == set()
    assert db.get_collocation_by_id(synes)[1].directions[Direction.PRODUCTION].state == SRSState.SUSPENDED


# ── O10: the suspended production card is never served or graded ────────────


async def test_the_suspended_production_card_is_never_served_or_graded(monkeypatch):
    from httpx import ASGITransport, AsyncClient

    import app.api.srs as srs_mod
    from app.main import app
    from app.models.lesson import Lesson, Phrase, Section, SectionType
    from app.storage.store import ContentStore
    from tests._helpers.lemmatizer import StubLemmatizer

    db = SRSDatabase(":memory:")
    _add(db, "mene", "think, believe")
    synes = _add(db, "synes", "think")
    db.set_anki_state_cache("daily_new_cap", "20")
    db.set_anki_state_cache("daily_review_cap", "200")
    lesson = Lesson(
        title="Day 1",
        language_code="no",
        sections=[
            Section(
                section_type=SectionType.NATURAL_SPEED,
                phrases=[Phrase(text="synes", voice_id="female-1", language_code="no", role="female-1")],
            )
        ],
        key_phrases=[],
    )
    store = ContentStore(":memory:")
    store.save_lesson("lesson-1", "curriculum-1", 1, lesson)
    app.state.srs_db, app.state.content_store = db, store
    monkeypatch.setattr(srs_mod, "get_lemmatizer", lambda code: StubLemmatizer())

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        queue = (await client.get("/api/srs/review-queue", params={"session_start": 1})).json()
        grade = await client.post(
            "/api/srs/content/lesson-1/grade",
            json={"card_grades": [{"item_id": synes, "direction": "production", "rating": "good"}]},
        )

    served = {(i["id"], i["direction"]) for i in queue["queue"]}
    assert (synes, "recognition") in served  # the control: the card is in the queue
    assert (synes, "production") not in served
    assert grade.status_code == 409
    assert grade.json()["detail"]["rows"][0]["reason"] == "suspended"
    assert _states(db, synes)["production"][0] == "suspended"
    with db._get_conn() as conn:
        assert conn.execute("SELECT COUNT(*) FROM tt_revlog").fetchone()[0] == 0


@pytest.mark.parametrize(
    ("current", "expected"),
    [
        ("also: mene", "also: mene"),  # already there: unchanged, not doubled
        ("", "also: mene"),  # an empty line takes the new one without a separator
    ],
)
def test_the_also_line_is_written_once(current, expected):
    from app.srs.db_collocations import _with_also_line

    extras = (BackField("Spelling", "x", "headword"), BackField(ALSO_FIELD, current, "headword"))
    out = _with_also_line(extras, "also: mene")
    assert [f.html for f in out if f.label == ALSO_FIELD] == [expected]
    assert out[0] == extras[0]
