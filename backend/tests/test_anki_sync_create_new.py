"""Tests for S3.9: sync_create_new (addNote + media)."""

from __future__ import annotations

import logging
from datetime import UTC, date, datetime, time
from hashlib import sha256

import pytest

from app.cards.media.pipeline import MediaResult
from app.models.srs_item import Direction, SRSState
from app.models.syntactic_unit import BackField, SyntacticUnit
from app.plugins.anki_sync.sync import (
    AnkiSync,
    CardRecord,
    DuplicateNoteError,
    NoteRecord,
    OfflineWriter,
    _safe_stem,
)
from app.srs.database import SRSDatabase
from tests._helpers.anki_sync_create_new import FakeReader, _make_dual_collection_conn  # noqa: F401
from tests._helpers.col_crt import col_crt_of, local_col_crt

# ── Helpers ───────────────────────────────────────────────────────────────────


def _sha(data: bytes) -> str:
    return sha256(data).hexdigest()


def _make_db() -> SRSDatabase:
    return SRSDatabase(":memory:")


def _make_collection_conn():
    """Build minimal in-memory collection.anki2 for OfflineWriter.create_note tests."""
    import sqlite3

    from app.cards.vocab_notetype import SLOVENE_VOCAB

    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript("""
        CREATE TABLE col (
            id INTEGER, crt INTEGER, mod INTEGER, scm INTEGER, ver INTEGER,
            dty INTEGER, usn INTEGER, ls INTEGER, conf TEXT, models TEXT,
            decks TEXT, dconf TEXT, tags TEXT
        );
        CREATE TABLE notes (
            id INTEGER PRIMARY KEY, guid TEXT UNIQUE, mid INTEGER, mod INTEGER,
            usn INTEGER, tags TEXT, flds TEXT, sfld TEXT, csum INTEGER,
            flags INTEGER, data TEXT
        );
        CREATE TABLE cards (
            id INTEGER PRIMARY KEY, nid INTEGER, did INTEGER, ord INTEGER,
            mod INTEGER, usn INTEGER, type INTEGER, queue INTEGER, due INTEGER,
            ivl INTEGER, factor INTEGER, reps INTEGER, lapses INTEGER, left INTEGER,
            odue INTEGER, odid INTEGER, flags INTEGER, data TEXT
        );
        CREATE TABLE revlog (
            id INTEGER PRIMARY KEY, cid INTEGER, usn INTEGER, ease INTEGER,
            ivl INTEGER, lastIvl INTEGER, factor INTEGER, time INTEGER, type INTEGER
        );
        CREATE TABLE notetypes (
            id INTEGER PRIMARY KEY, name TEXT, mtime_secs INTEGER,
            usn INTEGER, config BLOB
        );
        CREATE TABLE templates (
            ntid INTEGER, ord INTEGER, name TEXT, mtime_secs INTEGER,
            usn INTEGER, config BLOB, PRIMARY KEY (ntid, ord)
        );
        CREATE TABLE fields (
            ntid INTEGER, ord INTEGER, name TEXT, config BLOB,
            PRIMARY KEY (ntid, ord)
        );
        CREATE TABLE decks (
            id INTEGER PRIMARY KEY, name TEXT, mtime_secs INTEGER,
            usn INTEGER, common BLOB
        );
    """)
    conn.execute("INSERT INTO col VALUES (1, 1704067200, 0, 1000, 18, 0, 0, 0, '{}', '{}', '{}', '{}', '{}')")
    conn.execute("INSERT INTO decks VALUES (12345, '0. Slovene', 0, 0, x'')")
    conn.execute(
        "INSERT INTO notetypes VALUES (1000001, ?, 0, 0, x'')",
        (SLOVENE_VOCAB.name,),
    )
    conn.executemany(
        "INSERT INTO fields VALUES (?, ?, ?, x'')",
        [(1000001, i, name) for i, name in enumerate(SLOVENE_VOCAB.field_names)],
    )
    conn.executemany(
        "INSERT INTO templates VALUES (?, ?, ?, 0, 0, x'')",
        [(1000001, 0, "Recognition"), (1000001, 1, "Production")],
    )
    conn.commit()
    return conn


def _add_item(db: SRSDatabase, text: str, translation: str) -> str:
    """Add a collocation with no Anki IDs. Returns guid."""
    unit = SyntacticUnit(text=text, translation=translation, word_count=1, difficulty=1, source="corpus")
    db.add_collocation(unit)
    return db.get_collocation(text).guid


def _add_item_with_anki_ids(db: SRSDatabase, text: str, translation: str, note_id: int = 9001) -> str:
    """Add a collocation WITH an Anki note_id already set."""
    guid = _add_item(db, text, translation)
    db.set_anki_ids(guid, note_id, {Direction.RECOGNITION: note_id * 10})
    return guid


def _add_cloze_item(db: SRSDatabase, text: str, sentence: str) -> str:
    """Add a cloze collocation with no Anki IDs. Returns guid."""
    unit = SyntacticUnit(
        text=text,
        translation="",
        word_count=1,
        difficulty=1,
        source="cloze",
        lemma=text.casefold(),
        source_sentence=sentence,
        card_type="cloze",
    )
    db.add_collocation(unit)
    return db.get_collocation(text).guid


class FakeCreateWriter:
    """Tracks calls for sync_create_new assertions."""

    def __init__(
        self,
        new_note_id: int = 5001,
        cards_by_ord: dict[int, int] | None = None,
    ) -> None:
        self.calls: list[tuple] = []
        self._new_note_id = new_note_id
        self._cards_by_ord = cards_by_ord if cards_by_ord is not None else {0: 50010, 1: 50011}

    def get_sort_field_name(self, model_name: str) -> str:
        return "Slovene"

    def create_note(
        self, deck_name: str, model_name: str, fields: dict, tags: list, language_code: str = "sl", course: bool = False
    ) -> int:
        self.calls.append(("create_note", deck_name, model_name, dict(fields), list(tags)))
        return self._new_note_id

    def store_media_file(self, filename: str, data: bytes) -> None:
        self.calls.append(("store_media_file", filename, len(data)))

    def get_cards_for_note(self, note_id: int) -> dict[int, int]:
        self.calls.append(("get_cards_for_note", note_id))
        return self._cards_by_ord

    # Stubs for the push path (not used in create_new tests)
    def update_note_fields(self, note_id, fields):
        return True

    def suspend(self, card_ids):
        pass

    def unsuspend(self, card_ids):
        pass

    def set_due_date(self, card_ids, days, ivl=None):
        pass

    def write_revlog(self, **kw):
        pass

    def set_specific_value_of_card(self, card_id, keys, new_values):
        pass

    def action_names(self) -> list[str]:
        return [c[0] for c in self.calls]


async def _no_media(word: str, english: str, *, used_image_urls: set[str], **_kwargs) -> MediaResult | None:
    return None


async def _forvo_media(word: str, english: str, *, used_image_urls: set[str], **_kwargs) -> MediaResult | None:
    return MediaResult(audio_bytes=b"mp3_data", audio_source="forvo")


async def _tts_media(word: str, english: str, *, used_image_urls: set[str], **_kwargs) -> MediaResult | None:
    return MediaResult(
        audio_bytes=b"tts_data",
        audio_source="tts",
        image_bytes=b"img_data",
        image_ext="jpg",
    )


async def _full_media(word: str, english: str, *, used_image_urls: set[str], **_kwargs) -> MediaResult | None:
    url = f"https://cdn.pixabay.com/{english}.jpg"
    used_image_urls.add(url)
    return MediaResult(
        audio_bytes=b"mp3_data",
        audio_source="forvo",
        image_bytes=b"img_data",
        image_ext="jpg",
        image_url=url,
    )


def _make_cloze_collection_conn():
    """Build minimal in-memory collection.anki2 with the Cloze notetype pre-seeded."""
    import sqlite3

    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript("""
        CREATE TABLE col (
            id INTEGER, crt INTEGER, mod INTEGER, scm INTEGER, ver INTEGER,
            dty INTEGER, usn INTEGER, ls INTEGER, conf TEXT, models TEXT,
            decks TEXT, dconf TEXT, tags TEXT
        );
        CREATE TABLE notes (
            id INTEGER PRIMARY KEY, guid TEXT UNIQUE, mid INTEGER, mod INTEGER,
            usn INTEGER, tags TEXT, flds TEXT, sfld TEXT, csum INTEGER,
            flags INTEGER, data TEXT
        );
        CREATE TABLE cards (
            id INTEGER PRIMARY KEY, nid INTEGER, did INTEGER, ord INTEGER,
            mod INTEGER, usn INTEGER, type INTEGER, queue INTEGER, due INTEGER,
            ivl INTEGER, factor INTEGER, reps INTEGER, lapses INTEGER, left INTEGER,
            odue INTEGER, odid INTEGER, flags INTEGER, data TEXT
        );
        CREATE TABLE revlog (
            id INTEGER PRIMARY KEY, cid INTEGER, usn INTEGER, ease INTEGER,
            ivl INTEGER, lastIvl INTEGER, factor INTEGER, time INTEGER, type INTEGER
        );
        CREATE TABLE notetypes (
            id INTEGER PRIMARY KEY, name TEXT, mtime_secs INTEGER,
            usn INTEGER, config BLOB
        );
        CREATE TABLE templates (
            ntid INTEGER, ord INTEGER, name TEXT, mtime_secs INTEGER,
            usn INTEGER, config BLOB, PRIMARY KEY (ntid, ord)
        );
        CREATE TABLE fields (
            ntid INTEGER, ord INTEGER, name TEXT, config BLOB,
            PRIMARY KEY (ntid, ord)
        );
        CREATE TABLE decks (
            id INTEGER PRIMARY KEY, name TEXT, mtime_secs INTEGER,
            usn INTEGER, common BLOB
        );
    """)
    conn.execute("INSERT INTO col VALUES (1, 1704067200, 0, 1000, 18, 0, 0, 0, '{}', '{}', '{}', '{}', '{}')")
    conn.execute("INSERT INTO decks VALUES (12345, '0. Slovene', 0, 0, x'')")
    conn.execute("INSERT INTO notetypes VALUES (1000001, 'Cloze', 0, 0, x'')")
    conn.executemany(
        "INSERT INTO fields VALUES (?, ?, ?, x'')",
        [(1000001, i, name) for i, name in enumerate(["Text", "Back Extra"])],
    )
    conn.executemany(
        "INSERT INTO templates VALUES (?, ?, ?, 0, 0, x'')",
        [(1000001, 0, "Cloze")],
    )
    conn.commit()
    return conn


# ── TestClozeNote ─────────────────────────────────────────────────────────────


