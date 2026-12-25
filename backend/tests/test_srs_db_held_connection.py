"""One SQLite connection for a whole read-mostly request (tunatale-38ke).

``GET /api/srs/due-counts`` over the Wolff course opened and closed 3012
connections in one request (profiled 2026-12-18: ~1.8 s of 2.6 s was connect,
pragmas and close). ``SRSDatabase.held_connection()`` lets the calling thread
reuse one connection while each call still commits as it did before.

A TEMP table lives only on the connection that created it, so it tells whether
two calls shared one: that is the oracle here, with no mock of sqlite3.
"""

from __future__ import annotations

import sqlite3
import threading

import pytest

from app.srs.database import SRSDatabase


@pytest.fixture
def file_db(tmp_path):
    path = tmp_path / "tt.db"
    db = SRSDatabase(f"sqlite:///{path}")
    yield db, path
    db.close()


def _make_temp(db) -> None:
    with db._get_conn() as conn:
        conn.execute("CREATE TEMP TABLE probe (x INTEGER)")


def _write_row(db, value: str) -> None:
    """A write through the same path every db method takes."""
    with db._get_conn() as conn:
        conn.execute("CREATE TABLE IF NOT EXISTS probe_rows (v TEXT)")
        conn.execute("INSERT INTO probe_rows (v) VALUES (?)", (value,))


def _rows_seen_by_another_connection(path) -> list[str]:
    other = sqlite3.connect(path)
    try:
        return [r[0] for r in other.execute("SELECT v FROM probe_rows")]
    except sqlite3.OperationalError:
        return []
    finally:
        other.close()


def _sees_temp(db) -> bool:
    with db._get_conn() as conn:
        return conn.execute("SELECT count(*) FROM sqlite_temp_master WHERE name = 'probe'").fetchone()[0] == 1


def test_without_a_hold_each_call_opens_its_own_connection(file_db):
    """Control: the oracle can tell two connections apart."""
    db, _ = file_db
    _make_temp(db)
    assert not _sees_temp(db)


def test_calls_inside_a_hold_share_one_connection(file_db):
    db, _ = file_db
    with db.held_connection():
        _make_temp(db)
        assert _sees_temp(db)
    assert not _sees_temp(db), "the held connection must close when the hold ends"


def test_each_call_inside_a_hold_still_commits(file_db):
    """A write is visible to another connection before the hold ends, as it was per call."""
    db, path = file_db
    with db.held_connection():
        _write_row(db, "v1")
        assert _rows_seen_by_another_connection(path) == ["v1"]


def test_a_failed_write_inside_a_hold_is_rolled_back(file_db):
    """As it is on a connection of its own (tunatale-xnv9.13): the next call's commit must not keep the half
    that ran, and the hold goes on working."""
    db, path = file_db
    with db.held_connection():
        _write_row(db, "before")
        _make_temp(db)
        with pytest.raises(RuntimeError, match="mid-write"), db._get_conn() as conn:
            conn.execute("INSERT INTO probe_rows (v) VALUES ('half')")
            raise RuntimeError("mid-write")
        assert _sees_temp(db), "still the held connection"
        _write_row(db, "after")
    assert _rows_seen_by_another_connection(path) == ["before", "after"]


def test_a_failed_write_inside_a_hold_releases_the_write_lock(file_db):
    """Another request must be able to write while the failed one's hold is still open."""
    db, path = file_db
    _write_row(db, "before")
    with db.held_connection():
        with pytest.raises(RuntimeError), db._get_conn() as conn:
            conn.execute("INSERT INTO probe_rows (v) VALUES ('half')")
            raise RuntimeError("mid-write")
        other = sqlite3.connect(path, timeout=0)
        try:
            other.execute("INSERT INTO probe_rows (v) VALUES ('other')")
            other.commit()
        finally:
            other.close()
    assert _rows_seen_by_another_connection(path) == ["before", "other"]


def test_a_hold_belongs_to_its_thread(file_db):
    """The db object is shared by every request: another thread must not use this hold."""
    db, _ = file_db
    seen: list[bool] = []
    with db.held_connection():
        _make_temp(db)
        t = threading.Thread(target=lambda: seen.append(_sees_temp(db)))
        t.start()
        t.join()
        assert _sees_temp(db)
    assert seen == [False]


def test_a_hold_closes_on_an_exception(file_db):
    db, _ = file_db
    with pytest.raises(RuntimeError), db.held_connection():
        _make_temp(db)
        raise RuntimeError("boom")
    assert not _sees_temp(db)


def test_a_nested_hold_reuses_the_outer_one(file_db):
    db, _ = file_db
    with db.held_connection():
        _make_temp(db)
        with db.held_connection():
            assert _sees_temp(db)
        assert _sees_temp(db), "the inner hold must not close the outer connection"


def test_an_in_memory_db_ignores_the_hold(srs_db):
    """:memory: already has one connection; the hold changes nothing."""
    with srs_db.held_connection():
        _make_temp(srs_db)
        assert _sees_temp(srs_db)


def test_a_transaction_inside_a_hold_keeps_its_own_connection(file_db):
    """begin_transaction's connection wins over the hold, so a rollback still rolls back."""
    db, path = file_db
    _write_row(db, "before")
    with db.held_connection(), db.begin_transaction(dry_run=True):
        _write_row(db, "rolled back")
    assert _rows_seen_by_another_connection(path) == ["before"]
