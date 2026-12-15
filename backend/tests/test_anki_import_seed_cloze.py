"""import_seed reads Cloze-notetype notes as cloze rows (tunatale-p7z1).

Before: one Cebuano cloze note in the deck aborted the whole import with 'No L2 scorer for this
language' (the Cloze notetype has no field profile, its fields no L2 markup class, and ceb no
scorer). Even with a scorer, a cloze came back as a vocab row, and a contrast or focus note lost
its ``morph:pair-`` / ``morph:focus-`` key, because field 0 holds the grid or the bold English that
``contrast_card.cloze_note_text`` writes, not the row's text.

The notes are minted by the real ``sync_create_new`` into the shared fake collection (TTS faked at
its network seam), copied to a file, and imported into a fresh TT database: the round trip a
Cebuano deck restore from Anki makes. Never a real collection.
"""

from __future__ import annotations

import sqlite3

import pytest

from app.languages import get_a1_morphology
from app.models.srs_item import Direction
from app.models.syntactic_unit import SyntacticUnit
from app.plugins.anki_sync.import_seed import import_seed
from app.plugins.anki_sync.sync import AnkiSync, OfflineWriter
from app.srs.contrast_card import contrast_card, note_unit
from app.srs.database import SRSDatabase
from app.srs.focus_card import focus_cards
from tests._helpers.anki_sync_create_new import FakeReader, _make_dual_collection_conn
from tests._helpers.col_crt import col_crt_of

_PATTERNS = {p.key: p for p in get_a1_morphology("ceb").patterns}
_DECK = "0. Slovene"
_FIELDS = ("text", "translation", "lemma", "disambig_key", "card_type", "source_sentence", "grammar")


@pytest.fixture
def spoken(monkeypatch) -> list[str]:
    import app.audio.cloze_tts as cloze_tts_mod
    import app.plugins.anki_sync.sync as sync_mod

    said: list[str] = []

    async def _tts(text, voice=None):
        said.append(text)
        return b"fake-mp3"

    monkeypatch.setattr(cloze_tts_mod, "generate_tts_audio", _tts)
    monkeypatch.setattr(cloze_tts_mod, "_MEDIA_DIR", sync_mod._MEDIA_DIR)
    return said


def _plain() -> SyntacticUnit:
    return SyntacticUnit(
        text="sa",
        translation="to, at",
        word_count=1,
        difficulty=1,
        source="llm",
        lemma="sa",
        card_type="cloze",
        source_sentence="Moadto ko {{c1::sa}} merkado.",
        source_sentence_translation="I'm going to the market.",
    )


def _units() -> dict[str, SyntacticUnit]:
    return {
        "plain": _plain(),
        "contrast": contrast_card("ceb", _PATTERNS["mo-mi"], "lakaw", 1).unit(),
        "contrast-line": contrast_card(
            "ceb", _PATTERNS["mo-mi"], "uban", 0, line=("Mouban ko ugma.", "I will go along tomorrow.")
        ).unit(),
        "focus": focus_cards("ceb", _PATTERNS["on-gi"], "inom")[0].unit(),
    }


async def _minted_collection(tmp_path, units):
    db = SRSDatabase(":memory:")
    for unit in units:
        db.add_collocation(unit, language_code="ceb")
    anki_conn = _make_dual_collection_conn()
    report = await AnkiSync(
        _anki_col_crt=col_crt_of(anki_conn),
        db=db,
        _reader=FakeReader(),
        _writer=OfflineWriter(anki_conn, media_dir=tmp_path),
        language_code="ceb",
    ).sync_create_new(deck_name=_DECK, model_name="Slovene Vocabulary")
    assert report.created == len(units)
    path = tmp_path / "collection.anki2"
    out = sqlite3.connect(path)
    anki_conn.commit()
    anki_conn.backup(out)
    out.close()
    return path


def _import(tmp_path, collection: str) -> SRSDatabase:
    tt = tmp_path / "tt.db"
    (tmp_path / "media").mkdir(exist_ok=True)
    import_seed(
        deck_name=_DECK,
        anki_collection_path=collection,
        anki_media_path=tmp_path / "anki-media",
        anki_backup_dir=tmp_path / "backups",
        tunatale_db_path=str(tt),
        media_dir=tmp_path / "media",
        fallback_log_path=tmp_path / "fallback.log",
        language_code="ceb",
    )
    return SRSDatabase(str(tt))


def _ids(tmp_path) -> list[int]:
    with sqlite3.connect(tmp_path / "tt.db") as conn:
        return [r[0] for r in conn.execute("SELECT id FROM collocations ORDER BY id")]


async def test_a_cebuano_deck_of_clozes_imports_each_as_the_cloze_it_was_minted_from(tmp_path, spoken):
    units = _units()
    db = _import(tmp_path, await _minted_collection(tmp_path, list(units.values())))

    rows = {i.syntactic_unit.text: i for i in (db.get_collocation_by_id(cid)[1] for cid in _ids(tmp_path))}
    assert len(rows) == len(units)
    for name, unit in units.items():
        got = rows[unit.text]
        for field in _FIELDS:
            assert getattr(got.syntactic_unit, field) == getattr(unit, field), (name, field)
        assert set(got.directions) == {Direction.PRODUCTION}, name
        assert got.anki_note_id is not None
    assert rows[units["contrast"].text].syntactic_unit.disambig_key.startswith("morph:pair-")
    assert rows[units["focus"].text].syntactic_unit.disambig_key.startswith("morph:focus-")
    assert rows["sa"].syntactic_unit.source_sentence_translation == "I'm going to the market."
    assert rows[units["contrast-line"].text].syntactic_unit.source_sentence_translation == "I will go along tomorrow."