class TestClozeNote:
    def test_create_cloze_note_steps_past_a_taken_card_id(self):
        """The card id starts at ``note_id + ord`` and must step over anything
        already sitting there, or the INSERT hits a PK collision.

        Deterministic on purpose. This loop DOES get exercised incidentally when
        two notes are created inside the same millisecond, which made it a
        timing-dependent coverage line: it was covered on an idle machine and
        uncovered under parallel load (`pytest -n auto`), so unrelated work that
        shifted timings could flip the 100% gate. Forcing the collision pins it.
        """
        anki_conn = _make_cloze_collection_conn()
        writer = OfflineWriter(anki_conn)
        # note_id = max(now_ms, MAX(notes.id) + 1) — seed a note far in the
        # future so the next id is predictable, then squat on its card id.
        taken = 9_000_000_000_000
        anki_conn.execute(
            "INSERT INTO notes (id, guid, mid, mod, usn, tags, flds, sfld, csum, flags, data) "
            "VALUES (?, 'squatter', 1000001, 0, -1, '', '', '', 0, 0, '')",
            (taken,),
        )
        anki_conn.execute(
            "INSERT INTO cards (id, nid, did, ord, mod, usn, type, queue, due, ivl, "
            "factor, reps, lapses, left, odue, odid, flags, data) "
            "VALUES (?, ?, 1, 0, 0, -1, 0, 0, 1, 0, 0, 0, 0, 0, 0, 0, 0, '')",
            (taken + 1, taken),
        )

        note_id = writer.create_cloze_note(
            deck_name="0. Slovene",
            cloze_text="knjiga, {{c1::ki}} je tam",
            tags=["tunatale"],
            language_code="sl",
        )

        assert note_id == taken + 1
        card = anki_conn.execute("SELECT id FROM cards WHERE nid = ?", (note_id,)).fetchone()
        assert card["id"] == taken + 2, "the taken id must be stepped over, not overwritten"

    def test_create_cloze_note_inserts_cloze_note_with_single_card(self):
        """create_cloze_note inserts note with correct notetype, usn=-1, single card."""
        anki_conn = _make_cloze_collection_conn()
        writer = OfflineWriter(anki_conn)
        cloze_text = "knjiga, {{c1::ki}} je tam"

        note_id = writer.create_cloze_note(
            deck_name="0. Slovene",
            cloze_text=cloze_text,
            tags=["tunatale", "cloze"],
            language_code="sl",
        )

        note = anki_conn.execute("SELECT * FROM notes WHERE id = ?", (note_id,)).fetchone()
        assert note is not None
        assert note["mid"] == 1000001  # Cloze notetype
        assert note["usn"] == -1
        assert note["mod"] > 0
        assert "tunatale" in note["tags"]
        assert "cloze" in note["tags"]

        cards = anki_conn.execute("SELECT * FROM cards WHERE nid = ?", (note_id,)).fetchall()
        assert len(cards) == 1
        card = cards[0]
        assert card["type"] == 0
        assert card["queue"] == 0
        assert card["ord"] == 0
        assert card["usn"] == -1

    def test_create_cloze_note_raises_if_cloze_notetype_missing(self):
        """Missing Cloze notetype raises ValueError."""
        import sqlite3

        conn = sqlite3.connect(":memory:")
        conn.row_factory = sqlite3.Row
        conn.executescript("""
            CREATE TABLE col (id INTEGER, crt INTEGER, mod INTEGER, scm INTEGER, ver INTEGER, dty INTEGER, usn INTEGER, ls INTEGER, conf TEXT, models TEXT, decks TEXT, dconf TEXT, tags TEXT);
            CREATE TABLE notes (id INTEGER PRIMARY KEY, guid TEXT UNIQUE, mid INTEGER, mod INTEGER, usn INTEGER, tags TEXT, flds TEXT, sfld TEXT, csum INTEGER, flags INTEGER, data TEXT);
            CREATE TABLE cards (id INTEGER PRIMARY KEY, nid INTEGER, did INTEGER, ord INTEGER, mod INTEGER, usn INTEGER, type INTEGER, queue INTEGER, due INTEGER, ivl INTEGER, factor INTEGER, reps INTEGER, lapses INTEGER, left INTEGER, odue INTEGER, odid INTEGER, flags INTEGER, data TEXT);
            CREATE TABLE revlog (id INTEGER PRIMARY KEY, cid INTEGER, usn INTEGER, ease INTEGER, ivl INTEGER, lastIvl INTEGER, factor INTEGER, time INTEGER, type INTEGER);
            CREATE TABLE notetypes (id INTEGER PRIMARY KEY, name TEXT, mtime_secs INTEGER, usn INTEGER, config BLOB);
            CREATE TABLE templates (ntid INTEGER, ord INTEGER, name TEXT, mtime_secs INTEGER, usn INTEGER, config BLOB, PRIMARY KEY (ntid, ord));
            CREATE TABLE fields (ntid INTEGER, ord INTEGER, name TEXT, config BLOB, PRIMARY KEY (ntid, ord));
            CREATE TABLE decks (id INTEGER PRIMARY KEY, name TEXT, mtime_secs INTEGER, usn INTEGER, common BLOB);
        """)
        conn.execute("INSERT INTO col VALUES (1, 1704067200, 0, 1000, 18, 0, 0, 0, '{}', '{}', '{}', '{}', '{}')")
        conn.execute("INSERT INTO decks VALUES (12345, '0. Slovene', 0, 0, x'')")
        conn.commit()

        writer = OfflineWriter(conn)
        with pytest.raises(ValueError, match="Cloze notetype not found"):
            writer.create_cloze_note(deck_name="0. Slovene", cloze_text="test", language_code="sl")

    def test_create_cloze_note_raises_if_deck_missing(self):
        """Missing deck name raises ValueError."""
        anki_conn = _make_cloze_collection_conn()
        writer = OfflineWriter(anki_conn)
        with pytest.raises(ValueError, match="not found"):
            writer.create_cloze_note(deck_name="Nonexistent Deck", cloze_text="test", language_code="sl")

    def test_create_cloze_note_duplicate_guid_raises(self):
        """Same cloze_text called twice raises DuplicateNoteError."""
        anki_conn = _make_cloze_collection_conn()
        writer = OfflineWriter(anki_conn)
        cloze_text = "knjiga, {{c1::ki}} je tam"

        writer.create_cloze_note(deck_name="0. Slovene", cloze_text=cloze_text, language_code="sl")
        with pytest.raises(DuplicateNoteError):
            writer.create_cloze_note(deck_name="0. Slovene", cloze_text=cloze_text, language_code="sl")

    def test_create_cloze_note_places_the_card_at_the_front_of_the_new_queue(self):
        """Cloze card uses the same front-of-queue allocator as create_note. Under
        DECK gather (Anki's app default) the front is the LOWEST position, so the new
        card lands below the existing one — not at MAX(due)+1, which is where these
        were invisible before Layer 83."""
        anki_conn = _make_cloze_collection_conn()
        # Pre-populate with an existing card at due=5
        existing_id = 9001
        guid = "aabbccdd00112233"
        anki_conn.execute(
            "INSERT INTO notes (id, guid, mid, mod, usn, tags, flds, sfld, csum, flags, data) "
            "VALUES (?, ?, 1000001, 0, 0, '', 'existing', 'existing', 0, 0, '')",
            (existing_id, guid),
        )
        anki_conn.execute(
            "INSERT INTO cards (id, nid, did, ord, mod, usn, type, queue, due, ivl, factor, reps, lapses, left, odue, odid, flags, data) "
            "VALUES (?, 9001, 12345, 0, 0, 0, 0, 0, 5, 0, 0, 0, 0, 0, 0, 0, 0, '')",
            (existing_id * 10,),
        )
        anki_conn.commit()

        writer = OfflineWriter(anki_conn)
        note_id = writer.create_cloze_note(
            deck_name="0. Slovene",
            cloze_text="knjiga, {{c1::je}} tam",
            language_code="sl",
        )
        due = anki_conn.execute("SELECT due FROM cards WHERE nid = ?", (note_id,)).fetchone()
        assert due is not None
        assert due["due"] < 5, "the new cloze card must sort ahead of the existing card at position 5"

    def test_create_cloze_note_allocates_at_the_tail_under_highest_position_gather(self):
        """The mirror image: under HighestPosition the tail IS the front, so the same
        allocator hands out MAX(due)+1. Proves the writer reads the setting."""
        anki_conn = _make_cloze_collection_conn()
        existing_id = 9001
        anki_conn.execute(
            "INSERT INTO notes (id, guid, mid, mod, usn, tags, flds, sfld, csum, flags, data) "
            "VALUES (?, ?, 1000001, 0, 0, '', 'existing', 'existing', 0, 0, '')",
            (existing_id, "aabbccdd00112233"),
        )
        anki_conn.execute(
            "INSERT INTO cards (id, nid, did, ord, mod, usn, type, queue, due, ivl, factor, reps, lapses, left, odue, odid, flags, data) "
            "VALUES (?, 9001, 12345, 0, 0, 0, 0, 0, 5, 0, 0, 0, 0, 0, 0, 0, 0, '')",
            (existing_id * 10,),
        )
        anki_conn.commit()

        writer = OfflineWriter(anki_conn, gather_descending=True)
        note_id = writer.create_cloze_note(
            deck_name="0. Slovene",
            cloze_text="knjiga, {{c1::je}} tam",
            language_code="sl",
        )
        due = anki_conn.execute("SELECT due FROM cards WHERE nid = ?", (note_id,)).fetchone()
        assert due["due"] == 6  # MAX(5) + 1


# ── TestSyncCreateNewRouting ──────────────────────────────────────────────────


