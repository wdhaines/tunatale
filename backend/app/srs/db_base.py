"""Shared infrastructure for the SRSDatabase mixin family.

Extracted verbatim from app/srs/database.py (god-module split, stage 3).
Holds connection/transaction management, the v0 bootstrap DDL, the shared
column/state constants, and the row->model mappers every concern mixin uses.
"""

from __future__ import annotations

import sqlite3
import threading
from collections.abc import Sequence
from contextlib import contextmanager, suppress
from datetime import UTC, datetime
from pathlib import Path

from app.common.connection_scope import lent_connection
from app.models.srs_item import Direction, DirectionState, SRSItem, SRSState
from app.models.syntactic_unit import SyntacticUnit, deserialize_extras
from app.srs.anki_mirror.rollover import anki_day_bounds_utc
from app.srs.direction_fields import DIRECTION_FIELDS
from app.srs.drill_card import is_drill_key
from app.srs.migrations import migrate


def _parse_last_review(value: str | None) -> datetime | None:
    """Parse last_review from DB. Handles both date and datetime strings."""
    if value is None:
        return None
    dt = datetime.fromisoformat(value)
    # Promote naive to UTC for safe comparisons
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt


def direction_state_from_row(row: sqlite3.Row) -> DirectionState:
    """One ``collocation_directions`` row (its ``direction`` plus every ``_DIR_COLUMNS`` column) as a
    DirectionState. The one builder every reader shares: hand-built copies in ``list_dirty`` and
    ``list_recently_graded_clean`` silently dropped fields (``bury_kind``, ``fsrs_force_next``, then
    ``anki_card_mod``, which made the push read every card as changed since the pull; Layer 99)."""
    d = Direction(row["direction"])
    due_at = (
        datetime.fromisoformat(row["due_at"]) if row["due_at"] else datetime.fromisoformat("2026-01-01T04:00:00+00:00")
    )
    prior_state_raw = row["prior_state"]
    introduced_at_raw = row["introduced_at"]
    return DirectionState(
        direction=d,
        due_at=due_at,
        stability=row["stability"],
        difficulty=row["fsrs_difficulty"],
        reps=row["reps"],
        lapses=row["lapses"],
        state=SRSState(row["state"]),
        last_review=_parse_last_review(row["last_review"]),
        last_review_time_ms=row["last_review_time_ms"] or 0,
        anki_card_id=row["anki_card_id"],
        anki_card_mod=row["anki_card_mod"],
        anki_due=row["anki_due"],
        anki_ord=row["anki_ord"],
        dirty_fsrs=bool(row["dirty_fsrs"]),
        last_synced_at=row["last_synced_at"],
        last_rating=row["last_rating"],
        left=row["left"],
        prior_state=SRSState(prior_state_raw) if prior_state_raw else None,
        prior_left=row["prior_left"],
        prior_stability=row["prior_stability"],
        introduced_at=datetime.fromisoformat(introduced_at_raw) if introduced_at_raw else None,
        bury_kind=row["bury_kind"] if "bury_kind" in row.keys() else None,  # noqa: SIM118
        fsrs_force_next=bool(row["fsrs_force_next"]),
    )


# Single-sourced in app.srs.anki_mirror.rollover; the legacy name stays importable here
# for existing call sites and tests.
_anki_day_bounds_utc = anki_day_bounds_utc


# v0 base schema. Fresh DBs go through v0 → v1 → v2 via migrations so every
# deployment converges on the same path.
_CREATE_COLLOCATIONS_V0 = """
CREATE TABLE IF NOT EXISTS collocations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    text TEXT UNIQUE NOT NULL,
    translation TEXT NOT NULL DEFAULT '',
    language_code TEXT NOT NULL DEFAULT 'sl',
    word_count INTEGER NOT NULL DEFAULT 1,
    unit_difficulty INTEGER NOT NULL DEFAULT 1,
    source TEXT NOT NULL DEFAULT 'corpus',
    corpus_frequency INTEGER NOT NULL DEFAULT 0,
    stability REAL NOT NULL DEFAULT 1.0,
    fsrs_difficulty REAL NOT NULL DEFAULT 5.0,
    due_date TEXT NOT NULL,
    reps INTEGER NOT NULL DEFAULT 0,
    lapses INTEGER NOT NULL DEFAULT 0,
    state TEXT NOT NULL DEFAULT 'new',
    last_review TEXT,
    created_at TEXT DEFAULT (datetime('now')),
    updated_at TEXT DEFAULT (datetime('now'))
)
"""