async def test_the_production_direction_keeps_the_anki_card(tmp_path, spoken):
    collection = await _minted_collection(tmp_path, [_plain()])
    card_id = sqlite3.connect(collection).execute("SELECT id FROM cards").fetchone()[0]
    db = _import(tmp_path, collection)
    (cid,) = _ids(tmp_path)
    assert db.get_collocation_by_id(cid)[1].directions[Direction.PRODUCTION].anki_card_id == card_id


# ── note_unit: the inverse of cloze_note_text ────────────────────────────────────────────────


@pytest.mark.parametrize("name", ["contrast", "contrast-line", "focus"])
def test_note_unit_inverts_cloze_note_text(name):
    from app.srs.contrast_card import cloze_note_text

    unit = _units()[name]
    field0 = cloze_note_text("ceb", unit, unit.source_sentence)
    back = note_unit("ceb", field0, grammar=unit.grammar, sentence_translation=unit.source_sentence_translation)
    assert back == unit


def test_a_plain_cloze_is_no_contrast_or_focus_note():
    unit = _plain()
    assert note_unit("ceb", unit.source_sentence, grammar="", sentence_translation="") is None


def test_a_grid_the_table_no_longer_makes_is_not_read_as_a_contrast_card():
    # the control: a grid with one form changed comes back None, so import_seed keeps it a plain cloze
    unit = _units()["contrast"]
    from app.srs.contrast_card import cloze_note_text

    field0 = cloze_note_text("ceb", unit, unit.source_sentence).replace("molakaw", "mulakaw")
    assert note_unit("ceb", field0, grammar=unit.grammar, sentence_translation="") is None


def test_a_language_with_no_morphology_reads_no_contrast_or_focus_note():
    assert note_unit("sl", "lakaw · walk<br>will walk: {{c1::molakaw}}", grammar="", sentence_translation="") is None


# ── the edges: what import_seed skips, and a deck imported twice ───────────────────────────────


def _edit_front(collection, front: str) -> None:
    with sqlite3.connect(collection) as conn:
        (flds,) = conn.execute("SELECT flds FROM notes").fetchone()
        conn.execute("UPDATE notes SET flds = ?, sfld = ?", (front + "\x1f" + flds.split("\x1f")[1], front))


@pytest.mark.parametrize("front", ["Moadto ko sa merkado.", "Moadto ko {{c1::<b></b>}} merkado."])
async def test_a_cloze_with_no_blank_to_read_is_skipped_not_fatal(tmp_path, spoken, front):
    collection = await _minted_collection(tmp_path, [_plain()])
    _edit_front(collection, front)
    tt = tmp_path / "tt.db"
    result = import_seed(
        deck_name=_DECK,
        anki_collection_path=collection,
        anki_media_path=tmp_path / "anki-media",
        anki_backup_dir=tmp_path / "backups",
        tunatale_db_path=str(tt),
        media_dir=tmp_path / "media",
        fallback_log_path=tmp_path / "fallback.log",
        language_code="ceb",
    )
    assert result["skipped_non_vocab"] == 1 and result["new_parents"] == 0
    assert _ids(tmp_path) == []


async def test_a_second_import_adds_nothing(tmp_path, spoken):
    collection = await _minted_collection(tmp_path, [_plain()])
    _import(tmp_path, collection)
    db = _import(tmp_path, collection)
    assert len(_ids(tmp_path)) == 1
    (cid,) = _ids(tmp_path)
    assert db.get_collocation_by_id(cid)[1].syntactic_unit.text == "sa"


async def test_a_note_already_linked_to_another_row_is_skipped(tmp_path, spoken):
    collection = await _minted_collection(tmp_path, [_plain()])
    db = _import(tmp_path, collection)
    _edit_front(collection, "Moadto ko {{c1::didto}} merkado.")  # same note id, another blank
    with sqlite3.connect(collection) as conn:
        conn.execute("UPDATE notes SET guid = 'other'")
    result = import_seed(
        deck_name=_DECK,
        anki_collection_path=collection,
        anki_media_path=tmp_path / "anki-media",
        anki_backup_dir=tmp_path / "backups",
        tunatale_db_path=str(tmp_path / "tt.db"),
        media_dir=tmp_path / "media",
        fallback_log_path=tmp_path / "fallback.log",
        language_code="ceb",
    )
    assert result["skipped_guid_collisions"] == 1
    assert [db.get_collocation_by_id(c)[1].syntactic_unit.text for c in _ids(tmp_path)] == ["sa"]


def test_a_focus_note_the_table_no_longer_makes_is_not_read_as_a_focus_card():
    from app.srs.contrast_card import cloze_note_text

    unit = _units()["focus"]
    field0 = cloze_note_text("ceb", unit, unit.source_sentence).replace("<b>Giinom</b>", "<b>Giinum</b>")
    assert field0 != cloze_note_text("ceb", unit, unit.source_sentence)
    assert note_unit("ceb", field0, grammar=unit.grammar, sentence_translation="") is None