class TestSyncCreateNewRouting:
    async def test_sync_create_new_routes_cloze_items_to_create_cloze_note(self):
        """Cloze items create Anki notes with Cloze notetype and {{c1::word}} text."""
        db = _make_db()
        _add_cloze_item(db, "ki", "knjiga, ki je tam")

        anki_conn = _make_dual_collection_conn()
        writer = OfflineWriter(anki_conn)
        await AnkiSync(
            _anki_col_crt=col_crt_of(anki_conn), db=db, _reader=FakeReader(), _writer=writer
        ).sync_create_new(deck_name="0. Slovene", model_name="Slovene Vocabulary")

        notes = anki_conn.execute("SELECT n.id, n.mid, n.flds, n.tags FROM notes n").fetchall()
        assert len(notes) == 1
        note = notes[0]
        assert note["mid"] == 1000002  # Cloze notetype
        assert "tunatale" in note["tags"]
        assert "cloze" in note["tags"]
        flds = note["flds"].split("\x1f")
        assert flds[0] == "knjiga, {{c1::ki}} je tam"

        # Cloze direction maps to PRODUCTION (not RECOGNITION)
        guid = db.get_collocation("ki").guid
        item = db.get_collocation_by_guid(guid)
        assert Direction.PRODUCTION in item.directions
        assert Direction.RECOGNITION not in item.directions

    async def test_sync_create_new_cloze_includes_sentence_translation_in_back_extra(self):
        """Cloze notes with sentence_translation get <span class='st'> in back_extra."""
        db = _make_db()
        unit = SyntacticUnit(
            text="vsak",
            translation="every",
            word_count=1,
            difficulty=1,
            source="llm",
            lemma="vsak",
            source_sentence="Odprto je vsak dan",
            source_sentence_translation="It is open every day",
            card_type="cloze",
        )
        db.add_collocation(unit)
        item = db.get_collocation("vsak")
        assert item is not None

        anki_conn = _make_dual_collection_conn()
        writer = OfflineWriter(anki_conn)
        await AnkiSync(
            _anki_col_crt=col_crt_of(anki_conn), db=db, _reader=FakeReader(), _writer=writer
        ).sync_create_new(deck_name="0. Slovene", model_name="Slovene Vocabulary")

        notes = anki_conn.execute("SELECT n.flds FROM notes n").fetchall()
        assert len(notes) == 1
        flds = notes[0][0].split("\x1f")
        assert "<i>every</i>" in flds[1]
        assert '<span class="st">It is open every day</span>' in flds[1]

    async def test_sync_create_new_cloze_with_audio_writes_sound_tag_and_copies_mp3(self, tmp_path):
        """Cloze with sentence audio: back_extra has [sound:...] and media file is stored."""
        db = _make_db()
        unit = SyntacticUnit(
            text="še",
            translation="yet",
            word_count=1,
            difficulty=1,
            source="llm",
            lemma="še",
            source_sentence="Ja, še nisem videl.",
            card_type="cloze",
        )
        db.add_collocation(unit)
        item = db.get_collocation_by_lemma("še")
        assert item is not None
        coll_id = db.get_collocation_by_lemma_with_id("še")[0]
        # Seed the audio media row + the source file in TT's media dir (where
        # _copy_tt_media_to_anki reads from — conftest pins _MEDIA_DIR to tmp).
        import app.plugins.anki_sync.sync as sync_mod

        (sync_mod._MEDIA_DIR / "tts_sentence_abc.mp3").write_bytes(b"fake-mp3")
        db.add_media(
            collocation_id=coll_id,
            kind="audio_tts_sentence",
            filename="tts_sentence_abc.mp3",
            path="media/tts_sentence_abc.mp3",
            anki_filename="",
            sha256="abc",
            size_bytes=8,
        )

        anki_conn = _make_dual_collection_conn()
        writer = OfflineWriter(anki_conn, media_dir=tmp_path)
        await AnkiSync(
            _anki_col_crt=col_crt_of(anki_conn), db=db, _reader=FakeReader(), _writer=writer
        ).sync_create_new(deck_name="0. Slovene", model_name="Slovene Vocabulary")

        notes = anki_conn.execute("SELECT n.flds FROM notes n").fetchall()
        assert len(notes) == 1
        flds = notes[0][0].split("\x1f")
        assert "[sound:tts_sentence_abc.mp3]" in flds[1]
        # The file was actually copied from TT's media dir into Anki's media dir.
        assert (tmp_path / "tts_sentence_abc.mp3").read_bytes() == b"fake-mp3"

    async def test_sync_create_new_routes_vocab_items_to_create_note(self):
        """Vocab items go through existing create_note path."""
        db = _make_db()
        _add_item(db, "voda", "water")

        anki_conn = _make_dual_collection_conn()
        writer = OfflineWriter(anki_conn)
        await AnkiSync(
            _anki_col_crt=col_crt_of(anki_conn), db=db, _reader=FakeReader(), _writer=writer
        ).sync_create_new(deck_name="0. Slovene", model_name="Slovene Vocabulary")

        notes = anki_conn.execute("SELECT n.id, n.mid, n.flds FROM notes n").fetchall()
        assert len(notes) == 1
        note = notes[0]
        assert note["mid"] == 1000001  # Slovene Vocabulary notetype
        flds = note["flds"].split("\x1f")
        assert flds[0] == "voda"

    async def test_sync_create_new_vocab_media_lands_in_tt_dir_and_row(self):
        """Sync-generated vocab media must also land in TT's media dir + a media row
        so the frontend serves it — not only Anki's collection.media. Regression for
        'image works in Anki but is broken/absent in TunaTale'."""
        import app.plugins.anki_sync.sync as sync_mod

        db = _make_db()
        _add_item(db, "voda", "water")
        coll_id = db.get_collocation_id_by_guid(db.get_collocation("voda").guid)

        anki_conn = _make_dual_collection_conn()
        writer = OfflineWriter(anki_conn)
        await AnkiSync(
            _anki_col_crt=col_crt_of(anki_conn), db=db, _reader=FakeReader(), _writer=writer
        ).sync_create_new(deck_name="0. Slovene", model_name="Slovene Vocabulary", _media_fn=_full_media)

        # Media rows recorded (the frontend resolves image_url/audio_url from these).
        aud = db.get_audio_filename(coll_id)
        img = db.get_image_filename(coll_id)
        assert aud and img, f"no TT media rows: audio={aud} image={img}"
        # Files written to TT's canonical media dir (conftest pins _MEDIA_DIR to tmp).
        assert (sync_mod._MEDIA_DIR / aud).read_bytes() == b"mp3_data"
        assert (sync_mod._MEDIA_DIR / img).read_bytes() == b"img_data"

    async def test_sync_create_new_reuses_existing_tt_media(self, tmp_path):
        """A card completed at add time (image + audio already in TT) must NOT be
        re-fetched at sync — sync attaches the existing media. Without this a card
        would get a second, different Pixabay image and Anki↔TT would diverge."""
        import app.plugins.anki_sync.sync as sync_mod

        db = _make_db()
        _add_item(db, "voda", "water")
        coll_id = db.get_collocation_id_by_guid(db.get_collocation("voda").guid)

        # Pre-store the add-time media (what generate_vocab_media writes at /items).
        (sync_mod._MEDIA_DIR / "sl_voda.mp3").write_bytes(b"addtime-aud")
        (sync_mod._MEDIA_DIR / "img_water.jpg").write_bytes(b"addtime-img")
        db.add_media(coll_id, "audio_forvo", "sl_voda.mp3", "media/sl_voda.mp3", "sl_voda.mp3", "s", 11)
        db.add_media(coll_id, "image", "img_water.jpg", "media/img_water.jpg", "img_water.jpg", "s", 11)

        called = False

        async def _spy_media(*_a, **_k):  # must NOT be invoked
            nonlocal called
            called = True
            return MediaResult(audio_bytes=b"OTHER", audio_source="forvo", image_bytes=b"OTHER", image_ext="jpg")

        anki_conn = _make_dual_collection_conn()
        writer = OfflineWriter(anki_conn, media_dir=tmp_path)
        await AnkiSync(
            _anki_col_crt=col_crt_of(anki_conn), db=db, _reader=FakeReader(), _writer=writer
        ).sync_create_new(deck_name="0. Slovene", model_name="Slovene Vocabulary", _media_fn=_spy_media)

        assert called is False, "media_fn was called despite existing TT media"
        # No duplicate media rows — still exactly the add-time filenames.
        assert db.get_audio_filename(coll_id) == "sl_voda.mp3"
        assert db.get_image_filename(coll_id) == "img_water.jpg"
        # The note references the reused filenames and the bytes were copied to Anki.
        flds = anki_conn.execute("SELECT n.flds FROM notes n").fetchone()["flds"]
        assert "[sound:sl_voda.mp3]" in flds
        assert '<img src="img_water.jpg">' in flds
        assert (tmp_path / "sl_voda.mp3").read_bytes() == b"addtime-aud"
        assert (tmp_path / "img_water.jpg").read_bytes() == b"addtime-img"

    async def test_sync_create_new_mixed_batch(self):
        """One vocab + one cloze in the same batch: both land correctly."""
        db = _make_db()
        vocab_guid = _add_item(db, "voda", "water")
        cloze_guid = _add_cloze_item(db, "ki", "knjiga, ki je tam")

        anki_conn = _make_dual_collection_conn()
        writer = OfflineWriter(anki_conn)
        await AnkiSync(
            _anki_col_crt=col_crt_of(anki_conn), db=db, _reader=FakeReader(), _writer=writer
        ).sync_create_new(deck_name="0. Slovene", model_name="Slovene Vocabulary")

        notes = anki_conn.execute("SELECT n.id, n.mid, n.guid, n.tags FROM notes n ORDER BY n.id").fetchall()
        assert len(notes) == 2

        # Cloze note
        cloze_notes = [n for n in notes if "cloze" in n["tags"]]
        assert len(cloze_notes) == 1
        assert cloze_notes[0]["mid"] == 1000002

        # Vocab note
        vocab_notes = [n for n in notes if "cloze" not in n["tags"]]
        assert len(vocab_notes) == 1
        assert vocab_notes[0]["mid"] == 1000001

        # Both items have anki_note_id set
        assert db.get_collocation_by_guid(cloze_guid).anki_note_id is not None
        assert db.get_collocation_by_guid(vocab_guid).anki_note_id is not None

    async def test_sync_create_new_uses_slovene_voc_for_source_llm(self):
        """LingQ /listen pushes TT rows with source='llm'; sync_create_new must
        create them as Slovene Vocabulary notes (not Basic) with 2 cards (Recognition + Production)."""
        db = _make_db()
        unit = SyntacticUnit(text="nič", translation="nothing", word_count=1, difficulty=1, source="llm")
        db.add_collocation(unit)
        guid = db.get_collocation("nič").guid

        anki_conn = _make_dual_collection_conn()
        writer = OfflineWriter(anki_conn)
        await AnkiSync(
            _anki_col_crt=col_crt_of(anki_conn), db=db, _reader=FakeReader(), _writer=writer
        ).sync_create_new(deck_name="0. Slovene", model_name="Slovene Vocabulary")

        notes = anki_conn.execute("SELECT id, mid, flds FROM notes").fetchall()
        assert len(notes) == 1
        assert notes[0]["mid"] == 1000001  # Slovene Vocabulary notetype
        # Both Recognition + Production cards were created
        cards = anki_conn.execute("SELECT ord FROM cards WHERE nid = ? ORDER BY ord", (notes[0]["id"],)).fetchall()
        assert [c["ord"] for c in cards] == [0, 1]
        # TT collocation has both directions populated with the new Anki card_ids
        item = db.get_collocation_by_guid(guid)
        rec = item.directions[Direction.RECOGNITION]
        prod = item.directions[Direction.PRODUCTION]
        assert rec.anki_card_id is not None
        assert prod.anki_card_id is not None
        assert rec.anki_card_id != prod.anki_card_id

    async def test_sync_create_new_vocab_duplicate_guid_links_not_creates(self):
        """If an Anki note with the matching guid already exists, sync_create_new
        catches DuplicateNoteError and links the TT row to the existing note rather
        than creating a duplicate. This is the spec the buggy LingQ importer violated.
        """
        db = _make_db()
        guid = _add_item(db, "trgovina", "shop")

        anki_conn = _make_dual_collection_conn()
        writer = OfflineWriter(anki_conn)
        await AnkiSync(
            _anki_col_crt=col_crt_of(anki_conn), db=db, _reader=FakeReader(), _writer=writer
        ).sync_create_new(deck_name="0. Slovene", model_name="Slovene Vocabulary")
        # Clear anki_note_id to simulate "the same word is being re-added".
        with db._get_conn() as conn:
            conn.execute("UPDATE collocations SET anki_note_id = NULL WHERE guid = ?", (guid,))
            db._commit(conn)

        report = await AnkiSync(
            _anki_col_crt=col_crt_of(anki_conn), db=db, _reader=FakeReader(), _writer=writer
        ).sync_create_new(deck_name="0. Slovene", model_name="Slovene Vocabulary")
        # Second pass: linked (1), not created (0). No duplicate note in Anki.
        assert report.created == 0
        assert report.linked == 1
        note_count = anki_conn.execute("SELECT COUNT(*) FROM notes").fetchone()[0]
        assert note_count == 1

    async def test_sync_create_new_cloze_duplicate_guid(self):
        """Cloze item whose text already exists as an Anki note uses DuplicateNoteError path."""
        db = _make_db()
        cloze_guid = _add_cloze_item(db, "ki", "knjiga, ki je tam")

        anki_conn = _make_dual_collection_conn()
        writer = OfflineWriter(anki_conn)

        # First sync creates the cloze note
        await AnkiSync(
            _anki_col_crt=col_crt_of(anki_conn), db=db, _reader=FakeReader(), _writer=writer
        ).sync_create_new(deck_name="0. Slovene", model_name="Slovene Vocabulary")

        # Clear anki_note_id so the item appears unsynced again
        with db._get_conn() as conn:
            conn.execute("UPDATE collocations SET anki_note_id = NULL WHERE guid = ?", (cloze_guid,))
            db._commit(conn)

        # Second sync hits DuplicateNoteError → linked (+1), not created
        report = await AnkiSync(
            _anki_col_crt=col_crt_of(anki_conn), db=db, _reader=FakeReader(), _writer=writer
        ).sync_create_new(deck_name="0. Slovene", model_name="Slovene Vocabulary")
        assert report.created == 0
        assert report.linked == 1

        # anki_note_id is still set from the linked path
        item = db.get_collocation_by_guid(cloze_guid)
        assert item.anki_note_id is not None
        # Cloze still has only PRODUCTION direction
        assert Direction.PRODUCTION in item.directions
        assert Direction.RECOGNITION not in item.directions

    async def test_sync_create_new_case_cloze_with_grammar_hint(self):
        """Morphology cloze writes plain {{c1::surface}} to Anki Text field, grammar hint to Back Extra."""
        db = _make_db()
        from app.srs.function_words import format_morphology_hint, make_morphology_cloze_text

        morph_cloze_sentence = make_morphology_cloze_text(
            "Ljubljano",
            "ljubljana",
            "Grem v Ljubljano s prijateljem.",
        )
        grammar_hint = format_morphology_hint("ljubljana", "noun:acc:sg", "sl")
        unit = SyntacticUnit(
            text="Ljubljano",
            translation="Ljubljana",
            word_count=1,
            difficulty=1,
            source="llm",
            lemma="ljubljana",
            disambig_key="morph:noun-acc-sg",
            card_type="cloze",
            source_sentence=morph_cloze_sentence,
            source_sentence_translation="I'm going to Ljubljana with a friend.",
            grammar=grammar_hint,
        )
        db.add_collocation(unit)

        anki_conn = _make_dual_collection_conn()
        writer = OfflineWriter(anki_conn)
        await AnkiSync(
            _anki_col_crt=col_crt_of(anki_conn), db=db, _reader=FakeReader(), _writer=writer
        ).sync_create_new(deck_name="0. Slovene", model_name="Slovene Vocabulary")

        notes = anki_conn.execute("SELECT n.id, n.mid, n.flds, n.tags, n.guid FROM notes n").fetchall()
        assert len(notes) == 1
        note = notes[0]
        assert note["mid"] == 1000002  # Cloze notetype
        flds = note["flds"].split("\x1f")
        assert flds[0] == "Grem v Ljubljan{{c1::o}} s prijateljem."

        # Back Extra contains translation, sentence translation, and grammar hint
        assert "Ljubljana" in flds[1]
        assert "I'm going to Ljubljana with a friend." in flds[1]
        assert "ljubljana, accusative singular" in flds[1]
        assert 'class="grammar"' in flds[1]

        # Verify GUID stability — re-sync with cleared anki_note_id should link, not duplicate
        guid = db.get_collocation("Ljubljano").guid
        with db._get_conn() as conn:
            conn.execute("UPDATE collocations SET anki_note_id = NULL WHERE guid = ?", (guid,))
            db._commit(conn)

        report = await AnkiSync(
            _anki_col_crt=col_crt_of(anki_conn), db=db, _reader=FakeReader(), _writer=writer
        ).sync_create_new(deck_name="0. Slovene", model_name="Slovene Vocabulary")
        assert report.created == 0
        assert report.linked == 1

    async def test_skips_wholly_suspended_item(self):
        """An item whose directions are ALL suspended is skipped.

        Covers the orphan-resurrection bug: a synced-then-untracked item's
        anki_note_id was cleared by orphan recovery, but sync_create_new must
        not re-create a card for it.
        """
        db = _make_db()
        guid = _add_item(db, "voda", "water")

        row_id = db.get_collocation_id_by_guid(guid)
        db.set_state_by_id(row_id, SRSState.SUSPENDED)

        anki_conn = _make_dual_collection_conn()
        writer = OfflineWriter(anki_conn)
        report = await AnkiSync(
            _anki_col_crt=col_crt_of(anki_conn), db=db, _reader=FakeReader(), _writer=writer
        ).sync_create_new(deck_name="0. Slovene", model_name="Slovene Vocabulary")

        assert report.count == 0
        assert report.created == 0
        notes = anki_conn.execute("SELECT COUNT(*) FROM notes").fetchone()[0]
        assert notes == 0

    async def test_creates_note_for_partially_suspended_item(self):
        """An item with one direction active and one suspended still gets a card."""
        db = _make_db()
        guid = _add_item(db, "voda", "water")

        row_id = db.get_collocation_id_by_guid(guid)
        db.set_state_by_id(row_id, SRSState.SUSPENDED, direction=Direction.PRODUCTION)

        anki_conn = _make_dual_collection_conn()
        writer = OfflineWriter(anki_conn)
        report = await AnkiSync(
            _anki_col_crt=col_crt_of(anki_conn), db=db, _reader=FakeReader(), _writer=writer
        ).sync_create_new(deck_name="0. Slovene", model_name="Slovene Vocabulary")

        assert report.count == 1
        assert report.created == 1
        notes = anki_conn.execute("SELECT COUNT(*) FROM notes").fetchone()[0]
        assert notes == 1

    async def test_dry_run_excludes_wholly_suspended(self):
        """dry_run count excludes wholly-suspended items."""
        db = _make_db()
        guid = _add_item(db, "voda", "water")
        _add_item(db, "vino", "wine")

        row_id = db.get_collocation_id_by_guid(guid)
        db.set_state_by_id(row_id, SRSState.SUSPENDED)

        writer = FakeCreateWriter()
        report = await AnkiSync(
            _anki_col_crt=local_col_crt(), db=db, _reader=FakeReader(), _writer=writer
        ).sync_create_new(deck_name="0. Slovene", model_name="Slovene Vocabulary", dry_run=True)

        assert report.count == 1
        assert "create_note" not in writer.action_names()


# ── TestListItemsWithoutAnkiNote ──────────────────────────────────────────────


class TestListItemsWithoutAnkiNote:
    def test_returns_item_without_anki_note(self):
        db = _make_db()
        guid = _add_item(db, "voda", "water")
        rows = db.list_items_without_anki_note()
        assert len(rows) == 1
        assert rows[0][0] == guid
        assert rows[0][1].syntactic_unit.text == "voda"

    def test_excludes_item_with_anki_note(self):
        db = _make_db()
        _add_item_with_anki_ids(db, "voda", "water")
        assert db.list_items_without_anki_note() == []

    def test_returns_empty_when_db_empty(self):
        db = _make_db()
        assert db.list_items_without_anki_note() == []

    def test_returns_only_items_without_note(self):
        db = _make_db()
        _add_item_with_anki_ids(db, "voda", "water")
        guid2 = _add_item(db, "miza", "table")
        rows = db.list_items_without_anki_note()
        assert len(rows) == 1
        assert rows[0][0] == guid2


# ── TestSafeStem ──────────────────────────────────────────────────────────────


class TestSafeStem:
    def test_basic_ascii(self):
        assert _safe_stem("voda", "sl") == "sl_voda"

    def test_spaces_become_underscores(self):
        assert _safe_stem("letni čas", "sl") == "sl_letni_čas"

    def test_strips_special_chars(self):
        assert _safe_stem("hello!", "tts") == "tts_hello"

    def test_prefix_applied(self):
        assert _safe_stem("table", "img").startswith("img_")


# ── TestSyncCreateNew ─────────────────────────────────────────────────────────


