"""Tests for S3.5: sync push (TunaTale → Anki)."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from dataclasses import replace
from datetime import UTC, date, datetime, time, timedelta

import pytest

from app.models.srs_item import Direction, DirectionState, Rating, SRSState
from app.models.syntactic_unit import SyntacticUnit
from app.plugins.anki_sync.sync import (
    AnkiSync,
    OfflineWriter,
    _local_today_4am,
    build_cloze_back_extra,
)
from app.plugins.anki_sync.sync_common import DuplicateNoteError
from app.srs.anki_mirror.rollover import anki_today
from app.srs.database import SRSDatabase
from tests._helpers.anki_sync_push import FakeReader, FakeWriter  # noqa: F401
from tests._helpers.col_crt import col_crt_of, local_col_crt
from tests.conftest import anki_day_anchor, make_card_record, make_note_record

# ── Shared helpers ─────────────────────────────────────────────────────────────


def _make_tt_db() -> SRSDatabase:
    return SRSDatabase(":memory:")


def _add_banka_with_anki_ids(
    db: SRSDatabase,
    *,
    anki_note_id: int = 9001,
    rec_cid: int = 90010,
    prod_cid: int = 90011,
) -> tuple[str, int, int, int]:
    """Add banka/bank to TT DB with Anki IDs. Returns (guid, note_id, rec_cid, prod_cid)."""
    unit = SyntacticUnit(text="banka", translation="bank", word_count=1, difficulty=1, source="corpus")
    db.add_collocation(unit)
    item = db.get_collocation("banka")
    assert item is not None
    guid = item.guid
    db.set_anki_ids(guid, anki_note_id, {Direction.RECOGNITION: rec_cid, Direction.PRODUCTION: prod_cid})
    return guid, anki_note_id, rec_cid, prod_cid


def _mark_direction_dirty(
    db: SRSDatabase,
    guid: str,
    direction: Direction = Direction.RECOGNITION,
    *,
    state: SRSState = SRSState.REVIEW,
    reps: int = 3,
    stability: float = 10.5,
    anki_card_id: int = 90010,
    due_date: date | None = None,
    last_rating: int = 3,
) -> None:
    """Update a direction to dirty_fsrs=True, simulating a TT review."""
    ds = DirectionState(
        direction=direction,
        due_at=datetime.combine(due_date or (date.today() + timedelta(days=10)), time(4, 0), tzinfo=UTC),
        stability=stability,
        difficulty=4.8,
        reps=reps,
        lapses=0,
        state=state,
        dirty_fsrs=True,
        anki_card_id=anki_card_id,
        last_rating=last_rating,
    )
    db.update_direction(guid, direction, ds)


class TestLocalToday4am:
    """_local_today_4am returns the most recent 4 AM rollover."""

    def test_after_4am_returns_today(self):
        # Naive = local wall-clock; see rollover._local_now (tunatale-vnf.5).
        after = datetime(2026, 5, 15, 10, 0, 0)
        assert _local_today_4am(after).day == 15

    def test_before_4am_returns_yesterday(self):
        before = datetime(2026, 5, 15, 3, 0, 0)
        assert _local_today_4am(before).day == 14


# ── TestListDirtyFieldEdits ────────────────────────────────────────────────────


class TestListDirtyFieldEdits:
    def test_returns_rows_with_dirty_fields(self):
        db = _make_tt_db()
        guid, *_ = _add_banka_with_anki_ids(db)
        db.set_dirty_fields(guid, "translation")
        rows = db.list_dirty_field_edits()
        assert len(rows) == 1
        row_guid, anki_note_id, dirty_str, item, _ = rows[0]
        assert row_guid == guid
        assert anki_note_id == 9001
        assert dirty_str == "translation"
        assert item.syntactic_unit.translation == "bank"

    def test_excludes_clean_rows(self):
        db = _make_tt_db()
        _add_banka_with_anki_ids(db)  # dirty_fields = '' (default)
        assert db.list_dirty_field_edits() == []

    def test_empty_when_nothing_in_db(self):
        db = _make_tt_db()
        assert db.list_dirty_field_edits() == []


# ── TestOfflineWriter
# ── TestOfflineWriter ──────────────────────────────────────────────────────────


def _make_anki_revlog_db() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute(
        "CREATE TABLE revlog "
        "(id INTEGER PRIMARY KEY, cid INTEGER, usn INTEGER, ease INTEGER, ivl INTEGER,"
        " lastIvl INTEGER, factor INTEGER, time INTEGER, type INTEGER)"
    )
    conn.commit()
    return conn


def _make_anki_full_db(col_crt: int | None = None) -> sqlite3.Connection:
    """Minimal collection.anki2 shape: col, notes, cards, revlog, decks — enough for writer tests."""
    from datetime import UTC, datetime, timedelta

    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript(
        """
        CREATE TABLE col (
            id INTEGER PRIMARY KEY, crt INTEGER, mod INTEGER, scm INTEGER,
            ver INTEGER, dty INTEGER, usn INTEGER, ls INTEGER
        );
        CREATE TABLE notes (
            id INTEGER PRIMARY KEY, guid TEXT, mid INTEGER, mod INTEGER,
            usn INTEGER, tags TEXT, flds TEXT, sfld TEXT, csum INTEGER,
            flags INTEGER, data TEXT
        );
        CREATE TABLE cards (
            id INTEGER PRIMARY KEY, nid INTEGER, did INTEGER, ord INTEGER,
            mod INTEGER, usn INTEGER, type INTEGER, queue INTEGER, due INTEGER,
            ivl INTEGER, factor INTEGER, reps INTEGER, lapses INTEGER,
            left INTEGER, odue INTEGER, odid INTEGER, flags INTEGER, data TEXT
        );
        CREATE TABLE revlog (
            id INTEGER PRIMARY KEY, cid INTEGER, usn INTEGER, ease INTEGER, ivl INTEGER,
            lastIvl INTEGER, factor INTEGER, time INTEGER, type INTEGER
        );
        CREATE TABLE decks (id INTEGER, name TEXT, mtime_secs INTEGER, usn INTEGER, common BLOB);
        """
    )
    if col_crt is None:
        # One year ago at midnight UTC — matches a typical Anki collection epoch.
        col_crt = int(
            (datetime.now(tz=UTC) - timedelta(days=365)).replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
        )
    conn.execute(
        "INSERT INTO col (id, crt, mod, scm, ver, dty, usn, ls) VALUES (1, ?, 0, 0, 18, 0, 0, 0)",
        (col_crt,),
    )
    conn.commit()
    return conn


def _seed_note_and_cards(
    conn: sqlite3.Connection,
    *,
    note_id: int = 9001,
    guid: str = "banka-guid",
    mid: int = 1,
    rec_cid: int = 90010,
    prod_cid: int = 90011,
    flds: tuple[str, ...] = ("banka", "bank", "", "", "", "", ""),
    queue: int = 2,
    card_type: int = 2,
    due: int = 0,
    ivl: int = 1,
) -> None:
    flds_str = "\x1f".join(flds)
    conn.execute(
        "INSERT INTO notes (id, guid, mid, mod, usn, tags, flds, sfld, csum, flags, data) "
        "VALUES (?, ?, ?, 100, 0, '', ?, ?, 0, 0, '')",
        (note_id, guid, mid, flds_str, flds[0]),
    )
    for cid, ord_ in ((rec_cid, 0), (prod_cid, 1)):
        conn.execute(
            "INSERT INTO cards "
            "(id, nid, did, ord, mod, usn, type, queue, due, ivl, factor, reps, lapses, left, odue, odid, flags, data) "
            "VALUES (?, ?, 1, ?, 100, 0, ?, ?, ?, ?, 2500, 0, 0, 0, 0, 0, 0, '')",
            (cid, note_id, ord_, card_type, queue, due, ivl),
        )
    conn.commit()


def _seed_vocab_notetype(conn: sqlite3.Connection, *, mid: int = 1) -> None:
    """Give *mid* TT's Slovene Vocabulary field roster, as a real collection would.

    A note's fields come from its notetype's ``fields`` rows; there is no
    default roster to fall back on (tunatale-w4m7.2), so a writer test that
    edits a note by field name must seed them.
    """
    from app.cards.vocab_notetype import SLOVENE_VOCAB

    conn.execute(
        "CREATE TABLE IF NOT EXISTS notetypes "
        "(id INTEGER PRIMARY KEY, name TEXT, mtime_secs INTEGER, usn INTEGER, config BLOB)"
    )
    conn.execute(
        "CREATE TABLE IF NOT EXISTS fields (ntid INTEGER, ord INTEGER, name TEXT, config BLOB, PRIMARY KEY (ntid, ord))"
    )
    conn.execute("INSERT INTO notetypes VALUES (?, ?, 0, 0, x'')", (mid, SLOVENE_VOCAB.name))
    conn.executemany(
        "INSERT INTO fields VALUES (?, ?, ?, x'')",
        [(mid, i, name) for i, name in enumerate(SLOVENE_VOCAB.field_names)],
    )
    conn.commit()


class TestBuildClozeBackExtra:
    def test_build_cloze_back_extra_with_note(self):
        """All three parts present: translation, sentence_translation, note."""
        result = build_cloze_back_extra(
            translation="every",
            sentence_translation="It is open every day",
            note="user note here",
        )
        assert "<i>every</i>" in result
        assert '<span class="st">It is open every day</span>' in result
        assert "user note here" in result
        assert result.count("<br>") >= 4  # two separators → 4 <br> chars

    def test_build_cloze_back_extra_with_audio(self):
        """sentence_audio_filename appends [sound:...] at the end."""
        result = build_cloze_back_extra(
            translation="every",
            sentence_translation="It is open every day",
            sentence_audio_filename="x.mp3",
        )
        assert result.endswith("[sound:x.mp3]")

    def test_build_cloze_back_extra_with_grammar(self):
        """Grammar hint renders in a <span class='grammar'> element."""
        result = build_cloze_back_extra(
            translation="every",
            sentence_translation="It is open every day",
            grammar="biti, 1st person singular",
        )
        assert '<span class="grammar">biti, 1st person singular</span>' in result

    def test_build_cloze_back_extra_audio_only(self):
        """With no other parts, returns just [sound:...]."""
        result = build_cloze_back_extra(
            translation="",
            sentence_translation="",
            sentence_audio_filename="x.mp3",
        )
        assert result == "[sound:x.mp3]"


class TestOfflineWriter:
    def test_write_revlog_inserts_row(self):
        conn = _make_anki_full_db()
        writer = OfflineWriter(conn)
        writer.write_revlog(cid=12345, ease=3, ivl=7, last_ivl=7, factor=2500, time_ms=1000, type_=2)
        row = conn.execute("SELECT * FROM revlog").fetchone()
        assert row is not None
        assert row["cid"] == 12345
        assert row["ease"] == 3
        assert row["ivl"] == 7
        assert row["factor"] == 2500
        assert row["type"] == 2

    def test_write_revlog_bumps_col_mod_preserves_usn(self):
        """col.usn is the sync anchor (server's last value), not a dirty flag.

        Layer 61: clobbering col.usn to -1 made AnkiWeb demand a full sync whenever
        another device (e.g. the phone) advanced the server's USN. _bump_col now
        only bumps mod; the revlog row itself carries usn=-1 to push.
        """
        conn = _make_anki_full_db()
        conn.execute("UPDATE col SET usn = 7")
        conn.commit()
        writer = OfflineWriter(conn)
        writer.write_revlog(cid=12345, ease=3, ivl=7, last_ivl=7, factor=2500, time_ms=1000, type_=2)
        col = conn.execute("SELECT mod, usn FROM col").fetchone()
        assert col["usn"] == 7
        assert col["mod"] > 0

    def test_write_revlog_increments_reps(self):
        conn = _make_anki_full_db()
        _seed_note_and_cards(conn, rec_cid=90010)
        writer = OfflineWriter(conn)
        card_before = conn.execute("SELECT reps, lapses FROM cards WHERE id=90010").fetchone()
        assert card_before["reps"] == 0
        assert card_before["lapses"] == 0
        writer.write_revlog(cid=90010, ease=3, ivl=7, last_ivl=7, factor=2500, time_ms=1000, type_=2)
        card_after = conn.execute("SELECT reps, lapses FROM cards WHERE id=90010").fetchone()
        assert card_after["reps"] == 1, "reps must be incremented by 1"
        assert card_after["lapses"] == 0, "non-lapse must not increment lapses"

    def test_write_revlog_increments_lapses_on_lapse(self):
        conn = _make_anki_full_db()
        _seed_note_and_cards(conn, rec_cid=90010)
        writer = OfflineWriter(conn)
        card_before = conn.execute("SELECT reps, lapses FROM cards WHERE id=90010").fetchone()
        assert card_before["reps"] == 0
        assert card_before["lapses"] == 0
        writer.write_revlog(cid=90010, ease=1, ivl=-600, last_ivl=10, factor=2500, time_ms=1000, type_=1, is_lapse=True)
        card_after = conn.execute("SELECT reps, lapses FROM cards WHERE id=90010").fetchone()
        assert card_after["reps"] == 1, "reps must be incremented"
        assert card_after["lapses"] == 1, "lapses must be incremented on lapse"

    def test_write_revlog_preserves_lapses_without_lapse(self):
        conn = _make_anki_full_db()
        _seed_note_and_cards(conn, rec_cid=90010)
        conn.execute("UPDATE cards SET lapses = 3 WHERE id = 90010")
        conn.commit()
        writer = OfflineWriter(conn)
        writer.write_revlog(cid=90010, ease=3, ivl=7, last_ivl=7, factor=2500, time_ms=1000, type_=2)
        card_after = conn.execute("SELECT reps, lapses FROM cards WHERE id=90010").fetchone()
        assert card_after["reps"] == 1
        assert card_after["lapses"] == 3, "pre-existing lapses must be preserved"

    def test_write_revlog_uses_preferred_id_when_free(self):
        """Layer 74: the pushed row lands at the exact grade-time id (== TT's own
        tt_revlog id) so sync_pull's ingest skips it as already-held."""
        conn = _make_anki_full_db()
        _seed_note_and_cards(conn, rec_cid=90010)
        writer = OfflineWriter(conn)
        writer.write_revlog(cid=90010, ease=3, ivl=7, last_ivl=7, factor=2500, time_ms=1000, type_=2, preferred_id=1700)
        ids = [r["id"] for r in conn.execute("SELECT id FROM revlog")]
        assert ids == [1700]

    def test_write_revlog_keeps_preferred_id_even_with_a_later_row_present(self):
        """The echo regression: a later (e.g. phone) revlog row must NOT bump the
        TT grade's id past it. Old code did max(preferred_id, max_id+1) → the echo
        landed ~seconds late, outside the ±5s dedup window, double-counting."""
        conn = _make_anki_full_db()
        _seed_note_and_cards(conn, rec_cid=90010)
        # A later grade already in the revlog (higher id than our preferred_id).
        conn.execute(
            "INSERT INTO revlog (id, cid, usn, ease, ivl, lastIvl, factor, time, type) "
            "VALUES (5000, 90010, -1, 3, 1, 1, 2500, 1000, 1)"
        )
        conn.commit()
        writer = OfflineWriter(conn)
        writer.write_revlog(cid=90010, ease=3, ivl=7, last_ivl=7, factor=2500, time_ms=1000, type_=2, preferred_id=1700)
        ids = sorted(r["id"] for r in conn.execute("SELECT id FROM revlog"))
        assert ids == [1700, 5000], "grade-time id preserved, not bumped to 5001"

    def test_write_revlog_bumps_on_preferred_id_collision(self):
        """If preferred_id is already taken (PK collision), fall back to max_id+1."""
        conn = _make_anki_full_db()
        _seed_note_and_cards(conn, rec_cid=90010)
        conn.execute(
            "INSERT INTO revlog (id, cid, usn, ease, ivl, lastIvl, factor, time, type) "
            "VALUES (1700, 90010, -1, 3, 1, 1, 2500, 1000, 1)"
        )
        conn.commit()
        writer = OfflineWriter(conn)
        writer.write_revlog(cid=90010, ease=3, ivl=7, last_ivl=7, factor=2500, time_ms=1000, type_=2, preferred_id=1700)
        ids = sorted(r["id"] for r in conn.execute("SELECT id FROM revlog"))
        assert ids == [1700, 1701], "collision → bumped to max_id+1"

    def test_update_note_fields_replaces_named_field_and_bumps_usn(self):
        conn = _make_anki_full_db()
        _seed_vocab_notetype(conn)
        _seed_note_and_cards(conn)
        conn.execute("UPDATE col SET usn = 7")
        conn.commit()
        writer = OfflineWriter(conn)
        writer.update_note_fields(9001, {"English": "bank (financial)"}, language_code="sl")

        row = conn.execute("SELECT flds, usn, mod FROM notes WHERE id=9001").fetchone()
        parts = row["flds"].split("\x1f")
        assert parts[0] == "banka"  # Slovene untouched
        assert parts[1] == "bank (financial)"  # English replaced
        assert row["usn"] == -1
        assert row["mod"] > 100  # bumped past seed value
        col = conn.execute("SELECT usn FROM col").fetchone()
        assert col["usn"] == 7  # anchor preserved (Layer 61); the note row pushes via its own usn=-1

    def test_update_note_fields_with_notetypes_table_no_match_raises(self):
        """The note's mid has no ``fields`` rows: raise, never guess a roster.

        This used to fall back to the Slovene Vocabulary field names, which
        would write a Tagalog or Norwegian note by Slovene field positions
        (tunatale-w4m7.2).
        """

        conn = _make_anki_full_db()
        conn.execute(
            "CREATE TABLE notetypes (id INTEGER PRIMARY KEY, name TEXT, mtime_secs INTEGER, usn INTEGER, config BLOB)"
        )
        conn.execute("CREATE TABLE fields (ntid INTEGER, ord INTEGER, name TEXT, config BLOB, PRIMARY KEY (ntid, ord))")
        # Insert a notetype with id=100, but seed the note with mid=999 (no match)
        conn.execute("INSERT INTO notetypes VALUES (100, 'Cloze', 0, 0, x'')")
        conn.execute("INSERT INTO fields VALUES (100, 0, 'Text', x''), (100, 1, 'Back Extra', x'')")
        _seed_note_and_cards(conn, mid=999, flds=("banka", "bank", "", "", "", "", ""))
        writer = OfflineWriter(conn)
        with pytest.raises(ValueError, match="no fields for notetype 999"):
            writer.update_note_fields(9001, {"English": "bank (financial)"}, language_code="sl")
        row = conn.execute("SELECT flds, usn FROM notes WHERE id=9001").fetchone()
        assert row["flds"].split("\x1f")[1] == "bank"  # untouched
        assert row["usn"] == 0

    def test_update_note_fields_without_a_fields_table_raises(self):
        conn = _make_anki_full_db()
        _seed_note_and_cards(conn)
        with pytest.raises(ValueError, match="no fields for notetype 1"):
            OfflineWriter(conn).update_note_fields(9001, {"English": "bank (financial)"}, language_code="sl")

    def test_update_note_fields_with_cloze_notetype(self):
        """Cloze notetype path: update Back Extra via update_note_fields."""
        conn = _make_anki_full_db()
        # Add notetypes table and Cloze notetype
        conn.execute(
            "CREATE TABLE notetypes (id INTEGER PRIMARY KEY, name TEXT, mtime_secs INTEGER, usn INTEGER, config BLOB)"
        )
        conn.execute("CREATE TABLE fields (ntid INTEGER, ord INTEGER, name TEXT, config BLOB, PRIMARY KEY (ntid, ord))")
        conn.execute("INSERT INTO notetypes VALUES (100, 'Cloze', 0, 0, x'')")
        conn.execute("INSERT INTO fields VALUES (100, 0, 'Text', x''), (100, 1, 'Back Extra', x'')")
        # Seed a cloze note with mid pointing to the Cloze notetype
        _seed_note_and_cards(conn, mid=100, flds=("vsak", "<i>every</i>", "", "", "", "", ""))
        writer = OfflineWriter(conn)
        writer.update_note_fields(
            9001,
            {"Back Extra": '<i>every</i><br><br><span class="st">It is open every day</span>'},
            language_code="sl",
        )
        row = conn.execute("SELECT flds, usn FROM notes WHERE id=9001").fetchone()
        parts = row["flds"].split("\x1f")
        assert parts[1] == '<i>every</i><br><br><span class="st">It is open every day</span>'
        assert row["usn"] == -1

    def test_update_note_fields_reads_norwegian_field_names_from_collection(self):
        """Generalized update_note_fields maps by the note's actual notetype fields.
        Updating the L2 field 'Norwegian' (absent from the legacy Slovene roster)
        proves it reads field names from the collection, not a hardcoded list."""
        from app.cards.vocab_notetype import NORWEGIAN_VOCAB

        conn = _make_anki_full_db()
        conn.execute(
            "CREATE TABLE notetypes (id INTEGER PRIMARY KEY, name TEXT, mtime_secs INTEGER, usn INTEGER, config BLOB)"
        )
        conn.execute("CREATE TABLE fields (ntid INTEGER, ord INTEGER, name TEXT, config BLOB, PRIMARY KEY (ntid, ord))")
        conn.execute("INSERT INTO notetypes VALUES (200, ?, 0, 0, x'')", (NORWEGIAN_VOCAB.name,))
        conn.executemany(
            "INSERT INTO fields VALUES (200, ?, ?, x'')",
            [(i, name) for i, name in enumerate(NORWEGIAN_VOCAB.field_names)],
        )
        _seed_note_and_cards(conn, mid=200, flds=("snakke", "to speak", "", "", "", "", ""))
        writer = OfflineWriter(conn)
        writer.update_note_fields(9001, {"Norwegian": "snakker", "Note": "Jeg snakker norsk."}, language_code="no")
        parts = conn.execute("SELECT flds FROM notes WHERE id=9001").fetchone()["flds"].split("\x1f")
        assert parts[0] == "snakker"  # L2 field (index 0) — would raise under the old Slovene roster
        assert parts[5] == "Jeg snakker norsk."  # Note field (index 5)

    def test_note_fields_by_role_unknown_note_is_none(self):
        conn = _make_anki_full_db()
        _seed_note_and_cards(conn)
        assert OfflineWriter(conn).note_fields_by_role(99999, language_code="sl") is None

    def test_note_fields_by_role_without_a_profile_is_tts_vocab_layout(self):
        # TT's own vocab notetype has no field-role profile: L2 in field 0, then English.
        conn = _make_anki_full_db()
        _seed_vocab_notetype(conn)
        _seed_note_and_cards(conn)
        roles = OfflineWriter(conn).note_fields_by_role(9001, language_code="sl")
        assert roles == {
            "text": "Slovene",
            "translation": "English",
            "source_sentence": "Note",
            "image": "Image",
            "audio": "Audio",
        }

    def test_suspend_sets_queue_minus_one_and_usn_minus_one(self):
        conn = _make_anki_full_db()
        _seed_note_and_cards(conn)
        writer = OfflineWriter(conn)
        writer.suspend([90010])

        row = conn.execute("SELECT queue, usn, mod FROM cards WHERE id=90010").fetchone()
        assert row["queue"] == -1
        assert row["usn"] == -1
        assert row["mod"] > 100
        # other card untouched
        other = conn.execute("SELECT queue FROM cards WHERE id=90011").fetchone()
        assert other["queue"] == 2

    def test_unsuspend_restores_queue_from_type(self):
        conn = _make_anki_full_db()
        _seed_note_and_cards(conn, queue=-1, card_type=2)  # suspended review card
        writer = OfflineWriter(conn)
        writer.unsuspend([90010])

        row = conn.execute("SELECT queue, usn FROM cards WHERE id=90010").fetchone()
        assert row["queue"] == 2  # restored to review
        assert row["usn"] == -1

    def test_set_due_date_shifts_due_relative_to_today(self):
        from datetime import timedelta

        # Seed relative to anki_today(), not date.today(): set_due_date computes
        # days_since_crt from the ANKI day, so a date.today() seed makes the
        # hardcoded expectation off by one inside [midnight, 04:00) (CI runs UTC).
        col_crt = int((anki_today() - timedelta(days=200)).strftime("%s"))
        conn = _make_anki_full_db(col_crt=col_crt)
        _seed_note_and_cards(conn, queue=2, card_type=2, due=0, ivl=1)
        writer = OfflineWriter(conn)
        writer.set_due_date([90010], "7")

        row = conn.execute("SELECT due, ivl, usn, mod FROM cards WHERE id=90010").fetchone()
        # due-days-since-crt today is 200; +7 = 207
        assert row["due"] == 207
        assert row["ivl"] == 7
        assert row["usn"] == -1
        assert row["mod"] > 100

    def test_update_note_fields_unknown_note_id_is_noop(self):
        conn = _make_anki_full_db()
        _seed_note_and_cards(conn)
        writer = OfflineWriter(conn)
        writer.update_note_fields(99999, {"English": "nope"}, language_code="sl")
        row = conn.execute("SELECT flds FROM notes WHERE id=9001").fetchone()
        # Original note untouched.
        assert row["flds"].split("\x1f")[1] == "bank"

    def test_update_note_fields_unknown_field_name_raises(self):
        import pytest

        conn = _make_anki_full_db()
        _seed_vocab_notetype(conn)
        _seed_note_and_cards(conn)
        writer = OfflineWriter(conn)
        with pytest.raises(ValueError, match="Unknown field"):
            writer.update_note_fields(9001, {"Back": "bank"}, language_code="sl")

    def test_set_due_date_preserves_suspension(self):
        from datetime import timedelta

        # Seed relative to anki_today(), not date.today(): set_due_date computes
        # days_since_crt from the ANKI day, so a date.today() seed makes the
        # hardcoded expectation off by one inside [midnight, 04:00) (CI runs UTC).
        col_crt = int((anki_today() - timedelta(days=200)).strftime("%s"))
        conn = _make_anki_full_db(col_crt=col_crt)
        _seed_note_and_cards(conn, queue=-1, card_type=2, due=0)
        writer = OfflineWriter(conn)
        writer.set_due_date([90010], "5")

        row = conn.execute("SELECT queue, due FROM cards WHERE id=90010").fetchone()
        assert row["queue"] == -1  # still suspended
        assert row["due"] == 205

    def test_set_learning_state_writes_queue_and_type_for_relearning(self):
        """REVIEW → RELEARNING push must flip queue=2,type=2 → queue=1,type=3.

        Regression: previously only updated left/due, leaving queue=2 — the next
        sync_pull then read a queue=2 card with a unix-timestamp due, which
        crashed compute_due_date with OverflowError on real Anki collections.
        """
        conn = _make_anki_full_db()
        _seed_note_and_cards(conn, queue=2, card_type=2, due=4500, ivl=10)
        writer = OfflineWriter(conn)
        writer.set_learning_state(90010, left=1001, due_at=1778000000, type_=3)

        row = conn.execute("SELECT queue, type, left, due, usn, mod FROM cards WHERE id=90010").fetchone()
        assert row["queue"] == 1, "RELEARNING must set queue=1 (intra-day learning queue)"
        assert row["type"] == 3, "RELEARNING must set type=3 (Anki's lapse type)"
        assert row["left"] == 1001
        assert row["due"] == 1778000000
        assert row["usn"] == -1

    def test_bury_siblings_review_graded_buries_review_sibling(self):
        """Layer 47: TT-graded Review card → Anki's bury_siblings writes queue=-2 to a queue=2 sibling.

        Mirrors Anki's `bury_siblings` (rslib/.../bury_and_suspend.rs:132) + the
        `siblings_for_bury.sql` query: sibling at queue=2 buried when bury_reviews=True.
        """
        conn = _make_anki_full_db()
        _seed_note_and_cards(conn, queue=2, card_type=2)
        conn.execute("UPDATE col SET usn = 7")
        conn.commit()
        writer = OfflineWriter(conn)
        n = writer.bury_siblings(graded_card_id=90011, graded_queue=2, bury_reviews=True)

        assert n == 1
        row = conn.execute("SELECT queue, usn, mod FROM cards WHERE id=90010").fetchone()
        assert row["queue"] == -2, "sibling must be sched-buried (queue=-2)"
        assert row["usn"] == -1
        assert row["mod"] > 100
        # graded card itself untouched
        graded = conn.execute("SELECT queue, mod FROM cards WHERE id=90011").fetchone()
        assert graded["queue"] == 2
        # col.mod bumped, col.usn anchor preserved (Layer 61); the buried card pushes via usn=-1
        col = conn.execute("SELECT mod, usn FROM col").fetchone()
        assert col["usn"] == 7

    def test_bury_siblings_no_op_when_all_flags_false(self):
        """bury_new=bury_reviews=bury_interday_learning=False → no writes."""
        conn = _make_anki_full_db()
        _seed_note_and_cards(conn, queue=2, card_type=2)
        writer = OfflineWriter(conn)
        n = writer.bury_siblings(graded_card_id=90011, graded_queue=2)

        assert n == 0
        row = conn.execute("SELECT queue FROM cards WHERE id=90010").fetchone()
        assert row["queue"] == 2

    def test_bury_siblings_skips_suspended_sibling(self):
        """Suspended siblings (queue=-1) are NEVER buried."""
        conn = _make_anki_full_db()
        _seed_note_and_cards(conn, queue=-1, card_type=2)
        writer = OfflineWriter(conn)
        n = writer.bury_siblings(graded_card_id=90011, graded_queue=2, bury_reviews=True)

        assert n == 0
        row = conn.execute("SELECT queue FROM cards WHERE id=90010").fetchone()
        assert row["queue"] == -1, "suspended sibling stays suspended"

    def test_bury_siblings_skips_intraday_learning_sibling(self):
        """queue=1 (intra-day Learn) siblings are NOT included in Anki's bury query.

        Per `siblings_for_bury.sql`, only queue=New(0)/Review(2)/DayLearn(3) are eligible.
        """
        conn = _make_anki_full_db()
        # Set the rec sibling (cid=90010) to queue=1 (learning)
        _seed_note_and_cards(conn, queue=2, card_type=2)
        conn.execute("UPDATE cards SET queue=1 WHERE id=90010")
        conn.commit()
        writer = OfflineWriter(conn)
        n = writer.bury_siblings(
            graded_card_id=90011,
            graded_queue=2,
            bury_new=True,
            bury_reviews=True,
            bury_interday_learning=True,
        )
        assert n == 0
        row = conn.execute("SELECT queue FROM cards WHERE id=90010").fetchone()
        assert row["queue"] == 1, "intra-day learning sibling stays unburied"

    def test_bury_siblings_review_grade_excludes_interday_learning(self):
        """Anki's `exclude_earlier_gathered_queues`: graded Review (gather_ord=2)
        disables bury_interday_learning (which requires gather_ord ≤ 1).

        bury_reviews kept (2 ≤ 2). So a queue=3 (DayLearn) sibling stays unburied
        even with bury_interday_learning=True at the call site.
        """
        conn = _make_anki_full_db()
        _seed_note_and_cards(conn, queue=2, card_type=2)
        conn.execute("UPDATE cards SET queue=3 WHERE id=90010")  # DayLearn sibling
        conn.commit()
        writer = OfflineWriter(conn)
        n = writer.bury_siblings(
            graded_card_id=90011,
            graded_queue=2,
            bury_interday_learning=True,
        )
        assert n == 0
        row = conn.execute("SELECT queue FROM cards WHERE id=90010").fetchone()
        assert row["queue"] == 3, "DayLearn sibling kept (interday bury disabled for Review grade)"

    def test_bury_siblings_learning_grade_buries_dayLearn_sibling(self):
        """Graded Learn (q=1, gather_ord=0): both bury_reviews and bury_interday_learning kept."""
        conn = _make_anki_full_db()
        _seed_note_and_cards(conn, queue=2, card_type=2)
        conn.execute("UPDATE cards SET queue=3 WHERE id=90010")  # DayLearn sibling
        conn.commit()
        writer = OfflineWriter(conn)
        n = writer.bury_siblings(
            graded_card_id=90011,
            graded_queue=1,
            bury_interday_learning=True,
        )
        assert n == 1
        row = conn.execute("SELECT queue FROM cards WHERE id=90010").fetchone()
        assert row["queue"] == -2

    def test_bury_siblings_buries_new_sibling_when_bury_new_true(self):
        """A queue=0 (New) sibling is buried when bury_new=True."""
        conn = _make_anki_full_db()
        _seed_note_and_cards(conn, queue=2, card_type=2)
        conn.execute("UPDATE cards SET queue=0 WHERE id=90010")
        conn.commit()
        writer = OfflineWriter(conn)
        n = writer.bury_siblings(graded_card_id=90011, graded_queue=2, bury_new=True)
        assert n == 1
        row = conn.execute("SELECT queue FROM cards WHERE id=90010").fetchone()
        assert row["queue"] == -2

    def test_bury_siblings_new_grade_drops_review_and_interday(self):
        """Graded New (gather_ord=3): drops bury_reviews and bury_interday_learning
        per exclude_earlier_gathered_queues. Only bury_new survives."""
        conn = _make_anki_full_db()
        _seed_note_and_cards(conn, queue=2, card_type=2)
        writer = OfflineWriter(conn)
        n = writer.bury_siblings(
            graded_card_id=90011,
            graded_queue=0,
            bury_reviews=True,
            bury_interday_learning=True,
        )
        assert n == 0, "review sibling NOT buried — bury_reviews dropped by New-grade gather_ord rule"

    def test_bury_siblings_unknown_queue_drops_all_flags(self):
        """An out-of-range graded_queue drops every flag — defensive: gather_ord=255
        fails every `gather_ord <= N` check, including bury_new (3)."""
        conn = _make_anki_full_db()
        _seed_note_and_cards(conn, queue=2, card_type=2)
        writer = OfflineWriter(conn)
        n = writer.bury_siblings(
            graded_card_id=90011,
            graded_queue=99,
            bury_new=True,
            bury_reviews=True,
            bury_interday_learning=True,
        )
        assert n == 0

    def test_bury_siblings_missing_card_returns_zero(self):
        """Graded card not present in cards table → no-op."""
        conn = _make_anki_full_db()
        _seed_note_and_cards(conn, queue=2, card_type=2)
        writer = OfflineWriter(conn)
        n = writer.bury_siblings(graded_card_id=999999, graded_queue=2, bury_reviews=True)
        assert n == 0

    def test_set_learning_state_preserves_suspension(self):
        """Suspended cards (queue=-1) must NOT be unsuspended by set_learning_state."""
        conn = _make_anki_full_db()
        _seed_note_and_cards(conn, queue=-1, card_type=2)
        writer = OfflineWriter(conn)
        writer.set_learning_state(90010, left=1001, due_at=1778000000, type_=3)

        row = conn.execute("SELECT queue, type FROM cards WHERE id=90010").fetchone()
        assert row["queue"] == -1, "suspension must be preserved"


# ── TestSyncPush ──────────────────────────────────────────────────────────────


class TestSyncPushForget:
    """A TT reset (dirty NEW direction, reps=0) must push an Anki "Forget" so
    both apps agree the card is new — not the default review-promoting
    set_due_date. Regression for the 2026-06-04 new-vs-review badge divergence.
    """

    @staticmethod
    def _reset_dirty(db, guid, direction, anki_card_id):
        ds = DirectionState(
            direction=direction,
            due_at=datetime.combine(date.today(), time(4, 0), tzinfo=UTC),
            stability=1.0,
            difficulty=5.0,
            reps=0,
            lapses=0,
            state=SRSState.NEW,
            dirty_fsrs=True,
            anki_card_id=anki_card_id,
        )
        db.update_direction(guid, direction, ds)

    def test_forgets_graduated_anki_card_and_does_not_promote_to_review(self):
        db = _make_tt_db()
        guid, _, _, prod_cid = _add_banka_with_anki_ids(db)
        self._reset_dirty(db, guid, Direction.PRODUCTION, prod_cid)

        writer = FakeWriter()
        writer.current_states[prod_cid] = {"queue": 2, "type": 2, "left": 0}  # Anki has it graduated
        AnkiSync(_anki_col_crt=local_col_crt(), db=db, _reader=FakeReader(), _writer=writer).sync_push()

        assert ("forget_card", prod_cid) in writer.calls
        assert "set_due_date" not in writer.action_names()  # must NOT promote to review
        assert db.get_collocation("banka").directions[Direction.PRODUCTION].dirty_fsrs is False

    def test_noop_when_anki_card_already_new(self):
        db = _make_tt_db()
        guid, _, _, prod_cid = _add_banka_with_anki_ids(db)
        self._reset_dirty(db, guid, Direction.PRODUCTION, prod_cid)

        writer = FakeWriter()
        writer.current_states[prod_cid] = {"queue": 0, "type": 0, "left": 0}  # already new
        AnkiSync(_anki_col_crt=local_col_crt(), db=db, _reader=FakeReader(), _writer=writer).sync_push()

        assert "forget_card" not in writer.action_names()
        assert db.get_collocation("banka").directions[Direction.PRODUCTION].dirty_fsrs is False

    def test_noop_when_anki_card_state_unknown(self):
        db = _make_tt_db()
        guid, _, _, prod_cid = _add_banka_with_anki_ids(db)
        self._reset_dirty(db, guid, Direction.PRODUCTION, prod_cid)

        writer = FakeWriter()  # no current_states entry → get_current_card_state returns None
        AnkiSync(_anki_col_crt=local_col_crt(), db=db, _reader=FakeReader(), _writer=writer).sync_push()

        assert "forget_card" not in writer.action_names()
        assert db.get_collocation("banka").directions[Direction.PRODUCTION].dirty_fsrs is False

    def test_dry_run_does_not_write_or_clean(self):
        db = _make_tt_db()
        guid, _, _, prod_cid = _add_banka_with_anki_ids(db)
        self._reset_dirty(db, guid, Direction.PRODUCTION, prod_cid)

        writer = FakeWriter()
        writer.current_states[prod_cid] = {"queue": 2, "type": 2, "left": 0}
        AnkiSync(_anki_col_crt=local_col_crt(), db=db, _reader=FakeReader(), _writer=writer).sync_push(dry_run=True)

        assert "forget_card" not in writer.action_names()
        assert db.get_collocation("banka").directions[Direction.PRODUCTION].dirty_fsrs is True


class TestSyncPush:
    def test_dirty_translation_calls_update_note_fields(self):
        db = _make_tt_db()
        guid, note_id, *_ = _add_banka_with_anki_ids(db)
        db.set_dirty_fields(guid, "translation")

        writer = FakeWriter()
        AnkiSync(_anki_col_crt=local_col_crt(), db=db, _reader=FakeReader(), _writer=writer).sync_push()

        assert "update_note_fields" in writer.action_names()
        call = next(c for c in writer.calls if c[0] == "update_note_fields")
        assert call[1] == note_id
        assert "English" in call[2]
        assert call[2]["English"] == "bank"
        assert "Back" not in call[2]

    def test_dirty_translation_clears_dirty_fields_after_push(self):
        db = _make_tt_db()
        guid, *_ = _add_banka_with_anki_ids(db)
        db.set_dirty_fields(guid, "translation")

        AnkiSync(_anki_col_crt=local_col_crt(), db=db, _reader=FakeReader(), _writer=FakeWriter()).sync_push()

        assert db.get_dirty_fields(guid) == ""

    def test_dirty_source_sentence_pushes_vocab_note_field(self):
        """A vocab card with dirty source_sentence pushes its Note (example) field."""
        db = _make_tt_db()
        unit = SyntacticUnit(
            text="imeti",
            translation="have",
            word_count=1,
            difficulty=1,
            source="user",
            lemma="imeti",
            source_sentence="Koliko časa imaš?",
        )
        db.add_collocation(unit, language_code="sl")
        item = db.get_collocation("imeti")
        guid = item.guid
        db.set_anki_ids(guid, 8801, {Direction.RECOGNITION: 88010, Direction.PRODUCTION: 88011})
        db.set_dirty_fields(guid, "source_sentence")

        writer = FakeWriter()
        AnkiSync(_anki_col_crt=local_col_crt(), db=db, _reader=FakeReader(), _writer=writer).sync_push()

        call = next(c for c in writer.calls if c[0] == "update_note_fields")
        assert call[1] == 8801
        assert call[2]["Note"] == "Koliko časa imaš?"
        assert db.get_dirty_fields(guid) == ""

    def test_dirty_text_writes_note_l2_field_and_clears(self):
        """A text-only dirty flag (set via update_collocation_fields) writes the
        edited headword into the note's own L2/sort field, clears dirty_fields,
        and stamps usn=-1 + a bumped mod (per .claude/rules/anki-sync.md)."""
        db = _make_tt_db()
        guid, note_id, *_ = _add_banka_with_anki_ids(db)
        coll_id = db.get_collocation_id_by_guid(guid)
        db.update_collocation_fields(coll_id, text="banka2", translation="bank")
        new_guid = db.get_collocation_by_id(coll_id)[1].guid
        assert db.get_dirty_fields(new_guid) == "text"

        anki_conn = _make_anki_full_db()
        _seed_vocab_notetype(anki_conn)
        _seed_note_and_cards(anki_conn, note_id=note_id)
        anki_conn.execute("UPDATE col SET usn = 7")
        anki_conn.commit()
        writer = OfflineWriter(anki_conn)
        AnkiSync(_anki_col_crt=col_crt_of(anki_conn), db=db, _reader=FakeReader(), _writer=writer).sync_push()

        row = anki_conn.execute("SELECT flds, usn, mod FROM notes WHERE id = ?", (note_id,)).fetchone()
        parts = row["flds"].split("\x1f")
        assert parts[0] == "banka2"  # L2/sort field (ord 0) now holds the edited headword
        assert parts[1] == "bank"
        assert row["usn"] == -1
        assert row["mod"] > 100  # bumped past the seed value
        col = anki_conn.execute("SELECT usn FROM col").fetchone()
        assert col["usn"] == 7  # Layer 61: col.usn anchor preserved
        assert db.get_dirty_fields(new_guid) == ""

    def test_dirty_text_on_cloze_is_discarded_not_pushed(self):
        """A text-dirty flag on a cloze unit must not try to write a nonexistent
        L2 field (its front is the clozed sentence, already handled by the
        source_sentence → Text branch). The not-applicable guard drops the stray
        flag so dirty_fields clears cleanly and Text/Back Extra stay untouched."""
        db = _make_tt_db()
        unit = SyntacticUnit(
            text="vsak",
            translation="every",
            word_count=1,
            difficulty=1,
            source="llm",
            lemma="vsak",
            card_type="cloze",
            source_sentence="{{c1::Odprto}} je vsak dan",
        )
        db.add_collocation(unit, language_code="sl")
        item = db.get_collocation_by_lemma("vsak")
        guid = item.guid
        note_id = 7777
        db.set_anki_ids(guid, note_id, {Direction.PRODUCTION: 70001})
        db.set_dirty_fields(guid, "text")

        anki_conn = _make_anki_full_db()
        anki_conn.execute(
            "CREATE TABLE notetypes (id INTEGER PRIMARY KEY, name TEXT, mtime_secs INTEGER, usn INTEGER, config BLOB)"
        )
        anki_conn.execute(
            "CREATE TABLE fields (ntid INTEGER, ord INTEGER, name TEXT, config BLOB, PRIMARY KEY (ntid, ord))"
        )
        anki_conn.execute("INSERT INTO notetypes VALUES (100, 'Cloze', 0, 0, x'')")
        anki_conn.execute("INSERT INTO fields VALUES (100, 0, 'Text', x''), (100, 1, 'Back Extra', x'')")
        anki_conn.commit()
        _seed_note_and_cards(
            anki_conn,
            note_id=note_id,
            mid=100,
            flds=("{{c1::Odprto}} je vsak dan", "<i>every</i>"),
        )

        writer = OfflineWriter(anki_conn)
        AnkiSync(_anki_col_crt=col_crt_of(anki_conn), db=db, _reader=FakeReader(), _writer=writer).sync_push()

        parts = anki_conn.execute("SELECT flds FROM notes WHERE id = ?", (note_id,)).fetchone()["flds"].split("\x1f")
        assert parts == ["{{c1::Odprto}} je vsak dan", "<i>every</i>"]  # Text / Back Extra untouched
        assert db.get_dirty_fields(guid) == ""

    def test_dirty_text_plus_translation_writes_both_fields_in_one_call(self):
        """text+translation dirty in one sync_push produces a single
        update_note_fields call carrying both the L2 field and the English field."""
        db = _make_tt_db()
        guid, *_ = _add_banka_with_anki_ids(db)
        db.set_dirty_fields(guid, "text,translation")

        writer = FakeWriter()
        AnkiSync(_anki_col_crt=local_col_crt(), db=db, _reader=FakeReader(), _writer=writer).sync_push()

        calls = [c for c in writer.calls if c[0] == "update_note_fields"]
        assert len(calls) == 1
        fields = calls[0][2]
        assert fields["Slovene"] == "banka"
        assert fields["English"] == "bank"
        assert db.get_dirty_fields(guid) == ""

    def test_dirty_source_sentence_pushes_cloze_text_field(self):
        """A cloze card with dirty source_sentence pushes its Text (front) field.

        The trigger is unchanged; the ROUTING moved (tunatale-keb0). "Text" is
        field 0 of a Cloze note, so it is also ``sfld`` and the source of
        ``csum`` and the text-derived ``guid`` — none of which
        ``update_note_fields`` writes. ``update_cloze_text`` moves all four
        together; see ``TestUpdateClozeText`` for what each one costs when it
        goes stale.
        """
        db = _make_tt_db()
        unit = SyntacticUnit(
            text="koliko",
            translation="how much",
            word_count=1,
            difficulty=1,
            source="user",
            lemma="koliko",
            card_type="cloze",
            source_sentence="{{c1::Koliko}} časa imaš?",
        )
        db.add_collocation(unit, language_code="sl")
        item = db.get_collocation_by_lemma("koliko")
        guid = item.guid
        db.set_anki_ids(guid, 8802, {Direction.PRODUCTION: 88021})
        db.set_dirty_fields(guid, "source_sentence")

        writer = FakeWriter()
        AnkiSync(_anki_col_crt=local_col_crt(), db=db, _reader=FakeReader(), _writer=writer).sync_push()

        call = next(c for c in writer.calls if c[0] == "update_cloze_text")
        assert call[1] == 8802
        assert call[2] == "{{c1::Koliko}} časa imaš?"
        assert db.get_dirty_fields(guid) == ""

    def test_dirty_cloze_sentence_translation_writes_back_extra(self):
        """Cloze card with dirty sentence_translation rebuilds Back Extra and pushes."""
        db = _make_tt_db()
        unit = SyntacticUnit(
            text="vsak",
            translation="every",
            word_count=1,
            difficulty=1,
            source="llm",
            lemma="vsak",
            card_type="cloze",
            source_sentence="Odprto je vsak dan",
            source_sentence_translation="It is open every day",
        )
        db.add_collocation(unit, language_code="sl")
        item = db.get_collocation_by_lemma("vsak")
        guid = item.guid
        # Cloze notes have only one card (PRODUCTION).
        db.set_anki_ids(guid, 7777, {Direction.PRODUCTION: 70001})
        db.set_dirty_fields(guid, "sentence_translation")

        writer = FakeWriter()
        AnkiSync(_anki_col_crt=local_col_crt(), db=db, _reader=FakeReader(), _writer=writer).sync_push()

        assert "update_note_fields" in writer.action_names()
        call = next(c for c in writer.calls if c[0] == "update_note_fields")
        assert call[1] == 7777
        assert "Back Extra" in call[2]
        be = call[2]["Back Extra"]
        assert "<i>every</i>" in be
        assert '<span class="st">It is open every day</span>' in be
        # Dirty fields cleared
        assert db.get_dirty_fields(guid) == ""

    def test_dirty_cloze_translation_writes_back_extra_not_english_field(self):
        """Cloze with dirty translation writes Back Extra (cloze has no English field)."""
        db = _make_tt_db()
        unit = SyntacticUnit(
            text="vsak",
            translation="every",
            word_count=1,
            difficulty=1,
            source="llm",
            lemma="vsak",
            card_type="cloze",
            source_sentence="Odprto je vsak dan",
            source_sentence_translation="",
        )
        db.add_collocation(unit, language_code="sl")
        item = db.get_collocation_by_lemma("vsak")
        guid = item.guid
        db.set_anki_ids(guid, 7777, {Direction.PRODUCTION: 70001})
        db.set_dirty_fields(guid, "translation")

        writer = FakeWriter()
        AnkiSync(_anki_col_crt=local_col_crt(), db=db, _reader=FakeReader(), _writer=writer).sync_push()

        assert "update_note_fields" in writer.action_names()
        call = next(c for c in writer.calls if c[0] == "update_note_fields")
        assert "Back Extra" in call[2]
        assert "English" not in call[2]
        assert "<i>every</i>" in call[2]["Back Extra"]

    def test_cloze_dirty_fields_not_matching_skips_back_extra(self):
        """Cloze with dirty field outside {translation, sentence_translation, note} → no update_note_fields."""
        db = _make_tt_db()
        unit = SyntacticUnit(
            text="vsak",
            translation="every",
            word_count=1,
            difficulty=1,
            source="llm",
            lemma="vsak",
            card_type="cloze",
            source_sentence="Odprto je vsak dan",
        )
        db.add_collocation(unit, language_code="sl")
        item = db.get_collocation_by_lemma("vsak")
        guid = item.guid
        db.set_anki_ids(guid, 7777, {Direction.PRODUCTION: 70001})
        # Mark a field NOT in the cloze back-extra set
        db.set_dirty_fields(guid, "direction")
        writer = FakeWriter()
        AnkiSync(_anki_col_crt=local_col_crt(), db=db, _reader=FakeReader(), _writer=writer).sync_push()
        assert "update_note_fields" not in writer.action_names()
        # Dirty fields preserved since nothing was pushed
        assert db.get_dirty_fields(guid) == "direction"

    def test_sync_push_writes_sound_tag_for_cloze_with_audio_and_copies_media(self, tmp_path):
        """Audio-dirty cloze: writes [sound:...] in Back Extra, copies MP3, clears dirty."""
        db = _make_tt_db()
        unit = SyntacticUnit(
            text="še",
            translation="yet",
            word_count=1,
            difficulty=1,
            source="llm",
            lemma="še",
            card_type="cloze",
            source_sentence="Ja, še nisem videl.",
        )
        db.add_collocation(unit, language_code="sl")
        coll_id, item = db.get_collocation_by_lemma_with_id("še")
        guid = item.guid
        db.set_anki_ids(guid, 813, {Direction.PRODUCTION: 70001})
        # Seed a sentence-audio media row + the actual file
        (tmp_path / "tts_sentence_abc.mp3").write_bytes(b"fake-mp3")
        db.add_media(
            collocation_id=coll_id,
            kind="audio_tts_sentence",
            filename="tts_sentence_abc.mp3",
            path=str(tmp_path / "tts_sentence_abc.mp3"),
            anki_filename="",
            sha256="abc",
            size_bytes=8,
        )
        db.set_dirty_fields(guid, "audio")

        writer = FakeWriter()
        AnkiSync(_anki_col_crt=local_col_crt(), db=db, _reader=FakeReader(), _writer=writer).sync_push()

        assert "update_note_fields" in writer.action_names()
        call = next(c for c in writer.calls if c[0] == "update_note_fields")
        assert "[sound:tts_sentence_abc.mp3]" in call[2]["Back Extra"]
        assert db.get_dirty_fields(guid) == ""

    def test_sync_push_skips_audio_copy_when_file_missing(self, tmp_path):
        """Audio-dirty cloze: media row exists but MP3 absent — tag still written, no store_media_file."""
        db = _make_tt_db()
        unit = SyntacticUnit(
            text="še",
            translation="yet",
            word_count=1,
            difficulty=1,
            source="llm",
            lemma="še",
            card_type="cloze",
            source_sentence="Ja, še nisem videl.",
        )
        db.add_collocation(unit, language_code="sl")
        coll_id, item = db.get_collocation_by_lemma_with_id("še")
        guid = item.guid
        db.set_anki_ids(guid, 813, {Direction.PRODUCTION: 70001})
        # Media row exists but NO file on disk
        db.add_media(
            collocation_id=coll_id,
            kind="audio_tts_sentence",
            filename="tts_sentence_nonexistent.mp3",
            path="/nonexistent/tts_sentence_nonexistent.mp3",
            anki_filename="",
            sha256="abc",
            size_bytes=8,
        )
        db.set_dirty_fields(guid, "audio")

        writer = FakeWriter()
        AnkiSync(_anki_col_crt=local_col_crt(), db=db, _reader=FakeReader(), _writer=writer).sync_push()

        assert "update_note_fields" in writer.action_names()
        call = next(c for c in writer.calls if c[0] == "update_note_fields")
        assert "[sound:tts_sentence_nonexistent.mp3]" in call[2]["Back Extra"]
        assert "store_media_file" not in writer.action_names()
        assert db.get_dirty_fields(guid) == ""

    def test_sync_push_audio_dirty_plus_other_fields_rebuilds_once(self, tmp_path):
        """Cloze with audio+translation dirty: single back_extra rebuild includes both."""
        db = _make_tt_db()
        unit = SyntacticUnit(
            text="še",
            translation="yet",
            word_count=1,
            difficulty=1,
            source="llm",
            lemma="še",
            card_type="cloze",
            source_sentence="Ja, še nisem videl.",
            source_sentence_translation="Yes, I haven't seen yet.",
        )
        db.add_collocation(unit, language_code="sl")
        coll_id, item = db.get_collocation_by_lemma_with_id("še")
        guid = item.guid
        db.set_anki_ids(guid, 813, {Direction.PRODUCTION: 70001})
        db.add_media(
            collocation_id=coll_id,
            kind="audio_tts_sentence",
            filename="tts_sentence_abc.mp3",
            path=str(tmp_path / "tts_sentence_abc.mp3"),
            anki_filename="",
            sha256="abc",
            size_bytes=8,
        )
        (tmp_path / "tts_sentence_abc.mp3").write_bytes(b"fake-mp3")
        db.set_dirty_fields(guid, "audio,translation")

        writer = FakeWriter()
        AnkiSync(_anki_col_crt=local_col_crt(), db=db, _reader=FakeReader(), _writer=writer).sync_push()

        call = next(c for c in writer.calls if c[0] == "update_note_fields")
        be = call[2]["Back Extra"]
        assert "<i>yet</i>" in be
        assert "[sound:tts_sentence_abc.mp3]" in be
        assert db.get_dirty_fields(guid) == ""

    def test_sync_push_audio_only_dry_run_does_not_copy_media(self, tmp_path):
        """Dry-run sync_push with audio dirty: no store_media_file call."""
        db = _make_tt_db()
        unit = SyntacticUnit(
            text="še",
            translation="yet",
            word_count=1,
            difficulty=1,
            source="llm",
            lemma="še",
            card_type="cloze",
            source_sentence="Ja, še nisem videl.",
        )
        db.add_collocation(unit, language_code="sl")
        coll_id, item = db.get_collocation_by_lemma_with_id("še")
        guid = item.guid
        db.set_anki_ids(guid, 813, {Direction.PRODUCTION: 70001})
        db.add_media(
            collocation_id=coll_id,
            kind="audio_tts_sentence",
            filename="tts_sentence_abc.mp3",
            path=str(tmp_path / "tts_sentence_abc.mp3"),
            anki_filename="",
            sha256="abc",
            size_bytes=8,
        )
        (tmp_path / "tts_sentence_abc.mp3").write_bytes(b"fake-mp3")
        db.set_dirty_fields(guid, "audio")

        writer = FakeWriter()
        AnkiSync(_anki_col_crt=local_col_crt(), db=db, _reader=FakeReader(), _writer=writer).sync_push(dry_run=True)

        assert "update_note_fields" not in writer.action_names()
        assert "store_media_file" not in writer.action_names()
        assert db.get_dirty_fields(guid) == "audio"

    def test_dirty_direction_calls_set_due_date(self):
        db = _make_tt_db()
        guid, _, rec_cid, _ = _add_banka_with_anki_ids(db)
        from app.srs.anki_mirror.rollover import anki_today

        due = anki_today() + timedelta(days=7)
        _mark_direction_dirty(db, guid, due_date=due)

        writer = FakeWriter()
        AnkiSync(_anki_col_crt=local_col_crt(), db=db, _reader=FakeReader(), _writer=writer).sync_push()

        assert "set_due_date" in writer.action_names()
        call = next(c for c in writer.calls if c[0] == "set_due_date")
        assert rec_cid in call[1]
        assert call[2] == "7"

    def test_dirty_direction_suspended_calls_suspend(self):
        db = _make_tt_db()
        guid, _, rec_cid, _ = _add_banka_with_anki_ids(db)
        _mark_direction_dirty(db, guid, state=SRSState.SUSPENDED, reps=0)

        writer = FakeWriter()
        AnkiSync(_anki_col_crt=local_col_crt(), db=db, _reader=FakeReader(), _writer=writer).sync_push()

        assert "suspend" in writer.action_names()
        call = next(c for c in writer.calls if c[0] == "suspend")
        assert rec_cid in call[1]

    def test_dirty_direction_not_suspended_calls_unsuspend(self):
        db = _make_tt_db()
        guid, _, rec_cid, _ = _add_banka_with_anki_ids(db)
        _mark_direction_dirty(db, guid, state=SRSState.REVIEW, reps=3)

        writer = FakeWriter()
        AnkiSync(_anki_col_crt=local_col_crt(), db=db, _reader=FakeReader(), _writer=writer).sync_push()

        assert "unsuspend" in writer.action_names()
        call = next(c for c in writer.calls if c[0] == "unsuspend")
        assert rec_cid in call[1]

    def test_suspend_one_direction_only_suspends_that_card(self):
        """Only the RECOGNITION card is suspended; PRODUCTION is untouched."""
        db = _make_tt_db()
        guid, _, rec_cid, prod_cid = _add_banka_with_anki_ids(db)
        # Only recognition is dirty+suspended
        _mark_direction_dirty(db, guid, Direction.RECOGNITION, state=SRSState.SUSPENDED, reps=0, anki_card_id=rec_cid)

        writer = FakeWriter()
        AnkiSync(_anki_col_crt=local_col_crt(), db=db, _reader=FakeReader(), _writer=writer).sync_push()

        suspended_ids = [id_ for c in writer.calls if c[0] == "suspend" for id_ in c[1]]
        unsuspended_ids = [id_ for c in writer.calls if c[0] == "unsuspend" for id_ in c[1]]
        assert rec_cid in suspended_ids
        assert prod_cid not in suspended_ids
        assert prod_cid not in unsuspended_ids

    def test_set_specific_value_not_called_without_force_fsrs(self):
        """setSpecificValueOfCard must not be called during a normal push."""
        db = _make_tt_db()
        guid, *_ = _add_banka_with_anki_ids(db)
        _mark_direction_dirty(db, guid)

        writer = FakeWriter()
        AnkiSync(_anki_col_crt=local_col_crt(), db=db, _reader=FakeReader(), _writer=writer).sync_push()

        assert "set_specific_value_of_card" not in writer.action_names()

    def test_dirty_direction_with_reps_inserts_revlog(self):
        """Pushing a reviewed dirty direction inserts revlog directly."""
        db = _make_tt_db()
        guid, _, rec_cid, _ = _add_banka_with_anki_ids(db)
        _mark_direction_dirty(db, guid, reps=3, stability=10.5)

        anki_conn = _make_anki_full_db()
        _seed_note_and_cards(anki_conn, rec_cid=rec_cid)
        writer = OfflineWriter(anki_conn)
        AnkiSync(_anki_col_crt=col_crt_of(anki_conn), db=db, _reader=FakeReader(), _writer=writer).sync_push()

        rows = anki_conn.execute("SELECT * FROM revlog").fetchall()
        assert len(rows) == 1
        assert rows[0]["cid"] == rec_cid
        assert rows[0]["ivl"] == max(1, round(10.5))

    def test_dirty_direction_with_reps_inserts_revlog_offline(self):
        """Offline: pushing a reviewed dirty direction inserts directly into Anki revlog."""
        db = _make_tt_db()
        guid, _, rec_cid, _ = _add_banka_with_anki_ids(db)
        _mark_direction_dirty(db, guid, reps=3, stability=10.5)

        anki_conn = _make_anki_full_db()
        _seed_note_and_cards(anki_conn, rec_cid=rec_cid)
        writer = OfflineWriter(anki_conn)
        AnkiSync(_anki_col_crt=col_crt_of(anki_conn), db=db, _reader=FakeReader(), _writer=writer).sync_push()

        row = anki_conn.execute("SELECT * FROM revlog").fetchone()
        assert row is not None
        assert row["cid"] == rec_cid
        assert row["ivl"] == max(1, round(10.5))

    def test_zero_reps_does_not_emit_revlog(self):
        """A direction with reps=0 (never reviewed) does not emit a revlog entry."""
        db = _make_tt_db()
        guid, *_ = _add_banka_with_anki_ids(db)
        _mark_direction_dirty(db, guid, reps=0, state=SRSState.SUSPENDED)

        writer = FakeWriter()
        AnkiSync(_anki_col_crt=local_col_crt(), db=db, _reader=FakeReader(), _writer=writer).sync_push()

        assert "write_revlog" not in writer.action_names()

    def test_sync_push_increments_anki_reps(self):
        """Pushing a dirty direction increments cards.reps in Anki DB."""
        db = _make_tt_db()
        guid, _, rec_cid, _ = _add_banka_with_anki_ids(db)
        _mark_direction_dirty(db, guid, reps=3, stability=10.5)

        anki_conn = _make_anki_full_db()
        _seed_note_and_cards(anki_conn, rec_cid=rec_cid)
        card_before = anki_conn.execute("SELECT reps FROM cards WHERE id=?", (rec_cid,)).fetchone()
        assert card_before["reps"] == 0

        writer = OfflineWriter(anki_conn)
        AnkiSync(_anki_col_crt=col_crt_of(anki_conn), db=db, _reader=FakeReader(), _writer=writer).sync_push()

        card_after = anki_conn.execute("SELECT reps, lapses FROM cards WHERE id=?", (rec_cid,)).fetchone()
        # reps jumps to ds.reps=3 via MAX(reps+1, ds_reps) — heals pre-existing drift
        assert card_after["reps"] == 3, "Anki cards.reps must be corrected to match TT's ds.reps"
        assert card_after["lapses"] == 0, "non-lapse must not increment lapses"

    def test_sync_push_increments_lapses_on_review_lapse(self):
        """Pushing a REVIEW→RELEARNING lapse increments cards.lapses in Anki DB."""
        from datetime import datetime as dt

        db = _make_tt_db()
        guid, _, rec_cid, _ = _add_banka_with_anki_ids(db)
        ds = DirectionState(
            direction=Direction.RECOGNITION,
            stability=0.5,
            difficulty=5.5,
            reps=4,
            lapses=1,
            state=SRSState.RELEARNING,
            dirty_fsrs=True,
            anki_card_id=rec_cid,
            last_rating=1,
            left=1001,
            due_at=dt.now(UTC) + timedelta(minutes=10),
            prior_state=SRSState.REVIEW,
            prior_left=None,
            prior_stability=10.0,
        )
        db.update_direction(guid, Direction.RECOGNITION, ds)

        anki_conn = _make_anki_full_db()
        _seed_note_and_cards(anki_conn, rec_cid=rec_cid)
        # Set Anki card to queued relearning (queue=1, type=3, left=1001) so the
        # anki_ahead guard doesn't block — it only fires when queue=2 (graduated)
        # or when Anki has fewer remaining steps than TT. Matching left=1001 keeps
        # the guard from blocking via the step-ahead check too.
        anki_conn.execute(
            "UPDATE cards SET queue = 1, type = 3, left = 1001 WHERE id = ?",
            (rec_cid,),
        )
        anki_conn.commit()
        writer = OfflineWriter(anki_conn)
        AnkiSync(_anki_col_crt=col_crt_of(anki_conn), db=db, _reader=FakeReader(), _writer=writer).sync_push()

        card = anki_conn.execute("SELECT reps, lapses FROM cards WHERE id=?", (rec_cid,)).fetchone()
        # reps jumps to ds.reps=4 and lapses to ds.lapses=1 via MAX(...) — heals pre-existing drift
        assert card["reps"] == 4, "reps must be corrected to TT's ds.reps"
        assert card["lapses"] == 1, "lapses must be corrected to TT's ds.lapses"

    def test_sync_push_heals_pre_existing_reps_drift(self):
        """Pre-existing drift in cards.reps is healed via MAX(reps+1, ds.reps)."""
        db = _make_tt_db()
        guid, _, rec_cid, _ = _add_banka_with_anki_ids(db)
        _mark_direction_dirty(db, guid, reps=5, stability=10.5)

        anki_conn = _make_anki_full_db()
        _seed_note_and_cards(anki_conn, rec_cid=rec_cid)
        # Simulate pre-existing drift: Anki has reps=2 but TT has already pushed 3
        # earlier grades without incrementing (pre-fix behavior).
        anki_conn.execute("UPDATE cards SET reps = 2, lapses = 1 WHERE id = ?", (rec_cid,))
        anki_conn.commit()

        writer = OfflineWriter(anki_conn)
        AnkiSync(_anki_col_crt=col_crt_of(anki_conn), db=db, _reader=FakeReader(), _writer=writer).sync_push()

        card = anki_conn.execute("SELECT reps, lapses FROM cards WHERE id=?", (rec_cid,)).fetchone()
        assert card["reps"] == 5, f"reps should jump from 2 to ds.reps=5 via MAX, got {card['reps']}"
        assert card["lapses"] == 1, "lapses should preserve existing drift value via MAX"

    def test_idempotent_after_push(self):
        """Running sync_push twice: second run finds nothing dirty."""
        db = _make_tt_db()
        guid, *_ = _add_banka_with_anki_ids(db)
        db.set_dirty_fields(guid, "translation")
        _mark_direction_dirty(db, guid)

        AnkiSync(_anki_col_crt=local_col_crt(), db=db, _reader=FakeReader(), _writer=FakeWriter()).sync_push()

        writer2 = FakeWriter()
        report2 = AnkiSync(_anki_col_crt=local_col_crt(), db=db, _reader=FakeReader(), _writer=writer2).sync_push()
        assert report2.notes_pushed == 0
        assert report2.directions_pushed == 0
        assert writer2.calls == []

    def test_note_without_anki_id_is_skipped(self):
        """Collocation with dirty_fields but no anki_note_id → no updateNoteFields."""
        db = _make_tt_db()
        unit = SyntacticUnit(text="banka", translation="bank", word_count=1, difficulty=1, source="corpus")
        db.add_collocation(unit)
        guid = db.get_collocation("banka").guid
        db.set_dirty_fields(guid, "translation")
        # No set_anki_ids call → anki_note_id remains None

        writer = FakeWriter()
        AnkiSync(_anki_col_crt=local_col_crt(), db=db, _reader=FakeReader(), _writer=writer).sync_push()

        assert "update_note_fields" not in writer.action_names()

    def test_direction_without_card_id_is_skipped(self):
        """Direction with dirty_fsrs but no anki_card_id → nothing pushed."""
        db = _make_tt_db()
        unit = SyntacticUnit(text="banka", translation="bank", word_count=1, difficulty=1, source="corpus")
        db.add_collocation(unit)
        guid = db.get_collocation("banka").guid
        # Mark dirty without setting anki_card_id
        ds = DirectionState(
            direction=Direction.RECOGNITION,
            due_at=datetime.combine(date.today() + timedelta(days=5), time(4, 0), tzinfo=UTC),
            stability=5.0,
            difficulty=4.8,
            reps=3,
            lapses=0,
            state=SRSState.REVIEW,
            dirty_fsrs=True,
            anki_card_id=None,  # no card ID
        )
        db.update_direction(guid, Direction.RECOGNITION, ds)

        writer = FakeWriter()
        report = AnkiSync(_anki_col_crt=local_col_crt(), db=db, _reader=FakeReader(), _writer=writer).sync_push()

        assert report.directions_pushed == 0
        assert writer.calls == []

    def test_unknown_dirty_field_is_skipped(self):
        """dirty_fields='direction' (unrecognised) produces no note update."""
        db = _make_tt_db()
        guid, *_ = _add_banka_with_anki_ids(db)
        db.set_dirty_fields(guid, "direction")

        writer = FakeWriter()
        report = AnkiSync(_anki_col_crt=local_col_crt(), db=db, _reader=FakeReader(), _writer=writer).sync_push()

        assert report.notes_pushed == 0
        assert "update_note_fields" not in writer.action_names()

    def test_dry_run_does_not_write(self):
        """dry_run=True: counts reported but no writes to DB or writer."""
        db = _make_tt_db()
        guid, *_ = _add_banka_with_anki_ids(db)
        db.set_dirty_fields(guid, "translation")
        _mark_direction_dirty(db, guid)

        writer = FakeWriter()
        report = AnkiSync(_anki_col_crt=local_col_crt(), db=db, _reader=FakeReader(), _writer=writer).sync_push(
            dry_run=True
        )

        assert report.notes_pushed == 1
        assert report.directions_pushed == 1
        assert writer.calls == []
        # DB still dirty
        assert db.get_dirty_fields(guid) == "translation"
        dirty = db.list_dirty()
        assert len(dirty) == 1


# ── TestSyncPushGuardsAgainstAnkiAhead (Fix 3) ────────────────────────────────


class TestSyncPushGuardsAgainstAnkiAhead:
    """Fix 3: push must not overwrite Anki when Anki has more progress than TT.

    Background: between syncs, the user may grade the same card more times in
    Anki than in TT (or vice versa). On the next sync, push would unconditionally
    write TT's `left`/state to Anki, erasing whatever step-progress or graduation
    Anki had recorded. push now consults `writer.get_current_card_state` first
    and skips the write when Anki is ahead. The matching divergence is resolved
    by sync_pull (Fix 2), which takes Anki's state.
    """

    def test_push_skips_learning_write_when_anki_graduated(self):
        from datetime import datetime as _dt

        db = _make_tt_db()
        guid, _, rec_cid, _ = _add_banka_with_anki_ids(db)
        ds = DirectionState(
            direction=Direction.RECOGNITION,
            state=SRSState.LEARNING,
            left=1001,
            due_at=_dt.now(UTC) + timedelta(minutes=10),
            reps=3,
            anki_card_id=rec_cid,
            dirty_fsrs=True,
            last_rating=3,
        )
        db.update_direction(guid, Direction.RECOGNITION, ds)

        writer = FakeWriter()
        # Anki has the card in REVIEW (graduated) while TT was offline.
        writer.current_states[rec_cid] = {"queue": 2, "type": 2, "left": 0}
        AnkiSync(_anki_col_crt=local_col_crt(), db=db, _reader=FakeReader(), _writer=writer).sync_push()

        assert not any(c[0] == "set_learning_state" for c in writer.calls)
        # The local grade is discarded; no revlog so we don't double-count.
        assert not any(c[0] == "write_revlog" for c in writer.calls)

    def test_push_skips_learning_write_when_anki_further_along(self):
        from datetime import datetime as _dt

        db = _make_tt_db()
        guid, _, rec_cid, _ = _add_banka_with_anki_ids(db)
        ds = DirectionState(
            direction=Direction.RECOGNITION,
            state=SRSState.LEARNING,
            left=1002,  # TT: total_remaining=2 (first of 2 steps)
            due_at=_dt.now(UTC) + timedelta(minutes=1),
            reps=3,
            anki_card_id=rec_cid,
            dirty_fsrs=True,
            last_rating=3,
        )
        db.update_direction(guid, Direction.RECOGNITION, ds)

        writer = FakeWriter()
        writer.current_states[rec_cid] = {"queue": 1, "type": 1, "left": 1001}  # Anki: tr=1
        AnkiSync(_anki_col_crt=local_col_crt(), db=db, _reader=FakeReader(), _writer=writer).sync_push()

        assert not any(c[0] == "set_learning_state" for c in writer.calls)

    def test_push_proceeds_when_anki_state_matches_tt(self):
        """Anki on the same step → push writes normally (TT's update is benign
        even if a no-op)."""
        from datetime import datetime as _dt

        db = _make_tt_db()
        guid, _, rec_cid, _ = _add_banka_with_anki_ids(db)
        ds = DirectionState(
            direction=Direction.RECOGNITION,
            state=SRSState.LEARNING,
            left=1001,
            due_at=_dt.now(UTC) + timedelta(minutes=10),
            reps=3,
            anki_card_id=rec_cid,
            dirty_fsrs=True,
            last_rating=3,
        )
        db.update_direction(guid, Direction.RECOGNITION, ds)

        writer = FakeWriter()
        writer.current_states[rec_cid] = {"queue": 1, "type": 1, "left": 1001}
        AnkiSync(_anki_col_crt=local_col_crt(), db=db, _reader=FakeReader(), _writer=writer).sync_push()

        assert any(c[0] == "set_learning_state" for c in writer.calls)

    def test_push_proceeds_when_anki_is_behind_tt(self):
        """When Anki has more total_remaining (is BEHIND TT), TT wins as before
        — push proceeds normally."""
        from datetime import datetime as _dt

        db = _make_tt_db()
        guid, _, rec_cid, _ = _add_banka_with_anki_ids(db)
        ds = DirectionState(
            direction=Direction.RECOGNITION,
            state=SRSState.LEARNING,
            left=1001,
            due_at=_dt.now(UTC) + timedelta(minutes=10),
            reps=3,
            anki_card_id=rec_cid,
            dirty_fsrs=True,
            last_rating=3,
        )
        db.update_direction(guid, Direction.RECOGNITION, ds)

        writer = FakeWriter()
        writer.current_states[rec_cid] = {"queue": 1, "type": 1, "left": 1002}  # Anki behind
        AnkiSync(_anki_col_crt=local_col_crt(), db=db, _reader=FakeReader(), _writer=writer).sync_push()

        assert any(c[0] == "set_learning_state" for c in writer.calls)

    # ── Layer 109 (tunatale-pvqn): a day-level step is pushed as queue 3 ──────

    def _push_learning(self, *, interval: int, due_at):
        from app.models.srs_item import RevlogRow

        db = _make_tt_db()
        guid, _, rec_cid, _ = _add_banka_with_anki_ids(db)
        answered = due_at - timedelta(hours=10)
        db.update_direction(
            guid,
            Direction.RECOGNITION,
            DirectionState(
                direction=Direction.RECOGNITION,
                state=SRSState.LEARNING,
                left=1001,
                due_at=due_at,
                reps=3,
                anki_card_id=rec_cid,
                dirty_fsrs=True,
                last_rating=3,
                last_review=answered,
            ),
        )
        db.append_revlog(
            RevlogRow(
                id=int(answered.timestamp() * 1000),
                collocation_id=db.get_collocation_id_by_guid(guid),
                direction=Direction.RECOGNITION,
                button_chosen=3,
                interval=interval,
                last_interval=-60,
                factor=0,
                taken_millis=1500,
                review_kind=0,
            )
        )
        writer = FakeWriter()
        writer.current_states[rec_cid] = {"queue": 1, "type": 1, "left": 1002}  # Anki behind
        AnkiSync(db=db, _reader=FakeReader(), _writer=writer, _anki_col_crt=1388836800).sync_push()
        return [c for c in writer.calls if c[0] == "set_learning_state"]

    def test_day_level_step_pushes_queue_3_with_its_col_day(self):
        """A step Anki turned into days is DayLearn: queue 3, ``due`` a col-day, not a timestamp."""
        from app.srs.anki_mirror.protobuf_wire import review_due_at_for_col_day

        due_at = review_due_at_for_col_day(1388836800, 4700)
        [call] = self._push_learning(interval=1, due_at=due_at)
        assert (call[3], call[5]) == (4700, 3)

    def test_intraday_step_still_pushes_queue_1_with_a_timestamp(self):
        from datetime import datetime as _dt

        due_at = _dt.now(UTC).replace(microsecond=0) + timedelta(minutes=10)
        [call] = self._push_learning(interval=-600, due_at=due_at)
        assert (call[3], call[5]) == (int(due_at.timestamp()), 1)

    # ── Recency guard (Layer 69): a NEWER TT grade must not defer to Anki ──────

    def test_push_relearning_when_tt_graded_after_anki(self):
        """Regression (the 'Imam dovolj časa' loss): a TT lapse (review→relearning)
        graded MORE RECENTLY than Anki's last change must push — not be discarded in
        favour of Anki's stale graduated (queue=2) state."""
        from datetime import datetime as _dt

        db = _make_tt_db()
        guid, _, rec_cid, _ = _add_banka_with_anki_ids(db)
        tt_grade = _dt.now(UTC)
        ds = DirectionState(
            direction=Direction.RECOGNITION,
            state=SRSState.RELEARNING,
            left=1001,
            due_at=tt_grade + timedelta(minutes=10),
            reps=12,
            anki_card_id=rec_cid,
            dirty_fsrs=True,
            last_rating=1,
            last_review=tt_grade,
            prior_state=SRSState.REVIEW,
        )
        db.update_direction(guid, Direction.RECOGNITION, ds)

        writer = FakeWriter()
        # Anki shows it graduated, but Anki's last change predates TT's grade.
        writer.current_states[rec_cid] = {
            "queue": 2,
            "type": 2,
            "left": 0,
            "mod": int(tt_grade.timestamp()) - 3600,
        }
        AnkiSync(_anki_col_crt=local_col_crt(), db=db, _reader=FakeReader(), _writer=writer).sync_push()

        assert any(c[0] == "set_learning_state" for c in writer.calls)
        assert any(c[0] == "write_revlog" for c in writer.calls)

    def test_push_defers_when_anki_graduated_and_newer_than_tt(self):
        """The legitimate Fix-3 case, now recency-aware: Anki graduated AND changed
        AFTER TT's grade (a genuinely stale TT view) → still defer."""
        from datetime import datetime as _dt

        db = _make_tt_db()
        guid, _, rec_cid, _ = _add_banka_with_anki_ids(db)
        tt_grade = _dt.now(UTC) - timedelta(hours=2)
        ds = DirectionState(
            direction=Direction.RECOGNITION,
            state=SRSState.LEARNING,
            left=1001,
            due_at=tt_grade + timedelta(minutes=10),
            reps=3,
            anki_card_id=rec_cid,
            dirty_fsrs=True,
            last_rating=3,
            last_review=tt_grade,
        )
        db.update_direction(guid, Direction.RECOGNITION, ds)

        writer = FakeWriter()
        writer.current_states[rec_cid] = {
            "queue": 2,
            "type": 2,
            "left": 0,
            "mod": int(_dt.now(UTC).timestamp()),  # Anki changed after TT's grade
        }
        writer.anki_answers[rec_cid] = [int(_dt.now(UTC).timestamp() * 1000)]  # by answering it (Layer 100)
        AnkiSync(_anki_col_crt=local_col_crt(), db=db, _reader=FakeReader(), _writer=writer).sync_push()

        assert not any(c[0] == "set_learning_state" for c in writer.calls)
        assert not any(c[0] == "write_revlog" for c in writer.calls)

    def test_push_relearning_when_anki_changed_after_tt_without_an_answer(self):
        """Layer 100 (tunatale-t6zu): Anki's mod moved past TT's lapse, but by a write that is not an answer (a
        flag, a deck move, an Optimize). Anki's graduated queue is the stale one, so the lapse pushes."""
        from datetime import datetime as _dt

        db = _make_tt_db()
        guid, _, rec_cid, _ = _add_banka_with_anki_ids(db)
        tt_grade = _dt.now(UTC) - timedelta(hours=2)
        ds = DirectionState(
            direction=Direction.RECOGNITION,
            state=SRSState.RELEARNING,
            left=1001,
            due_at=tt_grade + timedelta(minutes=10),
            reps=12,
            anki_card_id=rec_cid,
            dirty_fsrs=True,
            last_rating=1,
            last_review=tt_grade,
            prior_state=SRSState.REVIEW,
        )
        db.update_direction(guid, Direction.RECOGNITION, ds)

        writer = FakeWriter()
        writer.current_states[rec_cid] = {"queue": 2, "type": 2, "left": 0, "mod": int(_dt.now(UTC).timestamp())}
        writer.anki_answers[rec_cid] = [int((tt_grade - timedelta(days=3)).timestamp() * 1000)]  # older answers only
        AnkiSync(_anki_col_crt=local_col_crt(), db=db, _reader=FakeReader(), _writer=writer).sync_push()

        assert any(c[0] == "set_learning_state" for c in writer.calls)
        assert any(c[0] == "write_revlog" for c in writer.calls)

    def test_push_defers_when_the_revlog_cannot_be_read(self):
        """Layer 100's answer test needs Anki's revlog. A writer that cannot read it keeps the conservative
        Fix-3 default: Anki's graduation, newer than TT's grade by mod, wins."""
        from datetime import datetime as _dt

        class _NoRevlogWriter(FakeWriter):
            @property
            def revlog_ids_for_card(self):
                raise AttributeError("revlog_ids_for_card")

        db = _make_tt_db()
        guid, _, rec_cid, _ = _add_banka_with_anki_ids(db)
        tt_grade = _dt.now(UTC) - timedelta(hours=2)
        ds = DirectionState(
            direction=Direction.RECOGNITION,
            state=SRSState.RELEARNING,
            left=1001,
            due_at=tt_grade + timedelta(minutes=10),
            reps=12,
            anki_card_id=rec_cid,
            dirty_fsrs=True,
            last_rating=1,
            last_review=tt_grade,
            prior_state=SRSState.REVIEW,
        )
        db.update_direction(guid, Direction.RECOGNITION, ds)

        writer = _NoRevlogWriter()
        writer.current_states[rec_cid] = {"queue": 2, "type": 2, "left": 0, "mod": int(_dt.now(UTC).timestamp())}
        AnkiSync(_anki_col_crt=local_col_crt(), db=db, _reader=FakeReader(), _writer=writer).sync_push()

        assert not any(c[0] == "set_learning_state" for c in writer.calls)

    def test_push_defers_when_anki_graduated_and_mod_unknown(self):
        """With Anki's `mod` unavailable, an answer newer than TT's grade still defers
        (Layer 100: the revlog, not `mod`, says who answered last)."""
        from datetime import datetime as _dt

        db = _make_tt_db()
        guid, _, rec_cid, _ = _add_banka_with_anki_ids(db)
        tt_grade = _dt.now(UTC)
        ds = DirectionState(
            direction=Direction.RECOGNITION,
            state=SRSState.RELEARNING,
            left=1001,
            due_at=tt_grade + timedelta(minutes=10),
            reps=12,
            anki_card_id=rec_cid,
            dirty_fsrs=True,
            last_rating=1,
            last_review=tt_grade,
            prior_state=SRSState.REVIEW,
        )
        db.update_direction(guid, Direction.RECOGNITION, ds)

        writer = FakeWriter()
        writer.current_states[rec_cid] = {"queue": 2, "type": 2, "left": 0}  # no mod
        writer.anki_answers[rec_cid] = [int(tt_grade.timestamp() * 1000) + 5000]  # Anki answered after TT
        AnkiSync(_anki_col_crt=local_col_crt(), db=db, _reader=FakeReader(), _writer=writer).sync_push()

        assert not any(c[0] == "set_learning_state" for c in writer.calls)

    def test_offline_writer_get_current_card_state_returns_queue_type_left(self):
        """OfflineWriter must expose Anki's current queue/type/left for the
        push-side guard. Reading goes through the writer's own connection
        (used during a sync_push transaction)."""
        anki_conn = _make_anki_full_db()
        # Insert a card with a known state.
        anki_conn.execute(
            "INSERT INTO cards (id, nid, did, ord, mod, usn, type, queue, due, ivl, factor, reps, lapses, left, odue, odid, flags, data) "
            "VALUES (90010, 9001, 1, 0, 0, -1, 1, 1, 1, 0, 2500, 3, 0, 1001, 0, 0, 0, '')"
        )
        anki_conn.commit()
        writer = OfflineWriter(anki_conn)
        state = writer.get_current_card_state(90010)
        assert state == {"queue": 1, "type": 1, "left": 1001, "mod": 0, "due": 1, "ivl": 0}

    def test_offline_writer_get_current_card_state_unknown_card_id(self):
        anki_conn = _make_anki_full_db()
        writer = OfflineWriter(anki_conn)
        assert writer.get_current_card_state(99999) is None


# ── TestDrainPendingRevlog ────────────────────────────────────────────────────


class TestSyncPushEase:
    """B5: sync_push must emit the learner's actual rating, not a hardcoded ease=3."""

    def test_sync_push_emits_real_ease_from_last_rating(self):
        """When last_rating=2 (Hard), write_revlog must receive ease=2."""
        db = _make_tt_db()
        guid, _, rec_cid, _ = _add_banka_with_anki_ids(db)
        ds = DirectionState(
            direction=Direction.RECOGNITION,
            due_at=datetime.combine(date.today() + timedelta(days=10), time(4, 0), tzinfo=UTC),
            stability=10.5,
            difficulty=4.8,
            reps=3,
            lapses=0,
            state=SRSState.REVIEW,
            dirty_fsrs=True,
            anki_card_id=rec_cid,
            last_rating=2,
        )
        db.update_direction(guid, Direction.RECOGNITION, ds)

        writer = FakeWriter()
        AnkiSync(_anki_col_crt=local_col_crt(), db=db, _reader=FakeReader(), _writer=writer).sync_push()

        revlog_calls = [c for c in writer.calls if c[0] == "write_revlog"]
        assert len(revlog_calls) == 1
        _, cid, ease, *_ = revlog_calls[0]
        assert ease == 2

    def test_schedule_to_push_chain_emits_real_ease(self):
        """Full B5 chain: schedule() → update_direction → sync_push → ease matches rating."""
        from app.models.srs_item import Rating
        from app.srs.fsrs import schedule as fsrs_schedule

        db = _make_tt_db()
        guid, _, rec_cid, _ = _add_banka_with_anki_ids(db)
        db.set_anki_ids(guid, 9001, {Direction.RECOGNITION: rec_cid, Direction.PRODUCTION: 90011})

        # Get item with reps so schedule produces a review (not a new)
        item = db.get_collocation_by_guid(guid)
        # Seed reps so it's not a new card
        from dataclasses import replace as dc_replace

        old_rec = item.directions[Direction.RECOGNITION]
        seeded = dc_replace(old_rec, reps=3, stability=5.0, state=SRSState.REVIEW)
        item.directions[Direction.RECOGNITION] = seeded
        db.update_direction(guid, Direction.RECOGNITION, seeded)

        # Schedule with AGAIN (ease=1)
        item = db.get_collocation_by_guid(guid)
        updated_item = fsrs_schedule(item, Rating.AGAIN, direction=Direction.RECOGNITION)
        rec_dir = updated_item.directions[Direction.RECOGNITION]
        db.update_direction(guid, Direction.RECOGNITION, rec_dir)

        writer = FakeWriter()
        AnkiSync(_anki_col_crt=local_col_crt(), db=db, _reader=FakeReader(), _writer=writer).sync_push()

        revlog_calls = [c for c in writer.calls if c[0] == "write_revlog"]
        assert len(revlog_calls) == 1
        _, _cid, ease, *_ = revlog_calls[0]
        assert ease == Rating.AGAIN.value  # 1

    def test_sync_push_falls_back_ease_3_when_last_rating_null(self):
        """When last_rating is None (pre-migration row), write_revlog uses ease=3."""
        db = _make_tt_db()
        guid, _, rec_cid, _ = _add_banka_with_anki_ids(db)
        ds = DirectionState(
            direction=Direction.RECOGNITION,
            due_at=datetime.combine(date.today() + timedelta(days=10), time(4, 0), tzinfo=UTC),
            stability=10.5,
            difficulty=4.8,
            reps=3,
            lapses=0,
            state=SRSState.REVIEW,
            dirty_fsrs=True,
            anki_card_id=rec_cid,
            last_rating=None,
        )
        db.update_direction(guid, Direction.RECOGNITION, ds)

        writer = FakeWriter()
        AnkiSync(_anki_col_crt=local_col_crt(), db=db, _reader=FakeReader(), _writer=writer).sync_push()

        revlog_calls = [c for c in writer.calls if c[0] == "write_revlog"]
        assert len(revlog_calls) == 1
        _, cid, ease, *_ = revlog_calls[0]
        assert ease == 3


# ── B6: revlog (type, ivl, lastIvl) reflects the actual transition ───────────


class TestSyncPushRevlogTransitions:
    """Push must emit revlog rows whose (type, ivl, lastIvl) match the
    transition the user just made — not a hardcoded type=2 with positive ivl.

    The piščanec scenario: a Review card lapsed (Again) into the relearning
    queue. Anki's UI later sees a 1-min step that has no preceding revlog row,
    so the next rating computes against a fictional prior state. We fix this
    by stashing prior_state on the DirectionState at grade time and deriving
    correct revlog values at push time.

    Anki's RevlogReviewKind: 0=Learning, 1=Review, 2=Relearning.
    Anki's ivl encoding: positive integer = days; negative integer = -seconds.
    """

    def test_review_again_writes_review_revlog_with_negative_step_ivl(self):
        """REVIEW + Again → RELEARNING: type=1, ivl=-(relearn_step_min*60), lastIvl≈prior stability days."""
        from datetime import datetime as dt

        db = _make_tt_db()
        guid, _, rec_cid, _ = _add_banka_with_anki_ids(db)
        ds = DirectionState(
            direction=Direction.RECOGNITION,
            stability=0.5,  # post-lapse stability (small)
            difficulty=5.5,
            reps=4,
            lapses=1,
            state=SRSState.RELEARNING,
            dirty_fsrs=True,
            anki_card_id=rec_cid,
            last_rating=1,  # Again
            left=1001,
            due_at=dt.now(UTC) + timedelta(minutes=10),
            prior_state=SRSState.REVIEW,
            prior_left=None,
            prior_stability=10.0,  # was a 10-day Review card
        )
        db.update_direction(guid, Direction.RECOGNITION, ds)

        writer = FakeWriter()
        AnkiSync(_anki_col_crt=local_col_crt(), db=db, _reader=FakeReader(), _writer=writer).sync_push()

        revlog_calls = [c for c in writer.calls if c[0] == "write_revlog"]
        assert len(revlog_calls) == 1
        _, _cid, ease, ivl, last_ivl, _factor, _time_ms, type_, _pref = revlog_calls[0]
        assert ease == 1
        assert type_ == 1, f"REVIEW→RELEARNING uses Review revlog kind (1), got {type_}"
        assert ivl == -600, f"expected -(10*60)=-600, got {ivl}"
        assert last_ivl == 10, f"expected last_ivl=prior stability days=10, got {last_ivl}"

    def test_review_good_writes_review_revlog_with_positive_ivl(self):
        """REVIEW + Good → REVIEW: type=1, ivl=stability_days, lastIvl=prior_stability_days."""
        db = _make_tt_db()
        guid, _, rec_cid, _ = _add_banka_with_anki_ids(db)
        ds = DirectionState(
            direction=Direction.RECOGNITION,
            due_at=datetime.combine(date.today() + timedelta(days=15), time(4, 0), tzinfo=UTC),
            stability=15.3,  # post-good stability (grew)
            difficulty=4.8,
            reps=5,
            lapses=0,
            state=SRSState.REVIEW,
            dirty_fsrs=True,
            anki_card_id=rec_cid,
            last_rating=3,
            prior_state=SRSState.REVIEW,
            prior_stability=10.0,
        )
        db.update_direction(guid, Direction.RECOGNITION, ds)

        writer = FakeWriter()
        AnkiSync(_anki_col_crt=local_col_crt(), db=db, _reader=FakeReader(), _writer=writer).sync_push()

        revlog_calls = [c for c in writer.calls if c[0] == "write_revlog"]
        assert len(revlog_calls) == 1
        _, _cid, _ease, ivl, last_ivl, _f, _t, type_, _p = revlog_calls[0]
        assert type_ == 1
        assert ivl == 15
        assert last_ivl == 10

    def test_learning_step_advance_writes_learning_revlog(self):
        """LEARNING(step0, left=2) + Good → LEARNING(step1, left=1): type=0, ivl=-600, lastIvl=-60.

        Anki encoding: low 3 digits = total_remaining; idx = total_steps - total_remaining.
        For learn_steps=[1m, 10m]: total_remaining=2 → step 0 (1m); total_remaining=1 → step 1 (10m).
        """
        from datetime import datetime as dt

        db = _make_tt_db()
        guid, _, rec_cid, _ = _add_banka_with_anki_ids(db)
        ds = DirectionState(
            direction=Direction.RECOGNITION,
            stability=1.0,
            difficulty=5.0,
            reps=2,
            lapses=0,
            state=SRSState.LEARNING,
            dirty_fsrs=True,
            anki_card_id=rec_cid,
            last_rating=3,  # Good
            left=1,  # total_remaining=1 → idx=1 (10min step)
            due_at=dt.now(UTC) + timedelta(minutes=10),
            prior_state=SRSState.LEARNING,
            prior_left=2,  # total_remaining=2 → idx=0 (1min step)
            prior_stability=1.0,
        )
        db.update_direction(guid, Direction.RECOGNITION, ds)

        writer = FakeWriter()
        AnkiSync(_anki_col_crt=local_col_crt(), db=db, _reader=FakeReader(), _writer=writer).sync_push()

        revlog_calls = [c for c in writer.calls if c[0] == "write_revlog"]
        assert len(revlog_calls) == 1
        _, _cid, ease, ivl, last_ivl, _f, _t, type_, _p = revlog_calls[0]
        assert ease == 3
        assert type_ == 0, f"learning step revlog uses kind=0, got {type_}"
        assert ivl == -600, f"new step is 10min → -600, got {ivl}"
        assert last_ivl == -60, f"prior step was 1min → -60, got {last_ivl}"

    def test_new_to_learning_writes_learning_revlog_with_zero_last_ivl(self):
        """NEW + Good → LEARNING(step1): type=0, ivl=-(step1_min*60), lastIvl=0."""
        from datetime import datetime as dt

        db = _make_tt_db()
        guid, _, rec_cid, _ = _add_banka_with_anki_ids(db)
        ds = DirectionState(
            direction=Direction.RECOGNITION,
            stability=1.0,
            difficulty=5.0,
            reps=1,
            lapses=0,
            state=SRSState.LEARNING,
            dirty_fsrs=True,
            anki_card_id=rec_cid,
            last_rating=3,
            left=1,  # total_remaining=1 → idx=1 (10min step)
            due_at=dt.now(UTC) + timedelta(minutes=10),
            prior_state=SRSState.NEW,
            prior_left=None,
            prior_stability=1.0,
        )
        db.update_direction(guid, Direction.RECOGNITION, ds)

        writer = FakeWriter()
        AnkiSync(_anki_col_crt=local_col_crt(), db=db, _reader=FakeReader(), _writer=writer).sync_push()

        revlog_calls = [c for c in writer.calls if c[0] == "write_revlog"]
        assert len(revlog_calls) == 1
        _, _cid, _ease, ivl, last_ivl, _f, _t, type_, _p = revlog_calls[0]
        assert type_ == 0
        assert ivl == -600
        assert last_ivl == 0, f"NEW→LEARNING has no prior step → lastIvl=0, got {last_ivl}"

    def test_learning_graduation_writes_learning_revlog_with_positive_ivl(self):
        """LEARNING(last step) + Good → REVIEW: type=0, ivl=stability_days, lastIvl=-(prior_step_min*60)."""
        db = _make_tt_db()
        guid, _, rec_cid, _ = _add_banka_with_anki_ids(db)
        ds = DirectionState(
            direction=Direction.RECOGNITION,
            stability=4.0,
            difficulty=5.0,
            reps=3,
            lapses=0,
            state=SRSState.REVIEW,
            dirty_fsrs=True,
            anki_card_id=rec_cid,
            last_rating=3,
            left=None,
            due_at=datetime.combine(date.today(), time(4, 0), tzinfo=UTC),
            prior_state=SRSState.LEARNING,
            prior_left=1,  # total_remaining=1 → idx=1 (10min step, last)
            prior_stability=1.0,
        )
        db.update_direction(guid, Direction.RECOGNITION, ds)

        writer = FakeWriter()
        AnkiSync(_anki_col_crt=local_col_crt(), db=db, _reader=FakeReader(), _writer=writer).sync_push()

        revlog_calls = [c for c in writer.calls if c[0] == "write_revlog"]
        assert len(revlog_calls) == 1
        _, _cid, _ease, ivl, last_ivl, _f, _t, type_, _p = revlog_calls[0]
        assert type_ == 0, f"graduation from learning uses kind=0, got {type_}"
        assert ivl == 4, f"new ivl=stability days=4, got {ivl}"
        assert last_ivl == -600, f"prior step was 10min → -600, got {last_ivl}"

    def test_relearning_again_writes_relearning_revlog(self):
        """RELEARNING + Again (restart) → RELEARNING: type=2, ivl=-(relearn_step*60), lastIvl=-(prior_step*60)."""
        from datetime import datetime as dt

        db = _make_tt_db()
        guid, _, rec_cid, _ = _add_banka_with_anki_ids(db)
        ds = DirectionState(
            direction=Direction.RECOGNITION,
            stability=0.3,
            difficulty=6.0,
            reps=5,
            lapses=2,
            state=SRSState.RELEARNING,
            dirty_fsrs=True,
            anki_card_id=rec_cid,
            last_rating=1,
            left=1001,  # 1 of 1 step remaining
            due_at=dt.now(UTC) + timedelta(minutes=10),
            prior_state=SRSState.RELEARNING,
            prior_left=1001,
            prior_stability=0.5,
        )
        db.update_direction(guid, Direction.RECOGNITION, ds)

        writer = FakeWriter()
        AnkiSync(_anki_col_crt=local_col_crt(), db=db, _reader=FakeReader(), _writer=writer).sync_push()

        revlog_calls = [c for c in writer.calls if c[0] == "write_revlog"]
        assert len(revlog_calls) == 1
        _, _cid, _ease, ivl, last_ivl, _f, _t, type_, _p = revlog_calls[0]
        assert type_ == 2, f"relearning→relearning uses kind=2, got {type_}"
        assert ivl == -600
        assert last_ivl == -600

    def test_unknown_prior_state_falls_back_to_legacy_review_shape(self):
        """prior_state=None (pre-migration row): keep old positive-ivl shape so legacy tests still hold."""
        db = _make_tt_db()
        guid, _, rec_cid, _ = _add_banka_with_anki_ids(db)
        _mark_direction_dirty(db, guid, reps=3, stability=10.5, last_rating=3)
        # _mark_direction_dirty doesn't set prior_state → defaults to None

        writer = FakeWriter()
        AnkiSync(_anki_col_crt=local_col_crt(), db=db, _reader=FakeReader(), _writer=writer).sync_push()

        revlog_calls = [c for c in writer.calls if c[0] == "write_revlog"]
        assert len(revlog_calls) == 1
        _, _cid, _ease, ivl, last_ivl, _f, _t, _type, _p = revlog_calls[0]
        # Legacy fallback: positive ivl=stability_days (banker's rounding: 10.5 → 10)
        assert ivl == 10
        assert last_ivl == 10

    def test_schedule_then_push_review_again_emits_relearn_step(self):
        """End-to-end: schedule(REVIEW, AGAIN) → DB → push writes type=1, ivl=-600.

        Pinned to local noon: the grade reads the wall clock, and within 10 minutes
        before 04:00 the 10m relearn step reaches the cutoff and is logged in days
        (ivl 1), as Anki logs it (red in backend-hostile-tz at local 03:58, PR #568).
        """
        from tests._helpers.localtz import local_timezone, timezone_with_local_hour

        with local_timezone(timezone_with_local_hour(12)):
            self._schedule_then_push_review_again()

    def _schedule_then_push_review_again(self):
        from dataclasses import replace as dc_replace

        from app.models.srs_item import Rating
        from app.srs.fsrs import schedule as fsrs_schedule

        db = _make_tt_db()
        guid, _, rec_cid, _ = _add_banka_with_anki_ids(db)

        item = db.get_collocation_by_guid(guid)
        old_rec = item.directions[Direction.RECOGNITION]
        seeded = dc_replace(old_rec, reps=3, stability=10.0, state=SRSState.REVIEW)
        db.update_direction(guid, Direction.RECOGNITION, seeded)

        item = db.get_collocation_by_guid(guid)
        updated_item = fsrs_schedule(item, Rating.AGAIN, direction=Direction.RECOGNITION)
        new_rec = updated_item.directions[Direction.RECOGNITION]
        assert new_rec.state == SRSState.RELEARNING
        assert new_rec.prior_state == SRSState.REVIEW, "schedule() must stash prior_state"
        db.update_direction(guid, Direction.RECOGNITION, new_rec)

        writer = FakeWriter()
        AnkiSync(_anki_col_crt=local_col_crt(), db=db, _reader=FakeReader(), _writer=writer).sync_push()

        revlog_calls = [c for c in writer.calls if c[0] == "write_revlog"]
        assert len(revlog_calls) == 1
        _, _cid, ease, ivl, last_ivl, _f, _t, type_, _p = revlog_calls[0]
        assert ease == 1
        assert type_ == 1
        assert ivl == -600
        assert last_ivl == 10  # round(10.0)


# ── B6: helper functions (branch coverage for _derive_revlog_shape) ──


class TestRevlogShapeHelpers:
    def test_derive_shape_falls_back_for_legacy_learning_state(self):
        """prior_state=None + state=LEARNING uses Learning revlog kind (0)."""
        from app.plugins.anki_sync.sync import _derive_revlog_shape

        ds = DirectionState(
            direction=Direction.RECOGNITION,
            due_at=datetime.combine(date.today(), time(4, 0), tzinfo=UTC),
            stability=2.0,
            state=SRSState.LEARNING,
            prior_state=None,
        )
        type_, ivl, last_ivl = _derive_revlog_shape(ds, [1.0, 10.0], [10.0])
        assert type_ == 0
        assert ivl == 2
        assert last_ivl == 2

    def test_derive_shape_falls_back_for_legacy_relearning_state(self):
        """prior_state=None + state=RELEARNING uses Relearning revlog kind (2)."""
        from app.plugins.anki_sync.sync import _derive_revlog_shape

        ds = DirectionState(
            direction=Direction.RECOGNITION,
            due_at=datetime.combine(date.today(), time(4, 0), tzinfo=UTC),
            stability=2.0,
            state=SRSState.RELEARNING,
            prior_state=None,
        )
        type_, ivl, last_ivl = _derive_revlog_shape(ds, [1.0, 10.0], [10.0])
        assert type_ == 2

    def test_derive_shape_relearning_with_unparseable_left_falls_back_to_first_step(self):
        """state=RELEARNING with left=None still produces -relearn_steps[0]*60 ivl."""
        from app.plugins.anki_sync.sync import _derive_revlog_shape

        ds = DirectionState(
            direction=Direction.RECOGNITION,
            due_at=datetime.combine(date.today(), time(4, 0), tzinfo=UTC),
            stability=0.5,
            state=SRSState.RELEARNING,
            left=None,
            prior_state=SRSState.REVIEW,
            prior_stability=5.0,
        )
        type_, ivl, last_ivl = _derive_revlog_shape(ds, [1.0, 10.0], [10.0])
        assert type_ == 1
        assert ivl == -600  # fallback to relearn_steps[0]
        assert last_ivl == 5

    def test_derive_shape_learning_with_unreadable_left_keeps_the_stability_ivl(self):
        """state=LEARNING with no left to read its step from: the legacy stability ivl,
        and a prior learning step without left is 0."""
        from app.plugins.anki_sync.sync import _derive_revlog_shape

        ds = DirectionState(
            direction=Direction.RECOGNITION,
            due_at=datetime.combine(date.today(), time(4, 0), tzinfo=UTC),
            stability=3.0,
            state=SRSState.LEARNING,
            left=None,
            prior_state=SRSState.LEARNING,
            prior_left=None,
        )
        assert _derive_revlog_shape(ds, [1.0, 10.0], [10.0]) == (0, 3, 0)

    def test_derive_shape_unexpected_prior_state_uses_fallback_last_ivl(self):
        """A prior_state outside the four known transitions (e.g. BURIED) falls
        through to the stability-based last_ivl branch."""
        from app.plugins.anki_sync.sync import _derive_revlog_shape

        ds = DirectionState(
            direction=Direction.RECOGNITION,
            due_at=datetime.combine(date.today(), time(4, 0), tzinfo=UTC),
            stability=4.0,
            state=SRSState.REVIEW,
            prior_state=SRSState.BURIED,
        )
        _type_, _ivl, last_ivl = _derive_revlog_shape(ds, [1.0, 10.0], [10.0])
        assert last_ivl == 4

    def test_derive_shape_hard_on_first_step_uses_avg_of_first_two_steps(self):
        """Hard-on-first-step parity: revlog ivl reflects the avg-of-first-two-steps
        delay Anki applies, not the per-step value.

        Anki's rslib uses (steps[0] + steps[1]) / 2 = 5.5 min for Hard on the
        first learning step with [1, 10]. The revlog should record ivl=-330,
        not -60. This catches the kuhinja regression where TT wrote -60 to
        revlog while Anki wrote -330 for the same grade.

        After the fuzz port, this is decoded from `left` + `last_rating` rather
        than `due_at - last_review` (which now includes Anki's positive fuzz).
        """
        from datetime import UTC, datetime, timedelta

        from app.models.srs_item import Rating
        from app.plugins.anki_sync.sync import _derive_revlog_shape
        from tests._helpers.localtz import local_timezone

        last_review = datetime(2026, 5, 8, 17, 5, 28, tzinfo=UTC)
        due_at = last_review + timedelta(seconds=330)
        ds = DirectionState(
            direction=Direction.RECOGNITION,
            stability=1.7,
            state=SRSState.LEARNING,
            left=2,  # all steps remaining = at step 0
            due_at=due_at,
            last_review=last_review,
            last_rating=Rating.HARD.value,
            prior_state=SRSState.LEARNING,
            prior_left=2,
        )
        with local_timezone("UTC"):  # a fixed time: else its step reaches 04:00 in some zone (9i5k.9)
            type_, ivl, last_ivl = _derive_revlog_shape(ds, [1.0, 10.0], [10.0])
        assert type_ == 0
        assert ivl == -330
        assert last_ivl == -60


# ── B14: offline ordering regression ─────────────────────────────────────────


class TestOfflineOrdering:
    """B14 regression: push must run before pull in offline mode.

    If pull runs first, it detects dirty_fsrs=True + fsrs_known=True → anki_wins
    → clears dirty_fsrs before push sees it → push emits nothing.
    """

    def test_push_before_pull_dirty_direction_gets_revlog(self):
        """Push-then-pull sequence fires write_revlog even when pull would anki_wins."""
        db = _make_tt_db()
        guid, _, rec_cid, _ = _add_banka_with_anki_ids(db)
        _mark_direction_dirty(db, guid, reps=3, stability=10.5, anki_card_id=rec_cid)

        # Reader returns fsrs_known=True — in pull-first order this clears dirty_fsrs
        class OrderedFakeReader:
            def get_note_records(self):
                card = make_card_record(
                    anki_card_id=rec_cid,
                    ord=0,
                    reps=5,
                    stability=15.0,
                    difficulty=4.5,
                    due_date=date.today() + timedelta(days=15),
                )
                return [make_note_record(anki_guid=guid, cards=[card])]

            def get_revlog_for_card(self, card_id: int, after_ms: int = 0) -> list:
                return []

        writer = FakeWriter()
        sync = AnkiSync(_anki_col_crt=local_col_crt(), db=db, _reader=OrderedFakeReader(), _writer=writer)

        # NEW correct order: push then pull
        sync.sync_push()
        sync.sync_pull()

        # Push must have fired write_revlog before pull cleared dirty_fsrs
        assert "write_revlog" in writer.action_names()
        # After push+pull, direction is clean
        assert db.list_dirty() == []


# ── TestRevlogFactor ─────────────────────────────────────────────────────────


class TestRevlogFactor:
    """revlog.factor must use Anki's difficulty_shifted formula, not the old
    ds.difficulty * 1000 (which wrote SM-2-range values Anki misinterprets).

    Anki factor = round(((d - 1.0)/9.0 + 0.1) * 1000), unclamped.
    Real FSRS difficulty is bounded [1, 10], so factor ∈ [100, 1100]."""

    def _push_with_difficulty(self, difficulty: float) -> list[tuple]:
        db = _make_tt_db()
        guid, _, rec_cid, _ = _add_banka_with_anki_ids(db)
        ds = DirectionState(
            direction=Direction.RECOGNITION,
            due_at=datetime.combine(date.today() + timedelta(days=10), time(4, 0), tzinfo=UTC),
            stability=10.5,
            difficulty=difficulty,
            reps=3,
            lapses=0,
            state=SRSState.REVIEW,
            dirty_fsrs=True,
            anki_card_id=rec_cid,
        )
        db.update_direction(guid, Direction.RECOGNITION, ds)
        writer = FakeWriter()
        AnkiSync(_anki_col_crt=local_col_crt(), db=db, _reader=FakeReader(), _writer=writer).sync_push()
        return writer.calls

    def test_difficulty_min_gives_factor_100(self):
        """d=1 (FSRS minimum) → shifted=0.1 → factor=100."""
        calls = self._push_with_difficulty(1.0)
        revlog_call = next(c for c in calls if c[0] == "write_revlog")
        assert revlog_call[5] == 100

    def test_difficulty_5_5_gives_factor_600(self):
        """d=5.5 → shifted=0.6 → factor=600."""
        calls = self._push_with_difficulty(5.5)
        revlog_call = next(c for c in calls if c[0] == "write_revlog")
        assert revlog_call[5] == 600

    def test_difficulty_max_gives_factor_1100(self):
        """d=10 (FSRS maximum) → shifted=1.1 → factor=1100."""
        calls = self._push_with_difficulty(10.0)
        revlog_call = next(c for c in calls if c[0] == "write_revlog")
        assert revlog_call[5] == 1100


# ── TestPushLearningCardLeftAndDue ────────────────────────────────────────


class TestPushLearningCardLeftAndDue:
    """Step 5: Push round-trip — verify left/due_at written to Anki correctly."""

    def _make_fake_reader(self, guid, rec_cid, queue=1, left=2002):
        """Create a fake reader that returns a single card record."""
        from datetime import date, timedelta

        class FakeReader:
            def __init__(self, records):
                self._records = records

            def get_note_records(self):
                return self._records

            def get_revlog_for_card(self, card_id: int, after_ms: int = 0) -> list:
                return []

        card = make_card_record(
            anki_card_id=rec_cid,
            ord=0,
            queue=queue,
            reps=1,
            stability=1.0,
            difficulty=5.0,
            due_date=date.today() + timedelta(days=1),
        )
        return FakeReader([make_note_record(anki_guid=guid, cards=[card])])

    def test_push_learning_good_advances_step(self, tmp_path):
        """Pushing a LEARNING+GOOD grade writes correct left and due (seconds)."""

        # Setup: create Anki DB with a learning card (left=2002, 2 steps remaining)
        db_path = tmp_path / "collection.anki2"
        conn = sqlite3.connect(str(db_path))
        conn.execute("CREATE TABLE col (id INTEGER PRIMARY KEY, crt INTEGER, mod INTEGER, usn INTEGER, ls INTEGER)")
        conn.execute("CREATE TABLE decks (id INTEGER, name TEXT, mtime_secs INTEGER, usn INTEGER, common BLOB)")
        conn.execute("INSERT INTO col VALUES (1, 1704067200, 0, 0, 0)")  # crt = 2024-01-01
        conn.execute(
            """CREATE TABLE cards (
                id INTEGER PRIMARY KEY,
                nid INTEGER,
                did INTEGER,
                ord INTEGER,
                mod INTEGER,
                usn INTEGER,
                type INTEGER,
                queue INTEGER,
                due INTEGER,
                ivl INTEGER,
                factor INTEGER,
                reps INTEGER,
                lapses INTEGER,
                left INTEGER,
                odue INTEGER,
                odid INTEGER,
                flags INTEGER,
                data TEXT
            )"""
        )
        # Card: learning state, left=2 (Anki encoding: total_remaining=2 → step 0)
        conn.execute(
            "INSERT INTO cards VALUES (90010, 9001, 123, 0, 0, 0, 1, 1, 1704103200, 0, 0, 1, 0, 2, 0, 0, 0, '{}')"
        )
        # Create revlog table (required by sync_push)
        conn.execute(
            """CREATE TABLE revlog (
                id INTEGER PRIMARY KEY,
                cid INTEGER,
                usn INTEGER,
                ease INTEGER,
                ivl INTEGER,
                lastIvl INTEGER,
                factor INTEGER,
                time INTEGER,
                type INTEGER
            )"""
        )
        conn.commit()
        conn.close()

        # Setup TunaTale DB with matching item
        db = _make_tt_db()
        guid, _, rec_cid, _ = _add_banka_with_anki_ids(db, anki_note_id=9001, rec_cid=90010)

        # Simulate a review: call schedule() with Rating.GOOD on a learning card with left=2002
        from datetime import datetime as dt
        from datetime import timedelta

        from app.srs.fsrs import Rating, schedule

        item = db.get_collocation("banka")
        assert item is not None
        rec_state = item.directions[Direction.RECOGNITION]

        # Set up the learning state at step 0 (Anki encoding: total_remaining=2 → left=2)
        now = dt.now(UTC)
        rec_state = DirectionState(
            direction=Direction.RECOGNITION,
            stability=1.0,
            difficulty=5.0,
            reps=1,
            lapses=0,
            state=SRSState.LEARNING,
            anki_card_id=rec_cid,
            left=2,
            due_at=now + timedelta(minutes=1),  # Step 0: 1 minute
            dirty_fsrs=True,
            last_rating=3,
        )
        db.update_direction(guid, Direction.RECOGNITION, rec_state)

        # Re-fetch so item reflects the LEARNING+left=2 state we just wrote
        item = db.get_collocation("banka")
        assert item is not None

        # schedule() with GOOD on step 0 of 2-step deck → advance to step 1 (left=1)
        result = schedule(item, Rating.GOOD, direction=Direction.RECOGNITION)
        new_state = result.directions[Direction.RECOGNITION]
        assert new_state.left == 1, f"Expected left=1 (total_remaining=1) after GOOD, got {new_state.left}"

        # Write the post-GOOD state back so sync_push has something to push
        db.update_direction(guid, Direction.RECOGNITION, new_state)

        # Push to Anki
        conn = sqlite3.connect(str(db_path))
        writer = OfflineWriter(conn)
        reader = self._make_fake_reader(guid, rec_cid, queue=1, left=2)
        sync = AnkiSync(_anki_col_crt=col_crt_of(conn), db=db, _reader=reader, _writer=writer)
        sync.sync_push()
        conn.close()

        # Verify Anki cards table updated correctly
        conn = sqlite3.connect(str(db_path))
        row = conn.execute("SELECT left, due, queue FROM cards WHERE id = 90010").fetchone()
        conn.close()

        # After GOOD on step 0 of 2: total_remaining decrements to 1 → left=1
        assert row is not None, "Card row should exist"
        new_left, new_due, new_queue = row
        assert new_left == 1, f"Expected left=1 after advancing step, got {new_left}"
        assert new_queue == 1, f"Expected queue=1 (still learning), got {new_queue}"
        # due should be an absolute timestamp (seconds) for queue=1
        assert new_due > 1704067200, f"Expected due as absolute timestamp, got {new_due}"

    def test_push_learning_step_advances_left(self, tmp_path):
        """Pushing learning steps correctly decrements steps_remaining in left."""
        db_path = tmp_path / "collection.anki2"
        conn = sqlite3.connect(str(db_path))
        conn.execute("CREATE TABLE col (id INTEGER PRIMARY KEY, crt INTEGER, mod INTEGER, usn INTEGER, ls INTEGER)")
        conn.execute("CREATE TABLE decks (id INTEGER, name TEXT, mtime_secs INTEGER, usn INTEGER, common BLOB)")
        conn.execute("INSERT INTO col VALUES (1, 1704067200, 0, 0, 0)")
        conn.execute(
            """CREATE TABLE cards (
                id INTEGER PRIMARY KEY,
                nid INTEGER, did INTEGER, ord INTEGER, mod INTEGER, usn INTEGER,
                type INTEGER, queue INTEGER, due INTEGER, ivl INTEGER, factor INTEGER,
                reps INTEGER, lapses INTEGER, left INTEGER, odue INTEGER, odid INTEGER,
                flags INTEGER, data TEXT
            )"""
        )
        # learning, left=1002 (1 step remaining of 2 total)
        conn.execute(
            "INSERT INTO cards VALUES (90010, 9001, 123, 0, 0, 0, 1, 1, 1704103200, 0, 0, 2, 0, 1002, 0, 0, 0, '{}')"
        )
        # Create revlog table (required by sync_push)
        conn.execute(
            """CREATE TABLE revlog (
                id INTEGER PRIMARY KEY,
                cid INTEGER,
                usn INTEGER,
                ease INTEGER,
                ivl INTEGER,
                lastIvl INTEGER,
                factor INTEGER,
                time INTEGER,
                type INTEGER
            )"""
        )
        conn.commit()
        conn.close()

        db = _make_tt_db()
        guid, _, rec_cid, _ = _add_banka_with_anki_ids(db, anki_note_id=9001, rec_cid=90010)
        # Mark as learning with left=1002 (1 step remaining)
        _mark_direction_dirty(
            db, guid, state=SRSState.LEARNING, reps=2, stability=1.0, anki_card_id=90010, last_rating=3
        )

        # Update the direction to have left=1002
        item = db.get_collocation("banka")
        rec_state = item.directions[Direction.RECOGNITION]
        rec_state = DirectionState(
            direction=rec_state.direction,
            stability=rec_state.stability,
            difficulty=rec_state.difficulty,
            reps=rec_state.reps,
            lapses=rec_state.lapses,
            state=SRSState.REVIEW,
            anki_card_id=rec_state.anki_card_id,
            anki_due=rec_state.anki_due,
            left=None,
            due_at=datetime.combine(date.today(), time(4, 0), tzinfo=UTC),
            dirty_fsrs=True,
        )
        db.update_direction(guid, Direction.RECOGNITION, rec_state)

        # Push
        conn = sqlite3.connect(str(db_path))
        writer = OfflineWriter(conn)
        reader = self._make_fake_reader(guid, rec_cid, queue=1, left=1002)
        sync = AnkiSync(_anki_col_crt=col_crt_of(conn), db=db, _reader=reader, _writer=writer)
        sync.sync_push()
        conn.close()

        # Verify: after GOOD on last step (1 remaining), should graduate (left=0, queue=2)
        conn = sqlite3.connect(str(db_path))
        row = conn.execute("SELECT left, queue FROM cards WHERE id = 90010").fetchone()
        conn.close()
        assert row is not None
        new_left, new_queue = row
        # After graduating from learning, left should be 0 and queue should be 2 (review)
        assert new_left == 0, f"Expected left=0 after graduating, got {new_left}"
        assert new_queue == 2, f"Expected queue=2 (review) after graduating, got {new_queue}"


# ── TestSyncPushBumpNewToday ─────────────────────────────────────────────────


def _make_anki_with_decks() -> sqlite3.Connection:
    """Full Anki DB shape incl. col, notes, cards, revlog AND a decks table."""
    conn = _make_anki_full_db()
    _REAL_BLOB = bytes.fromhex("18A12338ABA702")
    conn.execute("INSERT INTO decks VALUES (1, '0. Slovene', 0, 0, ?)", (_REAL_BLOB,))
    conn.commit()
    return conn


class TestSyncPushBuriesSiblings:
    """Layer 47: sync_push must replicate Anki's grade-time sibling-bury.

    The mechanism is a backfill scan after the main push loops: every TT
    direction with ``last_review`` in today's local-day window triggers
    ``writer.bury_siblings``. Covers (a) just-pushed grades AND (b) earlier
    grades that were already cleaned by a prior push (e.g., before Layer 47
    landed). Idempotent via ``bury_siblings`` ``WHERE queue IN (allowed)``.
    """

    def _make_graded_today(
        self,
        db,
        guid: str,
        rec_cid: int,
        *,
        state: SRSState = SRSState.REVIEW,
        dirty_fsrs: bool = False,
    ) -> None:
        ds = DirectionState(
            direction=Direction.RECOGNITION,
            due_at=datetime.combine(date.today() + timedelta(days=18), time(4, 0), tzinfo=UTC),
            stability=15.0,
            difficulty=3.0,
            reps=4,
            lapses=0,
            state=state,
            dirty_fsrs=dirty_fsrs,
            anki_card_id=rec_cid,
            last_review=datetime.now(UTC),
            last_rating=4,
            prior_state=SRSState.REVIEW,
            left=1001 if state in (SRSState.LEARNING, SRSState.RELEARNING) else None,
        )
        db.update_direction(guid, Direction.RECOGNITION, ds)

    def test_backfill_fires_for_today_graded_dirty_direction(self):
        """A still-dirty direction graded today triggers the backfill bury."""
        db = _make_tt_db()
        guid, _, rec_cid, _ = _add_banka_with_anki_ids(db)
        db.set_anki_state_cache("bury_review", "True")
        db.set_anki_state_cache("bury_new", "False")
        self._make_graded_today(db, guid, rec_cid, dirty_fsrs=True)

        writer = FakeWriter()
        sync = AnkiSync(db=db, _reader=FakeReader(), _writer=writer, _anki_col_crt=1704067200)
        sync.sync_push()

        bury_calls = [c for c in writer.calls if c[0] == "bury_siblings"]
        assert len(bury_calls) == 1
        _, gcid, gq, b_new, b_rev, _ = bury_calls[0]
        assert gcid == rec_cid
        assert gq == 2
        assert b_rev is True

    def test_backfill_fires_for_today_graded_clean_direction(self):
        """Layer 47 regression: a NON-dirty (already-pushed) direction graded
        today STILL gets bury'd. This is the iti mimo case — the grade
        propagated to Anki pre-Layer-47, ``dirty_fsrs`` cleared, but the
        sibling was never buried. Subsequent sync_push must backfill it.
        """
        db = _make_tt_db()
        guid, _, rec_cid, _ = _add_banka_with_anki_ids(db)
        db.set_anki_state_cache("bury_review", "True")
        self._make_graded_today(db, guid, rec_cid, dirty_fsrs=False)

        writer = FakeWriter()
        sync = AnkiSync(db=db, _reader=FakeReader(), _writer=writer, _anki_col_crt=1704067200)
        sync.sync_push()

        bury_calls = [c for c in writer.calls if c[0] == "bury_siblings"]
        assert len(bury_calls) == 1, "backfill must fire for clean today-graded direction"

    def test_backfill_skips_when_direction_has_no_last_review(self):
        """Brand-new card with last_review=None must NOT trigger bury."""
        db = _make_tt_db()
        guid, _, rec_cid, _ = _add_banka_with_anki_ids(db)
        db.set_anki_state_cache("bury_review", "True")
        ds = DirectionState(
            direction=Direction.RECOGNITION,
            due_at=datetime.combine(date.today() + timedelta(days=1), time(4, 0), tzinfo=UTC),
            stability=1.0,
            difficulty=5.0,
            reps=0,
            lapses=0,
            state=SRSState.NEW,
            dirty_fsrs=True,
            anki_card_id=rec_cid,
        )
        db.update_direction(guid, Direction.RECOGNITION, ds)

        writer = FakeWriter()
        sync = AnkiSync(db=db, _reader=FakeReader(), _writer=writer, _anki_col_crt=1704067200)
        sync.sync_push()

        assert not any(c[0] == "bury_siblings" for c in writer.calls)

    def test_backfill_passes_learning_queue_for_relearning_state(self):
        """RELEARNING → graded_queue=1 (intra-day Learn)."""
        db = _make_tt_db()
        guid, _, rec_cid, _ = _add_banka_with_anki_ids(db)
        db.set_anki_state_cache("bury_review", "True")
        self._make_graded_today(db, guid, rec_cid, state=SRSState.RELEARNING)

        writer = FakeWriter()
        sync = AnkiSync(db=db, _reader=FakeReader(), _writer=writer, _anki_col_crt=1704067200)
        sync.sync_push()

        bury_calls = [c for c in writer.calls if c[0] == "bury_siblings"]
        assert len(bury_calls) == 1
        assert bury_calls[0][2] == 1, "RELEARNING graded_queue must be 1"

    def test_backfill_skips_suspended_state(self):
        """SUSPENDED state → no Anki queue mapping → no bury fired."""
        db = _make_tt_db()
        guid, _, rec_cid, _ = _add_banka_with_anki_ids(db)
        db.set_anki_state_cache("bury_review", "True")
        self._make_graded_today(db, guid, rec_cid, state=SRSState.SUSPENDED)

        writer = FakeWriter()
        sync = AnkiSync(db=db, _reader=FakeReader(), _writer=writer, _anki_col_crt=1704067200)
        sync.sync_push()

        assert not any(c[0] == "bury_siblings" for c in writer.calls)

    def test_backfill_short_circuits_when_all_flags_disabled(self):
        """bury_new=False AND bury_review=False → backfill returns before scanning."""
        db = _make_tt_db()
        guid, _, rec_cid, _ = _add_banka_with_anki_ids(db)
        db.set_anki_state_cache("bury_review", "False")
        db.set_anki_state_cache("bury_new", "False")
        self._make_graded_today(db, guid, rec_cid)

        writer = FakeWriter()
        sync = AnkiSync(db=db, _reader=FakeReader(), _writer=writer, _anki_col_crt=1704067200)
        sync.sync_push()

        assert not any(c[0] == "bury_siblings" for c in writer.calls)


class TestSyncPushBumpNewToday:
    """sync_push must bump the "new today" deck counter on NEW→non-NEW introduction."""

    def test_sync_push_bumps_new_today_on_first_grade(self):
        db = _make_tt_db()
        guid, _, rec_cid, _ = _add_banka_with_anki_ids(db)
        anki_conn = _make_anki_with_decks()
        # First grade scenario: Anki's card is still NEW (queue=0, type=0).
        _seed_note_and_cards(anki_conn, rec_cid=rec_cid, queue=0, card_type=0)
        # Set up a NEW→LEARNING transition (prior_state=new, state=learning, reps=1)
        col_crt = 1704067200
        ds = DirectionState(
            direction=Direction.RECOGNITION,
            due_at=datetime.combine(date.today() + timedelta(days=1), time(4, 0), tzinfo=UTC),
            stability=1.0,
            difficulty=5.0,
            reps=1,
            lapses=0,
            state=SRSState.LEARNING,
            dirty_fsrs=True,
            anki_card_id=rec_cid,
            last_rating=3,
            left=1,
            prior_state=SRSState.NEW,
        )
        db.update_direction(guid, Direction.RECOGNITION, ds)

        # Build a reader that returns the note with first_review_ms=None (no prior revlog)
        class NoRevlogReader:
            def get_note_records(self):
                card = make_card_record(
                    anki_card_id=rec_cid,
                    ord=0,
                    queue=1,
                    reps=1,
                    stability=1.0,
                    difficulty=5.0,
                    due_date=date.today() + timedelta(days=1),
                    first_review_ms=None,
                )
                return [make_note_record(anki_guid=guid, cards=[card])]

        writer = OfflineWriter(anki_conn)
        sync = AnkiSync(
            db=db,
            _reader=NoRevlogReader(),
            _writer=writer,
            _anki_col_crt=col_crt,
        )
        sync.sync_push()

        # Verify decks.common field 4 == 1
        row = anki_conn.execute("SELECT common FROM decks WHERE id = 1").fetchone()
        from app.srs.anki_mirror.protobuf_wire import find_varint_field

        assert find_varint_field(bytes(row[0]), 4) == 1

    def test_sync_push_does_not_bump_when_deck_id_none(self):
        """First loop: NEW→non-NEW with no deck mapping → bump skipped (covers deck_id is None branch)."""
        db = _make_tt_db()
        guid, _, rec_cid, _ = _add_banka_with_anki_ids(db)
        col_crt = 1704067200
        ds = DirectionState(
            direction=Direction.RECOGNITION,
            due_at=datetime.combine(date.today() + timedelta(days=10), time(4, 0), tzinfo=UTC),
            stability=10.0,
            difficulty=4.8,
            reps=3,
            lapses=0,
            state=SRSState.REVIEW,
            dirty_fsrs=True,
            anki_card_id=rec_cid,
            last_rating=3,
            prior_state=SRSState.NEW,
        )
        db.update_direction(guid, Direction.RECOGNITION, ds)

        writer = FakeWriter()
        sync = AnkiSync(
            db=db,
            _reader=FakeReader(),
            _writer=writer,
            _anki_col_crt=col_crt,
        )
        sync.sync_push()

        bump_calls = [c for c in writer.calls if c[0] == "bump_deck_new_today"]
        assert bump_calls == []

    def test_sync_push_second_loop_bumps_new_today(self):
        """Second loop (clean with last_rating) bumps NEW→non-NEW when no prior revlog."""
        db = _make_tt_db()
        guid, _, rec_cid, _ = _add_banka_with_anki_ids(db)
        anki_conn = _make_anki_with_decks()
        # First-introduction scenario: Anki card is still NEW.
        _seed_note_and_cards(anki_conn, rec_cid=rec_cid, queue=0, card_type=0)

        col_crt = 1704067200
        ds = DirectionState(
            direction=Direction.RECOGNITION,
            due_at=datetime.combine(date.today() + timedelta(days=10), time(4, 0), tzinfo=UTC),
            stability=10.0,
            difficulty=4.8,
            reps=3,
            lapses=0,
            state=SRSState.REVIEW,
            dirty_fsrs=False,
            anki_card_id=rec_cid,
            last_rating=3,
            prior_state=SRSState.NEW,
        )
        db.update_direction(guid, Direction.RECOGNITION, ds)

        class NoPriorRevlogReader:
            def get_note_records(self):
                return []

        writer = OfflineWriter(anki_conn)
        sync = AnkiSync(
            db=db,
            _reader=NoPriorRevlogReader(),
            _writer=writer,
            _anki_col_crt=col_crt,
        )
        sync.sync_push()

        row = anki_conn.execute("SELECT common FROM decks WHERE id = 1").fetchone()
        from app.srs.anki_mirror.protobuf_wire import find_varint_field

        assert find_varint_field(bytes(row[0]), 4) == 1

    def test_sync_push_first_loop_does_not_bump_when_prior_nonzero(self):
        """First loop: NEW→non-NEW with prior revlog today → no bump (prior != 0)."""
        db = _make_tt_db()
        guid, _, rec_cid, _ = _add_banka_with_anki_ids(db)
        col_crt = 1704067200
        ds = DirectionState(
            direction=Direction.RECOGNITION,
            due_at=datetime.combine(date.today() + timedelta(days=10), time(4, 0), tzinfo=UTC),
            stability=10.0,
            difficulty=4.8,
            reps=3,
            lapses=0,
            state=SRSState.REVIEW,
            dirty_fsrs=True,
            anki_card_id=rec_cid,
            last_rating=3,
            prior_state=SRSState.NEW,
        )
        db.update_direction(guid, Direction.RECOGNITION, ds)

        class FakeWriterWithPriorRevlog(FakeWriter):
            pass

        writer = FakeWriterWithPriorRevlog()
        sync = AnkiSync(
            db=db,
            _reader=FakeReader(),
            _writer=writer,
            _anki_col_crt=col_crt,
        )
        sync.sync_push()

        bump_calls = [c for c in writer.calls if c[0] == "bump_deck_new_today"]
        assert bump_calls == []

    def test_sync_push_counts_zero_when_first_grade_was_yesterday(self):
        """Recompute correctly counts 0 when the card's first revlog is from a prior day.

        Even though sync_push writes a fresh revlog today, MIN(revlog.id) for
        this cid is yesterday's seeded entry — so the card doesn't qualify as a
        first-grade-today.
        """
        db = _make_tt_db()
        guid, _, rec_cid, _ = _add_banka_with_anki_ids(db)
        anki_conn = _make_anki_with_decks()
        _seed_note_and_cards(anki_conn, rec_cid=rec_cid)

        today_4am_ms = int(_local_today_4am().timestamp() * 1000)
        anki_conn.execute(
            "INSERT INTO revlog (id, cid, usn, ease, ivl, lastIvl, factor, time, type) "
            "VALUES (?, ?, -1, 3, 10, 0, 2500, 1000, 0)",
            (today_4am_ms - 1000, rec_cid),
        )
        anki_conn.commit()

        col_crt = 1704067200
        ds = DirectionState(
            direction=Direction.RECOGNITION,
            due_at=datetime.combine(date.today() + timedelta(days=10), time(4, 0), tzinfo=UTC),
            stability=10.0,
            difficulty=4.8,
            reps=3,
            lapses=0,
            state=SRSState.REVIEW,
            dirty_fsrs=False,
            anki_card_id=rec_cid,
            last_rating=3,
            prior_state=SRSState.NEW,
        )
        db.update_direction(guid, Direction.RECOGNITION, ds)

        writer = OfflineWriter(anki_conn)
        sync = AnkiSync(
            db=db,
            _reader=FakeReader(),
            _writer=writer,
            _anki_col_crt=col_crt,
        )
        sync.sync_push()

        row = anki_conn.execute("SELECT common FROM decks WHERE id = 1").fetchone()
        from app.srs.anki_mirror.protobuf_wire import find_varint_field

        assert find_varint_field(bytes(row[0]), 4) == 0

    def test_sync_push_second_loop_does_not_bump_when_deck_id_none(self):
        """Second loop: NEW→non-NEW with no deck mapping → bump skipped."""
        db = _make_tt_db()
        guid, _, rec_cid, _ = _add_banka_with_anki_ids(db)
        col_crt = 1704067200
        ds = DirectionState(
            direction=Direction.RECOGNITION,
            due_at=datetime.combine(date.today() + timedelta(days=10), time(4, 0), tzinfo=UTC),
            stability=10.0,
            difficulty=4.8,
            reps=3,
            lapses=0,
            state=SRSState.REVIEW,
            dirty_fsrs=False,
            anki_card_id=rec_cid,
            last_rating=3,
            prior_state=SRSState.NEW,
        )
        db.update_direction(guid, Direction.RECOGNITION, ds)

        writer = FakeWriter()
        sync = AnkiSync(
            db=db,
            _reader=FakeReader(),
            _writer=writer,
            _anki_col_crt=col_crt,
        )
        sync.sync_push()

        bump_calls = [c for c in writer.calls if c[0] == "bump_deck_new_today"]
        assert bump_calls == []

    def test_sync_push_dry_run_does_not_bump(self):
        db = _make_tt_db()
        guid, _, rec_cid, _ = _add_banka_with_anki_ids(db)
        anki_conn = _make_anki_with_decks()
        _seed_note_and_cards(anki_conn, rec_cid=rec_cid)

        col_crt = 1704067200
        ds = DirectionState(
            direction=Direction.RECOGNITION,
            due_at=datetime.combine(date.today() + timedelta(days=1), time(4, 0), tzinfo=UTC),
            stability=1.0,
            difficulty=5.0,
            reps=1,
            lapses=0,
            state=SRSState.LEARNING,
            dirty_fsrs=True,
            anki_card_id=rec_cid,
            last_rating=3,
            left=1,
            prior_state=SRSState.NEW,
        )
        db.update_direction(guid, Direction.RECOGNITION, ds)

        writer = FakeWriter()
        sync = AnkiSync(
            db=db,
            _reader=FakeReader(),
            _writer=writer,
            _anki_col_crt=col_crt,
        )
        sync.sync_push(dry_run=True)

        row = anki_conn.execute("SELECT common FROM decks WHERE id = 1").fetchone()
        from app.srs.anki_mirror.protobuf_wire import find_varint_field

        assert find_varint_field(bytes(row[0]), 4) is None

    def test_sync_push_counts_once_when_card_graded_in_both_apps(self):
        """Card graded today in Anki AND in TT → recompute counts it exactly once.

        Scenario: user graded card X in Anki first (revlog entry today, Anki's
        newToday=1), then graded in TT, then synced. TT's push writes a second
        revlog today for the same cid. The recompute counts DISTINCT cids
        whose MIN(revlog.id) is today — still 1, not 2.
        """
        db = _make_tt_db()
        guid, _, rec_cid, _ = _add_banka_with_anki_ids(db)
        anki_conn = _make_anki_with_decks()
        _seed_note_and_cards(anki_conn, rec_cid=rec_cid, queue=1, card_type=1, due=0, ivl=0)

        # Simulate Anki's earlier-today grade with a revlog entry.
        today_4am_ms = int(_local_today_4am().timestamp() * 1000)
        anki_conn.execute(
            "INSERT INTO revlog (id, cid, usn, ease, ivl, lastIvl, factor, time, type) "
            "VALUES (?, ?, -1, 3, 1, 0, 2500, 1000, 0)",
            (today_4am_ms + 100, rec_cid),
        )
        anki_conn.commit()

        col_crt = 1704067200
        ds = DirectionState(
            direction=Direction.RECOGNITION,
            due_at=datetime.combine(date.today(), time(4, 0), tzinfo=UTC),
            stability=1.0,
            difficulty=5.0,
            reps=1,
            lapses=0,
            state=SRSState.LEARNING,
            dirty_fsrs=True,
            anki_card_id=rec_cid,
            last_rating=3,
            left=1,
            prior_state=SRSState.NEW,
        )
        from datetime import datetime as _dt

        ds.due_at = _dt.now(UTC) + timedelta(minutes=1)
        db.update_direction(guid, Direction.RECOGNITION, ds)

        writer = OfflineWriter(anki_conn)
        sync = AnkiSync(
            db=db,
            _reader=FakeReader(),
            _writer=writer,
            _anki_col_crt=col_crt,
        )
        sync.sync_push()

        row = anki_conn.execute("SELECT common FROM decks WHERE id = 1").fetchone()
        from app.srs.anki_mirror.protobuf_wire import find_varint_field

        # Distinct cid count whose first revlog is today = 1 (rec_cid).
        # Both revlog entries are today's, but they share one cid.
        assert find_varint_field(bytes(row[0]), 4) == 1

    def test_sync_push_recomputes_review_today_from_revlog(self):
        """Layer 73: the recompute writes ``review_today`` (deck.common field 5)
        from today's interday-queue revlog rows, not 0.

        Two cards reviewed today (type=1, lastIvl≥1) → review_today=2; an intraday
        relearn (type=2, lastIvl<1) is excluded. Both cards were first graded
        *yesterday*, so new_today (field 4) stays 0 — they're reviews, not intros.
        """
        db = _make_tt_db()
        guid, _, rec_cid, prod_cid = _add_banka_with_anki_ids(db)
        anki_conn = _make_anki_with_decks()
        _seed_note_and_cards(anki_conn, rec_cid=rec_cid, prod_cid=prod_cid, queue=2, card_type=2, due=10, ivl=15)

        today_4am_ms = int(_local_today_4am().timestamp() * 1000)
        rows = [
            # First grade YESTERDAY for both → neither counts as new_today.
            (today_4am_ms - 100_000, rec_cid, 1, 10, 30),
            (today_4am_ms - 100_000 + 1, prod_cid, 1, 8, 20),
            # Today's interday reviews → review_today counts both. rec_cid's is a
            # lapse into the 10m relearn step (ivl -600: intraday, queue 1).
            (today_4am_ms + 100, rec_cid, 1, 30, -600),
            (today_4am_ms + 200, prod_cid, 1, 20, 25),
            # Today's intraday relearn (the lapse queued it intraday) → excluded.
            (today_4am_ms + 300, rec_cid, 2, -600, 1),
        ]
        for rid, cid, type_, last_ivl, ivl in rows:
            anki_conn.execute(
                "INSERT INTO revlog (id, cid, usn, ease, ivl, lastIvl, factor, time, type) "
                "VALUES (?, ?, -1, 3, ?, ?, 2000, 1500, ?)",
                (rid, cid, ivl, last_ivl, type_),
            )
        anki_conn.commit()

        col_crt = 1704067200
        writer = OfflineWriter(anki_conn)
        sync = AnkiSync(db=db, _reader=FakeReader(), _writer=writer, _anki_col_crt=col_crt)
        sync.sync_push()

        from app.srs.anki_mirror.protobuf_wire import find_varint_field

        row = anki_conn.execute("SELECT common, usn FROM decks WHERE id = 1").fetchone()
        blob = bytes(row[0])
        assert find_varint_field(blob, 5) == 2  # review_today recomputed (not dropped to 0)
        assert find_varint_field(blob, 4) == 0  # no new-today cards
        assert row["usn"] == -1  # deck row pushes via its own usn

    def test_sync_push_does_not_double_bump_on_second_push_same_card(self):
        """`prior_state='new'` is sticky across learning steps. The bump must
        fire only on the first push (when Anki's card is still queue=0). The
        second push for the same card has queue=1 (set by the first push), so
        no bump.
        """
        db = _make_tt_db()
        guid, _, rec_cid, _ = _add_banka_with_anki_ids(db)
        anki_conn = _make_anki_with_decks()
        _seed_note_and_cards(anki_conn, rec_cid=rec_cid, queue=0, card_type=0, due=0, ivl=0)

        col_crt = 1704067200

        from datetime import datetime as _dt

        # First push: NEW→LEARNING, left=2
        ds1 = DirectionState(
            direction=Direction.RECOGNITION,
            due_at=datetime.combine(date.today(), time(4, 0), tzinfo=UTC),
            stability=1.0,
            difficulty=5.0,
            reps=1,
            lapses=0,
            state=SRSState.LEARNING,
            dirty_fsrs=True,
            anki_card_id=rec_cid,
            last_rating=3,
            left=2,
            prior_state=SRSState.NEW,
        )
        ds1.due_at = _dt.now(UTC) + timedelta(minutes=1)
        db.update_direction(guid, Direction.RECOGNITION, ds1)

        writer = OfflineWriter(anki_conn)
        sync = AnkiSync(
            db=db,
            _reader=FakeReader(),
            _writer=writer,
            _anki_col_crt=col_crt,
        )
        sync.sync_push()

        from app.srs.anki_mirror.protobuf_wire import find_varint_field

        row = anki_conn.execute("SELECT common FROM decks WHERE id = 1").fetchone()
        assert find_varint_field(bytes(row[0]), 4) == 1, "first push should bump"

        # Second push: user graded again, still in learning. prior_state STAYS new (sticky).
        ds2 = DirectionState(
            direction=Direction.RECOGNITION,
            due_at=datetime.combine(date.today(), time(4, 0), tzinfo=UTC),
            stability=1.5,
            difficulty=5.0,
            reps=2,
            lapses=0,
            state=SRSState.LEARNING,
            dirty_fsrs=True,
            anki_card_id=rec_cid,
            last_rating=3,
            left=1,
            prior_state=SRSState.NEW,  # sticky
        )
        ds2.due_at = _dt.now(UTC) + timedelta(minutes=2)
        db.update_direction(guid, Direction.RECOGNITION, ds2)

        sync2 = AnkiSync(
            db=db,
            _reader=FakeReader(),
            _writer=writer,
            _anki_col_crt=col_crt,
        )
        sync2.sync_push()

        row = anki_conn.execute("SELECT common FROM decks WHERE id = 1").fetchone()
        # Counter should still be 1, not 2
        assert find_varint_field(bytes(row[0]), 4) == 1, "second push must NOT bump again"

    def test_sync_push_counts_zero_for_review_push_with_prior_history(self):
        """Recompute correctly excludes a review-state push when the card was
        already first-graded on a prior day.
        """
        db = _make_tt_db()
        guid, _, rec_cid, _ = _add_banka_with_anki_ids(db)
        anki_conn = _make_anki_with_decks()
        _seed_note_and_cards(anki_conn, rec_cid=rec_cid, queue=2, card_type=2)

        # Card was already graded prior to today.
        today_4am_ms = int(_local_today_4am().timestamp() * 1000)
        anki_conn.execute(
            "INSERT INTO revlog (id, cid, usn, ease, ivl, lastIvl, factor, time, type) "
            "VALUES (?, ?, -1, 3, 10, 0, 2500, 1000, 0)",
            (today_4am_ms - 100000, rec_cid),
        )
        anki_conn.commit()

        col_crt = 1704067200
        ds = DirectionState(
            direction=Direction.RECOGNITION,
            due_at=datetime.combine(date.today() + timedelta(days=10), time(4, 0), tzinfo=UTC),
            stability=10.0,
            difficulty=4.8,
            reps=3,
            lapses=0,
            state=SRSState.REVIEW,
            dirty_fsrs=True,
            anki_card_id=rec_cid,
            last_rating=3,
            prior_state=SRSState.REVIEW,
        )
        db.update_direction(guid, Direction.RECOGNITION, ds)

        writer = FakeWriter()
        sync = AnkiSync(
            db=db,
            _reader=FakeReader(),
            _writer=writer,
            _anki_col_crt=col_crt,
        )
        sync.sync_push()

        row = anki_conn.execute("SELECT common FROM decks WHERE id = 1").fetchone()
        from app.srs.anki_mirror.protobuf_wire import find_varint_field

        assert find_varint_field(bytes(row[0]), 4) is None

    def test_sync_push_skips_recompute_when_writer_lacks_methods(self):
        """Writer missing list_decks_with_revlog_today → recompute is no-op (covers early return)."""
        db = _make_tt_db()
        col_crt = 1704067200

        class BareWriter:
            pass

        writer = BareWriter()
        sync = AnkiSync(
            db=db,
            _reader=FakeReader(),
            _writer=writer,
            _anki_col_crt=col_crt,
        )
        # Should not raise despite the writer lacking all three required methods.
        sync.sync_push()
        # No assertion needed — the test passes if no exception is raised;
        # the hasattr guard in _recompute_anki_studied_today_all_decks returns early.


# ── Layer 70: push carries FSRS memory state ───────────────────────────────────


def _mark_dirty_graded(
    db: SRSDatabase,
    guid: str,
    *,
    state: SRSState = SRSState.REVIEW,
    stability: float = 18.2671,
    difficulty: float = 8.883,
    reps: int = 12,
    last_review: datetime | None = None,
    left: int | None = None,
    anki_card_id: int = 90010,
) -> DirectionState:
    """Seed a TT-graded (dirty) direction with an explicit last_review."""
    if last_review is None:
        last_review = datetime.now(UTC) - timedelta(hours=2)
    ds = DirectionState(
        direction=Direction.RECOGNITION,
        due_at=last_review + timedelta(days=27),
        stability=stability,
        difficulty=difficulty,
        reps=reps,
        lapses=2,
        state=state,
        dirty_fsrs=True,
        anki_card_id=anki_card_id,
        last_review=last_review,
        last_review_time_ms=int(last_review.timestamp() * 1000),
        last_rating=3,
        left=left,
    )
    db.update_direction(guid, Direction.RECOGNITION, ds)
    return ds


def _memory_state_calls(writer: FakeWriter) -> list[tuple]:
    return [c for c in writer.calls if c[0] == "update_card_memory_state"]


class TestPushMemoryStateLayer70:
    """Every TT grade push must carry the post-grade FSRS memory state.

    The cid=428 loss (2026-06-10): push wrote scheduling + revlog but not
    ``cards.data``, so Anki's s/d/lrt went stale and the subsequent pull
    reverted TT's grade with them. ``update_card_memory_state`` closes the
    push half; the pull recency guard closes the pull half.
    """

    def test_review_grade_pushes_memory_state(self):
        db = _make_tt_db()
        guid, _, rec_cid, _ = _add_banka_with_anki_ids(db)
        ds = _mark_dirty_graded(db, guid, anki_card_id=rec_cid)

        writer = FakeWriter()
        AnkiSync(_anki_col_crt=local_col_crt(), db=db, _reader=FakeReader(), _writer=writer).sync_push()

        calls = _memory_state_calls(writer)
        assert len(calls) == 1
        _, cid, stability, difficulty, lrt_secs, dr = calls[0]
        assert cid == rec_cid
        assert stability == 18.2671
        assert difficulty == 8.883
        assert lrt_secs == int(ds.last_review.timestamp())
        assert dr is not None  # desired_retention threaded from FSRS params

    def test_relearning_grade_pushes_memory_state(self):
        """The 428 arc shape: a relearning-step grade must also carry memory state."""
        db = _make_tt_db()
        guid, _, rec_cid, _ = _add_banka_with_anki_ids(db)
        _mark_dirty_graded(db, guid, state=SRSState.RELEARNING, stability=1.8681, left=1001, anki_card_id=rec_cid)

        writer = FakeWriter()
        AnkiSync(_anki_col_crt=local_col_crt(), db=db, _reader=FakeReader(), _writer=writer).sync_push()

        assert "set_learning_state" in writer.action_names()
        calls = _memory_state_calls(writer)
        assert len(calls) == 1
        assert calls[0][2] == 1.8681

    def test_anki_ahead_defer_skips_memory_state(self):
        """When push defers to Anki (anki_ahead), TT's memory state must NOT be pushed."""
        db = _make_tt_db()
        guid, _, rec_cid, _ = _add_banka_with_anki_ids(db)
        ds = _mark_dirty_graded(db, guid, state=SRSState.RELEARNING, left=1001, anki_card_id=rec_cid)
        # Strip last_review so the Layer-69 recency rescue cannot fire.
        db.update_direction(guid, Direction.RECOGNITION, replace(ds, last_review=None, last_review_time_ms=0))

        writer = FakeWriter()
        writer.current_states[rec_cid] = {"queue": 2, "type": 2, "left": 0, "mod": 1}
        AnkiSync(_anki_col_crt=local_col_crt(), db=db, _reader=FakeReader(), _writer=writer).sync_push()

        assert _memory_state_calls(writer) == []

    def test_dry_run_skips_memory_state(self):
        db = _make_tt_db()
        guid, _, rec_cid, _ = _add_banka_with_anki_ids(db)
        _mark_dirty_graded(db, guid, anki_card_id=rec_cid)

        writer = FakeWriter()
        AnkiSync(_anki_col_crt=local_col_crt(), db=db, _reader=FakeReader(), _writer=writer).sync_push(dry_run=True)

        assert _memory_state_calls(writer) == []

    def test_new_reset_skips_memory_state(self):
        """A reset-to-NEW push (forget) carries no grade — no memory state write."""
        db = _make_tt_db()
        guid, _, rec_cid, _ = _add_banka_with_anki_ids(db)
        ds = DirectionState(
            direction=Direction.RECOGNITION,
            due_at=datetime.now(UTC),
            stability=1.0,
            difficulty=5.0,
            reps=0,
            lapses=0,
            state=SRSState.NEW,
            dirty_fsrs=True,
            anki_card_id=rec_cid,
        )
        db.update_direction(guid, Direction.RECOGNITION, ds)

        writer = FakeWriter()
        AnkiSync(_anki_col_crt=local_col_crt(), db=db, _reader=FakeReader(), _writer=writer).sync_push()

        assert _memory_state_calls(writer) == []

    def test_reps_zero_non_force_skips_memory_state(self):
        """reps=0 non-KNOWN direction: nothing graded yet — no memory state write."""
        db = _make_tt_db()
        guid, _, rec_cid, _ = _add_banka_with_anki_ids(db)
        ds = _mark_dirty_graded(db, guid, reps=0, anki_card_id=rec_cid)
        db.update_direction(guid, Direction.RECOGNITION, replace(ds, reps=0))

        writer = FakeWriter()
        AnkiSync(_anki_col_crt=local_col_crt(), db=db, _reader=FakeReader(), _writer=writer).sync_push()

        assert _memory_state_calls(writer) == []

    def test_schema_too_new_skips_memory_state(self):
        """Unknown newer Anki schema: don't write data (same guard as force_fsrs)."""
        db = _make_tt_db()
        guid, _, rec_cid, _ = _add_banka_with_anki_ids(db)
        _mark_dirty_graded(db, guid, anki_card_id=rec_cid)

        writer = FakeWriter()
        sync = AnkiSync(_anki_col_crt=local_col_crt(), db=db, _reader=FakeReader(), _writer=writer)
        sync._anki_col_ver = 99
        sync.sync_push()

        assert _memory_state_calls(writer) == []
        assert "write_revlog" in writer.action_names()  # revlog still pushed

    def test_last_review_none_pushes_null_lrt(self):
        """A graded direction with no last_review pushes s/d without lrt."""
        db = _make_tt_db()
        guid, _, rec_cid, _ = _add_banka_with_anki_ids(db)
        ds = _mark_dirty_graded(db, guid, anki_card_id=rec_cid)
        db.update_direction(guid, Direction.RECOGNITION, replace(ds, last_review=None, last_review_time_ms=0))

        writer = FakeWriter()
        AnkiSync(_anki_col_crt=local_col_crt(), db=db, _reader=FakeReader(), _writer=writer).sync_push()

        calls = _memory_state_calls(writer)
        assert len(calls) == 1
        assert calls[0][4] is None  # last_review_secs


class TestOfflineWriterUpdateCardMemoryState:
    """Merge-update of cards.data: unrelated keys survive (pos/decay/dr)."""

    def _make_conn(self, data: str = ""):
        conn = sqlite3.connect(":memory:")
        conn.execute(
            "CREATE TABLE cards (id INTEGER PRIMARY KEY, ivl INTEGER, factor INTEGER, data TEXT, mod INTEGER, usn INTEGER)"
        )
        conn.execute("CREATE TABLE col (id INTEGER PRIMARY KEY, mod INTEGER, ls INTEGER)")
        conn.execute("INSERT INTO col VALUES (1, 0, 0)")
        conn.execute("INSERT INTO cards (id, ivl, factor, data, mod, usn) VALUES (12345, 0, 0, ?, 0, 5)", (data,))
        conn.commit()
        return conn

    def _data(self, conn) -> dict:
        return json.loads(conn.execute("SELECT data FROM cards WHERE id = 12345").fetchone()[0])

    def test_merge_preserves_unrelated_keys(self):
        conn = self._make_conn('{"pos": 872, "dr": 0.86, "decay": 0.5, "s": 8.2442, "d": 8.385, "lrt": 111}')
        OfflineWriter(conn).update_card_memory_state(
            12345, stability=18.2671, difficulty=8.883, last_review_secs=222, desired_retention=0.9
        )
        data = self._data(conn)
        assert data["s"] == 18.2671
        assert data["d"] == 8.883
        assert data["lrt"] == 222
        assert data["pos"] == 872  # preserved
        assert data["decay"] == 0.5  # preserved
        assert data["dr"] == 0.86  # existing dr NOT overwritten

    def test_marks_row_and_col_dirty(self):
        conn = self._make_conn("{}")
        OfflineWriter(conn).update_card_memory_state(12345, stability=2.5, difficulty=6.1, last_review_secs=222)
        row = conn.execute("SELECT usn, mod FROM cards WHERE id = 12345").fetchone()
        assert row[0] == -1
        assert row[1] > 0
        assert conn.execute("SELECT mod FROM col").fetchone()[0] > 0

    def test_empty_data_gets_full_memory_state(self):
        conn = self._make_conn("")
        OfflineWriter(conn).update_card_memory_state(
            12345, stability=2.5, difficulty=6.1, last_review_secs=222, desired_retention=0.9
        )
        data = self._data(conn)
        assert data == {"s": 2.5, "d": 6.1, "lrt": 222, "dr": 0.9}

    def test_no_desired_retention_no_dr_key(self):
        conn = self._make_conn("{}")
        OfflineWriter(conn).update_card_memory_state(12345, stability=2.5, difficulty=6.1, last_review_secs=222)
        assert "dr" not in self._data(conn)

    def test_no_last_review_no_lrt_key(self):
        conn = self._make_conn("{}")
        OfflineWriter(conn).update_card_memory_state(12345, stability=2.5, difficulty=6.1)
        assert "lrt" not in self._data(conn)

    def test_malformed_data_treated_as_empty(self):
        conn = self._make_conn("not json{")
        OfflineWriter(conn).update_card_memory_state(12345, stability=2.5, difficulty=6.1, last_review_secs=222)
        assert self._data(conn) == {"s": 2.5, "d": 6.1, "lrt": 222}

    def test_non_dict_data_treated_as_empty(self):
        conn = self._make_conn("[1, 2]")
        OfflineWriter(conn).update_card_memory_state(12345, stability=2.5, difficulty=6.1, last_review_secs=222)
        assert self._data(conn) == {"s": 2.5, "d": 6.1, "lrt": 222}

    def test_missing_card_is_noop(self):
        conn = self._make_conn("{}")
        OfflineWriter(conn).update_card_memory_state(99999, stability=2.5, difficulty=6.1)
        assert self._data(conn) == {}  # untouched


# ── TestPerGradeRevlogPush ────────────────────────────────────────────────────


class TestPerGradeRevlogPush:
    """Guardrail tests for per-grade tt_revlog row push (MED-LOW parity fix).

    When TT grades a card twice between syncs (e.g. a lapse then a relearn
    step), the old collapsed-per-direction approach wrote ONE revlog row
    reflecting only the latest state. The fix pushes each unpushed tt_revlog
    row verbatim at its own grade-time id.
    """

    def _seed_tt_revlog_rows(self, db, coll_id, anki_card_id):
        """Insert two tt_revlog rows for the same card: a lapse (type=1,
        button_chosen=1) followed by a relearn step (type=2, button_chosen=3).
        Returns (lapse_id, relearn_id)."""
        from app.models.srs_item import Direction, RevlogRow

        lapse_ms = int(datetime(2026, 7, 10, 13, 49, 0, tzinfo=UTC).timestamp() * 1000)
        relearn_ms = int(datetime(2026, 7, 10, 15, 52, 0, tzinfo=UTC).timestamp() * 1000)
        db.append_revlog(
            RevlogRow(
                id=lapse_ms,
                collocation_id=coll_id,
                direction=Direction.RECOGNITION,
                button_chosen=1,
                interval=-600,
                last_interval=10,
                factor=0,
                taken_millis=2500,
                review_kind=1,
                anki_card_id=anki_card_id,
            )
        )
        db.append_revlog(
            RevlogRow(
                id=relearn_ms,
                collocation_id=coll_id,
                direction=Direction.RECOGNITION,
                button_chosen=3,
                interval=-60,
                last_interval=-600,
                factor=0,
                taken_millis=1800,
                review_kind=2,
                anki_card_id=anki_card_id,
            )
        )
        return lapse_ms, relearn_ms

    def test_two_grades_pushes_both_revlog_rows(self):
        """Unit: two TT grades between syncs (lapse + relearn step) → push
        writes BOTH revlog rows at their exact grade-time ids with
        tt_revlog-verbatim values."""
        db = _make_tt_db()
        guid, _, rec_cid, _ = _add_banka_with_anki_ids(db)
        coll_id = db.get_collocation_id_by_guid(guid)
        assert coll_id is not None
        lapse_ms, relearn_ms = self._seed_tt_revlog_rows(db, coll_id, rec_cid)

        # Mark direction dirty so sync_push fires
        ds = DirectionState(
            direction=Direction.RECOGNITION,
            due_at=datetime.now(UTC) + timedelta(minutes=10),
            stability=0.5,
            difficulty=5.5,
            reps=4,
            lapses=1,
            state=SRSState.RELEARNING,
            dirty_fsrs=True,
            anki_card_id=rec_cid,
            last_rating=3,
            left=1001,
            prior_state=SRSState.REVIEW,
            prior_left=None,
            prior_stability=10.0,
        )
        db.update_direction(guid, Direction.RECOGNITION, ds)

        anki_conn = _make_anki_full_db()
        _seed_note_and_cards(anki_conn, rec_cid=rec_cid, queue=1, card_type=3, due=0, ivl=-600)
        anki_conn.execute("UPDATE cards SET left = 1001 WHERE id = ?", (rec_cid,))
        anki_conn.commit()

        writer = OfflineWriter(anki_conn)
        AnkiSync(_anki_col_crt=col_crt_of(anki_conn), db=db, _reader=FakeReader(), _writer=writer).sync_push()

        rows = sorted(
            anki_conn.execute("SELECT id, cid, ease, ivl, lastIvl, type FROM revlog").fetchall(),
            key=lambda r: r["id"],
        )
        assert len(rows) == 2, f"Expected 2 revlog rows, got {len(rows)}"

        # Row 0: the lapse (type=1, button_chosen=1) at its exact grade-time id
        assert rows[0]["id"] == lapse_ms
        assert rows[0]["cid"] == rec_cid
        assert rows[0]["ease"] == 1
        assert rows[0]["type"] == 1  # review_kind from tt_revlog
        assert rows[0]["lastIvl"] == 10  # last_interval from tt_revlog

        # Row 1: the relearn step (type=2, button_chosen=3) at its exact grade-time id
        assert rows[1]["id"] == relearn_ms
        assert rows[1]["ease"] == 3
        assert rows[1]["type"] == 2  # review_kind from tt_revlog
        assert rows[1]["ivl"] == -60  # interval from tt_revlog

    def test_reps_lapses_bumped_by_row_count(self):
        """Reps bumps by total rows inserted; lapses bumps by rows where
        review_kind=1 AND button_chosen=1.

        Set card's reps=10, lapses=3 directly after seeding so the assertions
        are NOT inside the MAX(reps+bump, ds.reps) floor's shadow — the test
        would stay green if the bump regressed to once-per-push."""
        db = _make_tt_db()
        guid, _, rec_cid, _ = _add_banka_with_anki_ids(db)
        coll_id = db.get_collocation_id_by_guid(guid)
        self._seed_tt_revlog_rows(db, coll_id, rec_cid)

        ds = DirectionState(
            direction=Direction.RECOGNITION,
            due_at=datetime.now(UTC) + timedelta(minutes=10),
            stability=0.5,
            difficulty=5.5,
            reps=4,
            lapses=1,
            state=SRSState.RELEARNING,
            dirty_fsrs=True,
            anki_card_id=rec_cid,
            last_rating=3,
            left=1001,
            prior_state=SRSState.REVIEW,
            prior_left=None,
            prior_stability=10.0,
        )
        db.update_direction(guid, Direction.RECOGNITION, ds)

        anki_conn = _make_anki_full_db()
        _seed_note_and_cards(anki_conn, rec_cid=rec_cid, queue=1, card_type=3, due=0, ivl=-600)
        anki_conn.execute(
            "UPDATE cards SET left = 1001, reps = 10, lapses = 3 WHERE id = ?",
            (rec_cid,),
        )
        anki_conn.commit()

        writer = OfflineWriter(anki_conn)
        AnkiSync(_anki_col_crt=col_crt_of(anki_conn), db=db, _reader=FakeReader(), _writer=writer).sync_push()

        card = anki_conn.execute("SELECT reps, lapses FROM cards WHERE id=?", (rec_cid,)).fetchone()
        # 2 rows inserted → reps = 10 + 2 = 12; 1 lapse row → lapses = 3 + 1 = 4
        assert card["reps"] == 12, f"Expected reps=12, got {card['reps']}"
        assert card["lapses"] == 4, f"Expected lapses=4, got {card['lapses']}"

    def test_idempotent_repush_inserts_nothing_new(self):
        """Idempotency: re-running push inserts nothing new. The second push
        sees MAX(revlog.id) == relearn_ms, and get_unpushed_revlog_rows
        returns empty (both tt_revlog ids ≤ the watermark)."""
        db = _make_tt_db()
        guid, _, rec_cid, _ = _add_banka_with_anki_ids(db)
        coll_id = db.get_collocation_id_by_guid(guid)
        lapse_ms, relearn_ms = self._seed_tt_revlog_rows(db, coll_id, rec_cid)

        ds = DirectionState(
            direction=Direction.RECOGNITION,
            due_at=datetime.now(UTC) + timedelta(minutes=10),
            stability=0.5,
            difficulty=5.5,
            reps=4,
            lapses=1,
            state=SRSState.RELEARNING,
            dirty_fsrs=True,
            anki_card_id=rec_cid,
            last_rating=3,
            left=1001,
            prior_state=SRSState.REVIEW,
            prior_left=None,
            prior_stability=10.0,
        )
        db.update_direction(guid, Direction.RECOGNITION, ds)

        anki_conn = _make_anki_full_db()
        _seed_note_and_cards(anki_conn, rec_cid=rec_cid, queue=1, card_type=3, due=0, ivl=-600)
        anki_conn.execute("UPDATE cards SET left = 1001 WHERE id = ?", (rec_cid,))
        anki_conn.commit()

        writer = OfflineWriter(anki_conn)
        AnkiSync(_anki_col_crt=col_crt_of(anki_conn), db=db, _reader=FakeReader(), _writer=writer).sync_push()

        count_after_first = anki_conn.execute("SELECT COUNT(*) FROM revlog").fetchone()[0]
        assert count_after_first == 2

        # Re-push: the direction was cleaned, so list_dirty yields nothing.
        # But even if it didn't, MAX(revlog.id) == relearn_ms blocks re-insertion.
        AnkiSync(_anki_col_crt=col_crt_of(anki_conn), db=db, _reader=FakeReader(), _writer=writer).sync_push()
        count_after_second = anki_conn.execute("SELECT COUNT(*) FROM revlog").fetchone()[0]
        assert count_after_second == 2, (
            f"Second push must not insert new revlog rows: {count_after_first} → {count_after_second}"
        )

    def test_outcome_reviews_today_parity(self):
        """Outcome: after push, count_reviews_today_for_deck (Anki-side) ==
        count_reviews_completed_today (TT-side) for the same day.

        Seeds TWO same-day review grades on the same card (both review_kind=1,
        last_interval >= 1) so the test passes ONLY with the per-row mechanism
        — it would stay green with the old single-row approach disabled."""
        from app.models.srs_item import RevlogRow

        db = _make_tt_db()
        guid, _, rec_cid, _ = _add_banka_with_anki_ids(db)
        coll_id = db.get_collocation_id_by_guid(guid)

        # Anchor both rows INSIDE today's Anki day ([04:00 local, +1d)) rather
        # than at wall-clock now: in the [04:00, 05:00) local band `now - 1h`
        # precedes the 4 AM rollover, reads as YESTERDAY's Anki day, and the
        # count drops to 1. The window start is inclusive on both sides, so
        # day_start and day_start+10min both count at every wall-clock hour.
        day_start = anki_day_anchor(anki_today())
        earlier_ms = int(day_start.timestamp() * 1000)
        now_ms = int((day_start + timedelta(minutes=10)).timestamp() * 1000)

        # Two interday review rows (both count for review_today on both sides)
        for ms, bc in [(earlier_ms, 3), (now_ms, 3)]:
            db.append_revlog(
                RevlogRow(
                    id=ms,
                    collocation_id=coll_id,
                    direction=Direction.RECOGNITION,
                    button_chosen=bc,
                    interval=15,
                    last_interval=10,
                    factor=0,
                    taken_millis=1500,
                    review_kind=1,
                    anki_card_id=rec_cid,
                )
            )

        ds = DirectionState(
            direction=Direction.RECOGNITION,
            due_at=datetime.now(UTC) + timedelta(days=15),
            stability=15.0,
            difficulty=3.0,
            reps=3,
            lapses=0,
            state=SRSState.REVIEW,
            dirty_fsrs=True,
            anki_card_id=rec_cid,
            last_rating=3,
            last_review=datetime.now(UTC),
            prior_state=SRSState.REVIEW,
            prior_left=None,
            prior_stability=10.0,
        )
        db.update_direction(guid, Direction.RECOGNITION, ds)

        anki_conn = _make_anki_with_decks()
        _seed_note_and_cards(anki_conn, rec_cid=rec_cid, queue=2, card_type=2, due=10, ivl=15)

        col_crt = 1704067200
        writer = OfflineWriter(anki_conn)
        sync = AnkiSync(db=db, _reader=FakeReader(), _writer=writer, _anki_col_crt=col_crt)
        sync.sync_push()

        # TT-side count — anki_today() names the Anki day, matching the
        # _local_today_4am() anchor below (both normalize to the active 4 AM
        # rollover, so the calendar day yields the same window either way).
        today = anki_today()
        tt_count = db.count_reviews_completed_today(today)

        # Anki-side count (recompute from revlog)
        today_4am_ms = int(_local_today_4am().timestamp() * 1000)
        anki_count = writer.count_reviews_today_for_deck(1, today_4am_ms)

        assert tt_count == 2, f"TT should see 2 reviews today, got {tt_count}"
        assert anki_count == 2, f"Anki should see 2 reviews today, got {anki_count}"
        assert tt_count == anki_count, f"Review count parity failed: TT={tt_count}, Anki={anki_count}"

    def test_max_revlog_id_for_card_returns_zero_when_empty(self):
        """max_revlog_id_for_card returns 0 for a card with no revlog rows."""
        conn = _make_anki_full_db()
        _seed_note_and_cards(conn, rec_cid=90010)
        writer = OfflineWriter(conn)
        assert writer.max_revlog_id_for_card(90010) == 0

    def test_max_revlog_id_for_card_returns_max(self):
        """max_revlog_id_for_card returns the highest revlog id for a card."""
        conn = _make_anki_full_db()
        _seed_note_and_cards(conn, rec_cid=90010)
        conn.execute(
            "INSERT INTO revlog (id, cid, usn, ease, ivl, lastIvl, factor, time, type) "
            "VALUES (1000, 90010, -1, 3, 7, 7, 2500, 1500, 1)"
        )
        conn.execute(
            "INSERT INTO revlog (id, cid, usn, ease, ivl, lastIvl, factor, time, type) "
            "VALUES (3000, 90010, -1, 3, 7, 7, 2500, 1500, 1)"
        )
        conn.commit()
        writer = OfflineWriter(conn)
        assert writer.max_revlog_id_for_card(90010) == 3000

    def test_get_unpushed_revlog_rows(self):
        """get_unpushed_revlog_rows returns rows with id > after_id."""
        from app.models.srs_item import RevlogRow

        db = _make_tt_db()
        guid, _, rec_cid, _ = _add_banka_with_anki_ids(db)
        coll_id = db.get_collocation_id_by_guid(guid)

        row1_ms = 1000
        row2_ms = 2000
        row3_ms = 3000
        for ms, bc, rk in [(row1_ms, 3, 1), (row2_ms, 1, 1), (row3_ms, 3, 2)]:
            db.append_revlog(
                RevlogRow(
                    id=ms,
                    collocation_id=coll_id,
                    direction=Direction.RECOGNITION,
                    button_chosen=bc,
                    interval=7,
                    last_interval=5 if rk == 1 else -60,
                    factor=0,
                    taken_millis=1500,
                    review_kind=rk,
                    anki_card_id=rec_cid,
                )
            )

        # After id=1000 → rows 2000 and 3000 are unpushed
        rows = db.get_unpushed_revlog_rows(coll_id, Direction.RECOGNITION, 1000)
        assert len(rows) == 2
        assert rows[0].id == 2000
        assert rows[1].id == 3000

        # After id=2500 → only row 3000 is unpushed
        rows = db.get_unpushed_revlog_rows(coll_id, Direction.RECOGNITION, 2500)
        assert len(rows) == 1
        assert rows[0].id == 3000

        # After id=3000 → nothing unpushed
        rows = db.get_unpushed_revlog_rows(coll_id, Direction.RECOGNITION, 3000)
        assert len(rows) == 0

    def test_push_revlog_skips_when_anki_card_id_is_none(self):
        """_push_revlog_for_direction returns immediately when
        ds.anki_card_id is None (card not yet created in Anki)."""
        db = _make_tt_db()
        guid, _, _, _ = _add_banka_with_anki_ids(db)
        writer = FakeWriter()
        sync = AnkiSync(_anki_col_crt=local_col_crt(), db=db, _reader=FakeReader(), _writer=writer)

        ds = DirectionState(
            direction=Direction.RECOGNITION,
            anki_card_id=None,
            reps=3,
            lapses=0,
            state=SRSState.REVIEW,
            stability=10.0,
            difficulty=4.8,
            due_at=datetime.combine(date.today() + timedelta(days=10), time(4, 0), tzinfo=UTC),
            last_rating=3,
        )
        sync._push_revlog_for_direction(guid, Direction.RECOGNITION, ds)
        # No write_revlog calls — early return
        assert not any(c[0] == "write_revlog" for c in writer.calls)

    def test_push_revlog_skips_when_coll_id_is_none(self):
        """_push_revlog_for_direction returns immediately when
        get_collocation_id_by_guid returns None (orphaned GUID)."""
        db = _make_tt_db()
        writer = FakeWriter()
        sync = AnkiSync(_anki_col_crt=local_col_crt(), db=db, _reader=FakeReader(), _writer=writer)

        ds = DirectionState(
            direction=Direction.RECOGNITION,
            anki_card_id=99999,
            reps=3,
            lapses=0,
            state=SRSState.REVIEW,
            stability=10.0,
            difficulty=4.8,
            due_at=datetime.combine(date.today() + timedelta(days=10), time(4, 0), tzinfo=UTC),
            last_rating=3,
        )
        sync._push_revlog_for_direction("nonexistent-guid", Direction.RECOGNITION, ds)
        assert not any(c[0] == "write_revlog" for c in writer.calls)


class TestSyncPushImage:
    """Step 7: a TT-side image swap/removal pushes the Anki note's Image field.

    Mirrors the sentence-audio copy-alongside-field precedent so the media-refresh
    collapse (which runs later in run_full_sync) sees the new file referenced and
    keeps it instead of reverting the swap.
    """

    def test_dirty_image_pushes_image_field_and_copies_media(self, tmp_path, monkeypatch):
        import app.plugins.anki_sync.sync as sync_mod

        monkeypatch.setattr(sync_mod, "_MEDIA_DIR", tmp_path)
        db = _make_tt_db()
        guid, note_id, *_ = _add_banka_with_anki_ids(db)
        coll_id = db.get_collocation_id_by_guid(guid)
        (tmp_path / "img_banka_ab12cd34.jpg").write_bytes(b"jpeg-bytes")
        db.add_media(
            collocation_id=coll_id,
            kind="image",
            filename="img_banka_ab12cd34.jpg",
            path=str(tmp_path / "img_banka_ab12cd34.jpg"),
            anki_filename="img_banka_ab12cd34.jpg",
            sha256="deadbeef",
            size_bytes=10,
        )
        db.set_dirty_fields(guid, "image")

        writer = FakeWriter()
        AnkiSync(_anki_col_crt=local_col_crt(), db=db, _reader=FakeReader(), _writer=writer).sync_push()

        call = next(c for c in writer.calls if c[0] == "update_note_fields")
        assert call[1] == note_id
        assert call[2]["Image"] == '<img src="img_banka_ab12cd34.jpg">'
        # FakeWriter records store_media_file as (name, len(data)); the bytes came
        # from _MEDIA_DIR/<filename> (b"jpeg-bytes", 10 bytes).
        assert ("store_media_file", "img_banka_ab12cd34.jpg", 10) in writer.calls
        assert db.get_dirty_fields(guid) == ""

    def test_dirty_image_removal_writes_empty_field_and_skips_copy(self):
        db = _make_tt_db()
        guid, note_id, *_ = _add_banka_with_anki_ids(db)
        # No image media row → get_image_filename returns None: this is a removal.
        db.set_dirty_fields(guid, "image")

        writer = FakeWriter()
        AnkiSync(_anki_col_crt=local_col_crt(), db=db, _reader=FakeReader(), _writer=writer).sync_push()

        call = next(c for c in writer.calls if c[0] == "update_note_fields")
        assert call[2]["Image"] == ""
        assert "store_media_file" not in writer.action_names()
        assert db.get_dirty_fields(guid) == ""

    def test_dirty_image_dry_run_preserves_flag_and_writes_nothing(self, tmp_path, monkeypatch):
        import app.plugins.anki_sync.sync as sync_mod

        monkeypatch.setattr(sync_mod, "_MEDIA_DIR", tmp_path)
        db = _make_tt_db()
        guid, *_ = _add_banka_with_anki_ids(db)
        coll_id = db.get_collocation_id_by_guid(guid)
        (tmp_path / "img_x.jpg").write_bytes(b"x")
        db.add_media(
            collocation_id=coll_id,
            kind="image",
            filename="img_x.jpg",
            path=str(tmp_path / "img_x.jpg"),
            anki_filename="img_x.jpg",
            sha256="x",
            size_bytes=1,
        )
        db.set_dirty_fields(guid, "image")

        writer = FakeWriter()
        AnkiSync(_anki_col_crt=local_col_crt(), db=db, _reader=FakeReader(), _writer=writer).sync_push(dry_run=True)

        assert "update_note_fields" not in writer.action_names()
        assert "store_media_file" not in writer.action_names()
        assert db.get_dirty_fields(guid) == "image"

    def _add_cloze(self, db) -> str:
        unit = SyntacticUnit(
            text="vsak",
            translation="every",
            word_count=1,
            difficulty=1,
            source="llm",
            lemma="vsak",
            card_type="cloze",
            source_sentence="Odprto je vsak dan",
        )
        db.add_collocation(unit, language_code="sl")
        item = db.get_collocation_by_lemma("vsak")
        db.set_anki_ids(item.guid, 7777, {Direction.PRODUCTION: 70001})
        return item.guid

    def test_cloze_stray_image_flag_is_discarded_not_pushed(self):
        db = _make_tt_db()
        guid = self._add_cloze(db)
        db.set_dirty_fields(guid, "image")

        writer = FakeWriter()
        AnkiSync(_anki_col_crt=local_col_crt(), db=db, _reader=FakeReader(), _writer=writer).sync_push()

        # Cloze notes have no Image field: nothing is pushed, but the stray flag
        # is dropped so it can't pin dirty_fields across every future sync.
        assert "update_note_fields" not in writer.action_names()
        assert db.get_dirty_fields(guid) == ""

    def test_cloze_stray_image_flag_preserved_on_dry_run(self):
        db = _make_tt_db()
        guid = self._add_cloze(db)
        db.set_dirty_fields(guid, "image")

        writer = FakeWriter()
        AnkiSync(_anki_col_crt=local_col_crt(), db=db, _reader=FakeReader(), _writer=writer).sync_push(dry_run=True)

        assert db.get_dirty_fields(guid) == "image"

    def test_pushed_image_reference_survives_media_refresh(self, tmp_path):
        """The <img src="FNAME"> the push writes keeps the TT image row alive
        through the media-refresh collapse — the reason the push must update the
        Anki Image field alongside the media copy (step 7's core contract)."""
        import hashlib

        from app.plugins.anki_sync.import_seed import _refresh_media_for_collocation

        db = _make_tt_db()
        guid, *_ = _add_banka_with_anki_ids(db)
        coll_id = db.get_collocation_id_by_guid(guid)
        data = b"the-swapped-image"
        fname = "img_banka_swapped.jpg"
        db.add_media(
            collocation_id=coll_id,
            kind="image",
            filename=fname,
            path=f"media/{fname}",
            anki_filename=fname,
            sha256=hashlib.sha256(data).hexdigest(),
            size_bytes=len(data),
        )
        anki_dir = tmp_path / "anki_media"
        anki_dir.mkdir()
        (anki_dir / fname).write_bytes(data)
        media_dir = tmp_path / "media"
        media_dir.mkdir()
        results = {"new_media": 0, "updated_media": 0, "unchanged_media": 0, "collapsed_media": 0}

        _refresh_media_for_collocation(anki_dir, [f'<img src="{fname}">'], coll_id, media_dir, db, results)

        assert db.get_image_filename(coll_id) == fname  # survived, not collapsed
        assert results["collapsed_media"] == 0

    def test_unreferenced_image_collapses_on_media_refresh(self, tmp_path):
        """The mirror: if the Anki note does NOT reference the TT image (what
        happens if the push is dropped), the media refresh collapses the row."""
        import hashlib

        from app.plugins.anki_sync.import_seed import _refresh_media_for_collocation

        db = _make_tt_db()
        guid, *_ = _add_banka_with_anki_ids(db)
        coll_id = db.get_collocation_id_by_guid(guid)
        data = b"orphaned-image"
        fname = "img_banka_orphan.jpg"
        db.add_media(
            collocation_id=coll_id,
            kind="image",
            filename=fname,
            path=f"media/{fname}",
            anki_filename=fname,
            sha256=hashlib.sha256(data).hexdigest(),
            size_bytes=len(data),
        )
        anki_dir = tmp_path / "anki_media"
        anki_dir.mkdir()
        media_dir = tmp_path / "media"
        media_dir.mkdir()
        results = {"new_media": 0, "updated_media": 0, "unchanged_media": 0, "collapsed_media": 0}

        # The note references no image — the swap was never pushed to Anki.
        _refresh_media_for_collocation(anki_dir, [""], coll_id, media_dir, db, results)

        assert db.get_image_filename(coll_id) is None  # collapsed
        assert results["collapsed_media"] == 1


class TestSyncPushAudio:
    """A vocab card's word audio that changed in TT reaches the Anki note.

    Audio used to reach Anki at exactly one moment, the mint. That was enough
    while every card got its audio there; it stopped being enough once metered
    TTS is rendered only for cards about to be seen (the audio pre-stage), and
    it was never enough for a repair — 690 Cebuano cards voiced in the wrong
    language (2026-10-06) had no path to a corrected ``Audio`` field.

    The same shape as ``TestSyncPushImage``: write the field AND copy the bytes,
    so the media refresh later in the sync finds the file referenced.
    """

    @staticmethod
    def _add_audio(db, coll_id, tmp_path, name="tts_banka_ab12cd34.mp3", kind="audio_tts"):
        (tmp_path / name).write_bytes(b"mp3-bytes")
        db.add_media(
            collocation_id=coll_id,
            kind=kind,
            filename=name,
            path=f"media/{name}",
            anki_filename=name,
            sha256="deadbeef",
            size_bytes=9,
        )

    def test_dirty_audio_pushes_the_audio_field_and_copies_the_file(self, tmp_path, monkeypatch):
        import app.plugins.anki_sync.sync as sync_mod

        monkeypatch.setattr(sync_mod, "_MEDIA_DIR", tmp_path)
        db = _make_tt_db()
        guid, note_id, *_ = _add_banka_with_anki_ids(db)
        self._add_audio(db, db.get_collocation_id_by_guid(guid), tmp_path)
        db.set_dirty_fields(guid, "audio")

        writer = FakeWriter()
        AnkiSync(_anki_col_crt=local_col_crt(), db=db, _reader=FakeReader(), _writer=writer).sync_push()

        call = next(c for c in writer.calls if c[0] == "update_note_fields")
        assert call[1] == note_id
        assert call[2] == {"Audio": "[sound:tts_banka_ab12cd34.mp3]"}
        assert ("store_media_file", "tts_banka_ab12cd34.mp3", 9) in writer.calls
        assert db.get_dirty_fields(guid) == ""

    def test_dirty_audio_with_no_tt_audio_clears_the_field(self):
        """A repair that drops wrong audio before the right audio exists."""
        db = _make_tt_db()
        guid, *_ = _add_banka_with_anki_ids(db)
        db.set_dirty_fields(guid, "audio")

        writer = FakeWriter()
        AnkiSync(_anki_col_crt=local_col_crt(), db=db, _reader=FakeReader(), _writer=writer).sync_push()

        call = next(c for c in writer.calls if c[0] == "update_note_fields")
        assert call[2] == {"Audio": ""}
        assert "store_media_file" not in writer.action_names()
        assert db.get_dirty_fields(guid) == ""

    def test_dry_run_keeps_the_flag_and_writes_nothing(self, tmp_path, monkeypatch):
        import app.plugins.anki_sync.sync as sync_mod

        monkeypatch.setattr(sync_mod, "_MEDIA_DIR", tmp_path)
        db = _make_tt_db()
        guid, *_ = _add_banka_with_anki_ids(db)
        self._add_audio(db, db.get_collocation_id_by_guid(guid), tmp_path)
        db.set_dirty_fields(guid, "audio")

        writer = FakeWriter()
        AnkiSync(_anki_col_crt=local_col_crt(), db=db, _reader=FakeReader(), _writer=writer).sync_push(dry_run=True)

        assert "update_note_fields" not in writer.action_names()
        assert "store_media_file" not in writer.action_names()
        assert db.get_dirty_fields(guid) == "audio"

    def test_a_notetype_without_an_audio_field_drops_the_flag_loudly(self, caplog):
        """An imported notetype TT cannot write audio into: the edit is dropped
        and said so, rather than pinning the flag across every future sync."""
        db = _make_tt_db()
        guid, note_id, *_ = _add_banka_with_anki_ids(db)
        db.set_dirty_fields(guid, "audio")

        class _NoAudioField(FakeWriter):
            def note_fields_by_role(self, note_id, *, language_code):
                return {"text": "Front", "translation": "Back"}

        writer = _NoAudioField()
        with caplog.at_level("WARNING"):
            AnkiSync(_anki_col_crt=local_col_crt(), db=db, _reader=FakeReader(), _writer=writer).sync_push()

        assert "update_note_fields" not in writer.action_names()
        assert db.get_dirty_fields(guid) == ""
        assert f"PUSH_FIELD_DROPPED nid={note_id} roles=audio" in caplog.text

    def test_the_pushed_audio_reference_survives_the_media_refresh(self, tmp_path):
        """What the field write is FOR: the refresh later in the same sync keeps
        a TT audio row only when the note references its file."""
        from app.plugins.anki_sync.import_seed import _refresh_media_for_collocation

        db = _make_tt_db()
        guid, *_ = _add_banka_with_anki_ids(db)
        coll_id = db.get_collocation_id_by_guid(guid)
        data = b"the-new-audio"
        fname = "tts_banka_ab12cd34.mp3"
        db.add_media(
            collocation_id=coll_id,
            kind="audio_tts",
            filename=fname,
            path=f"media/{fname}",
            anki_filename=fname,
            sha256=hashlib.sha256(data).hexdigest(),
            size_bytes=len(data),
        )
        anki_dir = tmp_path / "anki_media"
        anki_dir.mkdir()
        (anki_dir / fname).write_bytes(data)
        media_dir = tmp_path / "media"
        media_dir.mkdir()
        results = {"new_media": 0, "updated_media": 0, "unchanged_media": 0, "collapsed_media": 0}

        _refresh_media_for_collocation(anki_dir, [f"[sound:{fname}]"], coll_id, media_dir, db, results)
        assert db.get_audio_filename(coll_id) == fname
        assert results["collapsed_media"] == 0

        # The mirror: an unreferenced row is what the refresh removes.
        _refresh_media_for_collocation(anki_dir, [""], coll_id, media_dir, db, results)
        assert db.get_audio_filename(coll_id) is None


class TestMissingNoteDoesNotConsumeTheEdit(TestSyncPushImage):
    """tunatale-7p4f. `update_note_fields` returns silently when the note is
    absent from the collection being written — and peer-sync writes
    `tt_collection`, not the user's. The push used to clear `dirty_fields` and
    increment `notes_pushed` regardless, so the edit was destroyed and the
    report counted a write that never happened.
    """

    def test_writer_reports_false_for_a_missing_note(self, fake_anki_db):
        """The primitive: a write to an id that isn't there reports that it wrote
        nothing, rather than being indistinguishable from success."""
        import sqlite3

        from app.plugins.anki_sync.sync_writer import OfflineWriter

        conn = sqlite3.connect(fake_anki_db)
        conn.row_factory = sqlite3.Row
        writer = OfflineWriter(conn)

        assert writer.update_note_fields(999_999_999_999, {"Front": "x"}, language_code="sl") is False

    def test_missing_note_keeps_the_flag_and_is_not_counted(self):
        """The consequence: nothing reached Anki, so the edit stays pending and
        the report does not claim a push."""
        db = _make_tt_db()
        guid = self._add_cloze(db)
        db.set_dirty_fields(guid, "translation")

        writer = FakeWriter()
        writer.note_exists = False  # the note is absent from THIS collection

        report = AnkiSync(_anki_col_crt=local_col_crt(), db=db, _reader=FakeReader(), _writer=writer).sync_push()

        assert db.get_dirty_fields(guid) == "translation", "the edit must survive for a later sync"
        assert report.notes_pushed == 0, "a write that changed nothing is not a push"

    def test_present_note_still_clears_and_counts(self):
        """Control: the normal path is unchanged."""
        db = _make_tt_db()
        guid = self._add_cloze(db)
        db.set_dirty_fields(guid, "translation")

        writer = FakeWriter()
        report = AnkiSync(_anki_col_crt=local_col_crt(), db=db, _reader=FakeReader(), _writer=writer).sync_push()

        assert db.get_dirty_fields(guid) == ""
        assert report.notes_pushed == 1


class TestPushBranchCounters(TestSyncPushImage):
    """tunatale-7rx7. `notes_pushed` alone cannot tell "nothing to do" from
    "tried and nothing landed"; these counters can, and they are what reaches
    the persisted PUSH_FIELDS line."""

    def test_counters_split_the_branches(self):
        db = _make_tt_db()
        guid = self._add_cloze(db)
        db.set_dirty_fields(guid, "image")  # stray on a cloze: no field, flag dropped

        report = AnkiSync(_anki_col_crt=local_col_crt(), db=db, _reader=FakeReader(), _writer=FakeWriter()).sync_push()

        assert report.rows_considered == 1
        assert report.no_fields == 1
        assert report.stray_dropped == 1
        assert report.notes_pushed == 0
        assert report.write_noop == 0

    def test_write_noop_is_counted_separately_from_a_real_push(self):
        db = _make_tt_db()
        guid = self._add_cloze(db)
        db.set_dirty_fields(guid, "translation")

        writer = FakeWriter()
        writer.note_exists = False
        report = AnkiSync(_anki_col_crt=local_col_crt(), db=db, _reader=FakeReader(), _writer=writer).sync_push()

        assert report.rows_considered == 1
        assert report.write_noop == 1
        assert report.notes_pushed == 0
        assert report.no_fields == 0, "a field WAS built; the write is what did nothing"


class TestUpdateClozeText:
    """Rewriting a minted cloze's sentence in place (tunatale-keb0).

    The "try again" control in ``/review`` regenerates a cloze whose blank the
    learner found underdetermined. Rewriting the sentence is NOT a plain field
    write, because ``create_cloze_note`` derives three things from the cloze
    text — the note ``guid``, the sort field ``sfld``, and its checksum ``csum``
    — and ``update_note_fields`` writes none of them.

    Rewriting ``notes.guid`` is established practice here, not new ground:
    ``.claude/rules/anki-sync.md`` records that a guid rewrite "stays within
    incremental-sync territory", which is what the retired ``backfill_guids``
    migration did to every note in the deck. This does it to one note at a time.
    """

    @staticmethod
    def _cloze_conn():
        conn = _make_anki_full_db()
        conn.execute(
            "CREATE TABLE notetypes (id INTEGER PRIMARY KEY, name TEXT, mtime_secs INTEGER, usn INTEGER, config BLOB)"
        )
        conn.execute("CREATE TABLE fields (ntid INTEGER, ord INTEGER, name TEXT, config BLOB, PRIMARY KEY (ntid, ord))")
        conn.execute("INSERT INTO notetypes VALUES (100, 'Cloze', 0, 0, x'')")
        conn.execute("INSERT INTO fields VALUES (100, 0, 'Text', x''), (100, 1, 'Back Extra', x'')")
        _seed_note_and_cards(conn, mid=100, flds=("{{c1::han}} kommer i morgen", "<i>he</i>", "", "", "", "", ""))
        conn.commit()
        return conn

    def test_writes_text_guid_sfld_and_csum_together(self):
        """All four move as one, or the note is internally inconsistent."""
        from app.common.guid import compute_guid

        conn = self._cloze_conn()
        writer = OfflineWriter(conn)
        new_text = "Kari kommer i morgen. {{c1::Hun}} tar toget."

        assert writer.update_cloze_text(9001, new_text, language_code="no") is True

        row = conn.execute("SELECT flds, sfld, csum, guid, usn, mod FROM notes WHERE id=9001").fetchone()
        parts = row["flds"].split("\x1f")
        assert parts[0] == new_text
        assert parts[1] == "<i>he</i>", "Back Extra must survive untouched"
        assert row["sfld"] == new_text, "browser sort column would otherwise show the old sentence"
        assert row["csum"] == int(hashlib.sha1(new_text.encode()).hexdigest()[:8], 16)
        assert row["guid"] == compute_guid(new_text, "no", "")
        assert row["usn"] == -1
        assert row["mod"] > 100

    def test_guid_stays_derivable_so_a_later_mint_finds_the_note(self):
        """The duplicate guard in `create_cloze_note` must still match.

        It looks the note up by ``compute_guid(cloze_text, …)``. Leave the guid
        stale and a later cloze that produces this same sentence computes a guid
        nothing matches, and mints a SECOND note for text already in the deck.
        """
        from app.common.guid import compute_guid

        conn = self._cloze_conn()
        writer = OfflineWriter(conn)
        new_text = "Kari kommer i morgen. {{c1::Hun}} tar toget."
        writer.update_cloze_text(9001, new_text, language_code="no")

        found = conn.execute("SELECT id FROM notes WHERE guid = ?", (compute_guid(new_text, "no", ""),)).fetchone()
        assert found is not None and found["id"] == 9001

    def test_scheduling_and_review_history_are_untouched(self):
        """The whole reason for rewriting in place rather than re-minting."""
        conn = self._cloze_conn()
        before = [
            dict(r)
            for r in conn.execute("SELECT id, nid, due, ivl, queue, type, reps, lapses, factor FROM cards ORDER BY id")
        ]
        writer = OfflineWriter(conn)
        writer.update_cloze_text(9001, "Noe helt annet med {{c1::hun}} i.", language_code="no")
        after = [
            dict(r)
            for r in conn.execute("SELECT id, nid, due, ivl, queue, type, reps, lapses, factor FROM cards ORDER BY id")
        ]
        assert before == after

    def test_bumps_col_mod_but_never_col_usn(self):
        """anki-safety-core: bump `col.mod` after a write, NEVER set `col.usn = -1`."""
        conn = self._cloze_conn()
        conn.execute("UPDATE col SET usn = 7, mod = 100")
        conn.commit()
        writer = OfflineWriter(conn)
        writer.update_cloze_text(9001, "Noe med {{c1::hun}} i.", language_code="no")
        col = conn.execute("SELECT usn, mod FROM col").fetchone()
        assert col["usn"] == 7, "the sync anchor must survive (Layer 61)"
        assert col["mod"] > 100

    def test_absent_note_returns_false_and_writes_nothing(self):
        """Same contract as `update_note_fields` (tunatale-7p4f): the caller must be able to tell.

        During peer-sync the collection being written is `tt_collection`, and a
        note the user deleted there is recoverable state, not an error — but a
        silent success would let the caller clear the dirty flag for a write that
        never happened.
        """
        conn = self._cloze_conn()
        writer = OfflineWriter(conn)
        assert writer.update_cloze_text(999_999, "whatever {{c1::hun}}", language_code="no") is False
        row = conn.execute("SELECT flds FROM notes WHERE id=9001").fetchone()
        assert row["flds"].split("\x1f")[0] == "{{c1::han}} kommer i morgen"

    def test_refuses_text_that_would_collide_with_another_note(self):
        """Two notes sharing a guid is the GUID-collision hazard (Layer 33/35).

        `create_cloze_note` raises `DuplicateNoteError` rather than insert one;
        a rewrite has the same duty and must leave the note as it found it.
        """
        from app.common.guid import compute_guid

        conn = self._cloze_conn()
        other = "{{c1::hun}} er her"
        conn.execute(
            "INSERT INTO notes (id, guid, mid, mod, usn, tags, flds, sfld, csum, flags, data) "
            "VALUES (9002, ?, 100, 100, 0, '', ?, ?, 0, 0, '')",
            (compute_guid(other, "no", ""), f"{other}\x1f", other),
        )
        conn.commit()
        writer = OfflineWriter(conn)

        with pytest.raises(DuplicateNoteError):
            writer.update_cloze_text(9001, other, language_code="no")

        row = conn.execute("SELECT flds FROM notes WHERE id=9001").fetchone()
        assert row["flds"].split("\x1f")[0] == "{{c1::han}} kommer i morgen"

    def test_rewriting_a_note_to_its_own_text_is_a_noop_not_a_collision(self):
        """Idempotency: the note's own guid must not read as somebody else's."""
        conn = self._cloze_conn()
        writer = OfflineWriter(conn)
        same = "{{c1::han}} kommer i morgen"
        assert writer.update_cloze_text(9001, same, language_code="no") is True


class TestClozeSentenceRewritePush:
    """A regenerated cloze sentence reaches Anki through `update_cloze_text` (tunatale-keb0).

    The push path already built a ``Text`` field when ``source_sentence`` went
    dirty, but sent it through ``update_note_fields`` — which writes ``flds``
    and nothing else. For a cloze that is the sort field, so ``sfld``, ``csum``
    and the text-derived ``guid`` were all left describing the previous
    sentence. The routing, not the trigger, is what changes here.
    """

    @staticmethod
    def _seed(db, *, sentence="{{c1::han}} kommer i morgen", dirty="source_sentence"):
        unit = SyntacticUnit(
            text="han",
            translation="he",
            word_count=1,
            difficulty=1,
            source="anki",
            lemma="han",
            card_type="cloze",
            source_sentence=sentence,
            source_sentence_translation="he is coming tomorrow",
        )
        db.add_collocation(unit, language_code="sl")
        item = db.get_collocation_by_lemma("han")
        db.set_anki_ids(item.guid, 7777, {Direction.PRODUCTION: 70001})
        db.set_dirty_fields(item.guid, dirty)
        return item.guid

    def test_dirty_source_sentence_routes_to_update_cloze_text(self):
        db = _make_tt_db()
        self._seed(db, sentence="Kari kommer. {{c1::Hun}} tar toget.")
        writer = FakeWriter()
        AnkiSync(_anki_col_crt=local_col_crt(), db=db, _reader=FakeReader(), _writer=writer).sync_push()

        assert "update_cloze_text" in writer.action_names()
        call = next(c for c in writer.calls if c[0] == "update_cloze_text")
        assert call[1] == 7777
        assert call[2] == "Kari kommer. {{c1::Hun}} tar toget."

    def test_text_is_not_smuggled_through_update_note_fields(self):
        """The defect this fixes: a plain field write leaves sfld/csum/guid stale."""
        db = _make_tt_db()
        self._seed(db)
        writer = FakeWriter()
        AnkiSync(_anki_col_crt=local_col_crt(), db=db, _reader=FakeReader(), _writer=writer).sync_push()

        for name, _note_id, payload in (c for c in writer.calls if c[0] == "update_note_fields"):
            assert "Text" not in payload, f"{name} must not carry the cloze Text field"

    def test_sentence_and_back_extra_both_land_when_both_are_dirty(self):
        """Two writes, both required — neither may swallow the other."""
        db = _make_tt_db()
        self._seed(db, dirty="source_sentence,sentence_translation")
        writer = FakeWriter()
        AnkiSync(_anki_col_crt=local_col_crt(), db=db, _reader=FakeReader(), _writer=writer).sync_push()

        names = writer.action_names()
        assert "update_cloze_text" in names
        call = next(c for c in writer.calls if c[0] == "update_note_fields")
        assert "Back Extra" in call[2]

    def test_dirty_flag_survives_a_guid_collision(self):
        """A refused rewrite must not read as a completed push.

        Same discipline as the `write_noop` branch (tunatale-7p4f): clearing the
        flag here would silently destroy the regenerated sentence.
        """
        db = _make_tt_db()
        guid = self._seed(db)
        writer = FakeWriter()
        writer.cloze_text_raises = DuplicateNoteError(4242)
        AnkiSync(_anki_col_crt=local_col_crt(), db=db, _reader=FakeReader(), _writer=writer).sync_push()

        assert db.get_dirty_fields(guid) == "source_sentence"

    def test_absent_note_keeps_the_flag_for_a_later_sync(self):
        db = _make_tt_db()
        guid = self._seed(db)
        writer = FakeWriter()
        writer.cloze_text_exists = False
        AnkiSync(_anki_col_crt=local_col_crt(), db=db, _reader=FakeReader(), _writer=writer).sync_push()

        assert db.get_dirty_fields(guid) == "source_sentence"


class TestUpdateClozeTextOnANonClozeNote:
    def test_a_note_without_a_text_field_raises(self):
        """Guard against pointing the cloze rewrite at a vocab note.

        `update_note_fields` raises ValueError for an unknown field name; this
        keeps that contract rather than silently writing field 0 of whatever
        notetype it was handed — which for a vocab note is the L2 word.
        """
        conn = _make_anki_full_db()
        _seed_vocab_notetype(conn)
        _seed_note_and_cards(conn)
        writer = OfflineWriter(conn)
        with pytest.raises(ValueError, match="no 'Text' field"):
            writer.update_cloze_text(9001, "{{c1::han}} kommer", language_code="no")


def test_a_translation_edit_on_the_norwegian_deck_lands_in_its_english_translation_field(tmp_path):
    # The 6000-words notetype has no "English" field — its gloss is
    # "English translation" (field 4). sync_push used to write "English" into
    # every vocab note and raise here (tunatale-w4m7.8 found the class).
    import sqlite3

    from app.plugins.anki_sync.import_seed import import_seed
    from app.plugins.anki_sync.sync import AnkiSync, OfflineReader, OfflineWriter
    from tests.conftest import build_norwegian_anki_db

    col = build_norwegian_anki_db(tmp_path)
    deck = "0. 6000 Most Frequent Norwegian Words [Part 1]"
    db_path = str(tmp_path / "tunatale_no.db")
    import_seed(
        anki_collection_path=col,
        anki_backup_dir=tmp_path / "bak",
        anki_media_path=tmp_path / "fake_media",
        deck_name=deck,
        language_code="no",
        tunatale_db_path=db_path,
        media_dir=tmp_path / "media",
        fallback_log_path=tmp_path / "fallback.log",
    )
    db = SRSDatabase(db_path)
    guid = db.get_collocation_by_anki_note_id(3001).guid
    db.set_translation_dirty(guid, "to exist")
    conn = sqlite3.connect(str(col))
    conn.row_factory = sqlite3.Row
    try:
        AnkiSync(
            _anki_col_crt=col_crt_of(conn),
            db=db,
            _reader=OfflineReader(conn, deck, language_code="no"),
            _writer=OfflineWriter(conn),
            language_code="no",
        ).sync_push()
        flds = conn.execute("SELECT flds FROM notes WHERE id = 3001").fetchone()[0].split("\x1f")
    finally:
        conn.close()
    assert flds == ["1", "være", "verb", "", "to exist"]
    assert db.get_dirty_fields(guid) == ""


class TestUpdateNoteFieldsKeepsDerivedColumns:
    """A note's field-0 edit carries its sort field, checksum and guid (2026-10-03).

    ``update_note_fields`` wrote ``flds`` alone. On TT's vocab notetype field 0
    is the L2 and the sort field, so renaming a card (sayis -> sais) left
    ``sfld`` (the browser's sort column and duplicate check), ``csum`` (Anki's
    checksum of the first field) and the text-derived ``guid`` describing the
    old word: the defect ``update_cloze_text`` fixed for clozes (tunatale-keb0).
    The guid is rewritten only when it IS text-derived; a note that came from
    the user's own Anki deck keeps the guid Anki gave it.
    """

    @staticmethod
    def _conn(*, guid: str | None = None, flds: tuple[str, ...] = ("banka", "bank", "", "", "", "", "")):
        from app.common.guid import compute_guid

        conn = _make_anki_full_db()
        _seed_vocab_notetype(conn)
        _seed_note_and_cards(conn, guid=guid or compute_guid(flds[0], "sl", flds[6]), flds=flds)
        return conn

    @staticmethod
    def _csum(text: str) -> int:
        return int(hashlib.sha1(text.encode()).hexdigest()[:8], 16)

    def test_an_l2_edit_moves_sfld_csum_and_guid_with_the_field(self):
        from app.common.guid import compute_guid

        conn = self._conn()
        assert OfflineWriter(conn).update_note_fields(9001, {"Slovene": "banke"}, language_code="sl") is True

        row = conn.execute("SELECT flds, sfld, csum, guid, usn FROM notes WHERE id=9001").fetchone()
        assert row["flds"].split("\x1f")[:2] == ["banke", "bank"]
        assert row["sfld"] == "banke"
        assert row["csum"] == self._csum("banke")
        assert row["guid"] == compute_guid("banke", "sl", "")
        assert row["usn"] == -1

    def test_the_disambig_key_stays_folded_into_the_guid(self):
        from app.common.guid import compute_guid

        conn = self._conn(flds=("banka", "bank", "", "", "", "", "noun"))
        OfflineWriter(conn).update_note_fields(9001, {"Slovene": "banke"}, language_code="sl")

        assert conn.execute("SELECT guid FROM notes").fetchone()["guid"] == compute_guid("banke", "sl", "noun")

    def test_a_rename_that_drops_the_disambig_key_moves_the_guid_to_the_new_key(self):
        """Cebuano 'ko' keyed genitive becomes the shared card 'nako' (tunatale-h0q3.71).

        The old guid was derived with the OLD key; checking it against the new
        key read it as an Anki-made guid and left it describing 'ko[genitive]'.
        """
        from app.common.guid import compute_guid

        conn = self._conn(flds=("banka", "bank", "", "", "", "", "genitive"))
        OfflineWriter(conn).update_note_fields(9001, {"Slovene": "banke", "DisambigKey": ""}, language_code="sl")

        assert conn.execute("SELECT guid FROM notes").fetchone()["guid"] == compute_guid("banke", "sl", "")

    def test_a_disambig_edit_alone_moves_the_guid(self):
        from app.common.guid import compute_guid

        conn = self._conn(flds=("banka", "bank", "", "", "", "", "genitive"))
        OfflineWriter(conn).update_note_fields(9001, {"DisambigKey": "noun"}, language_code="sl")

        row = conn.execute("SELECT guid, sfld, csum FROM notes").fetchone()
        assert row["guid"] == compute_guid("banka", "sl", "noun")
        assert row["sfld"] == "banka"

    def test_a_disambig_edit_onto_another_notes_guid_is_refused(self):
        from app.common.guid import compute_guid

        conn = self._conn(flds=("banka", "bank", "", "", "", "", "genitive"))
        conn.execute(
            "INSERT INTO notes (id, guid, mid, mod, usn, tags, flds, sfld, csum, flags, data) "
            "VALUES (9002, ?, 1, 100, 0, '', 'banka', 'banka', 0, 0, '')",
            (compute_guid("banka", "sl", ""),),
        )
        conn.commit()

        with pytest.raises(DuplicateNoteError):
            OfflineWriter(conn).update_note_fields(9001, {"DisambigKey": ""}, language_code="sl")

    def test_markup_is_stripped_from_the_sort_field_and_its_checksum(self):
        conn = self._conn()
        OfflineWriter(conn).update_note_fields(9001, {"Slovene": "<b>banke</b>"}, language_code="sl")

        row = conn.execute("SELECT sfld, csum FROM notes").fetchone()
        assert (row["sfld"], row["csum"]) == ("banke", self._csum("banke"))

    def test_a_note_anki_made_keeps_its_own_guid(self):
        conn = self._conn(guid="Anki+Own/Guid")
        OfflineWriter(conn).update_note_fields(9001, {"Slovene": "banke"}, language_code="sl")

        row = conn.execute("SELECT sfld, csum, guid FROM notes").fetchone()
        assert row["guid"] == "Anki+Own/Guid"
        assert (row["sfld"], row["csum"]) == ("banke", self._csum("banke"))

    def test_an_edit_off_field_0_leaves_the_derived_columns_alone(self):
        conn = self._conn()
        conn.execute("UPDATE notes SET csum = 12345")
        before = dict(conn.execute("SELECT sfld, csum, guid FROM notes").fetchone())
        OfflineWriter(conn).update_note_fields(9001, {"English": "a bank"}, language_code="sl")

        assert dict(conn.execute("SELECT sfld, csum, guid FROM notes").fetchone()) == before

    def test_a_sort_field_other_than_field_0_is_left_alone(self):
        """Anki's csum is always the first field's; sfld is the SORT field's."""
        conn = self._conn()
        conn.execute("UPDATE notes SET sfld = 'bank'")  # this notetype sorts by English
        OfflineWriter(conn).update_note_fields(9001, {"Slovene": "banke"}, language_code="sl")

        row = conn.execute("SELECT sfld, csum FROM notes").fetchone()
        assert (row["sfld"], row["csum"]) == ("bank", self._csum("banke"))

    def test_an_edit_that_would_take_another_notes_guid_is_refused_and_writes_nothing(self):
        from app.common.guid import compute_guid

        conn = self._conn()
        conn.execute(
            "INSERT INTO notes (id, guid, mid, mod, usn, tags, flds, sfld, csum, flags, data) "
            "VALUES (9002, ?, 1, 100, 0, '', 'banke', 'banke', 0, 0, '')",
            (compute_guid("banke", "sl", ""),),
        )
        conn.commit()

        with pytest.raises(DuplicateNoteError):
            OfflineWriter(conn).update_note_fields(9001, {"Slovene": "banke"}, language_code="sl")

        row = conn.execute("SELECT flds, usn FROM notes WHERE id=9001").fetchone()
        assert (row["flds"].split("\x1f")[0], row["usn"]) == ("banka", 0)

    def test_scheduling_is_untouched(self):
        conn = self._conn()
        query = "SELECT id, due, ivl, queue, type, reps, lapses, factor FROM cards ORDER BY id"
        before = [dict(r) for r in conn.execute(query)]
        OfflineWriter(conn).update_note_fields(9001, {"Slovene": "banke"}, language_code="sl")

        assert [dict(r) for r in conn.execute(query)] == before


class TestVocabTextPush:
    """A renamed word card reaches Anki as the same note under its new guid."""

    def test_the_anki_guid_follows_tts_renamed_guid(self):
        db = _make_tt_db()
        old_guid, note_id, *_ = _add_banka_with_anki_ids(db)
        coll_id = db.get_collocation_id_by_guid(old_guid)
        db.update_collocation_fields(coll_id, text="banke", translation="bank")
        new_guid = db.get_collocation_by_id(coll_id)[1].guid

        anki_conn = _make_anki_full_db()
        _seed_vocab_notetype(anki_conn)
        _seed_note_and_cards(anki_conn, note_id=note_id, guid=old_guid)
        AnkiSync(
            _anki_col_crt=col_crt_of(anki_conn), db=db, _reader=FakeReader(), _writer=OfflineWriter(anki_conn)
        ).sync_push()

        row = anki_conn.execute("SELECT sfld, guid FROM notes WHERE id = ?", (note_id,)).fetchone()
        assert (row["sfld"], row["guid"]) == ("banke", new_guid)
        assert db.get_dirty_fields(new_guid) == ""

    def test_dirty_flag_survives_a_guid_collision(self, caplog):
        """A refused rewrite is not a push: keep the flag (the tunatale-7p4f discipline)."""
        db = _make_tt_db()
        guid, *_ = _add_banka_with_anki_ids(db)
        db.set_dirty_fields(guid, "text")
        writer = FakeWriter()
        writer.note_fields_raises = DuplicateNoteError(4242)

        report = AnkiSync(_anki_col_crt=local_col_crt(), db=db, _reader=FakeReader(), _writer=writer).sync_push()

        assert db.get_dirty_fields(guid) == "text"
        assert (report.write_noop, report.notes_pushed) == (1, 0)
        assert "NOTE_TEXT_COLLISION nid=9001" in caplog.text


def test_a_row_left_dirty_whose_card_cannot_be_read_keeps_its_stored_mod(caplog):
    """Layer 99: the push records its own card write as the row's anki_card_mod only when it can read the card.
    A card it cannot read (gone from the collection) leaves the stored mod alone; the row stays dirty."""
    import logging

    db = _make_tt_db()
    guid, _, rec_cid, _ = _add_banka_with_anki_ids(db)
    _mark_dirty_graded(db, guid, anki_card_id=rec_cid)
    real_list = db.list_dirty

    def listed_then_regraded(*a, **k):
        listed = real_list(*a, **k)
        with db._get_conn() as conn:
            conn.execute("UPDATE collocation_directions SET reps = reps + 1 WHERE anki_card_id = ?", (rec_cid,))
            conn.commit()
        return listed

    db.list_dirty = listed_then_regraded
    writer = FakeWriter()  # current_states is empty: get_current_card_state answers None
    with caplog.at_level(logging.WARNING):
        AnkiSync(_anki_col_crt=local_col_crt(), db=db, _reader=FakeReader(), _writer=writer).sync_push()
    del db.list_dirty
    [(_, _, ds)] = [r for r in db.list_dirty() if r[2].anki_card_id == rec_cid]
    assert "GRADED_DURING_PUSH" in caplog.text
    assert ds.dirty_fsrs and ds.anki_card_mod is None


def test_no_revlog_row_is_derived_for_a_collocation_deleted_during_the_push():
    """Layer 99, review R7: the derived fallback row is written only while the row still holds what the push
    read. A collocation deleted mid-push has no row to hold it, so nothing is derived."""
    db = _make_tt_db()
    guid, _, rec_cid, _ = _add_banka_with_anki_ids(db)
    _mark_dirty_graded(db, guid, anki_card_id=rec_cid)
    real_id = db.get_collocation_id_by_guid

    def found_then_deleted(g):
        coll_id = real_id(g)
        if coll_id is not None:
            with db._get_conn() as conn:
                conn.execute("DELETE FROM collocation_directions WHERE collocation_id = ?", (coll_id,))
                conn.execute("DELETE FROM collocations WHERE id = ?", (coll_id,))
                conn.commit()
        return coll_id

    db.get_collocation_id_by_guid = found_then_deleted
    writer = FakeWriter()
    AnkiSync(_anki_col_crt=local_col_crt(), db=db, _reader=FakeReader(), _writer=writer).sync_push()
    assert "write_revlog" not in writer.action_names()


class TestRevlogShapeOnTheIntroductionArc:
    """tunatale-4vik (Layer 106). prior_state='new' is sticky through graduation, so
    the fallback reads what the card was answered FROM off ``introduced_at``: a
    review answered on the day the card graduated logs Review (1), as Anki does;
    a brand-new card's first answer still logs Learn (0)."""

    @staticmethod
    def _answer(ratings, *, reset_introduced=False):
        """Answer a new card through the real scheduler, seconds apart."""
        from app.models.srs_item import SRSItem
        from app.srs.fsrs import schedule

        unit = SyntacticUnit(text="t", translation="t", word_count=1, difficulty=1, source="t")
        now = datetime(2026, 12, 12, 15, 0, tzinfo=UTC)
        item = SRSItem(
            syntactic_unit=unit,
            directions={Direction.RECOGNITION: DirectionState(direction=Direction.RECOGNITION, due_at=now)},
            guid="g-arc",
            anki_note_id=1,
        )
        for i, rating in enumerate(ratings):
            item = schedule(
                item,
                rating,
                direction=Direction.RECOGNITION,
                now=now + timedelta(seconds=5 * i),
                learn_steps=[1.0, 10.0],
                relearn_steps=[10.0],
            )
        ds = item.directions[Direction.RECOGNITION]
        return replace(ds, introduced_at=None) if reset_introduced else ds

    def test_review_on_the_graduation_day_logs_review(self):
        from app.plugins.anki_sync.sync import _derive_revlog_shape

        ds = self._answer([Rating.GOOD, Rating.GOOD, Rating.GOOD])
        assert (ds.state, ds.prior_state, ds.prior_left) == (SRSState.REVIEW, SRSState.NEW, None)  # the ambiguity
        type_, _ivl, last_ivl = _derive_revlog_shape(ds, [1.0, 10.0], [10.0])
        assert type_ == 1
        assert last_ivl == round(ds.prior_stability)  # Layer 104's prior-review residual

    def test_first_answer_easy_still_logs_learn(self):
        """The control: same post-answer shape, but introduced by this answer."""
        from app.plugins.anki_sync.sync import _derive_revlog_shape

        ds = self._answer([Rating.EASY])
        assert (ds.state, ds.prior_state, ds.prior_left) == (SRSState.REVIEW, SRSState.NEW, None)
        assert ds.introduced_at == ds.last_review
        assert _derive_revlog_shape(ds, [1.0, 10.0], [10.0])[::2] == (0, 0)

    def test_without_an_introduction_stamp_it_reads_as_new(self):
        """A legacy row with no introduced_at keeps the pre-Layer-106 reading."""
        from app.plugins.anki_sync.sync import _derive_revlog_shape

        ds = self._answer([Rating.GOOD, Rating.GOOD, Rating.GOOD], reset_introduced=True)
        assert _derive_revlog_shape(ds, [1.0, 10.0], [10.0])[::2] == (0, 0)