_CREATE_VIOLATIONS = """
CREATE TABLE IF NOT EXISTS violations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    collocation_text TEXT NOT NULL,
    day_number INTEGER NOT NULL,
    violation_type TEXT NOT NULL,
    details TEXT,
    created_at TEXT DEFAULT (datetime('now'))
)
"""

_CREATE_SYNC_CONFLICTS = """
CREATE TABLE IF NOT EXISTS sync_conflicts (
    id INTEGER PRIMARY KEY,
    guid TEXT NOT NULL,
    direction TEXT,
    field TEXT NOT NULL,
    local_value TEXT,
    remote_value TEXT,
    resolution TEXT NOT NULL,
    resolved_at TEXT NOT NULL
)
"""

_CREATE_ANKI_STATE_CACHE = """
CREATE TABLE IF NOT EXISTS anki_state_cache (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_at TEXT NOT NULL
)
"""

_CREATE_LEMMA_ANALYSIS_CACHE = """
CREATE TABLE IF NOT EXISTS lemma_analysis_cache (
    sentence       TEXT NOT NULL,
    language_code  TEXT NOT NULL,
    model_version  TEXT NOT NULL,
    analyses_json  TEXT NOT NULL,
    updated_at     TEXT NOT NULL,
    PRIMARY KEY (sentence, language_code, model_version)
)
"""

_CREATE_IMAGE_QUERY_CACHE = """
CREATE TABLE IF NOT EXISTS image_query_cache (
    word           TEXT NOT NULL,
    english        TEXT NOT NULL,
    model_version  TEXT NOT NULL,
    query          TEXT NOT NULL,
    updated_at     TEXT NOT NULL,
    PRIMARY KEY (word, english, model_version)
)
"""

_CREATE_LESSON_LISTENS = """
CREATE TABLE IF NOT EXISTS lesson_listens (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    lesson_id TEXT NOT NULL,
    listened_at TEXT NOT NULL,
    source TEXT NOT NULL DEFAULT 'listen' CHECK(source IN ('listen','import'))
)
"""

# Columns on `collocation_directions` mapped onto a DirectionState.
# Derived from the field registry (app/srs/direction_fields.py) — register new
# columns there, never append here.
_DIR_COLUMNS = tuple(f.column for f in DIRECTION_FIELDS)
# Ids per IN (...) list: under SQLite's default 999-variable limit on older builds.
_IN_CHUNK = 900

#: SQL for ``collocations.dirty_fields`` with ``card_data`` added (once): the flag
#: that makes the next push rebuild a "TT Sentence" note from its line's rows.
FLAG_CARD_DATA_SQL = """CASE
    WHEN dirty_fields IS NULL OR dirty_fields = '' THEN 'card_data'
    WHEN (',' || dirty_fields || ',') LIKE '%,card_data,%' THEN dirty_fields
    ELSE dirty_fields || ',card_data' END"""


def delete_collocation_rows(conn: sqlite3.Connection, row_ids: list[int]) -> None:
    """Delete collocations, the one way every delete does it (tunatale-fwzc).

    A cloze whose word is going away keeps its row, its note and its history and
    loses only ``base_collocation_id``, which has no ON DELETE action and so
    would refuse the delete. Nothing is flagged dirty: the link is TT-local.

    A lesson's drill card leaves its not-wanted mark (tunatale-h0q3.117): the sync
    adds a studied lesson's missing drill cards, so one deleted without a mark would
    be back the next morning. Grade shows it Off, and turning it on clears the mark.
    """
    placeholders = ",".join("?" * len(row_ids))
    keys = conn.execute(f"SELECT disambig_key FROM collocations WHERE id IN ({placeholders})", row_ids).fetchall()
    conn.executemany(
        "INSERT OR IGNORE INTO sentence_card_marks (card_key) VALUES (?)",
        [(key,) for (key,) in keys if is_drill_key(key or "")],
    )
    conn.execute(
        f"UPDATE collocations SET base_collocation_id = NULL WHERE base_collocation_id IN ({placeholders})", row_ids
    )
    conn.execute(f"DELETE FROM collocations WHERE id IN ({placeholders})", row_ids)