class TestSyncCreateNew:
    async def test_creates_note_for_item_without_anki_id(self):
        db = _make_db()
        _add_item(db, "voda", "water")
        writer = FakeCreateWriter()
        report = await AnkiSync(
            _anki_col_crt=local_col_crt(), db=db, _reader=FakeReader(), _writer=writer
        ).sync_create_new(deck_name="0. Slovene", model_name="Slovene Vocabulary")
        assert report.count == 1
        assert "create_note" in writer.action_names()

    async def test_skips_item_with_existing_anki_id(self):
        db = _make_db()
        _add_item_with_anki_ids(db, "voda", "water")
        writer = FakeCreateWriter()
        report = await AnkiSync(
            _anki_col_crt=local_col_crt(), db=db, _reader=FakeReader(), _writer=writer
        ).sync_create_new(deck_name="0. Slovene", model_name="Slovene Vocabulary")
        assert report.count == 0
        assert "create_note" not in writer.action_names()

    async def test_returns_zero_when_no_new_items(self):
        db = _make_db()
        writer = FakeCreateWriter()
        report = await AnkiSync(
            _anki_col_crt=local_col_crt(), db=db, _reader=FakeReader(), _writer=writer
        ).sync_create_new(deck_name="0. Slovene", model_name="Slovene Vocabulary")
        assert report.count == 0

    async def test_dry_run_counts_but_does_not_write(self):
        db = _make_db()
        _add_item(db, "voda", "water")
        writer = FakeCreateWriter()
        report = await AnkiSync(
            _anki_col_crt=local_col_crt(), db=db, _reader=FakeReader(), _writer=writer
        ).sync_create_new(deck_name="0. Slovene", model_name="Slovene Vocabulary", dry_run=True)
        assert report.count == 1
        assert "create_note" not in writer.action_names()
        # DB not updated
        assert db.list_items_without_anki_note()[0][0] is not None

    async def test_no_media_fn_creates_note_with_empty_media_fields(self):
        db = _make_db()
        _add_item(db, "voda", "water")
        writer = FakeCreateWriter()
        await AnkiSync(_anki_col_crt=local_col_crt(), db=db, _reader=FakeReader(), _writer=writer).sync_create_new(
            deck_name="0. Slovene", model_name="Slovene Vocabulary", _media_fn=None
        )
        call = next(c for c in writer.calls if c[0] == "create_note")
        fields = call[3]
        assert fields["Audio"] == ""
        assert fields["Image"] == ""

    async def test_forvo_audio_uses_sl_prefix(self):
        db = _make_db()
        _add_item(db, "voda", "water")
        writer = FakeCreateWriter()
        await AnkiSync(_anki_col_crt=local_col_crt(), db=db, _reader=FakeReader(), _writer=writer).sync_create_new(
            deck_name="0. Slovene", model_name="Slovene Vocabulary", _media_fn=_forvo_media
        )
        stored = [c for c in writer.calls if c[0] == "store_media_file"]
        assert len(stored) == 1
        assert stored[0][1].startswith("sl_")

    async def test_tts_audio_uses_tts_prefix(self):
        db = _make_db()
        _add_item(db, "voda", "water")
        writer = FakeCreateWriter()
        await AnkiSync(_anki_col_crt=local_col_crt(), db=db, _reader=FakeReader(), _writer=writer).sync_create_new(
            deck_name="0. Slovene", model_name="Slovene Vocabulary", _media_fn=_tts_media
        )
        stored = [c for c in writer.calls if c[0] == "store_media_file"]
        assert len(stored) == 2  # audio + image
        audio_files = [s for s in stored if s[1].startswith("tts_")]
        assert len(audio_files) == 1
        assert audio_files[0][1] == "tts_voda_ae0f38a7.mp3"  # sha256(b"tts_data")[:8], tunatale-xj83

    async def test_audio_field_contains_sound_tag(self):
        db = _make_db()
        _add_item(db, "voda", "water")
        writer = FakeCreateWriter()
        await AnkiSync(_anki_col_crt=local_col_crt(), db=db, _reader=FakeReader(), _writer=writer).sync_create_new(
            deck_name="0. Slovene", model_name="Slovene Vocabulary", _media_fn=_forvo_media
        )
        call = next(c for c in writer.calls if c[0] == "create_note")
        assert "[sound:" in call[3]["Audio"]

    async def test_image_field_contains_img_tag(self):
        db = _make_db()
        _add_item(db, "voda", "water")
        writer = FakeCreateWriter()
        await AnkiSync(_anki_col_crt=local_col_crt(), db=db, _reader=FakeReader(), _writer=writer).sync_create_new(
            deck_name="0. Slovene", model_name="Slovene Vocabulary", _media_fn=_tts_media
        )
        call = next(c for c in writer.calls if c[0] == "create_note")
        assert '<img src="' in call[3]["Image"]

    async def test_source_sentence_written_to_note_field(self):
        """Item with source_sentence should have it in the Note field."""
        db = _make_db()
        # Add item with source context
        unit = SyntacticUnit(
            text="kako si",
            translation="how are you",
            word_count=2,
            difficulty=1,
            source="user",
            source_sentence="Kako si? Jaz sem dobro.",
        )
        db.add_collocation(unit)
        _ = db.get_collocation("kako si").guid  # Ensure item is created

        writer = FakeCreateWriter()
        await AnkiSync(_anki_col_crt=local_col_crt(), db=db, _reader=FakeReader(), _writer=writer).sync_create_new(
            deck_name="0. Slovene", model_name="Slovene Vocabulary"
        )
        call = next(c for c in writer.calls if c[0] == "create_note")
        fields = call[3]
        assert fields["Note"] == "Kako si? Jaz sem dobro."

    async def test_empty_source_sentence_gives_empty_note_field(self):
        """Item without source_sentence should have empty Note field."""
        db = _make_db()
        _add_item(db, "voda", "water")  # No source_sentence
        writer = FakeCreateWriter()
        await AnkiSync(_anki_col_crt=local_col_crt(), db=db, _reader=FakeReader(), _writer=writer).sync_create_new(
            deck_name="0. Slovene", model_name="Slovene Vocabulary"
        )
        call = next(c for c in writer.calls if c[0] == "create_note")
        fields = call[3]
        assert fields["Note"] == ""

    async def test_image_stored_with_img_prefix(self):
        db = _make_db()
        _add_item(db, "voda", "water")
        writer = FakeCreateWriter()
        await AnkiSync(_anki_col_crt=local_col_crt(), db=db, _reader=FakeReader(), _writer=writer).sync_create_new(
            deck_name="0. Slovene", model_name="Slovene Vocabulary", _media_fn=_full_media
        )
        stored = [c for c in writer.calls if c[0] == "store_media_file"]
        filenames = [c[1] for c in stored]
        assert any(f.startswith("img_") for f in filenames)

    async def test_media_fn_returning_none_stores_no_media(self):
        db = _make_db()
        _add_item(db, "voda", "water")
        writer = FakeCreateWriter()
        await AnkiSync(_anki_col_crt=local_col_crt(), db=db, _reader=FakeReader(), _writer=writer).sync_create_new(
            deck_name="0. Slovene", model_name="Slovene Vocabulary", _media_fn=_no_media
        )
        assert "store_media_file" not in writer.action_names()

    async def test_updates_db_with_note_id(self):
        db = _make_db()
        _add_item(db, "voda", "water")
        writer = FakeCreateWriter(new_note_id=5001)
        await AnkiSync(_anki_col_crt=local_col_crt(), db=db, _reader=FakeReader(), _writer=writer).sync_create_new(
            deck_name="0. Slovene", model_name="Slovene Vocabulary"
        )
        item = db.get_collocation("voda")
        assert item.anki_note_id == 5001

    async def test_updates_db_with_card_ids(self):
        db = _make_db()
        _add_item(db, "voda", "water")
        writer = FakeCreateWriter(new_note_id=5001, cards_by_ord={0: 50010, 1: 50011})
        await AnkiSync(_anki_col_crt=local_col_crt(), db=db, _reader=FakeReader(), _writer=writer).sync_create_new(
            deck_name="0. Slovene", model_name="Slovene Vocabulary"
        )
        item = db.get_collocation("voda")
        rec = item.directions.get(Direction.RECOGNITION)
        prod = item.directions.get(Direction.PRODUCTION)
        assert rec is not None and rec.anki_card_id == 50010
        assert prod is not None and prod.anki_card_id == 50011

    async def test_handles_note_with_only_one_card(self):
        db = _make_db()
        _add_item(db, "voda", "water")
        writer = FakeCreateWriter(new_note_id=5001, cards_by_ord={0: 50010})
        await AnkiSync(_anki_col_crt=local_col_crt(), db=db, _reader=FakeReader(), _writer=writer).sync_create_new(
            deck_name="0. Slovene", model_name="Slovene Vocabulary"
        )
        item = db.get_collocation("voda")
        assert item.anki_note_id == 5001
        assert item.directions[Direction.RECOGNITION].anki_card_id == 50010

    async def test_handles_note_with_no_cards(self):
        db = _make_db()
        _add_item(db, "voda", "water")
        writer = FakeCreateWriter(new_note_id=5001, cards_by_ord={})
        await AnkiSync(_anki_col_crt=local_col_crt(), db=db, _reader=FakeReader(), _writer=writer).sync_create_new(
            deck_name="0. Slovene", model_name="Slovene Vocabulary"
        )
        # note_id still stored even if no cards
        item = db.get_collocation("voda")
        assert item.anki_note_id == 5001

    async def test_creates_multiple_notes(self):
        db = _make_db()
        _add_item(db, "voda", "water")
        _add_item(db, "miza", "table")
        writer = FakeCreateWriter()
        report = await AnkiSync(
            _anki_col_crt=local_col_crt(), db=db, _reader=FakeReader(), _writer=writer
        ).sync_create_new(deck_name="0. Slovene", model_name="Slovene Vocabulary")
        assert report.count == 2
        assert len([c for c in writer.calls if c[0] == "create_note"]) == 2

    async def test_deduplicates_images_via_used_image_urls(self):
        """used_image_urls accumulates across items so second item sees first URL."""
        db = _make_db()
        _add_item(db, "voda", "water")
        _add_item(db, "miza", "table")

        received_used_urls: list[frozenset] = []

        async def tracking_media(word, english, *, used_image_urls, **_kwargs):
            received_used_urls.append(frozenset(used_image_urls))
            url = f"https://cdn.pixabay.com/{english}.jpg"
            used_image_urls.add(url)
            return MediaResult(audio_bytes=b"x", audio_source="forvo")

        writer = FakeCreateWriter()
        await AnkiSync(_anki_col_crt=local_col_crt(), db=db, _reader=FakeReader(), _writer=writer).sync_create_new(
            deck_name="0. Slovene",
            model_name="Slovene Vocabulary",
            _media_fn=tracking_media,
        )
        # First item saw empty set; second item saw first URL
        assert received_used_urls[0] == frozenset()
        assert len(received_used_urls[1]) == 1

    async def test_note_fields_include_slovene_and_english(self):
        db = _make_db()
        _add_item(db, "voda", "water")
        writer = FakeCreateWriter()
        await AnkiSync(_anki_col_crt=local_col_crt(), db=db, _reader=FakeReader(), _writer=writer).sync_create_new(
            deck_name="0. Slovene", model_name="Slovene Vocabulary"
        )
        call = next(c for c in writer.calls if c[0] == "create_note")
        fields = call[3]
        assert fields["Slovene"] == "voda"
        assert fields["English"] == "water"

    async def test_note_has_tunatale_tag(self):
        db = _make_db()
        _add_item(db, "voda", "water")
        writer = FakeCreateWriter()
        await AnkiSync(_anki_col_crt=local_col_crt(), db=db, _reader=FakeReader(), _writer=writer).sync_create_new(
            deck_name="0. Slovene", model_name="Slovene Vocabulary"
        )
        call = next(c for c in writer.calls if c[0] == "create_note")
        assert "tunatale" in call[4]  # tags

    async def test_dry_run_does_not_update_db(self):
        db = _make_db()
        _add_item(db, "voda", "water")
        writer = FakeCreateWriter()
        await AnkiSync(_anki_col_crt=local_col_crt(), db=db, _reader=FakeReader(), _writer=writer).sync_create_new(
            deck_name="0. Slovene", model_name="Slovene Vocabulary", dry_run=True
        )
        item = db.get_collocation("voda")
        assert item.anki_note_id is None

    async def test_duplicate_note_error_links_offline(self):
        """DuplicateNoteError from OfflineWriter links without calling find_notes."""
        from app.plugins.anki_sync.sync import DuplicateNoteError

        db = _make_db()
        _add_item(db, "voda", "water")

        class OfflineDupWriter(FakeCreateWriter):
            def create_note(self, deck, model, fields, tags, language_code="sl", course=False):
                raise DuplicateNoteError(note_id=8888)

        writer = OfflineDupWriter()
        report = await AnkiSync(
            _anki_col_crt=local_col_crt(), db=db, _reader=FakeReader(), _writer=writer
        ).sync_create_new(deck_name="0. Slovene", model_name="Slovene Vocabulary")
        assert report.linked == 1
        assert report.created == 0
        assert db.get_collocation("voda").anki_note_id == 8888
        # find_notes must NOT be called (offline path knows the ID from the exception)
        assert not any(c[0] == "find_notes" for c in writer.calls)

    async def test_creates_notes_with_the_newest_item_at_the_front(self):
        """sync_create_new with a real OfflineWriter: the newest TT item ends up
        frontmost in the new queue — Layer 24/25's listen-first intent. Under DECK
        gather "frontmost" is the LOWEST position, so the newest item now gets the
        lowest cards.due rather than the highest."""
        from app.cards.vocab_notetype import SLOVENE_VOCAB
        from app.plugins.anki_sync.sync import OfflineWriter

        db = _make_db()
        guid_old = _add_item(db, "staro", "old")
        guid_new = _add_item(db, "novo", "new")
        with db._get_conn() as conn:
            conn.execute("UPDATE collocations SET created_at = '2026-01-01 00:00:00' WHERE guid = ?", (guid_old,))
            conn.execute("UPDATE collocations SET created_at = '2026-06-01 00:00:00' WHERE guid = ?", (guid_new,))
            conn.commit()

        anki_conn = _make_collection_conn()
        writer = OfflineWriter(anki_conn)
        await AnkiSync(
            _anki_col_crt=col_crt_of(anki_conn), db=db, _reader=FakeReader(), _writer=writer
        ).sync_create_new(deck_name="0. Slovene", model_name=SLOVENE_VOCAB.name)
        rows = anki_conn.execute(
            "SELECT n.guid, c.due FROM notes n JOIN cards c ON c.nid = n.id WHERE c.type = 0 ORDER BY c.due ASC"
        ).fetchall()
        assert len(rows) == 4  # 2 notes × 2 cards each (rec + prod)
        guids = [r["guid"] for r in rows]
        # Ascending position order = serve order under DECK gather: the NEWER item's
        # pair sorts ahead of the older item's pair.
        assert guids[0] == guid_new
        assert guids[2] == guid_old

    async def test_preserves_existing_anki_due(self):
        """sync_create_new doesn't touch existing cards' due values."""
        from app.cards.vocab_notetype import SLOVENE_VOCAB
        from app.plugins.anki_sync.sync import OfflineWriter

        db = _make_db()
        _add_item_with_anki_ids(db, "obstojeca", "existing", note_id=9999)
        guid_new = _add_item(db, "nova", "new")

        anki_conn = _make_collection_conn()
        writer = OfflineWriter(anki_conn)
        # Pre-populate with existing cards at due=1,2,3
        anki_conn.execute(
            "INSERT INTO notes (id, guid, mid, mod, usn, tags, flds, sfld, csum, flags, data) "
            "VALUES (9999, 'existing', 1000001, 0, 0, '', 'existing', 'existing', 0, 0, '')"
        )
        for due_val in (1, 2, 3):
            anki_conn.execute(
                "INSERT INTO cards (id, nid, did, ord, mod, usn, type, queue, due, ivl, factor, reps, lapses, left, odue, odid, flags, data) "
                "VALUES (?, 9999, 12345, ?, 0, 0, 0, 0, ?, 0, 0, 0, 0, 0, 0, 0, 0, '')",
                (9000 + due_val, due_val - 1, due_val),
            )
        anki_conn.commit()

        await AnkiSync(
            _anki_col_crt=col_crt_of(anki_conn), db=db, _reader=FakeReader(), _writer=writer
        ).sync_create_new(deck_name="0. Slovene", model_name=SLOVENE_VOCAB.name)
        unchanged = anki_conn.execute("SELECT due FROM cards WHERE id IN (9001, 9002, 9003) ORDER BY id").fetchall()
        assert [r["due"] for r in unchanged] == [1, 2, 3]

        new_due = anki_conn.execute(
            "SELECT c.due FROM cards c JOIN notes n ON c.nid = n.id WHERE n.guid = ? LIMIT 1",
            (guid_new,),
        ).fetchone()
        assert new_due is not None
        assert new_due["due"] < 1, "under DECK gather the new card belongs ahead of the existing ones at 1..3"

    async def test_sorts_by_created_at_asc_before_creating_notes(self):
        """sync_create_new sorts oldest-first so each successive item is allocated
        ahead of the previous one, leaving the newest frontmost. The sort is the same
        under either gather direction — it is the allocator that knows which end the
        front is (Layer 83)."""
        db = _make_db()
        guid_new = _add_item(db, "new_word", "new")
        guid_old = _add_item(db, "old_word", "old")
        with db._get_conn() as conn:
            conn.execute("UPDATE collocations SET created_at = '2026-01-01 00:00:00' WHERE guid = ?", (guid_old,))
            conn.execute("UPDATE collocations SET created_at = '2026-06-01 00:00:00' WHERE guid = ?", (guid_new,))
            conn.commit()

        writer = FakeCreateWriter()
        await AnkiSync(_anki_col_crt=local_col_crt(), db=db, _reader=FakeReader(), _writer=writer).sync_create_new(
            deck_name="0. Slovene", model_name="Slovene Vocabulary"
        )
        create_calls = [c for c in writer.calls if c[0] == "create_note"]
        assert len(create_calls) == 2
        assert create_calls[0][3]["Slovene"] == "old_word"
        assert create_calls[1][3]["Slovene"] == "new_word"

    async def test_same_second_created_at_does_not_crash(self):
        """Multiple items with identical created_at produce no crash; all 3 created."""
        db = _make_db()
        _add_item(db, "word_a", "a")
        _add_item(db, "word_b", "b")
        _add_item(db, "word_c", "c")

        writer = FakeCreateWriter()
        await AnkiSync(_anki_col_crt=local_col_crt(), db=db, _reader=FakeReader(), _writer=writer).sync_create_new(
            deck_name="0. Slovene", model_name="Slovene Vocabulary"
        )
        create_calls = [c for c in writer.calls if c[0] == "create_note"]
        assert len(create_calls) == 3


