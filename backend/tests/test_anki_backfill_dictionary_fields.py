"""Tests for app.plugins.anki_sync.backfill_dictionary_fields (tunatale-h0q3.2).

Data-only: after ``add_dictionary_fields`` gives the notetype its five fields,
this fills them on the notes that already exist, from the same registry facet
the mint path uses. A dry run is the default, and it lists the words Wolff
does not settle, for the owner. A field that already holds something is never
overwritten: the owner may have corrected it by hand.
"""

from __future__ import annotations

import dataclasses
import sqlite3
from pathlib import Path

import pytest

from app.cards.vocab_notetype import CEBUANO_VOCAB, create_vocab_notetype, mark_same_front
from app.languages import dictionary_note_fields
from app.plugins.anki_sync.backfill_dictionary_fields import apply_backfill, plan_backfill, run

MID = 1790361065576
NOW_MS = 1_800_000_000_000
NAMES = CEBUANO_VOCAB.field_names

_SCHEMA = """
    CREATE TABLE col (id INTEGER, crt INTEGER, mod INTEGER, scm INTEGER, ver INTEGER, dty INTEGER,
        usn INTEGER, ls INTEGER, conf TEXT, models TEXT, decks TEXT, dconf TEXT, tags TEXT);
    CREATE TABLE notes (id INTEGER PRIMARY KEY, guid TEXT, mid INTEGER, mod INTEGER, usn INTEGER,
        tags TEXT, flds TEXT, sfld TEXT, csum INTEGER, flags INTEGER, data TEXT);
    CREATE TABLE cards (id INTEGER PRIMARY KEY, nid INTEGER, did INTEGER, ord INTEGER, mod INTEGER,
        usn INTEGER, type INTEGER, queue INTEGER, due INTEGER, ivl INTEGER, factor INTEGER, reps INTEGER,
        lapses INTEGER, left INTEGER, odue INTEGER, odid INTEGER, flags INTEGER, data TEXT);
    CREATE TABLE revlog (id INTEGER PRIMARY KEY, cid INTEGER, usn INTEGER, ease INTEGER, ivl INTEGER,
        lastIvl INTEGER, factor INTEGER, time INTEGER, type INTEGER);
    CREATE TABLE notetypes (id INTEGER PRIMARY KEY, name TEXT, mtime_secs INTEGER, usn INTEGER, config BLOB);
    CREATE TABLE fields (ntid INTEGER, ord INTEGER, name TEXT, config BLOB, PRIMARY KEY (ntid, ord));
    CREATE TABLE templates (ntid INTEGER, ord INTEGER, name TEXT, mtime_secs INTEGER, usn INTEGER, config BLOB,
        PRIMARY KEY (ntid, ord));
"""


def _flds(**values: str) -> str:
    return "\x1f".join(values.get(n.replace(" ", "_"), "") for n in NAMES)


def _populate(conn: sqlite3.Connection) -> None:
    conn.execute("INSERT INTO col VALUES (1, 0, 100, 1000, 18, 0, 5, 0, '{}', '{}', '{}', '{}', '{}')")
    create_vocab_notetype(conn, CEBUANO_VOCAB, MID, 50)
    notes = [
        (1, _flds(Cebuano="maayo", English="good")),
        (2, _flds(Cebuano="xyzzy", English="nothing at all")),
        # Already corrected by hand: its Spelling stays, the empty layers fill.
        (3, _flds(Cebuano="tan-aw", English="to look", Spelling="tán-aw (sic)")),
        (4, _flds(Cebuano="<b>tulo</b>", English="three<br>")),
    ]
    for nid, flds in notes:
        conn.execute(
            "INSERT INTO notes VALUES (?, ?, ?, 100, 7, '', ?, ?, 0, 0, '')", (nid, f"g{nid}", MID, flds, f"w{nid}")
        )
    conn.execute("INSERT INTO notetypes VALUES (2, 'Other', 50, 0, X'')")
    conn.execute("INSERT INTO notes VALUES (99, 'g99', 2, 100, 7, '', 'maayo\x1fgood', 'maayo', 0, 0, '')")
    conn.commit()


def _make_conn() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript(_SCHEMA)
    _populate(conn)
    return conn


def _fields(conn: sqlite3.Connection, nid: int) -> dict[str, str]:
    return dict(
        zip(NAMES, conn.execute("SELECT flds FROM notes WHERE id=?", (nid,)).fetchone()[0].split("\x1f"), strict=True)
    )


