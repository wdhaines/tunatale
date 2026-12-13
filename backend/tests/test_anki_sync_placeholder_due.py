"""Layer 110 (tunatale-n3ti): a new card's placeholder ``due_at`` is not a change.

``sqlite_reader.py::compute_due_at`` gives an Anki card with no schedule (queue 0,
or buried/suspended with type 0) a ``due_at`` of today 04:00 UTC: its real place
is ``anki_due``, the new-queue position. So the day's first sync used to find
every NEW and buried-new direction "different" by ``due_at`` alone, rewrite each
one, and count it in ``pull_dirs`` (2,682 of 2,682 on the 2026-11-19 Norwegian
probe), which left ``pull_dirs`` unable to tell a quiet day from a busy one.

Real collection, real reader, real writer, push then pull as ``run_full_sync``
orders them. "The next local day" is TT's stored placeholder moved back one Anki
day, which is exactly what TT holds when the clock rolls over: Anki stores no
due for a new card, so the reader's side moves and TT's does not.
"""

from __future__ import annotations

import json
import sqlite3
import time
from datetime import timedelta

from app.models.srs_item import Direction, DirectionState, SRSState
from app.plugins.anki_sync.sync import AnkiSync, OfflineReader, OfflineWriter, _write_sync_soak_log
from app.srs.anki_mirror.rollover import anki_today, due_at_rollover_utc
from app.srs.database import SRSDatabase

_NO_DECK = "0. 6000 Most Frequent Norwegian Words [Part 1]"
_CARD_A, _NOTE_A = 30020, 3002  # løfte (noun): type 0, never reviewed
_CARD_B, _NOTE_B = 30030, 3003  # løfte (verb): type 0, never reviewed
_POS_A, _POS_B = 4242, 4243


def _deck(tmp_path, *, queue_a: int = 0) -> tuple[SRSDatabase, sqlite3.Connection]:
    """(db, conn): a TT deck seeded from a Norwegian collection holding two new cards."""
    from app.plugins.anki_sync.import_seed import import_seed
    from tests.conftest import build_norwegian_anki_db

    col = build_norwegian_anki_db(tmp_path, with_homographs=True)
    setup = sqlite3.connect(str(col))
    setup.execute("UPDATE cards SET due = ?, queue = ? WHERE id = ?", (_POS_A, queue_a, _CARD_A))
    setup.execute("UPDATE cards SET due = ? WHERE id = ?", (_POS_B, _CARD_B))
    setup.execute(
        "CREATE TABLE decks (id INTEGER PRIMARY KEY, name TEXT, mtime_secs INTEGER, usn INTEGER, common BLOB)"
    )
    setup.commit()
    setup.close()
    db_path = str(tmp_path / "tunatale_no.db")
    import_seed(
        anki_collection_path=col,
        anki_backup_dir=tmp_path / "bak",
        anki_media_path=tmp_path / "fake_media",
        deck_name=_NO_DECK,
        language_code="no",
        tunatale_db_path=db_path,
        media_dir=tmp_path / "media",
        fallback_log_path=tmp_path / "fallback.log",
    )
    conn = sqlite3.connect(str(col))
    conn.row_factory = sqlite3.Row
    return SRSDatabase(db_path), conn


def _sync(db: SRSDatabase, conn: sqlite3.Connection):
    """(push_report, pull_report) of one push-then-pull against the collection."""
    sync = AnkiSync(
        db=db,
        _reader=OfflineReader(conn, _NO_DECK, language_code="no"),
        _writer=OfflineWriter(conn),
        _anki_col_crt=conn.execute("SELECT crt FROM col").fetchone()[0],
        language_code="no",
    )
    push = sync.sync_push()
    return push, sync.sync_pull()


def _dir(db: SRSDatabase, note_id: int) -> DirectionState:
    return db.get_collocation_by_anki_note_id(note_id).directions[Direction.RECOGNITION]


def _roll_over(db: SRSDatabase, *note_ids: int):
    """Move TT's stored placeholder for *note_ids* back one Anki day: the next local day."""
    yesterday = due_at_rollover_utc(anki_today() - timedelta(days=1))
    with db._get_conn() as conn:
        for nid in note_ids:
            conn.execute(
                "UPDATE collocation_directions SET due_at = ? WHERE anki_card_id = ?",
                (yesterday.isoformat(), nid * 10),
            )
        conn.commit()
    return yesterday


def _anki_write(conn: sqlite3.Connection, sql: str, params: tuple) -> None:
    """An Anki-side edit, stamped as Anki stamps one (mod + usn=-1)."""
    conn.execute(sql, params)
    conn.commit()