# ── Image status counter tests ─────────────────────────────────────────────────


class TestSyncCreateNewImageCounters:
    async def test_image_ok_increments_ok_counter(self):
        async def _ok_media(word, english, *, used_image_urls, **_kwargs):
            url = f"https://cdn.pixabay.com/{english}.jpg"
            used_image_urls.add(url)
            return MediaResult(
                audio_bytes=b"x",
                audio_source="forvo",
                image_bytes=b"i",
                image_ext="jpg",
                image_url=url,
                image_status="ok",
            )

        db = _make_db()
        _add_item(db, "voda", "water")
        writer = FakeCreateWriter()
        report = await AnkiSync(
            _anki_col_crt=local_col_crt(), db=db, _reader=FakeReader(), _writer=writer
        ).sync_create_new(deck_name="0. Slovene", model_name="Slovene Vocabulary", _media_fn=_ok_media)
        assert report.image_ok == 1
        assert report.image_no_results == 0
        assert report.image_failed == 0

    async def test_image_no_results_increments_counter(self):
        async def _no_results_media(word, english, *, used_image_urls, **_kwargs):
            return MediaResult(audio_bytes=b"x", audio_source="forvo", image_status="no_results")

        db = _make_db()
        _add_item(db, "voda", "water")
        writer = FakeCreateWriter()
        report = await AnkiSync(
            _anki_col_crt=local_col_crt(), db=db, _reader=FakeReader(), _writer=writer
        ).sync_create_new(deck_name="0. Slovene", model_name="Slovene Vocabulary", _media_fn=_no_results_media)
        assert report.image_ok == 0
        assert report.image_no_results == 1
        assert report.image_failed == 0

    async def test_image_rate_limited_increments_failed_counter(self):
        async def _rate_limited_media(word, english, *, used_image_urls, **_kwargs):
            return MediaResult(audio_bytes=b"x", audio_source="forvo", image_status="rate_limited")

        db = _make_db()
        _add_item(db, "voda", "water")
        writer = FakeCreateWriter()
        report = await AnkiSync(
            _anki_col_crt=local_col_crt(), db=db, _reader=FakeReader(), _writer=writer
        ).sync_create_new(deck_name="0. Slovene", model_name="Slovene Vocabulary", _media_fn=_rate_limited_media)
        assert report.image_ok == 0
        assert report.image_no_results == 0
        assert report.image_failed == 1

    async def test_existing_tt_media_no_media_fn_counters_zero(self):
        """A card with existing TT media (no _media_fn call) leaves counters at 0."""
        import app.plugins.anki_sync.sync as sync_mod

        db = _make_db()
        _add_item(db, "voda", "water")
        coll_id = db.get_collocation_id_by_guid(db.get_collocation("voda").guid)

        (sync_mod._MEDIA_DIR / "sl_voda.mp3").write_bytes(b"addtime-aud")
        (sync_mod._MEDIA_DIR / "img_water.jpg").write_bytes(b"addtime-img")
        db.add_media(coll_id, "audio_forvo", "sl_voda.mp3", "media/sl_voda.mp3", "sl_voda.mp3", "s", 11)
        db.add_media(coll_id, "image", "img_water.jpg", "media/img_water.jpg", "img_water.jpg", "s", 11)

        anki_conn = _make_dual_collection_conn()
        writer = OfflineWriter(anki_conn)
        report = await AnkiSync(
            _anki_col_crt=col_crt_of(anki_conn), db=db, _reader=FakeReader(), _writer=writer
        ).sync_create_new(deck_name="0. Slovene", model_name="Slovene Vocabulary", _media_fn=None)
        assert report.image_ok == 0
        assert report.image_no_results == 0
        assert report.image_failed == 0


# ── Reverse-import tests (Layer 22: Anki→TT) ──────────────────────────────────


class _ReverseFakeReader:
    """Fake OfflineReader.get_note_records that returns pre-built NoteRecords."""

    def __init__(self, records: list[NoteRecord]) -> None:
        self._records = records

    def get_note_records(self) -> list[NoteRecord]:
        return self._records


class _ReverseFakeWriter:
    """Writer stub for sync_create_new reverse-import tests."""

    def get_sort_field_name(self, model_name):
        return "Slovene"

    def create_note(self, deck_name, model_name, fields, tags, language_code="sl", course=False):
        return 5001

    def create_cloze_note(self, deck_name, cloze_text, back_extra, tags, language_code="sl", course=False):
        return 5001

    def get_cards_for_note(self, note_id):
        return {0: 50010, 1: 50011}

    def store_media_file(self, fn, data):
        pass

    def update_note_fields(self, *a):
        return True

    def suspend(self, *a):
        pass

    def unsuspend(self, *a):
        pass

    def set_due_date(self, *a, **kw):
        pass

    def write_revlog(self, **kw):
        pass

    def set_specific_value_of_card(self, *a):
        pass

    def find_notes(self, q):
        return []


class TestReverseImportLayer22:
    """sync_create_new reverse-import pass mints TT rows from Anki-only notes."""

    async def test_reverse_imports_anki_only_notes(self):
        """An Anki-only note with no TT row gets imported as a new collocation."""
        db = _make_db()
        reader = _ReverseFakeReader(
            [
                NoteRecord(
                    anki_note_id=1001,
                    anki_guid="test-guid-1",
                    l2_text="voda",
                    translation="water",
                    note="",
                    disambig_key="",
                    mod=0,
                    cards=[
                        CardRecord(
                            anki_card_id=90010,
                            ord=0,
                            direction=Direction.RECOGNITION,
                            queue=2,
                            reps=3,
                            lapses=0,
                            stability=5.0,
                            difficulty=4.0,
                            due_at=datetime.combine(date.today(), time(4, 0), tzinfo=UTC),
                            anki_due=10,
                            anki_card_mod=100,
                        ),
                    ],
                ),
            ]
        )
        writer = _ReverseFakeWriter()
        report = await AnkiSync(_anki_col_crt=local_col_crt(), db=db, _reader=reader, _writer=writer).sync_create_new(
            deck_name="0. Slovene", model_name="Slovene Vocabulary"
        )

        assert report.notes_created_from_anki == 1
        item = db.get_collocation("voda")
        assert item is not None
        assert item.anki_note_id == 1001
        rec_dir = item.directions[Direction.RECOGNITION]
        assert rec_dir.state == SRSState.REVIEW
        assert rec_dir.stability == 5.0
        assert rec_dir.reps == 3

    async def test_reverse_import_collapses_no_opinion_to_the_creation_default(self):
        """A profile-less note reverse-imports as ``""``/``()``, not ``None``.

        The reader reports ``None`` for a notetype that declares no Article or
        rich-back fields, so the heal can tell "Anki has no such field" from
        "Anki's field is blank". Reverse-import is a CREATE, not a heal — there
        is no local value to protect — and both columns are NOT NULL, so the
        sentinel has to collapse here or the insert raises IntegrityError.

        Untested until now because the pull-side ``FakeReader`` returns no
        records, so no ``None`` ever reached this constructor.
        """
        db = _make_db()
        reader = _ReverseFakeReader(
            [
                NoteRecord(
                    anki_note_id=1002,
                    anki_guid="test-guid-no-opinion",
                    l2_text="zrak",
                    translation="air",
                    note="",
                    disambig_key="",
                    mod=0,
                    article=None,
                    extras=None,
                    cards=[
                        CardRecord(
                            anki_card_id=90020,
                            ord=0,
                            direction=Direction.RECOGNITION,
                            queue=2,
                            reps=1,
                            lapses=0,
                            stability=3.0,
                            difficulty=4.0,
                            due_at=datetime.combine(date.today(), time(4, 0), tzinfo=UTC),
                            anki_due=10,
                            anki_card_mod=100,
                        ),
                    ],
                ),
            ]
        )
        report = await AnkiSync(
            _anki_col_crt=local_col_crt(), db=db, _reader=reader, _writer=_ReverseFakeWriter()
        ).sync_create_new(deck_name="0. Slovene", model_name="Slovene Vocabulary")

        assert report.notes_created_from_anki == 1
        item = db.get_collocation("zrak")
        assert item is not None
        assert item.syntactic_unit.article == ""
        assert item.syntactic_unit.extras == ()

    async def test_reverse_import_uses_active_language_not_hardcoded_sl(self, monkeypatch):
        """Anki→TT ingest tags created collocations with settings.target_language,
        not a hardcoded 'sl'. Regression: a Norwegian sync crashed with
        UNIQUE(text, disambig_key) because the 'sl' guid missed the existing 'no'
        collocation and tried to INSERT a duplicate (sync_engine.py:1443)."""
        from app.common.guid import compute_guid
        from app.config import settings

        monkeypatch.setattr(settings, "target_language", "no")
        db = _make_db()
        reader = _ReverseFakeReader(
            [
                NoteRecord(
                    anki_note_id=2002,
                    anki_guid="anki-native-guid",
                    l2_text="være",
                    translation="be",
                    note="",
                    disambig_key="verb",
                    mod=0,
                    cards=[
                        CardRecord(
                            anki_card_id=20020,
                            ord=0,
                            direction=Direction.RECOGNITION,
                            queue=2,
                            reps=3,
                            lapses=0,
                            stability=5.0,
                            difficulty=4.0,
                            due_at=datetime.combine(date.today(), time(4, 0), tzinfo=UTC),
                            anki_due=10,
                            anki_card_mod=100,
                        ),
                    ],
                ),
            ]
        )
        report = await AnkiSync(
            _anki_col_crt=local_col_crt(), db=db, _reader=reader, _writer=_ReverseFakeWriter()
        ).sync_create_new(
            deck_name="0. 6000 Most Frequent Norwegian Words [Part 1]",
            model_name="6000 Most Frequent Norwegian Words",
        )
        assert report.notes_created_from_anki == 1
        with db._get_conn() as conn:
            row = conn.execute("SELECT language_code, guid FROM collocations WHERE text = 'være'").fetchone()
        assert row[0] == "no"  # the active language, not the old hardcoded 'sl'
        assert row[1] == compute_guid("være", "no", "verb")

    async def test_reverse_import_handles_queue_2_reps_0(self):
        """Anki card with (queue=2, reps=0) reverse-imports as REVIEW."""
        db = _make_db()
        reader = _ReverseFakeReader(
            [
                NoteRecord(
                    anki_note_id=1002,
                    anki_guid="test-guid-2",
                    l2_text="banka",
                    translation="bank",
                    note="",
                    disambig_key="",
                    mod=0,
                    cards=[
                        CardRecord(
                            anki_card_id=90020,
                            ord=0,
                            direction=Direction.RECOGNITION,
                            queue=2,
                            reps=0,
                            lapses=0,
                            stability=0.0,
                            difficulty=0.0,
                            due_at=datetime.combine(date.today(), time(4, 0), tzinfo=UTC),
                            anki_due=10,
                            anki_card_mod=0,
                        ),
                    ],
                ),
            ]
        )
        writer = _ReverseFakeWriter()
        await AnkiSync(_anki_col_crt=local_col_crt(), db=db, _reader=reader, _writer=writer).sync_create_new(
            deck_name="0. Slovene", model_name="Slovene Vocabulary"
        )

        item = db.get_collocation("banka")
        assert item is not None
        rec_dir = item.directions[Direction.RECOGNITION]
        assert rec_dir.state == SRSState.REVIEW

    async def test_reverse_import_skips_already_linked(self):
        """An Anki note already linked in TT is not re-imported."""
        db = _make_db()
        guid = _add_item_with_anki_ids(db, "voda", "water", note_id=1001)

        reader = _ReverseFakeReader(
            [
                NoteRecord(
                    anki_note_id=1001,
                    anki_guid=guid,
                    l2_text="voda",
                    translation="water",
                    note="",
                    disambig_key="",
                    mod=0,
                    cards=[
                        CardRecord(
                            anki_card_id=90010,
                            ord=0,
                            direction=Direction.RECOGNITION,
                            queue=2,
                            reps=3,
                            lapses=0,
                            stability=5.0,
                            difficulty=4.0,
                            due_at=datetime.combine(date.today(), time(4, 0), tzinfo=UTC),
                            anki_due=10,
                        ),
                    ],
                ),
            ]
        )
        writer = _ReverseFakeWriter()
        report = await AnkiSync(_anki_col_crt=local_col_crt(), db=db, _reader=reader, _writer=writer).sync_create_new(
            deck_name="0. Slovene", model_name="Slovene Vocabulary"
        )

        assert report.notes_created_from_anki == 0

    async def test_reverse_import_handles_cloze(self):
        """A cloze Anki note reverse-imports as a single PRODUCTION direction."""
        db = _make_db()
        reader = _ReverseFakeReader(
            [
                NoteRecord(
                    anki_note_id=1003,
                    anki_guid="cloze-guid-1",
                    l2_text="ki",
                    translation="which",
                    note="knjiga, ki je tam",
                    disambig_key="",
                    mod=0,
                    cards=[
                        CardRecord(
                            anki_card_id=90030,
                            ord=0,
                            direction=Direction.RECOGNITION,
                            queue=0,
                            reps=0,
                            lapses=0,
                            stability=1.0,
                            difficulty=5.0,
                            due_at=datetime.combine(date.today(), time(4, 0), tzinfo=UTC),
                            anki_due=0,
                        ),
                    ],
                    is_cloze=True,
                ),
            ]
        )
        writer = _ReverseFakeWriter()
        report = await AnkiSync(_anki_col_crt=local_col_crt(), db=db, _reader=reader, _writer=writer).sync_create_new(
            deck_name="0. Slovene", model_name="Slovene Vocabulary"
        )

        assert report.notes_created_from_anki == 1
        item = db.get_collocation("ki")
        assert item is not None
        assert item.anki_note_id == 1003
        assert item.syntactic_unit.card_type == "cloze"
        assert Direction.PRODUCTION in item.directions
        assert Direction.RECOGNITION not in item.directions

    async def test_reverse_import_multi_cloze_picks_first_card(self):
        """Multi-deletion cloze (c1/c2/c3) uses only the first card (ord=0)."""
        db = _make_db()
        reader = _ReverseFakeReader(
            [
                NoteRecord(
                    anki_note_id=1005,
                    anki_guid="multi-cloze-guid",
                    l2_text="ki",
                    translation="which",
                    note="knjiga, {{c1::ki}} je {{c2::tam}}",
                    disambig_key="",
                    mod=0,
                    is_cloze=True,
                    cards=[
                        CardRecord(
                            anki_card_id=90050,
                            ord=0,
                            direction=Direction.RECOGNITION,
                            queue=2,
                            reps=5,
                            lapses=0,
                            stability=5.0,
                            difficulty=4.0,
                            due_at=datetime.combine(date.today(), time(4, 0), tzinfo=UTC),
                            anki_due=10,
                            anki_card_mod=100,
                        ),
                        CardRecord(
                            anki_card_id=90051,
                            ord=1,
                            direction=Direction.PRODUCTION,
                            queue=2,
                            reps=3,
                            lapses=1,
                            stability=3.0,
                            difficulty=5.0,
                            due_at=datetime.combine(date.today(), time(4, 0), tzinfo=UTC),
                            anki_due=20,
                            anki_card_mod=101,
                        ),
                        CardRecord(
                            anki_card_id=90052,
                            ord=2,
                            direction=Direction.PRODUCTION,
                            queue=0,
                            reps=0,
                            lapses=0,
                            stability=1.0,
                            difficulty=5.0,
                            due_at=datetime.combine(date.today(), time(4, 0), tzinfo=UTC),
                            anki_due=0,
                            anki_card_mod=102,
                        ),
                    ],
                ),
            ]
        )
        writer = _ReverseFakeWriter()
        report = await AnkiSync(_anki_col_crt=local_col_crt(), db=db, _reader=reader, _writer=writer).sync_create_new(
            deck_name="0. Slovene", model_name="Slovene Vocabulary"
        )

        assert report.notes_created_from_anki == 1
        item = db.get_collocation("ki")
        assert item is not None
        directions = item.directions
        assert Direction.PRODUCTION in directions
        assert Direction.RECOGNITION not in directions
        prod = directions[Direction.PRODUCTION]
        assert prod.anki_card_id == 90050
        assert prod.reps == 5
        assert prod.stability == 5.0

    async def test_reverse_import_skips_note_with_no_cards(self):
        """An Anki note with zero cards produces no TT row (directions is empty)."""
        db = _make_db()
        reader = _ReverseFakeReader(
            [
                NoteRecord(
                    anki_note_id=1004,
                    anki_guid="no-cards-guid",
                    l2_text="missing",
                    translation="missing",
                    note="",
                    disambig_key="",
                    mod=0,
                    cards=[],
                ),
            ]
        )
        writer = _ReverseFakeWriter()
        report = await AnkiSync(_anki_col_crt=local_col_crt(), db=db, _reader=reader, _writer=writer).sync_create_new(
            deck_name="0. Slovene", model_name="Slovene Vocabulary"
        )

        assert report.notes_created_from_anki == 0
        assert db.get_collocation("missing") is None