class TestPlan:
    def test_plans_each_note_of_the_notetype(self):
        plan = plan_backfill(_make_conn(), CEBUANO_VOCAB, "ceb")
        assert sorted(u.note_id for u in plan.updates) == [1, 3, 4]
        assert [(m.word, m.english) for m in plan.misses] == [("xyzzy", "nothing at all")]

    def test_reads_the_word_and_english_as_the_pull_does(self):
        plan = plan_backfill(_make_conn(), CEBUANO_VOCAB, "ceb")
        tulo = next(u for u in plan.updates if u.note_id == 4)
        assert (tulo.word, tulo.english) == ("tulo", "three")
        assert tulo.fields == dictionary_note_fields("ceb", "tulo", "three")

    def test_never_overwrites_a_field_that_holds_something(self):
        plan = plan_backfill(_make_conn(), CEBUANO_VOCAB, "ceb")
        tan_aw = next(u for u in plan.updates if u.note_id == 3)
        assert "Spelling" not in tan_aw.fields
        assert tan_aw.fields["Meaning"]

    def test_a_note_already_filled_is_counted_not_planned(self):
        conn = _make_conn()
        apply_backfill(conn, plan_backfill(conn, CEBUANO_VOCAB, "ceb"), now_ms=NOW_MS)
        again = plan_backfill(conn, CEBUANO_VOCAB, "ceb")
        assert again.updates == []
        assert again.already_filled == 3
        assert [m.word for m in again.misses] == ["xyzzy"]

    def test_refuses_a_notetype_that_has_not_been_migrated(self):
        conn = _make_conn()
        conn.execute("DELETE FROM fields WHERE ntid=? AND ord >= 7", (MID,))
        with pytest.raises(ValueError, match="add_dictionary_fields"):
            plan_backfill(conn, CEBUANO_VOCAB, "ceb")

    def test_raises_for_a_missing_notetype(self):
        conn = _make_conn()
        conn.execute("DELETE FROM notetypes WHERE id=?", (MID,))
        with pytest.raises(ValueError, match="not found"):
            plan_backfill(conn, CEBUANO_VOCAB, "ceb")