# States that should never surface in the due queue regardless of due_date.
_NON_REVIEWABLE_STATES = ("new", "suspended", "known", "buried")

# Column assignments that return a direction to a pristine NEW card (no FSRS
# history). Shared by `reset_collocation` and `set_state_by_id`'s NEW branch so
# the "what NEW means" definition lives in one place. `due_at = ?` is bound to
# today's 4 AM rollover by the caller (so the card reads due-today, not stuck).
_NEW_RESET_SET = (
    "state = 'new', stability = 1.0, fsrs_difficulty = 5.0, reps = 0, lapses = 0, due_at = ?, last_review = NULL"
)
# States that count as "in the learning bucket" (Anki queue=1 / queue=3).
# Shared by get_learning_items (review queue) and count_learning (badge).
_LEARNING_STATES = ("learning", "relearning")


# Journal modes that need no write: ``wal`` is already what we want, and
# ``memory`` is what a ``:memory:`` connection reports — it cannot become WAL.
_JOURNAL_MODES_TO_KEEP = ("wal", "memory")


def _configure_connection(conn: sqlite3.Connection) -> None:
    """Apply the standard pragmas to a fresh SQLite connection.

    - ``foreign_keys`` — enforce FK constraints (SQLite defaults them off).
    - ``busy_timeout`` — wait up to 5s for a lock instead of raising
      ``database is locked`` immediately. The live read endpoints
      (``/queue-stats``, ``/review-queue``) otherwise fail the instant a
      peer-sync holds a write transaction.
    - ``journal_mode = WAL`` — readers proceed against the last committed
      snapshot without blocking on the writer, so a slow sync (a big first
      import plus the optimize's divergence writes) doesn't lock out the UI.
      A no-op on ``:memory:`` connections (stays ``memory``).

    Setting the journal mode is the one statement here that can fail. It needs a
    brief exclusive lock and, unlike ordinary statements, does NOT honour
    ``busy_timeout`` — it returns SQLITE_BUSY the instant another connection is
    mid-write. Since the mode is a property of the *file*, not the connection,
    both the "already set" and the "someone else is setting it" cases mean the
    work is done or being done by somebody: read first, and treat a lost race as
    success. Getting this wrong killed the loser of a two-process open before it
    reached a migration.
    """
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA busy_timeout = 5000")
    if conn.execute("PRAGMA journal_mode").fetchone()[0].lower() not in _JOURNAL_MODES_TO_KEEP:
        # Suppressed because losing the race is a success for our purposes. Worst
        # case this connection runs under the file's existing journal mode, which
        # is correct, just less concurrent — and every other statement honours
        # busy_timeout, so nothing downstream is at risk.
        with suppress(sqlite3.OperationalError):
            conn.execute("PRAGMA journal_mode = WAL")