# ── Norwegian production write-back (Phase 3) ─────────────────────────────

_NO_DECK = "0. 6000 Most Frequent Norwegian Words [Part 1]"
_NO_VOCAB_MID = 1000003
_NO_DECK_ID = 77777


def _make_norwegian_collection_conn():
    """Collection with the Norwegian deck + a Norwegian Vocabulary notetype."""
    from app.cards.vocab_notetype import NORWEGIAN_VOCAB

    conn = _make_dual_collection_conn()  # reuse the table schema + Slovene/Cloze notetypes
    conn.execute("INSERT INTO decks VALUES (?, ?, 0, 0, x'')", (_NO_DECK_ID, _NO_DECK))
    conn.execute("INSERT INTO notetypes VALUES (?, ?, 0, 0, x'')", (_NO_VOCAB_MID, NORWEGIAN_VOCAB.name))
    conn.executemany(
        "INSERT INTO fields VALUES (?, ?, ?, x'')",
        [(_NO_VOCAB_MID, i, name) for i, name in enumerate(NORWEGIAN_VOCAB.field_names)],
    )
    conn.executemany(
        "INSERT INTO templates VALUES (?, ?, ?, 0, 0, x'')",
        [(_NO_VOCAB_MID, 0, "Recognition"), (_NO_VOCAB_MID, 1, "Production")],
    )
    conn.commit()
    return conn


class TestSyncCreateNewNorwegian:
    async def test_mints_norwegian_vocab_note_with_recognition_and_production(self, monkeypatch):
        from app.common.guid import compute_guid
        from app.plugins.anki_sync.sync_engine import settings as _engine_settings

        monkeypatch.setattr(_engine_settings, "target_language", "no")

        db = _make_db()
        _add_item(db, "snakke", "to speak")  # vocab → recognition + production

        anki_conn = _make_norwegian_collection_conn()
        writer = OfflineWriter(anki_conn)
        report = await AnkiSync(
            _anki_col_crt=col_crt_of(anki_conn), db=db, _reader=FakeReader(), _writer=writer
        ).sync_create_new(deck_name=_NO_DECK, model_name="Norwegian Vocabulary")
        assert report.created == 1

        note = anki_conn.execute("SELECT id, mid, guid, flds FROM notes").fetchone()
        assert note["mid"] == _NO_VOCAB_MID  # minted into Norwegian Vocabulary, not the 6000 deck notetype
        assert note["guid"] == compute_guid("snakke", "no", "")  # language folded into GUID
        assert note["flds"].split("\x1f")[0] == "snakke"  # L2 in field ord 0 ("Norwegian")

        cards = anki_conn.execute("SELECT ord FROM cards WHERE nid = ? ORDER BY ord", (note["id"],)).fetchall()
        assert [c["ord"] for c in cards] == [0, 1]  # recognition + production

        # TT row linked to the new Anki ids.
        item = db.get_collocation_by_guid(db.get_collocation("snakke").guid)
        assert item.anki_note_id == note["id"]
        assert Direction.RECOGNITION in item.directions and Direction.PRODUCTION in item.directions

    async def test_attaches_image_to_norwegian_image_field(self, monkeypatch):
        """An add-time/fetched image round-trips into the Norwegian Vocabulary
        Image field via sync_create_new (on-demand images for Norwegian)."""
        from app.cards.vocab_notetype import NORWEGIAN_VOCAB
        from app.plugins.anki_sync.sync_engine import settings as _engine_settings

        monkeypatch.setattr(_engine_settings, "target_language", "no")

        db = _make_db()
        _add_item(db, "bil", "car")

        anki_conn = _make_norwegian_collection_conn()
        writer = OfflineWriter(anki_conn)
        # _tts_media returns image_bytes; store_media_file no-ops without a media_dir
        # but the <img> tag is still written into the note's Image field.
        await AnkiSync(
            _anki_col_crt=col_crt_of(anki_conn), db=db, _reader=FakeReader(), _writer=writer
        ).sync_create_new(deck_name=_NO_DECK, model_name="Norwegian Vocabulary", _media_fn=_tts_media)

        img_idx = NORWEGIAN_VOCAB.field_names.index("Image")
        flds = anki_conn.execute("SELECT flds FROM notes").fetchone()["flds"].split("\x1f")
        assert flds[img_idx].startswith('<img src="')

    async def test_mints_norwegian_preposition_cloze_into_cloze_notetype(self, monkeypatch):
        """A Norwegian preposition cloze (Phase 4) round-trips into the built-in
        Cloze notetype with a 'no'-folded GUID."""
        from app.common.guid import compute_guid
        from app.plugins.anki_sync.sync_engine import settings as _engine_settings

        monkeypatch.setattr(_engine_settings, "target_language", "no")

        db = _make_db()
        _add_cloze_item(db, "på", "Jeg bor på Bergen")  # "i live in Bergen"

        anki_conn = _make_norwegian_collection_conn()
        writer = OfflineWriter(anki_conn)
        report = await AnkiSync(
            _anki_col_crt=col_crt_of(anki_conn), db=db, _reader=FakeReader(), _writer=writer
        ).sync_create_new(deck_name=_NO_DECK, model_name="Norwegian Vocabulary")
        assert report.created == 1

        note = anki_conn.execute("SELECT mid, guid, flds, tags FROM notes").fetchone()
        assert note["mid"] == 1000002  # built-in Cloze notetype
        cloze_text = "Jeg bor {{c1::på}} Bergen"
        assert note["flds"].split("\x1f")[0] == cloze_text
        assert note["guid"] == compute_guid(cloze_text, "no", "")
        assert "cloze" in note["tags"]

        # Cloze maps to PRODUCTION only.
        item = db.get_collocation_by_guid(db.get_collocation("på").guid)
        assert Direction.PRODUCTION in item.directions
        assert Direction.RECOGNITION not in item.directions


# ── TestSyncCreateNewClozeAudioMint (tunatale-skyv) ───────────────────────────


class TestSyncCreateNewClozeAudioMint:
    """A sync-minted cloze must reach Anki WITH [sound:], not without it.

    The origin of tunatale-skyv: `promote_production_cards::_fallback_to_cloze`
    writes a TT cloze collocation and stops — nothing synthesizes its sentence
    audio. A later sync's `sync_create_new` then read
    `get_sentence_audio_filename` (None), and `build_cloze_back_extra` omits the
    `[sound:…]` part entirely when it is None. So the note was born with no audio
    reference at all; the audio was never late, it was never a candidate.

    Measured on the live Norwegian deck 2026-09-05: 84 cloze collocations,
    3 with no `audio_tts_sentence` media row (`nedpå`, `uti`, `ålreit`, minted
    2026-09-04 21:47–21:56), all three already pushed to the sync server.

    The TTS network boundary is faked (`generate_tts_audio`, the same seam
    `test_backfill_cloze_tts.py` uses); everything else is the real path.
    """

    @staticmethod
    def _add_soundless_cloze(db) -> int:
        unit = SyntacticUnit(
            text="uti",
            translation="out in",
            word_count=1,
            difficulty=1,
            source="anki",
            lemma="uti",
            source_sentence="Han bor {{c1::uti}} skogen",
            source_sentence_translation="He lives out in the forest",
            card_type="cloze",
        )
        db.add_collocation(unit)
        return db.get_collocation_by_lemma_with_id("uti")[0]

    async def test_sync_minted_cloze_with_no_audio_gets_it_synthesized(self, tmp_path, monkeypatch):
        """The gap itself: no media row -> sync_create_new synthesizes, then references it."""
        import app.audio.cloze_tts as cloze_tts_mod
        import app.plugins.anki_sync.sync as sync_mod

        async def _fake_tts(text, voice=None):
            return b"fake-mp3"

        monkeypatch.setattr(cloze_tts_mod, "generate_tts_audio", _fake_tts)
        monkeypatch.setattr(cloze_tts_mod, "_MEDIA_DIR", sync_mod._MEDIA_DIR)

        db = _make_db()
        coll_id = self._add_soundless_cloze(db)
        assert db.get_sentence_audio_filename(coll_id) is None, "precondition: the skyv shape"

        anki_conn = _make_dual_collection_conn()
        writer = OfflineWriter(anki_conn, media_dir=tmp_path)
        await AnkiSync(
            _anki_col_crt=col_crt_of(anki_conn), db=db, _reader=FakeReader(), _writer=writer
        ).sync_create_new(deck_name="0. Slovene", model_name="Slovene Vocabulary")

        # The media row now exists in TT...
        filename = db.get_sentence_audio_filename(coll_id)
        assert filename is not None, "sync_create_new must synthesize audio a cloze does not have"

        # ...the note references it...
        notes = anki_conn.execute("SELECT n.flds FROM notes n").fetchall()
        assert len(notes) == 1
        back_extra = notes[0][0].split("\x1f")[1]
        assert f"[sound:{filename}]" in back_extra

        # ...and the bytes actually reached Anki's media dir.
        assert (tmp_path / filename).read_bytes() == b"fake-mp3"

    async def test_tts_outage_still_creates_the_note_and_says_so(self, tmp_path, monkeypatch, caplog):
        """Fail-open: a TTS outage must not block cloze creation, but must be audible.

        Part C of the skyv instrument map: the cloze-mint path had NO instrument —
        `sync_create_new`'s cloze branch, `create_cloze_note`, `build_cloze_back_extra`
        and the whole of `sync_push` contain zero logger calls, so a soundless mint
        left no byte anywhere. This is the grep string that did not exist.
        """
        import app.audio.cloze_tts as cloze_tts_mod
        import app.plugins.anki_sync.sync as sync_mod

        async def _exploding_tts(text, voice=None):
            raise RuntimeError("edge-tts unreachable")

        monkeypatch.setattr(cloze_tts_mod, "generate_tts_audio", _exploding_tts)
        monkeypatch.setattr(cloze_tts_mod, "_MEDIA_DIR", sync_mod._MEDIA_DIR)

        db = _make_db()
        coll_id = self._add_soundless_cloze(db)

        anki_conn = _make_dual_collection_conn()
        writer = OfflineWriter(anki_conn, media_dir=tmp_path)
        with caplog.at_level(logging.WARNING, logger="app.anki.sync"):
            await AnkiSync(
                _anki_col_crt=col_crt_of(anki_conn), db=db, _reader=FakeReader(), _writer=writer
            ).sync_create_new(deck_name="0. Slovene", model_name="Slovene Vocabulary")

        # The note is created regardless — a vendor outage must not fail the mint closed.
        notes = anki_conn.execute("SELECT n.flds FROM notes n").fetchall()
        assert len(notes) == 1
        assert "[sound:" not in notes[0][0]
        assert db.get_sentence_audio_filename(coll_id) is None
        # ...and it is no longer silent.
        assert "CLOZE_MINT_NO_AUDIO" in caplog.text

    async def test_existing_audio_is_not_resynthesized(self, tmp_path, monkeypatch):
        """Idempotence: a cloze that already has audio must not trigger a TTS call.

        Guards the cost side — sync runs every few minutes (measured: 8 syncs
        between 21:39 and 22:06 on 2026-09-04), and tunatale-byw is the standing
        lesson about per-item network calls inside the sync sequence.
        """
        import app.audio.cloze_tts as cloze_tts_mod
        import app.plugins.anki_sync.sync as sync_mod

        calls: list[str] = []

        async def _counting_tts(text, voice=None):
            calls.append(text)
            return b"fake-mp3"

        monkeypatch.setattr(cloze_tts_mod, "generate_tts_audio", _counting_tts)
        monkeypatch.setattr(cloze_tts_mod, "_MEDIA_DIR", sync_mod._MEDIA_DIR)

        db = _make_db()
        coll_id = self._add_soundless_cloze(db)
        (sync_mod._MEDIA_DIR / "tts_sentence_seeded.mp3").write_bytes(b"seeded")
        db.add_media(
            collocation_id=coll_id,
            kind="audio_tts_sentence",
            filename="tts_sentence_seeded.mp3",
            path="media/tts_sentence_seeded.mp3",
            anki_filename="",
            sha256="seeded",
            size_bytes=6,
        )

        anki_conn = _make_dual_collection_conn()
        writer = OfflineWriter(anki_conn, media_dir=tmp_path)
        await AnkiSync(
            _anki_col_crt=col_crt_of(anki_conn), db=db, _reader=FakeReader(), _writer=writer
        ).sync_create_new(deck_name="0. Slovene", model_name="Slovene Vocabulary")

        assert calls == [], "a cloze that already has audio must not hit the TTS boundary"
        notes = anki_conn.execute("SELECT n.flds FROM notes n").fetchall()
        assert "[sound:tts_sentence_seeded.mp3]" in notes[0][0]