class TestApply:
    def test_writes_the_planned_fields_and_leaves_the_rest(self):
        conn = _make_conn()
        apply_backfill(conn, plan_backfill(conn, CEBUANO_VOCAB, "ceb"), now_ms=NOW_MS)
        maayo = _fields(conn, 1)
        assert maayo["Spelling"] == "màáyo"
        assert {k: maayo[k] for k in dictionary_note_fields("ceb", "maayo", "good")} == dictionary_note_fields(
            "ceb", "maayo", "good"
        )
        assert (maayo["Cebuano"], maayo["English"]) == ("maayo", "good")
        assert _fields(conn, 3)["Spelling"] == "tán-aw (sic)"
        assert _fields(conn, 4)["Cebuano"] == "<b>tulo</b>"  # field 0 is never rewritten

    def test_marks_only_written_notes_dirty_and_bumps_col_mod_not_scm_or_usn(self):
        conn = _make_conn()
        apply_backfill(conn, plan_backfill(conn, CEBUANO_VOCAB, "ceb"), now_ms=NOW_MS)
        rows = {r["id"]: (r["usn"], r["mod"]) for r in conn.execute("SELECT id, usn, mod FROM notes")}
        assert rows == {
            1: (-1, NOW_MS // 1000),
            2: (7, 100),
            3: (-1, NOW_MS // 1000),
            4: (-1, NOW_MS // 1000),
            99: (7, 100),
        }
        # Data-only: no full upload (scm), and col.usn is the sync anchor (Layer 61).
        assert tuple(conn.execute("SELECT scm, mod, usn FROM col").fetchone()) == (1000, NOW_MS, 5)

    def test_an_empty_plan_writes_nothing(self):
        conn = _make_conn()
        apply_backfill(conn, plan_backfill(conn, CEBUANO_VOCAB, "ceb"), now_ms=NOW_MS)
        apply_backfill(conn, plan_backfill(conn, CEBUANO_VOCAB, "ceb"), now_ms=NOW_MS + 5000)
        assert conn.execute("SELECT mod FROM col").fetchone()[0] == NOW_MS

    def test_defaults_now_ms_to_wall_clock(self):
        conn = _make_conn()
        apply_backfill(conn, plan_backfill(conn, CEBUANO_VOCAB, "ceb"))
        assert conn.execute("SELECT mod FROM col").fetchone()[0] > 1_700_000_000_000


def _build_collection_file(tmp_path: Path) -> Path:
    db_path = tmp_path / "collection.anki2"
    conn = sqlite3.connect(str(db_path))
    conn.executescript(_SCHEMA)
    _populate(conn)
    conn.close()
    return db_path


def _spelling(db_path: Path, nid: int) -> str:
    conn = sqlite3.connect(str(db_path))
    try:
        return conn.execute("SELECT flds FROM notes WHERE id=?", (nid,)).fetchone()[0].split("\x1f")[7]
    finally:
        conn.close()


class TestRun:
    def test_dry_run_is_the_default_and_lists_the_misses(self, tmp_path, capsys):
        db_path = _build_collection_file(tmp_path)
        result = run(language_code="ceb", anki_collection_path=db_path, anki_backup_dir=tmp_path / "bak")
        assert (result.updates, result.misses) == (3, 1)
        assert _spelling(db_path, 1) == ""
        out = capsys.readouterr().out
        assert "[DRY RUN]" in out
        assert "xyzzy\tnothing at all" in out

    def test_apply_writes_the_collection_file(self, tmp_path, capsys):
        db_path = _build_collection_file(tmp_path)
        run(language_code="ceb", anki_collection_path=db_path, anki_backup_dir=tmp_path / "bak", apply=True)
        assert _spelling(db_path, 1) == "màáyo"
        assert "[DONE]" in capsys.readouterr().out

    def test_raises_for_a_language_whose_cards_have_no_layers(self, tmp_path):
        with pytest.raises(ValueError, match="no dictionary layers"):
            run(language_code="no", anki_collection_path=_build_collection_file(tmp_path), anki_backup_dir=tmp_path)

    def test_uses_settings_defaults_when_paths_none(self, tmp_path, monkeypatch):
        import app.plugins.anki_sync.backfill_dictionary_fields as mod

        db_path = _build_collection_file(tmp_path)

        class _FakeSettings:
            anki_collection_path = db_path
            anki_backup_dir = tmp_path / "bak_settings"

        monkeypatch.setattr(mod, "settings", _FakeSettings())
        assert run(language_code="ceb").updates == 3


class TestRefresh:
    """--refresh rewrites a dictionary field whose value is no longer what the
    dictionary gives (tunatale-h0q3.21: 75 live spelling lines in Wolff's letters
    instead of the card's). Every change is listed, old -> new, in the dry run."""

    def test_refresh_rewrites_a_field_that_differs(self):
        conn = _make_conn()
        plan = plan_backfill(conn, CEBUANO_VOCAB, "ceb", refresh=True)
        tan_aw = next(u for u in plan.updates if u.note_id == 3)
        assert tan_aw.fields["Spelling"] == dictionary_note_fields("ceb", "tan-aw", "to look")["Spelling"]
        assert tan_aw.old["Spelling"] == "tán-aw (sic)"

    def test_refresh_leaves_equal_fields_alone(self):
        conn = _make_conn()
        apply_backfill(conn, plan_backfill(conn, CEBUANO_VOCAB, "ceb"), now_ms=NOW_MS)
        again = plan_backfill(conn, CEBUANO_VOCAB, "ceb", refresh=True)
        assert [u.note_id for u in again.updates] == [3]  # only the hand-set Spelling differs
        assert set(again.updates[0].fields) == {"Spelling"}

    def test_refresh_never_blanks_a_field(self):
        conn = _make_conn()
        conn.execute("UPDATE notes SET flds = ? WHERE id = 2", (_flds(Cebuano="xyzzy", English="?", Meaning="kept"),))
        plan = plan_backfill(conn, CEBUANO_VOCAB, "ceb", refresh=True)
        assert 2 not in [u.note_id for u in plan.updates]

    @pytest.mark.parametrize("old_also", ["short form: x; also: wala", "also: wala"])
    def test_refresh_keeps_a_same_meaning_also_line(self, old_also):
        """The Also field also carries the same-meaning pairing (tunatale-fau0.2, 'also: áwto'),
        which the dictionary never gives: it writes 'short form: ...' / 'short for ...'. A
        refresh replaces the dictionary's part and keeps that line (tunatale-fau0.6, the Anki
        twin of hzkt's fix to backfill_dictionary_extras)."""
        conn = _make_conn()
        _note(conn, 10, Cebuano="dili", English="not", Also=old_also)
        given = dictionary_note_fields("ceb", "dili", "not")["Also"]
        assert given and "also: " not in given  # the premise: the dictionary's own line, no pairing

        plan = plan_backfill(conn, CEBUANO_VOCAB, "ceb", refresh=True)
        update = next(u for u in plan.updates if u.note_id == 10)
        assert update.fields["Also"] == f"{given}; also: wala"
        assert update.old["Also"] == old_also

        apply_backfill(conn, plan, now_ms=NOW_MS)
        assert _fields(conn, 10)["Also"] == f"{given}; also: wala"
        # A second refresh finds nothing to do on the Also field.
        again = plan_backfill(conn, CEBUANO_VOCAB, "ceb", refresh=True)
        assert all("Also" not in u.fields for u in again.updates if u.note_id == 10)

    def test_refresh_reads_the_line_inside_the_same_front_mark(self):
        """The mark the sync gives a shared front (tunatale-dqsl) is not a difference to write back."""
        conn = _make_conn()
        given = dictionary_note_fields("ceb", "dili", "not")["Also"]
        _note(conn, 10, Cebuano="dili", English="not", Also=mark_same_front(given))
        _note(conn, 11, Cebuano="dili", English="not", Also="short form: stale")
        plan = plan_backfill(conn, CEBUANO_VOCAB, "ceb", refresh=True)
        written = {u.note_id: u.fields.get("Also") for u in plan.updates}
        assert written[11] == given  # control: a line that differs is rewritten
        assert written.get(10) is None

    def test_refresh_leaves_a_pairing_alone_when_the_dictionary_gives_no_also(self):
        """A word the dictionary settles with no short form keeps its pairing as it is: the
        merge applies only to a dictionary Also line (review of PR #521, T1: without that,
        'also: áwto' became '; also: áwto' on 27 live notes)."""
        conn = _make_conn()
        found = dictionary_note_fields("ceb", "kotse", "car")
        assert found and "Also" not in found  # the premise: settled, no short-form line
        _note(conn, 10, Cebuano="kotse", English="car", Also="also: wala")

        plan = plan_backfill(conn, CEBUANO_VOCAB, "ceb", refresh=True)
        assert all("Also" not in u.fields for u in plan.updates if u.note_id == 10)
        apply_backfill(conn, plan, now_ms=NOW_MS)
        assert _fields(conn, 10)["Also"] == "also: wala"

    def test_refresh_leaves_an_also_field_that_already_matches_with_its_pairing(self):
        """Control: the dictionary's line followed by the pairing is already right."""
        conn = _make_conn()
        given = dictionary_note_fields("ceb", "dili", "not")["Also"]
        _note(conn, 10, Cebuano="dili", English="not", Also=f"{given}; also: wala")
        plan = plan_backfill(conn, CEBUANO_VOCAB, "ceb", refresh=True)
        assert all("Also" not in u.fields for u in plan.updates if u.note_id == 10)

    def test_run_refresh_lists_each_change(self, tmp_path, capsys):
        db_path = _build_collection_file(tmp_path)
        run(language_code="ceb", anki_collection_path=db_path, anki_backup_dir=tmp_path / "1", apply=True)
        capsys.readouterr()
        result = run(language_code="ceb", anki_collection_path=db_path, anki_backup_dir=tmp_path / "2", refresh=True)
        out = capsys.readouterr().out
        assert result.updates == 1
        assert "tan-aw\tSpelling: tán-aw (sic) -> " in out


def _note(conn: sqlite3.Connection, nid: int, **values: str) -> None:
    conn.execute(
        "INSERT INTO notes VALUES (?, ?, ?, 100, 7, '', ?, ?, 0, 0, '')",
        (nid, f"g{nid}", MID, _flds(**values), f"w{nid}"),
    )


class TestShortForm:
    """tunatale-0rlg: the sense is the note's DisambigKey, and the line is written like any layer."""

    def test_the_note_key_picks_the_long_word(self):
        conn = _make_conn()
        # ta, not mo: mo keyed genitive is nimo's card since the merge (PR 462).
        _note(conn, 10, Cebuano="ta", English="we (including you)")
        _note(conn, 11, Cebuano="ta", English="our (including you); by us", DisambigKey="genitive")
        by_id = {u.note_id: u for u in plan_backfill(conn, CEBUANO_VOCAB, "ceb").updates}
        assert by_id[10].fields["Also"] == "short for kitá"
        assert by_id[11].fields["Also"] == "short for nátò"

    def test_a_word_wolff_cannot_settle_still_gets_its_line(self):
        """The line never waits on him: this note would otherwise be a Miss."""
        conn = _make_conn()
        _note(conn, 10, Cebuano="inday", English="zzz no such sense")
        update = next(u for u in plan_backfill(conn, CEBUANO_VOCAB, "ceb").updates if u.note_id == 10)
        assert update.fields["Also"] == "short form: day"

    def test_a_notetype_before_the_field_is_filled_without_it(self):
        """Backfill can run between the two migrations: a field the notetype lacks is not written."""
        before = dataclasses.replace(CEBUANO_VOCAB, also=False)
        conn = sqlite3.connect(":memory:")
        conn.row_factory = sqlite3.Row
        conn.executescript(_SCHEMA)
        conn.execute("INSERT INTO col VALUES (1, 0, 100, 1000, 18, 0, 5, 0, '{}', '{}', '{}', '{}', '{}')")
        create_vocab_notetype(conn, before, MID, 50)
        flds = "\x1f".join(("dili", "no; not", *[""] * 10))
        conn.execute("INSERT INTO notes VALUES (1, 'g1', ?, 100, 7, '', ?, 'dili', 0, 0, '')", (MID, flds))
        plan = plan_backfill(conn, before, "ceb")
        assert "Also" not in plan.updates[0].fields
        assert plan.updates[0].fields["Spelling"]
        apply_backfill(conn, plan, now_ms=NOW_MS)