def test_next_day_sync_writes_no_new_card_and_reports_the_placeholders(tmp_path):
    db, conn = _deck(tmp_path)
    try:
        _sync(db, conn)  # day 1: settles
        yesterday = _roll_over(db, _NOTE_A, _NOTE_B)
        assert _dir(db, _NOTE_A).due_at == yesterday  # the control: the roll-over landed

        push, pull = _sync(db, conn)

        assert pull.directions_updated == 0
        assert pull.placeholder_dues == 2
        # Not rewritten: TT keeps its own placeholder.
        assert _dir(db, _NOTE_A).due_at == yesterday
        assert _dir(db, _NOTE_B).due_at == yesterday
        assert _dir(db, _NOTE_A).anki_due == _POS_A

        log = tmp_path / "sync.log"
        _write_sync_soak_log(log, pull=pull, push=push, db=db)
        assert "pull_dirs=0 pull_placeholder_dues=2 conflicts=0" in log.read_text()
    finally:
        conn.close()


def test_new_card_moved_in_the_new_queue_is_still_pulled(tmp_path):
    db, conn = _deck(tmp_path)
    try:
        _sync(db, conn)
        _roll_over(db, _NOTE_A, _NOTE_B)
        _anki_write(conn, "UPDATE cards SET due = 9999, mod = ?, usn = -1 WHERE id = ?", (int(time.time()), _CARD_A))

        _, pull = _sync(db, conn)

        assert pull.directions_updated == 1
        assert pull.placeholder_dues == 1  # B only
        assert _dir(db, _NOTE_A).anki_due == 9999
        assert _dir(db, _NOTE_A).due_at == due_at_rollover_utc(anki_today())  # the whole candidate lands
    finally:
        conn.close()


def test_new_card_graded_in_anki_today_is_still_pulled(tmp_path):
    db, conn = _deck(tmp_path)
    try:
        _sync(db, conn)
        _roll_over(db, _NOTE_A, _NOTE_B)
        now = int(time.time())
        _anki_write(
            conn,
            "UPDATE cards SET type = 1, queue = 1, due = ?, left = 1, reps = 1, mod = ?, usn = -1, data = ? WHERE id = ?",
            (now + 600, now, json.dumps({"s": 0.4, "d": 7.1, "lrt": now}), _CARD_A),
        )
        _anki_write(
            conn,
            "INSERT INTO revlog VALUES (?, ?, -1, 3, -600, 0, 0, 5000, 0)",
            (now * 1000, _CARD_A),
        )

        _, pull = _sync(db, conn)

        assert pull.directions_updated == 1
        assert pull.placeholder_dues == 1  # B only
        a = _dir(db, _NOTE_A)
        assert a.state == SRSState.LEARNING
        assert a.reps == 1
    finally:
        conn.close()


def test_buried_new_card_on_both_sides_is_a_placeholder(tmp_path):
    """The 41 buried directions of the 2026-11-19 probe: buried in Anki, buried in TT, nothing else moved."""
    db, conn = _deck(tmp_path, queue_a=-3)
    try:
        _sync(db, conn)
        assert _dir(db, _NOTE_A).state == SRSState.BURIED  # the control: seeded buried
        yesterday = _roll_over(db, _NOTE_A, _NOTE_B)

        _, pull = _sync(db, conn)

        assert pull.directions_updated == 0
        assert pull.placeholder_dues == 2
        assert _dir(db, _NOTE_A).due_at == yesterday
    finally:
        conn.close()


def test_buried_new_card_released_in_anki_still_syncs_its_state(tmp_path):
    db, conn = _deck(tmp_path, queue_a=-3)
    try:
        _sync(db, conn)
        _roll_over(db, _NOTE_A, _NOTE_B)
        _anki_write(conn, "UPDATE cards SET queue = 0, mod = ?, usn = -1 WHERE id = ?", (int(time.time()), _CARD_A))

        _, pull = _sync(db, conn)

        assert pull.directions_updated == 1
        assert pull.placeholder_dues == 1
        a = _dir(db, _NOTE_A)
        assert a.state == SRSState.NEW
        assert a.bury_kind is None
    finally:
        conn.close()


def test_new_card_buried_in_anki_still_syncs_its_state(tmp_path):
    db, conn = _deck(tmp_path)
    try:
        _sync(db, conn)
        _roll_over(db, _NOTE_A, _NOTE_B)
        _anki_write(conn, "UPDATE cards SET queue = -3, mod = ?, usn = -1 WHERE id = ?", (int(time.time()), _CARD_A))

        _, pull = _sync(db, conn)

        assert pull.directions_updated == 1
        assert pull.placeholder_dues == 1
        a = _dir(db, _NOTE_A)
        assert a.state == SRSState.BURIED
        assert a.bury_kind == "sched"
    finally:
        conn.close()


def test_suspended_new_card_on_both_sides_is_a_placeholder(tmp_path):
    """compute_due_at gives a suspended type-0 card the same placeholder as a buried one."""
    db, conn = _deck(tmp_path, queue_a=-1)
    try:
        _sync(db, conn)
        assert _dir(db, _NOTE_A).state == SRSState.SUSPENDED  # the control: seeded suspended
        _roll_over(db, _NOTE_A, _NOTE_B)

        _, pull = _sync(db, conn)

        assert pull.directions_updated == 0
        assert pull.placeholder_dues == 2
    finally:
        conn.close()