class TestCreateNewDrawsNumbers:
    """A number minted as a NEW card is drawn, not photographed (tunatale-w4m7.10).

    The base-list seed adds words with no media, so the sync's own fetch was the
    one that picked their picture — a Pixabay photo for "five" — while only
    words promoted through the pre-stage got the counting picture.
    """

    async def test_a_number_word_gets_its_drawn_picture_and_no_image_fetch(self):
        from app.cards.number_picture import number_picture

        db = _make_db()
        _add_item(db, "fem", "five")
        media_kwargs: list[dict] = []

        async def media(word, english, *, used_image_urls, **kwargs):
            media_kwargs.append(kwargs)
            return MediaResult(audio_bytes=b"AUD", audio_source="tts", image_status="skipped")

        writer = FakeCreateWriter()
        await AnkiSync(
            _anki_col_crt=local_col_crt(), db=db, _reader=FakeReader(), _writer=writer, language_code="no"
        ).sync_create_new(deck_name="0. Norwegian", model_name="Norwegian Vocabulary", _media_fn=media)

        picture = number_picture("fem", "no")
        assert picture is not None
        assert db.get_image_filename(db.get_collocation_id_by_guid(db.get_collocation("fem").guid)) == picture.filename
        fields = next(c for c in writer.calls if c[0] == "create_note")[3]
        assert fields["Image"] == f'<img src="{picture.filename}">'
        assert ("store_media_file", picture.filename, len(picture.svg)) in writer.calls
        assert media_kwargs[0]["skip_image"] is True
        assert fields["Audio"].startswith("[sound:tts_")

    async def test_a_spatial_word_gets_its_drawn_picture_and_no_image_fetch(self):
        """Same route as a number, for a spatial word (tunatale-hvj0)."""
        from app.cards.spatial_picture import spatial_picture

        db = _make_db()
        _add_item(db, "under", "under")
        media_kwargs: list[dict] = []

        async def media(word, english, *, used_image_urls, **kwargs):
            media_kwargs.append(kwargs)
            return MediaResult(audio_bytes=b"AUD", audio_source="tts", image_status="skipped")

        writer = FakeCreateWriter()
        await AnkiSync(
            _anki_col_crt=local_col_crt(), db=db, _reader=FakeReader(), _writer=writer, language_code="no"
        ).sync_create_new(deck_name="0. Norwegian", model_name="Norwegian Vocabulary", _media_fn=media)

        picture = spatial_picture("under", "no", "under")
        assert picture is not None
        fields = next(c for c in writer.calls if c[0] == "create_note")[3]
        assert fields["Image"] == f'<img src="{picture.filename}">'
        assert media_kwargs[0]["skip_image"] is True

    async def test_a_pronouns_two_senses_mint_with_their_own_pictures(self):
        """tunatale-37c1: Cebuano ``mo`` is two notes, the subject (own key) and the
        owner (key ``genitive``). Each mints with its own drawing and sentence,
        and the key reaches the note's DisambigKey field so the pair keeps two guids."""
        from app.cards.pronoun_picture import pronoun_picture

        db = _make_db()
        for key, gloss in (("", "you (plural)"), ("genitive", "your; by you (one person)")):
            unit = SyntacticUnit(
                text="mo", translation=gloss, word_count=1, difficulty=1, source="user", disambig_key=key
            )
            db.add_collocation(unit, language_code="ceb")

        async def media(word, english, *, used_image_urls, **kwargs):
            return MediaResult(audio_bytes=b"AUD", audio_source="tts", image_status="skipped")

        writer = FakeCreateWriter()
        await AnkiSync(
            _anki_col_crt=local_col_crt(), db=db, _reader=FakeReader(), _writer=writer, language_code="ceb"
        ).sync_create_new(deck_name="0. Cebuano", model_name="Cebuano Vocabulary", _media_fn=media)

        minted = {c[3]["DisambigKey"]: c[3]["Image"] for c in writer.calls if c[0] == "create_note"}
        assert minted == {
            "": f'<img src="{pronoun_picture("mo", "ceb", "you (plural)").filename}">',
            "genitive": f'<img src="{pronoun_picture("mo", "ceb", "your", "genitive").filename}">',
        }

    async def test_an_ordinary_word_still_asks_the_media_fn_for_an_image(self):
        """The control: `skip_image` is never sent for a word that is not a number."""
        db = _make_db()
        _add_item(db, "båt", "boat")
        media_kwargs: list[dict] = []

        async def media(word, english, *, used_image_urls, **kwargs):
            media_kwargs.append(kwargs)
            return MediaResult(image_bytes=b"IMG", image_ext="jpg", image_status="ok")

        writer = FakeCreateWriter()
        await AnkiSync(
            _anki_col_crt=local_col_crt(), db=db, _reader=FakeReader(), _writer=writer, language_code="no"
        ).sync_create_new(deck_name="0. Norwegian", model_name="Norwegian Vocabulary", _media_fn=media)

        assert "skip_image" not in media_kwargs[0]
        boat = db.get_collocation_id_by_guid(db.get_collocation("båt").guid)
        assert db.get_image_filename(boat) == f"img_boat_{_sha(b'IMG')[:8]}.jpg"


class TestCreateNewImagesAreUniquePerCard:
    """The sync mint was the last image write with neither guard (tunatale-t61w).

    The add-time write and the pre-stage both refuse bytes another card already
    holds, and both hash-suffix the filename. The mint did neither. Measured
    2026-10-06 on the owner's Cebuano deck: the add-time fetch refused `anhi`
    "come" a picture `bisita` "visitor" already showed, and the sync five minutes
    later fetched the same picture and stored it as the bare `img_come.jpg` — so
    the mint undid the refusal, and two production fronts now ask for different
    words with one photograph.
    """

    _URL_1 = "https://cdn.pixabay.com/photo/first.jpg"
    _URL_2 = "https://cdn.pixabay.com/photo/second.jpg"

    @staticmethod
    def _holder(db, image_bytes: bytes) -> int:
        """A card that already shows *image_bytes*, linked so the mint skips it."""
        _add_item_with_anki_ids(db, "skip", "ship")
        holder = db.get_collocation_id_by_guid(db.get_collocation("skip").guid)
        db.add_media(holder, "image", "img_ship.jpg", "media/img_ship.jpg", "img_ship.jpg", _sha(image_bytes), 5)
        return holder

    def _media(self, results):
        calls: list[dict] = []
        queue = list(results)

        async def media(word, english, *, used_image_urls, **kwargs):
            calls.append({**kwargs, "word": word, "used_image_urls": set(used_image_urls)})
            result = queue.pop(0)
            if result is not None and result.image_url:
                used_image_urls.add(result.image_url)  # what fetch_card_media does
            return result

        return media, calls

    @staticmethod
    async def _mint(db, media):
        writer = FakeCreateWriter()
        await AnkiSync(
            _anki_col_crt=local_col_crt(), db=db, _reader=FakeReader(), _writer=writer, language_code="no"
        ).sync_create_new(deck_name="0. Norwegian", model_name="Norwegian Vocabulary", _media_fn=media)
        return writer

    def _taken(self):
        return MediaResult(image_bytes=b"TAKEN", image_ext="jpg", image_url=self._URL_1, image_status="ok")

    async def test_a_picture_another_card_holds_is_refetched_with_its_url_barred(self):
        db = _make_db()
        self._holder(db, b"TAKEN")
        _add_item(db, "båt", "boat")
        media, calls = self._media(
            [self._taken(), MediaResult(image_bytes=b"FREE", image_ext="jpg", image_url=self._URL_2, image_status="ok")]
        )

        writer = await self._mint(db, media)

        filename = f"img_boat_{_sha(b'FREE')[:8]}.jpg"
        boat = db.get_collocation_id_by_guid(db.get_collocation("båt").guid)
        assert db.get_image_filename(boat) == filename
        fields = next(c for c in writer.calls if c[0] == "create_note")[3]
        assert fields["Image"] == f'<img src="{filename}">'
        assert ("store_media_file", filename, 4) in writer.calls
        assert len(calls) == 2
        assert calls[1]["used_image_urls"] == {self._URL_1}
        assert calls[1]["audio"] == "none", "a picture alone: the first call already settled the audio"
        assert "skip_image" not in calls[1]

    async def test_a_second_duplicate_mints_the_card_without_a_picture(self, caplog):
        """Imageless, not shared. The card then sits in the image repair queue
        (`list_production_cards_missing_images`), which the pre-stage drains."""
        db = _make_db()
        holder = self._holder(db, b"TAKEN")
        _add_item(db, "båt", "boat")
        media, calls = self._media([self._taken(), self._taken()])

        with caplog.at_level("WARNING"):
            writer = await self._mint(db, media)

        boat = db.get_collocation_id_by_guid(db.get_collocation("båt").guid)
        assert db.get_image_filename(boat) is None
        assert not db.is_image_unavailable(boat), "a duplicate is not a verdict that the word cannot be pictured"
        fields = next(c for c in writer.calls if c[0] == "create_note")[3]
        assert fields["Image"] == ""
        assert len(calls) == 2, "one retry, no loop"
        assert f"duplicates collocation {holder}" in caplog.text

    async def test_two_cards_minted_in_one_sync_do_not_share_a_picture(self):
        """The within-run half: the first card's row is written before the second
        is checked, so the same guard covers a batch."""
        db = _make_db()
        _add_item(db, "båt", "boat")
        _add_item(db, "skute", "boat")
        media, _calls = self._media(
            [
                self._taken(),
                self._taken(),
                MediaResult(image_bytes=b"FREE", image_ext="jpg", image_url=self._URL_2, image_status="ok"),
            ]
        )

        await self._mint(db, media)

        names = {
            db.get_image_filename(db.get_collocation_id_by_guid(db.get_collocation(word).guid))
            for word in ("båt", "skute")
        }
        assert names == {f"img_boat_{_sha(b'TAKEN')[:8]}.jpg", f"img_boat_{_sha(b'FREE')[:8]}.jpg"}

    async def test_the_filename_carries_the_digest(self):
        """A shared gloss must not resolve to one filename: the bare form had the
        second card's write replace the first card's picture on disk."""
        import app.plugins.anki_sync.sync as sync_mod

        db = _make_db()
        _add_item(db, "båt", "boat")
        _add_item(db, "skute", "boat")
        media, _calls = self._media(
            [
                MediaResult(image_bytes=b"ONE", image_ext="jpg", image_status="ok"),
                MediaResult(image_bytes=b"TWO", image_ext="jpg", image_status="ok"),
            ]
        )

        await self._mint(db, media)

        first = db.get_image_filename(db.get_collocation_id_by_guid(db.get_collocation("båt").guid))
        second = db.get_image_filename(db.get_collocation_id_by_guid(db.get_collocation("skute").guid))
        assert first != second
        assert (sync_mod._MEDIA_DIR / first).read_bytes() == b"ONE"
        assert (sync_mod._MEDIA_DIR / second).read_bytes() == b"TWO"

    async def test_a_refused_duplicate_is_not_counted_as_an_image(self):
        """`image_ok` is the report's "cards that got a picture". A fetch that
        succeeded and was then refused did not give the card one."""
        db = _make_db()
        self._holder(db, b"TAKEN")
        _add_item(db, "båt", "boat")
        media, _calls = self._media([self._taken(), self._taken()])

        writer = FakeCreateWriter()
        report = await AnkiSync(
            _anki_col_crt=local_col_crt(), db=db, _reader=FakeReader(), _writer=writer, language_code="no"
        ).sync_create_new(deck_name="0. Norwegian", model_name="Norwegian Vocabulary", _media_fn=media)

        assert report.image_ok == 0
        assert report.image_duplicate == 1


class TestCreateNewDefersMeteredAudio:
    """A sync mint does not render a METERED voice (tunatale-r8hk).

    A minted card is NEW, and a seeded list is weeks of new cards. Forvo is
    free, so the mint still asks for that; the TTS render waits for
    ``prestage_card_audio``, which reaches the card when it is about to be seen.
    Which voices are metered is ``settings.deferred_card_tts_providers``.
    """

    @staticmethod
    async def _mint(language_code, media):
        db = _make_db()
        _add_item(db, "gabii", "night")
        writer = FakeCreateWriter()
        await AnkiSync(
            _anki_col_crt=local_col_crt(), db=db, _reader=FakeReader(), _writer=writer, language_code=language_code
        ).sync_create_new(deck_name="deck", model_name="model", _media_fn=media)
        return db, next(c for c in writer.calls if c[0] == "create_note")[3]

    async def test_a_metered_language_asks_the_mint_for_forvo_only(self):
        media_kwargs: list[dict] = []

        async def media(word, english, *, used_image_urls, **kwargs):
            media_kwargs.append(kwargs)
            return MediaResult(audio_status="no_pronunciation", image_status="no_results")

        db, fields = await self._mint("ceb", media)

        assert media_kwargs[0]["audio"] == "forvo"
        assert fields["Audio"] == "", "no recording and no render: the note is minted without audio"
        assert db.get_audio_filename(db.get_collocation_id_by_guid(db.get_collocation("gabii").guid)) is None

    async def test_a_forvo_recording_found_at_mint_is_still_attached(self):
        async def media(word, english, *, used_image_urls, **kwargs):
            return MediaResult(audio_bytes=b"HUMAN", audio_source="forvo", audio_status="found")

        _db, fields = await self._mint("ceb", media)

        assert fields["Audio"] == "[sound:ceb_gabii.mp3]"

    async def test_an_unmetered_language_is_still_rendered_at_mint(self):
        """The control: Norwegian's card voice is not metered, so nothing changes."""
        media_kwargs: list[dict] = []

        async def media(word, english, *, used_image_urls, **kwargs):
            media_kwargs.append(kwargs)
            return MediaResult(audio_bytes=b"AUD", audio_source="tts")

        _db, fields = await self._mint("no", media)

        assert "audio" not in media_kwargs[0]
        assert fields["Audio"] == "[sound:tts_gabii_5e758851.mp3]"