class SRSDatabaseBase:
    """SQLite-backed SRS repository.

    Use `:memory:` as db_path for in-memory test databases.
    """

    def close(self) -> None:
        """Explicitly close the in-memory connection."""
        if self._in_memory and self._conn is not None:
            self._conn.close()
            self._conn = None  # type: ignore[assignment]

    def __enter__(self) -> SRSDatabaseBase:
        return self

    def __exit__(self, *_) -> None:
        self.close()

    def __init__(
        self,
        db_path: str = ":memory:",
        *,
        pre_migration_backup_dir: Path | None = None,
        anki_config_expires: bool = True,
    ) -> None:
        # Whether mirrored Anki deck config ages out (cache_registry
        # max_age_days). True for a deck that syncs: sync_pull re-stamps every
        # config row, so an old row means sync is broken. False for a deck that
        # can NEVER sync (another account's, app.storage.user_dbs): nothing
        # would ever re-stamp it, so its seeded config is authoritative instead
        # of silently reverting to defaults after 30 days (tunatale-98zf.5).
        self.anki_config_expires = anki_config_expires
        # Where to park a snapshot of the schema a pending migration is about to
        # leave behind. Supplied by app.main's lifespan from settings; None
        # everywhere else (tests, CLI one-offs), which skips the snapshot.
        self._pre_migration_backup_dir = pre_migration_backup_dir
        self._path: str | None = None
        # This thread's connection while a held_connection() block runs.
        self._held = threading.local()
        self._in_memory = db_path == ":memory:"
        if self._in_memory:
            self._conn = sqlite3.connect(":memory:", check_same_thread=False)
            # One connection serves every caller, and tests drive it from
            # worker threads (asyncio.to_thread under gather): two threads
            # stepping it at once corrupt each other's cursors (tunatale-fcbq).
            # Reentrant, because a method holding the connection calls others.
            self._mem_lock = threading.RLock()
            self._conn.row_factory = sqlite3.Row
            _configure_connection(self._conn)
            self._init_schema(self._conn)
        else:
            # Handle sqlite:// URL format
            if db_path.startswith("sqlite:///"):
                db_path = db_path[10:]  # Remove "sqlite:///"
            path = Path(db_path)
            path.parent.mkdir(parents=True, exist_ok=True)
            self._path = str(path)
            self._conn = None
            with self._file_conn() as conn:
                self._init_schema(conn)

    @property
    def path(self) -> str | None:
        """The database file, or ``None`` for an in-memory one."""
        return self._path

    def _init_schema(self, conn: sqlite3.Connection) -> None:
        conn.execute(_CREATE_COLLOCATIONS_V0)
        conn.execute(_CREATE_VIOLATIONS)
        conn.commit()
        migrate(
            conn,
            db_path=self._path,
            pre_migration_backup_dir=self._pre_migration_backup_dir,
        )
        conn.execute(_CREATE_SYNC_CONFLICTS)
        conn.execute(_CREATE_ANKI_STATE_CACHE)
        conn.execute(_CREATE_LEMMA_ANALYSIS_CACHE)
        conn.execute(_CREATE_IMAGE_QUERY_CACHE)
        conn.execute(_CREATE_LESSON_LISTENS)
        conn.commit()

    def _connect(self) -> sqlite3.Connection:
        """A new connection to the database file, set up as every call expects it."""
        conn = sqlite3.connect(self._path, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        _configure_connection(conn)
        return conn

    @contextmanager
    def _file_conn(self):
        conn = self._connect()
        try:
            yield conn
            conn.commit()
        finally:
            conn.close()

    @contextmanager
    def held_connection(self):
        """Reuse one connection for this thread's calls until the block ends (tunatale-38ke).

        Each call still commits on exit, exactly as with its own connection, so
        a write is durable and its lock released call by call; only connect,
        the pragmas and close are paid once. The hold is per thread because one
        db object serves every request. ``begin_transaction`` still takes
        precedence, a nested hold reuses the outer one, and ``:memory:`` (one
        connection already) ignores it. Measured: ``GET /api/srs/due-counts``
        over 41 lessons opened 3012 connections, ~1.8 s of 2.6 s.

        A request reuses its connections without a hold (``connection_scope``,
        tunatale-xnv9.15); the hold borrows one of those. It still serves work
        outside a request.
        """
        local = self._held
        if self._in_memory or getattr(local, "conn", None) is not None:
            yield self
            return
        with lent_connection(self, self._connect) as conn:
            local.conn = conn
            try:
                yield self
            finally:
                local.conn = None

    @contextmanager
    def _get_conn(self):
        txn = getattr(self, "_txn_conn", None)
        held = getattr(self._held, "conn", None)
        if txn is not None:
            yield txn
        elif self._in_memory:
            with self._mem_lock:
                yield self._conn
        elif held is not None:
            # A connection of its own drops a failed call's half-finished write by closing. This one
            # stays open, so the next call's commit would keep it (tunatale-xnv9.13).
            try:
                yield held
                held.commit()
            except BaseException:
                held.rollback()
                raise
        else:
            with lent_connection(self, self._connect) as conn:
                yield conn

    def _commit(self, conn: sqlite3.Connection) -> None:
        if getattr(self, "_txn_conn", None) is not None:
            return  # transaction context handles commits
        if self._in_memory:
            conn.commit()
        # file-backed contexts commit on exit

    @contextmanager
    def begin_transaction(self, dry_run: bool = False):
        """Wrap subsequent DB calls in a single transaction.

        COMMIT on success unless dry_run=True; ROLLBACK on any exception.
        """
        assert not hasattr(self, "_txn_conn"), "Nested transactions not supported"
        if self._in_memory:
            conn = self._conn
            prev_iso = conn.isolation_level
            conn.isolation_level = None
            conn.execute("BEGIN")
        else:
            conn = self._connect()
            conn.isolation_level = None
            conn.execute("BEGIN")
        self._txn_conn = conn
        try:
            yield self
            if dry_run:
                conn.execute("ROLLBACK")
            else:
                conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise
        finally:
            del self._txn_conn
            if self._in_memory:
                conn.isolation_level = prev_iso
            else:
                conn.close()

    def _load_directions(self, conn: sqlite3.Connection, collocation_id: int) -> dict[Direction, DirectionState]:
        rows = conn.execute(
            f"SELECT direction, {', '.join(_DIR_COLUMNS)} FROM collocation_directions WHERE collocation_id = ?",
            (collocation_id,),
        ).fetchall()
        directions: dict[Direction, DirectionState] = {}
        for row in rows:
            ds = direction_state_from_row(row)
            directions[ds.direction] = ds
        return directions

    def _load_directions_for(
        self, conn: sqlite3.Connection, collocation_ids: Sequence[int]
    ) -> dict[int, dict[Direction, DirectionState]]:
        """``_load_directions`` for many rows in one query per chunk (tunatale-xnv9.3).

        Each row's directions keep the per-row order: the per-row query reads the
        (collocation_id, direction) primary key, so they come in direction order.
        A row with none gets an empty dict, as ``_load_directions`` gives it.
        """
        out: dict[int, dict[Direction, DirectionState]] = {cid: {} for cid in collocation_ids}
        ids = list(out)
        for start in range(0, len(ids), _IN_CHUNK):
            chunk = ids[start : start + _IN_CHUNK]
            rows = conn.execute(
                f"SELECT collocation_id, direction, {', '.join(_DIR_COLUMNS)} FROM collocation_directions "
                f"WHERE collocation_id IN ({','.join('?' * len(chunk))}) ORDER BY collocation_id, direction",
                chunk,
            ).fetchall()
            for row in rows:
                ds = direction_state_from_row(row)
                out[row["collocation_id"]][ds.direction] = ds
        return out

    def _rows_to_items(self, conn: sqlite3.Connection, rows: Sequence[sqlite3.Row]) -> list[SRSItem]:
        """``_row_to_item`` over *rows*, their directions loaded in one query, not one per row."""
        directions = self._load_directions_for(conn, [r["id"] for r in rows])
        return [self._row_to_item(conn, r, directions[r["id"]]) for r in rows]

    def _row_to_item(
        self,
        conn: sqlite3.Connection,
        row: sqlite3.Row,
        directions: dict[Direction, DirectionState] | None = None,
    ) -> SRSItem:
        unit = SyntacticUnit(
            text=row["text"],
            translation=row["translation"],
            word_count=row["word_count"],
            difficulty=row["unit_difficulty"],
            source=row["source"],
            frequency=row["corpus_frequency"],
            lemma=row["lemma"],
            guid=row["guid"],
            disambig_key=row["disambig_key"],
            article=row["article"] if "article" in row.keys() else "",  # noqa: SIM118
            extras=deserialize_extras(row["extras"] if "extras" in row.keys() else None),  # noqa: SIM118
            grammar=row["grammar"],
            note=row["note"],
            source_sentence=row["source_sentence"],
            source_sentence_translation=row["sentence_translation"] if "sentence_translation" in row.keys() else "",  # noqa: SIM118
            source_lesson_id=row["source_lesson_id"],
            source_line_index=row["source_line_index"],
            card_type=row["card_type"] if "card_type" in row.keys() else "vocab",  # noqa: SIM118
            card_data=row["card_data"] if "card_data" in row.keys() else "",  # noqa: SIM118
        )
        if directions is None:
            directions = self._load_directions(conn, row["id"])
        return SRSItem(
            syntactic_unit=unit,
            directions=directions,
            guid=row["guid"],
            anki_note_id=row["anki_note_id"],
        )
