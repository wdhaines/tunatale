"""move_also_line: the Also line leaves the recognition front of every live notetype (tunatale-dqsl)."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from app.cards.vocab_notetype import (
    ALSO_BLOCK,
    ALSO_CSS,
    ALSO_FRONT_BLOCK,
    ALSO_FRONT_CSS,
    CEBUANO_VOCAB,
    NORWEGIAN_VOCAB,
    build_template_config,
)
from app.config import settings
from app.plugins.anki_sync.add_also_field import add_also_field
from app.plugins.anki_sync.move_also_line import main, move_also_line
from tests.test_anki_add_also_field import (
    CEB_MID,
    FREQ_CSS,
    FREQ_MID,
    FREQ_NAME,
    NO_MID,
    NOW,
    NOW_MS,
    _collection_file,
    _css,
    _make_conn,
    _templates,
)

LATER_MS = NOW_MS + 5_000_000


def _before() -> sqlite3.Connection:
    """The three live notetypes as they stood on 2026-12-21, everything synced."""
    conn = _make_conn()
    add_also_field(conn, now_ms=NOW_MS)
    for table in ("notetypes", "templates", "notes", "cards"):
        conn.execute(f"UPDATE {table} SET usn = 0")
    conn.commit()
    return conn


def test_the_frequency_decks_front_hides_the_line_and_its_back_already_has_it():
    conn = _before()
    (q0, a0), production = _templates(conn, FREQ_MID)
    assert set(move_also_line(conn, now_ms=LATER_MS).values()) == {"moved"}
    assert _templates(conn, FREQ_MID) == [(q0.replace(ALSO_BLOCK, ALSO_FRONT_BLOCK), a0), production]
    assert _css(conn, FREQ_MID) == FREQ_CSS + ALSO_CSS + ALSO_FRONT_CSS


def test_it_is_data_only_and_marks_what_it_touched():
    conn = _before()
    before = tuple(conn.execute("SELECT scm, usn FROM col").fetchone())
    notes = conn.execute("SELECT * FROM notes ORDER BY id").fetchall()
    move_also_line(conn, now_ms=LATER_MS)
    assert tuple(conn.execute("SELECT scm, usn FROM col").fetchone()) == before  # no full upload
    assert conn.execute("SELECT mod FROM col").fetchone()[0] == LATER_MS
    assert list(map(tuple, conn.execute("SELECT * FROM notes ORDER BY id"))) == list(map(tuple, notes))
    dirty = {tuple(r) for r in conn.execute("SELECT id, mtime_secs FROM notetypes WHERE usn = -1")}
    assert dirty == {(mid, LATER_MS // 1000) for mid in (CEB_MID, NO_MID, FREQ_MID)}
    assert {tuple(r) for r in conn.execute("SELECT ntid, ord FROM templates WHERE usn = -1")} == {
        (mid, 0) for mid in (CEB_MID, NO_MID, FREQ_MID)
    }


def test_a_second_run_changes_nothing():
    conn = _before()
    move_also_line(conn)
    dump = list(conn.iterdump())
    assert set(move_also_line(conn, now_ms=LATER_MS).values()) == {"current"}
    assert list(conn.iterdump()) == dump


def test_a_front_it_cannot_read_stops_everything_before_the_first_write():
    conn = _before()
    conn.execute(
        "UPDATE templates SET config = ? WHERE ntid = ? AND ord = 0", (build_template_config("x", "y"), FREQ_MID)
    )
    dump = list(conn.iterdump())
    with pytest.raises(ValueError, match=FREQ_NAME):
        move_also_line(conn)
    assert list(conn.iterdump()) == dump


def test_a_collection_without_the_notetypes_is_left_alone():
    conn = _before()
    conn.execute("DELETE FROM notetypes")
    assert set(move_also_line(conn).values()) == {"absent"}


def test_the_command_reports_and_a_dry_run_writes_nothing(tmp_path: Path, monkeypatch, capsys):
    path = _collection_file(tmp_path)
    with sqlite3.connect(path) as conn:
        add_also_field(conn, now_ms=NOW_MS)
    monkeypatch.setattr(settings, "tt_collection_path", path)
    args = ["--backup-dir", str(tmp_path / "backups")]

    def front() -> str:
        with sqlite3.connect(path) as conn:
            return _templates(conn, CEB_MID)[0][0]

    assert main([*args, "--dry-run"]) == 0
    assert f"[DRY RUN] {CEBUANO_VOCAB.name!r}: moved" in capsys.readouterr().out
    assert ALSO_BLOCK in front()
    assert main(args) == 0
    assert f"{NORWEGIAN_VOCAB.name!r}: moved" in capsys.readouterr().out
    assert ALSO_FRONT_BLOCK in front()
    assert NOW < LATER_MS