# ── A second sense mints with its recognition card suspended (tunatale-ocv3) ──
#
# The owner's R2 (tunatale-37c1): a word with a second sense is two notes, and
# both recognition fronts are the bare word, so the second note's recognition
# card is suspended and the first note's gloss names both senses. On 2026-10-16
# that was done by hand for the three live notes; these pin it as automatic.

_CEB_DECK = "0. Cebuano"
_CEB_VOCAB_MID = 1000004
_CEB_DECK_ID = 88888


def _make_cebuano_collection_conn():
    """Collection with a Cebuano deck and the Cebuano Vocabulary notetype."""
    from app.cards.vocab_notetype import CEBUANO_VOCAB

    conn = _make_dual_collection_conn()
    conn.execute("INSERT INTO decks VALUES (?, ?, 0, 0, x'')", (_CEB_DECK_ID, _CEB_DECK))
    conn.execute("INSERT INTO notetypes VALUES (?, ?, 0, 0, x'')", (_CEB_VOCAB_MID, CEBUANO_VOCAB.name))
    conn.executemany(
        "INSERT INTO fields VALUES (?, ?, ?, x'')",
        [(_CEB_VOCAB_MID, i, name) for i, name in enumerate(CEBUANO_VOCAB.field_names)],
    )
    conn.executemany(
        "INSERT INTO templates VALUES (?, ?, ?, 0, 0, x'')",
        [(_CEB_VOCAB_MID, 0, "Recognition"), (_CEB_VOCAB_MID, 1, "Production")],
    )
    conn.commit()
    return conn


def _add_sense(db: SRSDatabase, text: str, gloss: str, key: str, language_code: str = "ceb") -> int:
    from app.common.guid import compute_guid

    unit = SyntacticUnit(text=text, translation=gloss, word_count=1, difficulty=1, source="user", disambig_key=key)
    db.add_collocation(unit, language_code=language_code)
    return db.get_collocation_id_by_guid(compute_guid(text, language_code, key))


def _states(db: SRSDatabase, coll_id: int) -> dict[str, str]:
    with db._get_conn() as conn:
        rows = conn.execute(
            "SELECT direction, state FROM collocation_directions WHERE collocation_id = ?", (coll_id,)
        ).fetchall()
    return {r["direction"]: r["state"] for r in rows}


class TestSecondSenseMintsSuspended:
    """A second sense whose front is the first sense's bare word starts with its
    recognition suspended (tunatale-ocv3). One whose Short form line tells the two
    fronts apart does not (tunatale-0rlg): owner ``mo`` says "short for nímo" where
    the subject says "short for kamó"."""

    def test_the_second_senses_recognition_starts_suspended(self):
        db = _make_db()
        subject = _add_sense(db, "ako", "I", "")
        owner = _add_sense(db, "ako", "my, mine; by me", "possessive")

        assert _states(db, owner) == {"recognition": "suspended", "production": "new"}
        assert _states(db, subject) == {"recognition": "new", "production": "new"}  # the control

    @pytest.mark.parametrize(
        ("word", "gloss", "key"),
        [
            ("ko", "my; by me", "genitive"),
            ("mo", "your; by you (one person)", "genitive"),
            ("ta", "our (including you); by us", "genitive"),
            ("kita", "we (including you)", "pronoun"),
        ],
    )
    def test_a_second_sense_its_short_form_line_tells_apart_is_not_suspended(self, word, gloss, key):
        db = _make_db()
        owner = _add_sense(db, word, gloss, key)

        assert _states(db, owner) == {"recognition": "new", "production": "new"}

    def test_a_key_the_table_does_not_list_is_an_ordinary_card(self):
        """Read off the table: a word class in DisambigKey, or a language with no
        senses, is not a second sense."""
        db = _make_db()
        noun = _add_sense(db, "ako", "a thing", "noun")
        norwegian = _add_sense(db, "løfte", "a promise", "noun", language_code="no")

        assert _states(db, noun) == {"recognition": "new", "production": "new"}
        assert _states(db, norwegian) == {"recognition": "new", "production": "new"}

    def test_adding_it_again_leaves_an_unsuspended_card_alone(self):
        """Only a new row starts suspended: the owner may un-suspend it."""
        db = _make_db()
        owner = _add_sense(db, "ako", "my, mine; by me", "possessive")
        db.set_suspended(owner, False, Direction.RECOGNITION)

        _add_sense(db, "ako", "my, mine; by me", "possessive")

        assert _states(db, owner)["recognition"] == "new"

    async def test_the_mint_and_push_suspend_it_in_anki(self):
        """Through the real writer: sync_create_new mints both notes, and the
        sync_push that run_full_sync runs next carries ``queue = -1``."""
        db = _make_db()
        subject = _add_sense(db, "ako", "I", "")
        owner = _add_sense(db, "ako", "my, mine; by me", "possessive")
        conn = _make_cebuano_collection_conn()
        sync = AnkiSync(
            _anki_col_crt=col_crt_of(conn),
            db=db,
            _reader=FakeReader(),
            _writer=OfflineWriter(conn),
            language_code="ceb",
        )

        report = await sync.sync_create_new(deck_name=_CEB_DECK, model_name="Cebuano Vocabulary")
        assert report.created == 2
        sync.sync_push()

        def anki_cards(coll_id: int) -> dict[int, tuple[int, int, int]]:
            nid = db.get_collocation_by_id(coll_id)[1].anki_note_id
            rows = conn.execute("SELECT ord, type, queue, usn FROM cards WHERE nid = ?", (nid,)).fetchall()
            return {r["ord"]: (r["type"], r["queue"], r["usn"]) for r in rows}

        assert anki_cards(owner) == {0: (0, -1, -1), 1: (0, 0, -1)}
        assert anki_cards(subject) == {0: (0, 0, -1), 1: (0, 0, -1)}  # the control
        owner_item = db.get_collocation_by_id(owner)[1]
        assert owner_item.directions[Direction.RECOGNITION].state == SRSState.SUSPENDED
        assert owner_item.directions[Direction.RECOGNITION].dirty_fsrs is False
        assert owner_item.directions[Direction.PRODUCTION].state == SRSState.NEW


# ── Cebuano: a minted card carries Wolff's layers (tunatale-h0q3.2) ─────────

_CEB_DECK = "0. Cebuano"
_CEB_VOCAB_MID = 1000005
_CEB_DECK_ID = 77779


def _make_cebuano_collection_conn(*, dictionary: bool = True):
    """The Cebuano deck + its vocab notetype, with or without the dictionary fields."""
    import dataclasses

    from app.cards.vocab_notetype import CEBUANO_VOCAB

    vocab = CEBUANO_VOCAB if dictionary else dataclasses.replace(CEBUANO_VOCAB, dictionary=False, also=False)
    conn = _make_dual_collection_conn()
    conn.execute("INSERT INTO decks VALUES (?, ?, 0, 0, x'')", (_CEB_DECK_ID, _CEB_DECK))
    conn.execute("INSERT INTO notetypes VALUES (?, ?, 0, 0, x'')", (_CEB_VOCAB_MID, vocab.name))
    conn.executemany(
        "INSERT INTO fields VALUES (?, ?, ?, x'')",
        [(_CEB_VOCAB_MID, i, name) for i, name in enumerate(vocab.field_names)],
    )
    conn.executemany(
        "INSERT INTO templates VALUES (?, ?, ?, 0, 0, x'')",
        [(_CEB_VOCAB_MID, 0, "Recognition"), (_CEB_VOCAB_MID, 1, "Production")],
    )
    conn.commit()
    return conn


def _ceb_note_fields(conn) -> dict[str, str]:
    names = [r[0] for r in conn.execute("SELECT name FROM fields WHERE ntid=? ORDER BY ord", (_CEB_VOCAB_MID,))]
    flds = conn.execute("SELECT flds FROM notes WHERE mid=?", (_CEB_VOCAB_MID,)).fetchone()[0]
    return dict(zip(names, flds.split("\x1f"), strict=True))


class TestSyncCreateNewCebuanoDictionary:
    async def test_a_minted_note_carries_the_spelling_and_the_layers(self):
        from app.languages import dictionary_note_fields

        db = _make_db()
        _add_item(db, "maayo", "good")
        conn = _make_cebuano_collection_conn()
        report = await AnkiSync(
            _anki_col_crt=col_crt_of(conn),
            db=db,
            _reader=FakeReader(),
            _writer=OfflineWriter(conn),
            language_code="ceb",
        ).sync_create_new(deck_name=_CEB_DECK, model_name="Cebuano Vocabulary")
        assert report.created == 1

        fields = _ceb_note_fields(conn)
        assert fields["Cebuano"] == "maayo"  # the word itself stays plain: it is the card's identity
        assert fields["Spelling"] == "màáyo"
        expected = dictionary_note_fields("ceb", "maayo", "good")
        assert {k: fields[k] for k in expected} == expected
        assert fields["Details"] and fields["Dictionary entry"]

    @pytest.mark.parametrize(
        ("text", "gloss", "key", "line"),
        [
            ("ta", "our (including you); by us", "genitive", "short for nátò"),
            ("kamo", "you (plural)", "", "short form: mo"),
            ("dili", "no; not", "", "short form: dì"),
        ],
    )
    async def test_a_minted_note_names_its_short_form(self, text, gloss, key, line):
        """tunatale-0rlg: the Short form line is written at mint, by sense."""
        db = _make_db()
        _add_sense(db, text, gloss, key)
        conn = _make_cebuano_collection_conn()
        await AnkiSync(
            _anki_col_crt=col_crt_of(conn),
            db=db,
            _reader=FakeReader(),
            _writer=OfflineWriter(conn),
            language_code="ceb",
        ).sync_create_new(deck_name=_CEB_DECK, model_name="Cebuano Vocabulary")
        assert _ceb_note_fields(conn)["Also"] == line

    @pytest.mark.parametrize(
        ("text", "gloss", "minted_with", "line"),
        [
            # A dictionary fix after the TT card was added reaches the note (tunatale-3a69).
            ("dili", "no; not", "short form: x", "short form: dì"),
            # ... and the same-meaning partner, which the dictionary never gives, stays.
            ("dili", "no; not", "short form: x; also: wala", "short form: dì; also: wala"),
            ("dili", "no; not", "also: wala", "short form: dì; also: wala"),
            # The dictionary gives this word no line: TT's own stays, a stale dictionary part goes.
            ("maayo", "good", "also: nindot", "also: nindot"),
            ("maayo", "good", "short form: x; also: nindot", "also: nindot"),
            ("maayo", "good", "short form: x", ""),
            # The dictionary knows nothing of the word: the card's line is all there is.
            ("xyzzy", "nothing at all", "short form: x", "short form: x"),
        ],
    )
    @pytest.mark.parametrize("flagged", [False, True])
    async def test_the_note_gets_todays_dictionary_line_not_the_one_the_card_was_added_with(
        self, text, gloss, minted_with, line, flagged
    ):
        """*flagged*: a partner minted before the note exists leaves the row ``also``-dirty, so the push right
        after the mint writes TT's own line. It must not put the stale one back."""
        db = _make_db()
        db.add_collocation(
            SyntacticUnit(text=text, translation=gloss, word_count=1, difficulty=1, source="corpus"), "ceb"
        )
        row = db.list_vocab_for_extras("ceb")[0]
        others = tuple(f for f in row.extras if f.label != "Also")
        db.set_extras(row.id, (*others, BackField("Also", minted_with, "headword")))
        if flagged:
            with db._get_conn() as conn_:
                conn_.execute("UPDATE collocations SET dirty_fields = 'also' WHERE id = ?", (row.id,))
                db._commit(conn_)
        conn = _make_cebuano_collection_conn()
        sync = AnkiSync(
            _anki_col_crt=col_crt_of(conn),
            db=db,
            _reader=FakeReader(),
            _writer=OfflineWriter(conn),
            language_code="ceb",
        )
        await sync.sync_create_new(deck_name=_CEB_DECK, model_name="Cebuano Vocabulary")
        assert _ceb_note_fields(conn)["Also"] == line
        sync.sync_push()
        assert _ceb_note_fields(conn)["Also"] == line
        # TT's card says the same before the next pull.
        extras = db.get_collocation_by_id(row.id)[1].syntactic_unit.extras
        assert [f.html for f in extras if f.label == "Also"] == ([line] if line else [])
        assert tuple(f for f in extras if f.label != "Also") == others

    async def test_a_note_with_no_short_form_leaves_the_field_empty(self):
        db = _make_db()
        _add_item(db, "maayo", "good")
        conn = _make_cebuano_collection_conn()
        await AnkiSync(
            _anki_col_crt=col_crt_of(conn),
            db=db,
            _reader=FakeReader(),
            _writer=OfflineWriter(conn),
            language_code="ceb",
        ).sync_create_new(deck_name=_CEB_DECK, model_name="Cebuano Vocabulary")
        assert _ceb_note_fields(conn)["Also"] == ""

    async def test_a_word_wolff_does_not_settle_is_minted_without_layers(self):
        db = _make_db()
        _add_item(db, "xyzzy", "nothing at all")
        conn = _make_cebuano_collection_conn()
        await AnkiSync(
            _anki_col_crt=col_crt_of(conn),
            db=db,
            _reader=FakeReader(),
            _writer=OfflineWriter(conn),
            language_code="ceb",
        ).sync_create_new(deck_name=_CEB_DECK, model_name="Cebuano Vocabulary")
        fields = _ceb_note_fields(conn)
        assert fields["Cebuano"] == "xyzzy"
        assert all(fields[k] == "" for k in ("Spelling", "Meaning", "Verb", "Details", "Dictionary entry"))

    async def test_a_notetype_not_yet_migrated_still_mints(self):
        # Until add_dictionary_fields runs on the live deck, the five values
        # have nowhere to go; the note is minted with the seven fields it has.
        db = _make_db()
        _add_item(db, "maayo", "good")
        conn = _make_cebuano_collection_conn(dictionary=False)
        report = await AnkiSync(
            _anki_col_crt=col_crt_of(conn),
            db=db,
            _reader=FakeReader(),
            _writer=OfflineWriter(conn),
            language_code="ceb",
        ).sync_create_new(deck_name=_CEB_DECK, model_name="Cebuano Vocabulary")
        assert report.created == 1
        assert list(_ceb_note_fields(conn))[-1] == "DisambigKey"
