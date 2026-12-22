"""Versioned SRS schema migrations keyed on PRAGMA user_version.

Each migration is a function taking a sqlite3.Connection and running inside
a single transaction. Migrations must be idempotent (safe to re-run).
"""

from __future__ import annotations

import json
import logging
import re
import sqlite3
from datetime import date
from pathlib import Path

from app.common.guid import compute_guid
from app.srs.function_words import format_morphology_hint
from app.storage.db_backup import snapshot_before_migration

_logger = logging.getLogger(__name__)

CURRENT_VERSION = 61


class SchemaTooNewError(RuntimeError):
    """The database's schema is newer than this build knows how to read.

    Raised instead of booting, because the alternative is worse than not
    starting. ``migrate``'s loop is one-directional (``while version <
    CURRENT_VERSION``), so an older build against a newer DB used to sail
    straight past it and serve requests against columns and constraints it was
    never written for. Image rollback is not schema rollback — this is the
    mechanism that says so out loud.
    """


# Default 4am UTC for new cards / cards without a valid due_at
_DEFAULT_DUE_AT = "04:00:00+00:00"

_SUFFIX_RE = re.compile(r"^(.+?)\s\((.+)\)$")


def _table_exists(conn: sqlite3.Connection, name: str) -> bool:
    row = conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name=?",
        (name,),
    ).fetchone()
    return row is not None


def _column_exists(conn: sqlite3.Connection, table: str, column: str) -> bool:
    cols = {r[1] for r in conn.execute(f"PRAGMA table_info({table})").fetchall()}
    return column in cols


def _get_version(conn: sqlite3.Connection) -> int:
    return conn.execute("PRAGMA user_version").fetchone()[0]


def _set_version(conn: sqlite3.Connection, version: int) -> None:
    conn.execute(f"PRAGMA user_version = {int(version)}")


def migrate_v0_to_v1(conn: sqlite3.Connection) -> None:
    """Add the lemma column + index to v0 collocations."""
    if _table_exists(conn, "collocations") and not _column_exists(conn, "collocations", "lemma"):
        conn.execute("ALTER TABLE collocations ADD COLUMN lemma TEXT")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_collocations_lemma ON collocations(lemma)")
    _set_version(conn, 1)


def migrate_v1_to_v2(conn: sqlite3.Connection) -> None:
    """Split FSRS state into a child table; add guid + media + tags."""
    # Idempotency guard: if already migrated, just bump version.
    if _table_exists(conn, "collocation_directions"):
        _set_version(conn, 2)
        return

    # Drop indexes attached to the v1 table before renaming so fresh names
    # on the v2 table don't collide with their v1 counterparts.
    for idx in ("idx_collocations_due_date", "idx_collocations_state", "idx_collocations_lemma"):
        conn.execute(f"DROP INDEX IF EXISTS {idx}")

    conn.execute("ALTER TABLE collocations RENAME TO _collocations_v1")

    conn.execute("""
        CREATE TABLE collocations (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            text TEXT UNIQUE NOT NULL,
            translation TEXT NOT NULL DEFAULT '',
            language_code TEXT NOT NULL DEFAULT 'sl',
            word_count INTEGER NOT NULL DEFAULT 1,
            unit_difficulty INTEGER NOT NULL DEFAULT 1,
            source TEXT NOT NULL DEFAULT 'corpus',
            corpus_frequency INTEGER NOT NULL DEFAULT 0,
            lemma TEXT,
            guid TEXT UNIQUE,
            anki_note_id INTEGER,
            dirty_fields TEXT NOT NULL DEFAULT '',
            last_synced_at TEXT,
            created_at TEXT DEFAULT (datetime('now')),
            updated_at TEXT DEFAULT (datetime('now'))
        )
    """)
    conn.execute("CREATE INDEX idx_collocations_lemma ON collocations(lemma)")
    conn.execute("CREATE INDEX idx_collocations_guid ON collocations(guid)")

    conn.execute("""
        CREATE TABLE collocation_directions (
            collocation_id INTEGER NOT NULL REFERENCES collocations(id) ON DELETE CASCADE,
            direction TEXT NOT NULL CHECK(direction IN ('recognition','production')),
            stability REAL NOT NULL DEFAULT 1.0,
            fsrs_difficulty REAL NOT NULL DEFAULT 5.0,
            due_date TEXT NOT NULL,
            reps INTEGER NOT NULL DEFAULT 0,
            lapses INTEGER NOT NULL DEFAULT 0,
            state TEXT NOT NULL DEFAULT 'new',
            last_review TEXT,
            anki_card_id INTEGER,
            dirty_fsrs INTEGER NOT NULL DEFAULT 0,
            last_synced_at TEXT,
            PRIMARY KEY (collocation_id, direction)
        )
    """)
    conn.execute("CREATE INDEX idx_directions_due_date ON collocation_directions(due_date)")
    conn.execute("CREATE INDEX idx_directions_state ON collocation_directions(state)")
    conn.execute("CREATE INDEX idx_directions_anki_card_id ON collocation_directions(anki_card_id)")

    conn.execute("""
        CREATE TABLE media (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            collocation_id INTEGER REFERENCES collocations(id) ON DELETE CASCADE,
            kind TEXT NOT NULL CHECK(kind IN ('image','audio_forvo','audio_tts')),
            filename TEXT NOT NULL,
            path TEXT,
            anki_filename TEXT,
            sha256 TEXT,
            bytes INTEGER,
            created_at TEXT DEFAULT (datetime('now'))
        )
    """)
    conn.execute("CREATE INDEX idx_media_collocation ON media(collocation_id)")
    conn.execute("CREATE INDEX idx_media_anki_filename ON media(anki_filename)")

    conn.execute("""
        CREATE TABLE collocation_tags (
            collocation_id INTEGER NOT NULL REFERENCES collocations(id) ON DELETE CASCADE,
            tag TEXT NOT NULL,
            PRIMARY KEY (collocation_id, tag)
        )
    """)

    today = date.today()
    old_rows = conn.execute("SELECT * FROM _collocations_v1").fetchall()
    for row in old_rows:
        row_d = dict(row)
        guid = compute_guid(row_d["text"], row_d["language_code"])
        cursor = conn.execute(
            """
            INSERT INTO collocations
                (text, translation, language_code, word_count, unit_difficulty,
                 source, corpus_frequency, lemma, guid)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                row_d["text"],
                row_d["translation"],
                row_d["language_code"],
                row_d["word_count"],
                row_d["unit_difficulty"],
                row_d["source"],
                row_d["corpus_frequency"],
                row_d.get("lemma"),
                guid,
            ),
        )
        new_id = cursor.lastrowid

        # Recognition direction: copy verbatim from v1 FSRS fields.
        conn.execute(
            """
            INSERT INTO collocation_directions
                (collocation_id, direction, stability, fsrs_difficulty, due_date,
                 reps, lapses, state, last_review)
            VALUES (?, 'recognition', ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                new_id,
                row_d["stability"],
                row_d["fsrs_difficulty"],
                row_d["due_date"],
                row_d["reps"],
                row_d["lapses"],
                row_d["state"],
                row_d["last_review"],
            ),
        )

        conn.execute(
            """
            INSERT INTO collocation_directions
                (collocation_id, direction, stability, fsrs_difficulty, due_date,
                 reps, lapses, state, last_review)
            VALUES (?, 'production', 1.0, 5.0, ?, 0, 0, 'new', NULL)
            """,
            (new_id, today.isoformat()),
        )

    conn.execute("DROP TABLE _collocations_v1")
    _set_version(conn, 2)


def migrate_v2_to_v3(conn: sqlite3.Connection) -> None:
    """Add disambig_key; change UNIQUE(text) → UNIQUE(text, disambig_key); recompute all guids."""
    if _column_exists(conn, "collocations", "disambig_key"):
        _set_version(conn, 3)
        return

    # SQLite 3.26+ rewrites FK references on RENAME TABLE. Renaming "collocations"
    # to a temp name would corrupt FKs in collocation_directions/media/collocation_tags.
    # Workaround: create a new table, copy data, DROP the old table (no FK rewrite on
    # DROP), then RENAME the new table back to "collocations" (no FK rewrite since no
    # child table references the temp name).
    conn.execute("PRAGMA foreign_keys = OFF")
    try:
        for idx in ("idx_collocations_lemma", "idx_collocations_guid"):
            conn.execute(f"DROP INDEX IF EXISTS {idx}")

        conn.execute("""
            CREATE TABLE _collocations_v3 (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                text TEXT NOT NULL,
                translation TEXT NOT NULL DEFAULT '',
                language_code TEXT NOT NULL DEFAULT 'sl',
                word_count INTEGER NOT NULL DEFAULT 1,
                unit_difficulty INTEGER NOT NULL DEFAULT 1,
                source TEXT NOT NULL DEFAULT 'corpus',
                corpus_frequency INTEGER NOT NULL DEFAULT 0,
                lemma TEXT,
                guid TEXT UNIQUE,
                disambig_key TEXT NOT NULL DEFAULT '',
                anki_note_id INTEGER,
                dirty_fields TEXT NOT NULL DEFAULT '',
                last_synced_at TEXT,
                created_at TEXT DEFAULT (datetime('now')),
                updated_at TEXT DEFAULT (datetime('now')),
                UNIQUE(text, disambig_key)
            )
        """)

        old_rows = conn.execute("SELECT * FROM collocations").fetchall()
        for row in old_rows:
            row_d = dict(row)
            m = _SUFFIX_RE.match(row_d["text"])
            if m:
                bare_text = m.group(1)
                disambig = m.group(2)
            else:
                bare_text = row_d["text"]
                disambig = ""
            new_guid = compute_guid(bare_text, row_d["language_code"], disambig)
            conn.execute(
                """
                INSERT INTO _collocations_v3
                    (id, text, translation, language_code, word_count, unit_difficulty,
                     source, corpus_frequency, lemma, guid, disambig_key, anki_note_id,
                     dirty_fields, last_synced_at, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    row_d["id"],
                    bare_text,
                    row_d["translation"],
                    row_d["language_code"],
                    row_d["word_count"],
                    row_d["unit_difficulty"],
                    row_d["source"],
                    row_d["corpus_frequency"],
                    row_d.get("lemma"),
                    new_guid,
                    disambig,
                    row_d.get("anki_note_id"),
                    row_d.get("dirty_fields", ""),
                    row_d.get("last_synced_at"),
                    row_d.get("created_at"),
                    row_d.get("updated_at"),
                ),
            )

        conn.execute("DROP TABLE collocations")
        conn.execute("ALTER TABLE _collocations_v3 RENAME TO collocations")
        conn.execute("CREATE INDEX idx_collocations_lemma ON collocations(lemma)")
        conn.execute("CREATE INDEX idx_collocations_guid ON collocations(guid)")

        _set_version(conn, 3)
    finally:
        conn.execute("PRAGMA foreign_keys = ON")


def migrate_v3_to_v4(conn: sqlite3.Connection) -> None:
    """Repair child-table FK references corrupted by the pre-H2 v2→v3 migration.

    An earlier version of migrate_v2_to_v3 did ALTER TABLE collocations RENAME TO
    _collocations_v2 as its first step. SQLite 3.26+ auto-rewrites FK references in
    child tables on RENAME, leaving them pointing to the now-dropped _collocations_v2.
    Fresh DBs migrated with the fixed code are unaffected; only the live DB needs repair.
    """
    broken = conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND sql LIKE '%_collocations_v2%'"
    ).fetchone()
    if broken is None:
        _set_version(conn, 4)
        return

    conn.execute("PRAGMA foreign_keys = OFF")
    try:
        conn.execute("""
            CREATE TABLE _cd_fix (
                collocation_id INTEGER NOT NULL REFERENCES collocations(id) ON DELETE CASCADE,
                direction TEXT NOT NULL CHECK(direction IN ('recognition','production')),
                stability REAL NOT NULL DEFAULT 1.0,
                fsrs_difficulty REAL NOT NULL DEFAULT 5.0,
                due_date TEXT NOT NULL,
                reps INTEGER NOT NULL DEFAULT 0,
                lapses INTEGER NOT NULL DEFAULT 0,
                state TEXT NOT NULL DEFAULT 'new',
                last_review TEXT,
                anki_card_id INTEGER,
                dirty_fsrs INTEGER NOT NULL DEFAULT 0,
                last_synced_at TEXT,
                PRIMARY KEY (collocation_id, direction)
            )
        """)
        conn.execute("""
            INSERT INTO _cd_fix
                (collocation_id, direction, stability, fsrs_difficulty, due_date,
                 reps, lapses, state, last_review, anki_card_id, dirty_fsrs, last_synced_at)
            SELECT collocation_id, direction, stability, fsrs_difficulty, due_date,
                   reps, lapses, state, last_review, anki_card_id, dirty_fsrs, last_synced_at
            FROM collocation_directions
        """)
        for idx in ("idx_directions_due_date", "idx_directions_state", "idx_directions_anki_card_id"):
            conn.execute(f"DROP INDEX IF EXISTS {idx}")
        conn.execute("DROP TABLE collocation_directions")
        conn.execute("ALTER TABLE _cd_fix RENAME TO collocation_directions")
        conn.execute("CREATE INDEX idx_directions_due_date ON collocation_directions(due_date)")
        conn.execute("CREATE INDEX idx_directions_state ON collocation_directions(state)")
        conn.execute("CREATE INDEX idx_directions_anki_card_id ON collocation_directions(anki_card_id)")

        conn.execute("""
            CREATE TABLE _media_fix (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                collocation_id INTEGER REFERENCES collocations(id) ON DELETE CASCADE,
                kind TEXT NOT NULL CHECK(kind IN ('image','audio_forvo','audio_tts')),
                filename TEXT NOT NULL,
                path TEXT,
                anki_filename TEXT,
                sha256 TEXT,
                bytes INTEGER,
                created_at TEXT DEFAULT (datetime('now'))
            )
        """)
        conn.execute("""
            INSERT INTO _media_fix
                (id, collocation_id, kind, filename, path, anki_filename, sha256, bytes, created_at)
            SELECT id, collocation_id, kind, filename, path, anki_filename, sha256, bytes, created_at
            FROM media
        """)
        for idx in ("idx_media_collocation", "idx_media_anki_filename"):
            conn.execute(f"DROP INDEX IF EXISTS {idx}")
        conn.execute("DROP TABLE media")
        conn.execute("ALTER TABLE _media_fix RENAME TO media")
        conn.execute("CREATE INDEX idx_media_collocation ON media(collocation_id)")
        conn.execute("CREATE INDEX idx_media_anki_filename ON media(anki_filename)")

        conn.execute("""
            CREATE TABLE _ct_fix (
                collocation_id INTEGER NOT NULL REFERENCES collocations(id) ON DELETE CASCADE,
                tag TEXT NOT NULL,
                PRIMARY KEY (collocation_id, tag)
            )
        """)
        conn.execute("""
            INSERT INTO _ct_fix (collocation_id, tag)
            SELECT collocation_id, tag FROM collocation_tags
        """)
        conn.execute("DROP TABLE collocation_tags")
        conn.execute("ALTER TABLE _ct_fix RENAME TO collocation_tags")

        fk_issues = conn.execute("PRAGMA foreign_key_check").fetchall()
        if fk_issues:
            raise RuntimeError(f"FK check failed after v3→v4 repair: {fk_issues}")

        _set_version(conn, 4)
    finally:
        conn.execute("PRAGMA foreign_keys = ON")


def migrate_v4_to_v5(conn: sqlite3.Connection) -> None:
    """Add last_rating INTEGER to collocation_directions (nullable, default NULL)."""
    if not _column_exists(conn, "collocation_directions", "last_rating"):
        conn.execute("ALTER TABLE collocation_directions ADD COLUMN last_rating INTEGER")
    _set_version(conn, 5)


def migrate_v5_to_v6(conn: sqlite3.Connection) -> None:
    """Add anki_due INTEGER (nullable) to collocation_directions for new-card ordering."""
    if not _column_exists(conn, "collocation_directions", "anki_due"):
        conn.execute("ALTER TABLE collocation_directions ADD COLUMN anki_due INTEGER")
    _set_version(conn, 6)


def migrate_v6_to_v7(conn: sqlite3.Connection) -> None:
    """Add grammar and note TEXT columns to collocations (default '')."""
    for col in ("grammar", "note"):
        if not _column_exists(conn, "collocations", col):
            conn.execute(f"ALTER TABLE collocations ADD COLUMN {col} TEXT NOT NULL DEFAULT ''")
    _set_version(conn, 7)


def migrate_v7_to_v8(conn: sqlite3.Connection) -> None:
    """Add source context columns to collocations for LingQ-style capture."""
    if not _column_exists(conn, "collocations", "source_sentence"):
        conn.execute("ALTER TABLE collocations ADD COLUMN source_sentence TEXT NOT NULL DEFAULT ''")
    if not _column_exists(conn, "collocations", "source_lesson_id"):
        conn.execute("ALTER TABLE collocations ADD COLUMN source_lesson_id TEXT")
    if not _column_exists(conn, "collocations", "source_line_index"):
        conn.execute("ALTER TABLE collocations ADD COLUMN source_line_index INTEGER")
    _set_version(conn, 8)


def migrate_v8_to_v9(conn: sqlite3.Connection) -> None:
    """Drop pending_revlog table (no longer used after removing online mode)."""
    conn.execute("DROP TABLE IF EXISTS pending_revlog")
    conn.execute("DROP INDEX IF EXISTS idx_pending_revlog_cid")
    _set_version(conn, 9)


def migrate_v9_to_v10(conn: sqlite3.Connection) -> None:
    """Add last_review_time_ms INTEGER column to collocation_directions (default 0)."""
    if not _column_exists(conn, "collocation_directions", "last_review_time_ms"):
        conn.execute("ALTER TABLE collocation_directions ADD COLUMN last_review_time_ms INTEGER NOT NULL DEFAULT 0")
    _set_version(conn, 10)


def migrate_v10_to_v11(conn: sqlite3.Connection) -> None:
    """Add left INTEGER and due_at TEXT columns to collocation_directions for learning steps."""
    if not _column_exists(conn, "collocation_directions", "left"):
        conn.execute("ALTER TABLE collocation_directions ADD COLUMN left INTEGER")
    if not _column_exists(conn, "collocation_directions", "due_at"):
        conn.execute("ALTER TABLE collocation_directions ADD COLUMN due_at TEXT")
    _set_version(conn, 11)


def migrate_v11_to_v12(conn: sqlite3.Connection) -> None:
    """Repair invariant: state='new' implies last_review IS NULL.

    Companion fix to ``parse_fsrs_data`` (sqlite_reader.py) which previously
    synthesized ``last_review`` from due/ivl even when reps=0. Anki cards in
    queue=2 with reps=0 (e.g. from FSRS imports or raw uploads) leaked through
    that path and produced rows with state='new' AND last_review set, which
    then displayed wrong review-count widgets.

    The Python-side fix prevents new occurrences. This migration repairs any
    existing rows. Idempotent: matches 0 rows on the second run.
    """
    conn.execute(
        "UPDATE collocation_directions "
        "SET last_review = NULL "
        "WHERE state = 'new' AND last_review IS NOT NULL AND reps = 0"
    )
    _set_version(conn, 12)


def migrate_v12_to_v13(conn: sqlite3.Connection) -> None:
    """Add prior_state, prior_left, prior_stability to collocation_directions.

    These columns snapshot the pre-grade direction state so the Anki sync push
    can emit a revlog row whose (type, ivl, lastIvl) reflect the actual
    transition (e.g. REVIEW + Again → RELEARNING with a 10-min step). Without
    them, push falls back to a hardcoded type=2/positive-ivl shape that leaves
    Anki unable to reconstruct the user's prior step on the next UI rating.
    """
    if not _column_exists(conn, "collocation_directions", "prior_state"):
        conn.execute("ALTER TABLE collocation_directions ADD COLUMN prior_state TEXT")
    if not _column_exists(conn, "collocation_directions", "prior_left"):
        conn.execute("ALTER TABLE collocation_directions ADD COLUMN prior_left INTEGER")
    if not _column_exists(conn, "collocation_directions", "prior_stability"):
        conn.execute("ALTER TABLE collocation_directions ADD COLUMN prior_stability REAL")
    _set_version(conn, 13)


def migrate_v14_to_v15(conn: sqlite3.Connection) -> None:
    """Fill lemma for single-word rows that lack it.

    Existing rows imported before lemma was tracked have lemma=NULL, which
    breaks get_collocation_by_lemma_with_id lookups in transcript extraction.
    The casefold() normalization matches compute_guid() and add_collocation().
    """
    conn.execute(
        "UPDATE collocations SET lemma = CASE WHEN word_count = 1 THEN LOWER(text) ELSE lemma END WHERE lemma IS NULL",
    )
    _set_version(conn, 15)


def migrate_v13_to_v14(conn: sqlite3.Connection) -> None:
    """Add `anki_card_mod` to collocation_directions.

    Mirrors Anki's `cards.mod` so the review-queue sort can match Anki's
    secondary tiebreak under RetrievabilityAscending: `fnvhash(id, mod)`.
    Without it, two cards with identical FSRS state diverge in head-of-queue
    order between TT and Anki. Populated by sync_pull from cards.mod.
    """
    if not _column_exists(conn, "collocation_directions", "anki_card_mod"):
        conn.execute("ALTER TABLE collocation_directions ADD COLUMN anki_card_mod INTEGER")
    _set_version(conn, 14)


def migrate_v15_to_v16(conn: sqlite3.Connection) -> None:
    """Delete phantom direction rows left over from the auto-fill bug.

    Pre-fix `_build_directions` invented a default DirectionState for any
    direction whose Anki notetype had no template at that ord — most visibly
    for phonics on the "Basic" notetype, which produced production-side
    rows with `anki_card_id IS NULL` per import. The fix removes the auto-
    fill; this migration sweeps up the residue.

    Safe-to-delete criteria (intersection of all):
      - direction has `anki_card_id IS NULL` (no Anki card backs this row)
      - parent collocation has `anki_note_id IS NOT NULL` (synced from Anki,
        so the missing card is not "pending creation")
      - `reps = 0` and `dirty_fsrs = 0` (no review history, no pending push)

    User-added rows awaiting their first sync_create_new (`anki_note_id IS
    NULL`) are preserved.
    """
    conn.execute(
        """
        DELETE FROM collocation_directions
        WHERE anki_card_id IS NULL
          AND reps = 0
          AND dirty_fsrs = 0
          AND collocation_id IN (
            SELECT id FROM collocations WHERE anki_note_id IS NOT NULL
          )
        """,
    )
    _set_version(conn, 16)


def migrate_v16_to_v17(conn: sqlite3.Connection) -> None:
    """Index collocations.created_at for the Phase C recency-prioritized new queue.

    get_new_items ORDER BY now leads with c.created_at DESC so freshly auto-added
    cards from /listen surface ahead of the imported Anki backlog. Without an index
    on created_at, every queue rebuild does a full sort. See docs/anki-parity-layers.md
    Layer 24 for the rationale (intentional divergence from Anki's due-position
    ordering).
    """
    conn.execute("CREATE INDEX IF NOT EXISTS idx_collocations_created_at ON collocations(created_at)")
    _set_version(conn, 17)


def migrate_v17_to_v18(conn: sqlite3.Connection) -> None:
    """Add collocation_directions.introduced_at for the Layer 26 first-grade marker.

    `count_new_introduced_today` previously filtered on `prior_state='new' AND
    last_review today` — over-counting sticky-NEW cards whose introduction was
    on a prior day but happened to be reviewed again today. With `introduced_at`
    set only on the first NEW→non-NEW transition, the count now mirrors Anki's
    `newToday` counter exactly. Existing rows get NULL (no backfill); they
    naturally fall out of the count, restoring the historical "introduced 0
    today" state until grades populate the column going forward.
    """
    cols = {r[1] for r in conn.execute("PRAGMA table_info(collocation_directions)")}
    if "introduced_at" not in cols:
        conn.execute("ALTER TABLE collocation_directions ADD COLUMN introduced_at TEXT")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_directions_introduced_at ON collocation_directions(introduced_at)")
    _set_version(conn, 18)


def migrate_v18_to_v19(conn: sqlite3.Connection) -> None:
    """Add collocations.card_type to support Phase F cloze cards.

    'vocab' (default): existing Slovene Vocabulary notetype path.
    'cloze': Anki built-in Cloze notetype with {{c1::surface}} in source_sentence.
    """
    if not _column_exists(conn, "collocations", "card_type"):
        conn.execute("ALTER TABLE collocations ADD COLUMN card_type TEXT DEFAULT 'vocab'")
    _set_version(conn, 19)


def migrate_v19_to_v20(conn: sqlite3.Connection) -> None:
    """Add collocation_directions.bury_kind to distinguish sched vs user bury.

    Anki has two bury kinds: ``queue=-3`` (sched/sibling bury, auto-unburied at
    rollover) and ``queue=-2`` (user/manual bury, sticks until manually
    unburied). Before this migration TT collapsed both into ``state='buried'``
    and the daily ``unbury_if_needed`` sweep wiped them all — surfacing
    manually-buried Anki cards as reviewable in TT.

    Backfill: every existing ``state='buried'`` row gets ``bury_kind='user'``.
    Pessimistic but safe — sibling-buried rows from the current day would
    survive until the next sync_pull rewrites the kind from Anki's queue value.
    """
    if not _column_exists(conn, "collocation_directions", "bury_kind"):
        conn.execute("ALTER TABLE collocation_directions ADD COLUMN bury_kind TEXT")
    conn.execute("UPDATE collocation_directions SET bury_kind = 'user' WHERE state = 'buried' AND bury_kind IS NULL")
    _set_version(conn, 20)


def migrate_v20_to_v21(conn: sqlite3.Connection) -> None:
    """Add sentence_translation column to collocations for cloze sentence-level English.

    Stores the English translation of the full source sentence (e.g. "It's open
    every day" for source_sentence "Odprto je vsak dan"). Populated at cloze
    creation time from lesson generation_metadata. Default empty string for
    existing rows.
    """
    if not _column_exists(conn, "collocations", "sentence_translation"):
        conn.execute("ALTER TABLE collocations ADD COLUMN sentence_translation TEXT NOT NULL DEFAULT ''")
    _set_version(conn, 21)


def migrate_v21_to_v22(conn: sqlite3.Connection) -> None:
    """Expand media.kind CHECK constraint to allow 'audio_tts_sentence'.

    The v1→v2 migration created media with a CHECK constraint restricting kind
    to ('image','audio_forvo','audio_tts'), which rejects 'audio_tts_sentence'.
    This migration recreates the table without the CHECK. No data is moved —
    the schema is the same except for the constraint. See the v3→v4 pattern.
    """
    # Heuristic: if any row already uses the new kind, we've already migrated.
    row = conn.execute(
        "SELECT COUNT(*) FROM media WHERE kind = 'audio_tts_sentence'",
    ).fetchone()
    if row and row[0] > 0:
        _set_version(conn, 22)
        return

    conn.execute("PRAGMA foreign_keys = OFF")
    try:
        conn.execute("""
            CREATE TABLE _media_v22 (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                collocation_id INTEGER REFERENCES collocations(id) ON DELETE CASCADE,
                kind TEXT NOT NULL,
                filename TEXT NOT NULL,
                path TEXT,
                anki_filename TEXT,
                sha256 TEXT,
                bytes INTEGER,
                created_at TEXT DEFAULT (datetime('now'))
            )
        """)
        conn.execute("""
            INSERT INTO _media_v22
                (id, collocation_id, kind, filename, path, anki_filename, sha256, bytes, created_at)
            SELECT id, collocation_id, kind, filename, path, anki_filename, sha256, bytes, created_at
            FROM media
        """)
        for idx in ("idx_media_collocation", "idx_media_anki_filename"):
            conn.execute(f"DROP INDEX IF EXISTS {idx}")
        conn.execute("DROP TABLE media")
        conn.execute("ALTER TABLE _media_v22 RENAME TO media")
        conn.execute("CREATE INDEX idx_media_collocation ON media(collocation_id)")
        conn.execute("CREATE INDEX idx_media_anki_filename ON media(anki_filename)")
        _set_version(conn, 22)
    finally:
        conn.execute("PRAGMA foreign_keys = ON")


def migrate_v22_to_v23(conn: sqlite3.Connection) -> None:
    r"""Mark `audio` dirty on cloze collocations with sentence audio + anki_note_id.

    One-shot: gets pre-existing cloze rows that were synthesized by the TTS
    backfill primed for the next sync_push, which will attach [sound:...] to
    Back Extra and copy the MP3 into Anki's collection.media/. Idempotent
    for the 'audio' token.
    """
    conn.execute(r"""
        UPDATE collocations
        SET dirty_fields = CASE
            WHEN dirty_fields IS NULL OR dirty_fields = '' THEN 'audio'
            WHEN ',' || dirty_fields || ',' LIKE '%,audio,%' THEN dirty_fields
            ELSE dirty_fields || ',audio'
        END
        WHERE card_type = 'cloze'
          AND anki_note_id IS NOT NULL
          AND id IN (SELECT DISTINCT collocation_id FROM media WHERE kind = 'audio_tts_sentence')
    """)
    _set_version(conn, 23)


def migrate_v23_to_v24(conn: sqlite3.Connection) -> None:
    r"""Backfill ``due_at`` for every row where it is NULL.

    Phase 1 of the ``due_date``→``due_at`` schema collapse. After this
    migration every row has ``due_at`` populated. The column stays nullable
    only until v25 drops ``due_date``.
    """
    rows = conn.execute(
        """
        SELECT collocation_id, direction, due_date, due_at, state, anki_due
        FROM collocation_directions
        WHERE due_at IS NULL
        """
    ).fetchall()
    for r in rows:
        # Learning/relearning rows persist sub-day due_at; without their original
        # timestamp the safest reconstruction is the start of the date. All other
        # states sit at the rollover hour (4am UTC) on the date.
        if r["state"] in ("learning", "relearning"):
            due_at = f"{r['due_date']}T00:00:00+00:00"
        else:
            due_at = f"{r['due_date']}T04:00:00+00:00"
        conn.execute(
            "UPDATE collocation_directions SET due_at = ? WHERE collocation_id = ? AND direction = ?",
            (due_at, r["collocation_id"], r["direction"]),
        )
    _set_version(conn, 24)


def migrate_v24_to_v25(conn: sqlite3.Connection) -> None:
    r"""Drop ``due_date`` column from ``collocation_directions``.

    Phase 4 of the ``due_date``→``due_at`` schema collapse. ``due_at`` is now
    the single source of truth for due-time. The column is ``NOT NULL`` after
    this migration.
    """
    has_due_date = _column_exists(conn, "collocation_directions", "due_date")
    if not has_due_date:
        _set_version(conn, 25)
        return

    conn.execute("PRAGMA foreign_keys = OFF")
    try:
        for idx in (
            "idx_directions_due_date",
            "idx_directions_state",
            "idx_directions_anki_card_id",
            "idx_directions_introduced_at",
        ):
            conn.execute(f"DROP INDEX IF EXISTS {idx}")

        conn.execute("DROP TABLE IF EXISTS _cd_v25")
        conn.execute("""
            CREATE TABLE _cd_v25 (
                collocation_id INTEGER NOT NULL REFERENCES collocations(id) ON DELETE CASCADE,
                direction TEXT NOT NULL CHECK(direction IN ('recognition','production')),
                stability REAL NOT NULL DEFAULT 1.0,
                fsrs_difficulty REAL NOT NULL DEFAULT 5.0,
                due_at TEXT NOT NULL,
                reps INTEGER NOT NULL DEFAULT 0,
                lapses INTEGER NOT NULL DEFAULT 0,
                state TEXT NOT NULL DEFAULT 'new',
                last_review TEXT,
                last_review_time_ms INTEGER NOT NULL DEFAULT 0,
                anki_card_id INTEGER,
                anki_card_mod INTEGER,
                anki_due INTEGER,
                dirty_fsrs INTEGER NOT NULL DEFAULT 0,
                last_synced_at TEXT,
                last_rating INTEGER,
                left INTEGER,
                prior_state TEXT,
                prior_left INTEGER,
                prior_stability REAL,
                introduced_at TEXT,
                bury_kind TEXT,
                PRIMARY KEY (collocation_id, direction)
            )
        """)

        conn.execute("""
            INSERT INTO _cd_v25
                (collocation_id, direction, stability, fsrs_difficulty, due_at,
                 reps, lapses, state, last_review, last_review_time_ms,
                 anki_card_id, anki_card_mod, anki_due, dirty_fsrs, last_synced_at,
                 last_rating, left, prior_state, prior_left, prior_stability,
                 introduced_at, bury_kind)
            SELECT
                collocation_id, direction, stability, fsrs_difficulty,
                COALESCE(due_at, date(due_date) || 'T04:00:00+00:00'),
                reps, lapses, state, last_review, last_review_time_ms,
                anki_card_id, anki_card_mod, anki_due, dirty_fsrs, last_synced_at,
                last_rating, left, prior_state, prior_left, prior_stability,
                introduced_at, bury_kind
            FROM collocation_directions
        """)

        conn.execute("DROP TABLE collocation_directions")
        conn.execute("ALTER TABLE _cd_v25 RENAME TO collocation_directions")
        conn.execute("CREATE INDEX idx_directions_state ON collocation_directions(state)")
        conn.execute("CREATE INDEX idx_directions_anki_card_id ON collocation_directions(anki_card_id)")
        conn.execute("CREATE INDEX idx_directions_introduced_at ON collocation_directions(introduced_at)")
        conn.execute("CREATE INDEX idx_directions_due_at ON collocation_directions(due_at)")

        null_count = conn.execute("SELECT COUNT(*) FROM collocation_directions WHERE due_at IS NULL").fetchone()[0]
        if null_count > 0:  # pragma: no cover
            # Defensive: v23→v24 must have populated due_at for every row, and the
            # COALESCE in the INSERT above re-fills any that slipped through.
            # Reaching this branch implies an inconsistent DB; the explicit raise
            # surfaces it rather than letting NOT NULL violate downstream.
            raise RuntimeError(f"v25 migration: {null_count} rows still have NULL due_at")

        _set_version(conn, 25)
    finally:
        conn.execute("PRAGMA foreign_keys = ON")


def migrate_v25_to_v26(conn: sqlite3.Connection) -> None:
    """Create tt_revlog table mirroring Anki's revlog schema.

    Stage 0 of the event-sync migration: writes-only table that captures
    every grade event from TT and Anki. No reads consume it until Stage 2.
    """
    if _table_exists(conn, "tt_revlog"):
        _set_version(conn, 26)
        return

    conn.execute("PRAGMA foreign_keys = OFF")
    try:
        conn.execute("""
            CREATE TABLE tt_revlog (
                id INTEGER PRIMARY KEY,
                collocation_id INTEGER NOT NULL,
                direction TEXT NOT NULL CHECK(direction IN ('recognition','production')),
                button_chosen INTEGER NOT NULL,
                interval INTEGER NOT NULL,
                last_interval INTEGER NOT NULL,
                factor INTEGER NOT NULL,
                taken_millis INTEGER NOT NULL,
                review_kind INTEGER NOT NULL,
                anki_card_id INTEGER,
                FOREIGN KEY (collocation_id, direction)
                    REFERENCES collocation_directions(collocation_id, direction) ON DELETE CASCADE
            )
        """)
        conn.execute("CREATE INDEX IF NOT EXISTS idx_tt_revlog_card ON tt_revlog(anki_card_id)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_tt_revlog_coll ON tt_revlog(collocation_id, direction)")
        _set_version(conn, 26)
    finally:
        conn.execute("PRAGMA foreign_keys = ON")


def migrate_v26_to_v27(conn: sqlite3.Connection) -> None:
    """Add Stage-3b compare-mode shadow columns to collocation_directions.

    ``stability_replayed`` / ``fsrs_difficulty_replayed`` are nullable, written
    only by ``_pull_merge_direction`` in ``compare`` mode (the replay-derived
    FSRS state, for SQL-diffing against the authoritative columns during the
    ≥1-week soak). Authoritative ``stability`` / ``fsrs_difficulty`` are
    untouched. Dropped in Stage 3b step 6 (migration v28) once the flag flips.
    """
    for col in ("stability_replayed", "fsrs_difficulty_replayed"):
        if not _column_exists(conn, "collocation_directions", col):
            conn.execute(f"ALTER TABLE collocation_directions ADD COLUMN {col} REAL")
    _set_version(conn, 27)


def migrate_v27_to_v28(conn: sqlite3.Connection) -> None:
    """Add collocations.lemma_key — the space-joined lemma tuple used to match
    multi-word collocation spans in the transcript.

    Nullable; the column starts NULL on every row. It is populated lazily on
    first read (``transcript._build_collocation_index`` computes + persists it)
    and eagerly at the interactive add-phrase write site, so the request path
    lemmatizes each collocation at most once ever instead of on every request.
    A pure-SQL migration can't run the (runtime-configured) lemmatizer, so it
    only adds the column — backfill is the read path's job.
    """
    if not _column_exists(conn, "collocations", "lemma_key"):
        conn.execute("ALTER TABLE collocations ADD COLUMN lemma_key TEXT")
    _set_version(conn, 28)


def migrate_v28_to_v29(conn: sqlite3.Connection) -> None:
    """Backfill the grammar column for existing inflection clozes.

    Phase 4a inflection clozes stored the morphological hint in the cloze
    markup (``{{c1::sem::biti, 1sg}}``). The grammar column was added as a
    separate field later. This migration backfills grammar for any inflection
    cloze where it's still empty by reconstructing the feature from the
    ``disambig_key`` (``morph:noun-acc-sg`` → feature ``noun:acc:sg``).
    """
    saved_factory = conn.row_factory
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute(
            """
            SELECT id, lemma, disambig_key, language_code FROM collocations
            WHERE card_type = 'cloze'
              AND disambig_key LIKE 'morph:%'
              AND (grammar IS NULL OR grammar = '')
            """
        ).fetchall()
        for row in rows:
            feature = row["disambig_key"].replace("morph:", "", 1).replace("-", ":")
            hint = format_morphology_hint(row["lemma"] or "", feature, row["language_code"] or "")
            if hint:
                conn.execute(
                    "UPDATE collocations SET grammar = ? WHERE id = ?",
                    (hint, row["id"]),
                )
    finally:
        conn.row_factory = saved_factory
    _set_version(conn, 29)


def migrate_v29_to_v30(conn: sqlite3.Connection) -> None:
    """Add ignored_lemmas table for card-less ignore list.

    Stores lemmas the user has chosen to ignore that have no Anki card.
    TT-only — no USN, no sync involvement.
    """
    if _table_exists(conn, "ignored_lemmas"):
        _set_version(conn, 30)
        return
    conn.execute("""
        CREATE TABLE ignored_lemmas (
            language_code TEXT NOT NULL,
            lemma TEXT NOT NULL,
            created_at TEXT DEFAULT (datetime('now')),
            PRIMARY KEY (language_code, lemma)
        )
    """)
    _set_version(conn, 30)


def migrate_v30_to_v31(conn: sqlite3.Connection) -> None:
    """Add reversible-known snapshot columns + fsrs_force_next to collocation_directions.

    Supports exactly-reversible "un-mark known". ``mark_known`` snapshots the
    pre-known schedule (``known_prior_state``/``known_prior_stability``/
    ``known_prior_due_at``) on entry; ``restore_known`` writes it back and sets
    ``fsrs_force_next=1`` so the next sync_push force-writes the restored
    stability into Anki's ``cards.data`` (a restored card is ``review``, which
    otherwise lacks a TT→Anki stability-write signal and would be re-clobbered
    by the next take-Anki-verbatim pull). All four are TT-only — no USN, no sync
    to Anki.
    """
    for col, decl in (
        ("known_prior_state", "TEXT"),
        ("known_prior_stability", "REAL"),
        ("known_prior_due_at", "TEXT"),
        ("fsrs_force_next", "INTEGER NOT NULL DEFAULT 0"),
    ):
        if not _column_exists(conn, "collocation_directions", col):
            conn.execute(f"ALTER TABLE collocation_directions ADD COLUMN {col} {decl}")
    _set_version(conn, 31)


def migrate_v31_to_v32(conn: sqlite3.Connection) -> None:
    """Drop the Stage-3b compare-mode shadow columns from collocation_directions.

    ``stability_replayed`` / ``fsrs_difficulty_replayed`` (added in v27) were
    written only under ``event_sync_pull='compare'``. Stage 3b decommissioned the
    ``event_sync_pull`` flag — sync_pull now has a single path (collapsed merge +
    recompute detector), so the shadow columns are dead. TT-only; no USN, no sync.
    """
    for col in ("stability_replayed", "fsrs_difficulty_replayed"):
        if _column_exists(conn, "collocation_directions", col):
            conn.execute(f"ALTER TABLE collocation_directions DROP COLUMN {col}")
    _set_version(conn, 32)


def migrate_v32_to_v33(conn: sqlite3.Connection) -> None:
    """Add ``collocations.article`` — the gender/indefinite article (en/ei/et).

    Sourced from the Anki note's "Article" field (the "6000 Most Frequent
    Norwegian Words" notetype) and shown as a display-time prefix on the
    headword ("en orden"). The stored ``text`` is left bare so the GUID
    (``compute_guid(text, lang, disambig_key)``) is unchanged. TT-local
    display data; no USN, no sync, no Anki write.
    """
    if not _column_exists(conn, "collocations", "article"):
        conn.execute("ALTER TABLE collocations ADD COLUMN article TEXT NOT NULL DEFAULT ''")
    _set_version(conn, 33)


def migrate_v33_to_v34(conn: sqlite3.Connection) -> None:
    """Add ``collocations.extras`` — rich back-of-card fields as a JSON string.

    Holds an ordered list of ``{label, html, tier}`` entries (IPA, inflections,
    examples, dictionary entry…) sourced from the Anki notetype's secondary
    fields (the "6000 Most Frequent Norwegian Words" profile declares them).
    Display-only, optional, Anki-sourced; ``""`` for rows without any. No USN,
    no sync, no Anki write — the GUID and ``text`` are untouched.
    """
    if not _column_exists(conn, "collocations", "extras"):
        conn.execute("ALTER TABLE collocations ADD COLUMN extras TEXT NOT NULL DEFAULT ''")
    _set_version(conn, 34)


def migrate_v34_to_v35(conn: sqlite3.Connection) -> None:
    """Add domain CHECK constraints to ``collocation_directions.bury_kind`` and
    ``prior_state`` — mechanical enforcement of two column-level invariants that
    previously lived only in ``.claude/rules/anki-queue-parity.md`` prose (rules
    10 and 7). SQLite can't ``ALTER … ADD CHECK``, so recreate the table (the
    v24→v25 pattern).

    The CHECK literals below are frozen at v35. Their domains are single-sourced
    in ``app/srs/direction_fields.py`` (``BURY_KIND_DOMAIN`` / ``PRIOR_STATE_DOMAIN``)
    and pinned back to this migration by
    ``tests/test_direction_invariants.py::test_check_domains_match_registry`` — a
    new SRSState/bury-kind value added to the registry without widening this CHECK
    fails that test, signalling "write a v36 migration". TT-local schema: no USN,
    no Anki write, no ``col.scm`` bump.
    """
    existing_sql = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name='collocation_directions'"
    ).fetchone()[0]
    if "bury_kind IS NULL OR bury_kind IN" in existing_sql:  # already constrained (idempotent re-run)
        _set_version(conn, 35)
        return

    conn.execute("PRAGMA foreign_keys = OFF")
    try:
        for idx in (
            "idx_directions_state",
            "idx_directions_anki_card_id",
            "idx_directions_introduced_at",
            "idx_directions_due_at",
        ):
            conn.execute(f"DROP INDEX IF EXISTS {idx}")

        conn.execute("DROP TABLE IF EXISTS _cd_v35")
        conn.execute("""
            CREATE TABLE _cd_v35 (
                collocation_id INTEGER NOT NULL REFERENCES collocations(id) ON DELETE CASCADE,
                direction TEXT NOT NULL CHECK(direction IN ('recognition','production')),
                stability REAL NOT NULL DEFAULT 1.0,
                fsrs_difficulty REAL NOT NULL DEFAULT 5.0,
                due_at TEXT NOT NULL,
                reps INTEGER NOT NULL DEFAULT 0,
                lapses INTEGER NOT NULL DEFAULT 0,
                state TEXT NOT NULL DEFAULT 'new',
                last_review TEXT,
                last_review_time_ms INTEGER NOT NULL DEFAULT 0,
                anki_card_id INTEGER,
                anki_card_mod INTEGER,
                anki_due INTEGER,
                dirty_fsrs INTEGER NOT NULL DEFAULT 0,
                last_synced_at TEXT,
                last_rating INTEGER,
                left INTEGER,
                prior_state TEXT CHECK(
                    prior_state IS NULL OR prior_state IN
                    ('new','learning','review','relearning','suspended','buried','known')
                ),
                prior_left INTEGER,
                prior_stability REAL,
                introduced_at TEXT,
                bury_kind TEXT CHECK(bury_kind IS NULL OR bury_kind IN ('sched','user')),
                known_prior_state TEXT,
                known_prior_stability REAL,
                known_prior_due_at TEXT,
                fsrs_force_next INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (collocation_id, direction)
            )
        """)
        # Normalise legacy rows that would violate the new CHECK constraints.
        # Case-variant prior_state (e.g. 'REVIEW', 'New') is lowercased;
        # truly out-of-domain prior_state/bury_kind is NULLed. Note: NULLing a
        # corrupt bury_kind on a state='buried' row leaves it invisible to the
        # daily unbury sweep (which releases kind='sched' only) — accepted for
        # corrupt-data-only rows; the next sync self-heals via the
        # state/bury_kind diff (queue-parity rule 6).
        _fix_case = conn.execute("""
            UPDATE collocation_directions
            SET prior_state = LOWER(prior_state)
            WHERE prior_state IS NOT NULL
              AND prior_state != LOWER(prior_state)
              AND LOWER(prior_state) IN
                  ('new','learning','review','relearning','suspended','buried','known')
        """).rowcount
        _null_prior = conn.execute("""
            UPDATE collocation_directions
            SET prior_state = NULL
            WHERE prior_state IS NOT NULL
              AND prior_state NOT IN
                  ('new','learning','review','relearning','suspended','buried','known')
        """).rowcount
        _null_bury = conn.execute("""
            UPDATE collocation_directions
            SET bury_kind = NULL
            WHERE bury_kind IS NOT NULL
              AND bury_kind NOT IN ('sched','user')
        """).rowcount
        if _fix_case or _null_prior or _null_bury:
            _logger.warning(
                "v35 migration normalised legacy data: "
                "lowercased %d prior_state, NULLed %d prior_state, NULLed %d bury_kind",
                _fix_case,
                _null_prior,
                _null_bury,
            )

        conn.execute("""
            INSERT INTO _cd_v35 SELECT
                collocation_id, direction, stability, fsrs_difficulty, due_at,
                reps, lapses, state, last_review, last_review_time_ms,
                anki_card_id, anki_card_mod, anki_due, dirty_fsrs, last_synced_at,
                last_rating, left, prior_state, prior_left, prior_stability,
                introduced_at, bury_kind, known_prior_state, known_prior_stability,
                known_prior_due_at, fsrs_force_next
            FROM collocation_directions
        """)
        conn.execute("DROP TABLE collocation_directions")
        conn.execute("ALTER TABLE _cd_v35 RENAME TO collocation_directions")
        conn.execute("CREATE INDEX idx_directions_state ON collocation_directions(state)")
        conn.execute("CREATE INDEX idx_directions_anki_card_id ON collocation_directions(anki_card_id)")
        conn.execute("CREATE INDEX idx_directions_introduced_at ON collocation_directions(introduced_at)")
        conn.execute("CREATE INDEX idx_directions_due_at ON collocation_directions(due_at)")
        _set_version(conn, 35)
    finally:
        conn.execute("PRAGMA foreign_keys = ON")


def migrate_v35_to_v36(conn: sqlite3.Connection) -> None:
    """Reclassify comma-separated spelling-variant cards as single-word.

    Anki fronts that list alternate spellings of one word (Norwegian ``mot, imot``)
    were imported as multi-word collocations — ``word_count`` came from
    ``text.split()``, so ``mot, imot`` got ``word_count=2``. That made them invisible
    to the reader's single-word lookup and dropped them into the multi-word span
    index they never match.

    A front whose whitespace-token count equals its comma count plus one is exactly
    such a variant list: ``commas + 1`` comma-groups holding ``commas + 1`` total
    tokens means every group is a single token (a genuine phrase like ``god morgen``
    has 0 commas; ``hei, hvordan går det`` has 1 comma but 4 tokens). Reset those to
    ``word_count=1``. ``lemma`` stays as-is — the reader matches these via the
    per-surface variant index (``transcript._build_variant_index``), not the lemma
    column. Language-agnostic by construction; the Slovene deck has no such rows.
    """
    conn.execute(
        "UPDATE collocations SET word_count = 1 "
        "WHERE word_count > 1 "
        "AND word_count = (LENGTH(text) - LENGTH(REPLACE(text, ',', ''))) + 1"
    )
    _set_version(conn, 36)


def migrate_v36_to_v37(conn: sqlite3.Connection) -> None:
    """Add mtime_ns to media table + index on collocations.anki_note_id.

    ``mtime_ns`` enables the media-refresh optimisation: skip SHA256
    re-hashing when ``(size_bytes, mtime_ns)`` haven't changed since last
    sync. Nullable; pre-migration rows get NULL (self-healing warm-up).

    The ``anki_note_id`` index speeds up the peer-sync reconcile's
    ``get_collocation_by_anki_note_id`` lookups (previously unindexed).
    """
    if not _column_exists(conn, "media", "mtime_ns"):
        conn.execute("ALTER TABLE media ADD COLUMN mtime_ns INTEGER")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_collocations_anki_note_id ON collocations(anki_note_id)")
    _set_version(conn, 37)


def migrate_v37_to_v38(conn: sqlite3.Connection) -> None:
    """Create lesson_listens table for per-lesson 'listened' state.

    TT-only: tracks which lessons the user has listened to, with a
    per-lesson count and last-listened timestamp. Not involved in sync,
    FSRS, or queue assembly.
    """
    if _table_exists(conn, "lesson_listens"):
        _set_version(conn, 38)
        return
    conn.execute("""
        CREATE TABLE lesson_listens (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            lesson_id TEXT NOT NULL,
            listened_at TEXT NOT NULL,
            source TEXT NOT NULL DEFAULT 'listen' CHECK(source IN ('listen','import'))
        )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_lesson_listens_lesson_id ON lesson_listens(lesson_id)")
    _set_version(conn, 38)


def migrate_v38_to_v39(conn: sqlite3.Connection) -> None:
    """Create lesson_reviews table for per-lesson 'check your work reviewed' state.

    TT-only: records when a lesson-scoped review session was completed
    (drained). Gates the "Check your work" link to one-shot-per-listen — a
    fresh listen re-arms it, a completed review clears it. Not involved in
    sync, FSRS, or queue assembly.
    """
    if _table_exists(conn, "lesson_reviews"):
        _set_version(conn, 39)
        return
    conn.execute("""
        CREATE TABLE lesson_reviews (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            lesson_id TEXT NOT NULL,
            reviewed_at TEXT NOT NULL
        )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_lesson_reviews_lesson_id ON lesson_reviews(lesson_id)")
    _set_version(conn, 39)


def migrate_v39_to_v40(conn: sqlite3.Connection) -> None:
    """Add tt_revlog.budget_neutral flag (default 0).

    A lesson 'Check your work' re-grade of a card the listen already reviewed
    today updates FSRS state (an Again is a real same-day lapse) but must NOT
    re-charge the daily review budget — the card was counted once already. The
    flag lets ``count_reviews_completed_today`` exclude the second row while the
    row still replays through FSRS and syncs to Anki as an ordinary review.
    TT-only: Anki has no such column; a pushed row is a normal revlog entry.
    """
    if not _column_exists(conn, "tt_revlog", "budget_neutral"):
        conn.execute("ALTER TABLE tt_revlog ADD COLUMN budget_neutral INTEGER NOT NULL DEFAULT 0")
    _set_version(conn, 40)


def migrate_v40_to_v41(conn: sqlite3.Connection) -> None:
    """Create pending_listen_grades table for staged listen grades.

    TT-only: provisional grades sit here until the user reviews each card
    (apply) or bulk-commits via "Sync it". Not involved in sync, FSRS, or
    queue assembly. A re-listen UPSERTs the existing row for each
    (collocation_id, direction).
    """
    if _table_exists(conn, "pending_listen_grades"):
        _set_version(conn, 41)
        return
    conn.execute("""
        CREATE TABLE pending_listen_grades (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            lesson_id TEXT NOT NULL,
            collocation_id INTEGER NOT NULL,
            direction TEXT NOT NULL,
            rating TEXT NOT NULL,
            grade_class TEXT,
            created_at TEXT NOT NULL,
            UNIQUE(collocation_id, direction)
        )
    """)
    # (collocation_id, direction) lookups ride the UNIQUE index; the lesson-scoped
    # reads (get_pending_grades / count_pending_grades) need their own.
    conn.execute("CREATE INDEX IF NOT EXISTS idx_pending_listen_grades_lesson_id ON pending_listen_grades(lesson_id)")
    _set_version(conn, 41)


def migrate_v41_to_v42(conn: sqlite3.Connection) -> None:
    """Make the pending-listen bucket per-lesson: add ``lesson_id`` to the key.

    v41's key was global — ``UNIQUE(collocation_id, direction)`` — and
    ``stage_pending_grade``'s upsert set ``lesson_id = excluded.lesson_id``, so a
    listen on one lesson silently re-parented every card it shared with another.
    Measured 2026-08-05: one ordinary listen on day-4 took day-5's "Check your
    work" bucket from 145 rows to 85, moving 60 rows across, with nothing in the
    UI to say a number had changed.

    SQLite can't alter a UNIQUE constraint in place, so this is the v34→v35
    table-rebuild pattern — minus its ``PRAGMA foreign_keys`` dance, which this
    table doesn't need: ``collocation_id`` is a bare INTEGER with no REFERENCES.

    No de-duplication pass is needed on the copy. The new key is strictly WEAKER
    than the old one, so every row that satisfied ``UNIQUE(collocation_id,
    direction)`` also satisfies ``UNIQUE(lesson_id, collocation_id, direction)``
    — a live row cannot conflict.

    🚨 The matching DELETE scope is deliberately NOT changed. See
    ``DbPendingGradesMixin.clear_pending_grade`` for why making it lesson-scoped
    "for consistency" reintroduces the bug this migration fixes.
    """
    existing_sql = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name='pending_listen_grades'"
    ).fetchone()[0]
    if "UNIQUE(lesson_id, collocation_id, direction)" in existing_sql:  # already rebuilt (idempotent re-run)
        _set_version(conn, 42)
        return

    conn.execute("DROP TABLE IF EXISTS _plg_v42")
    conn.execute("""
        CREATE TABLE _plg_v42 (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            lesson_id TEXT NOT NULL,
            collocation_id INTEGER NOT NULL,
            direction TEXT NOT NULL,
            rating TEXT NOT NULL,
            grade_class TEXT,
            created_at TEXT NOT NULL,
            UNIQUE(lesson_id, collocation_id, direction)
        )
    """)
    conn.execute("""
        INSERT INTO _plg_v42 (id, lesson_id, collocation_id, direction, rating, grade_class, created_at)
        SELECT id, lesson_id, collocation_id, direction, rating, grade_class, created_at
        FROM pending_listen_grades
    """)
    conn.execute("DROP INDEX IF EXISTS idx_pending_listen_grades_lesson_id")
    conn.execute("DROP TABLE pending_listen_grades")
    conn.execute("ALTER TABLE _plg_v42 RENAME TO pending_listen_grades")
    # The (lesson_id, …) UNIQUE index now serves lesson-scoped reads as a prefix
    # match, but keep the dedicated index: it is narrower, and dropping it would
    # silently re-plan get_pending_grades / count_pending_grades.
    conn.execute("CREATE INDEX idx_pending_listen_grades_lesson_id ON pending_listen_grades(lesson_id)")
    _set_version(conn, 42)


def migrate_v42_to_v43(conn: sqlite3.Connection) -> None:
    """Link a base cloze to the word it covers (``base_collocation_id``).

    A word that cannot be pictured gets its production card as a **cloze**, and a
    cloze is a separate note on Anki's built-in ``Cloze`` notetype. It therefore
    has to keep its own collocation: ``sync_pull`` resolves each Anki note
    through ``get_collocation_by_anki_note_id``, one note to one row, and
    ``set_anki_ids`` assumes every direction's card belongs to that row's note.
    Folding the cloze's production direction onto the vocab row would make one
    collocation own two notes and break both.

    So the two rows stay, and this column records which word the cloze covers.
    Without it the reader has to infer the pairing from a shared lemma or text,
    which cannot distinguish a homograph (``løfte`` noun vs verb, 17 such pairs
    in the Norwegian deck) and cannot match a NULL lemma at all — the two ways
    the first version of the promotion phase's exclusion clause was wrong.

    Nullable, and no backfill: every existing row predates the promotion phase's
    cloze fallback, and there are zero minted base clozes in the real Norwegian
    collection. A backfill would have to guess the pairing from text, which is
    precisely what this column replaces.
    """
    if _column_exists(conn, "collocations", "base_collocation_id"):
        _set_version(conn, 43)
        return
    conn.execute("ALTER TABLE collocations ADD COLUMN base_collocation_id INTEGER REFERENCES collocations(id)")
    # The read is "does this word have a base cloze?" — i.e. a lookup BY the
    # covered word, not by the cloze. Without the index that is a table scan on
    # every transcript token.
    conn.execute("CREATE INDEX IF NOT EXISTS idx_collocations_base_collocation_id ON collocations(base_collocation_id)")
    _set_version(conn, 43)


def migrate_v44_to_v45(conn: sqlite3.Connection) -> None:
    """LLM-written cloze sentences, cached per word (``cloze_sentence_cache``).

    ``choose_cloze_sentence`` returns ``None`` when the note's own examples carry
    no blankable form of the word, and its docstring has always named the
    remedy — *"the word needs the LLM tier, which is not built"*. Those words get
    no production card at all: they are closed-class, so there is no image path
    either. This is where that tier's output lands (tunatale-keb0).

    Written by ``prestage_cloze_sentences`` off the critical path, read by
    ``_fallback_to_cloze`` at mint time. The pre-stage is why this is a table
    rather than a call: the mint makes no network call, and an LLM round trip
    inside the sync is the regression ``prestage_production_images`` exists to
    prevent.

    ``model_version`` is in the key, mirroring ``image_query_cache``: a model
    change invalidates cleanly instead of serving sentences written by a model
    whose prompt has since changed. ``status`` and ``competitors`` carry the
    judge's verdict so a reader can see WHY a sentence was kept without paying
    for the judgement again.
    """
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS cloze_sentence_cache (
            word           TEXT NOT NULL,
            language_code  TEXT NOT NULL,
            model_version  TEXT NOT NULL,
            sentence       TEXT NOT NULL,
            status         TEXT NOT NULL,
            competitors    TEXT NOT NULL DEFAULT '',
            updated_at     TEXT NOT NULL,
            PRIMARY KEY (word, language_code, model_version)
        )
        """
    )
    _set_version(conn, 45)


def migrate_v45_to_v46(conn: sqlite3.Connection) -> None:
    """Delete media rows whose collocation no longer exists.

    Eight of them on the Norwegian deck (2026-09-06), including two copies each
    of ``img_alibi.jpg`` / ``img_Lund.jpg`` / ``img_Hansen.jpg`` — the 2026-07-29
    ignore-list incident's debris.

    ⚠️ Debris, NOT an ongoing leak, and the difference is the reason this is a
    migration and not a change to ``delete_collocation``. The FK is declared
    ``ON DELETE CASCADE`` and ``db_base`` sets ``PRAGMA foreign_keys = ON``, so a
    delete today takes its media with it — verified by control before this was
    written: seed a collocation with an image row, call ``delete_collocation``,
    count what is left (0). The orphans predate that guarantee; several
    migrations here rebuild tables under ``PRAGMA foreign_keys = OFF``, which is
    where rows can outlive their parent.

    Rows only. The files they named stay on disk: a migration that reaches into
    the filesystem is not transactional, would run against a developer's real
    ``backend/media`` during tests, and an unreferenced jpg costs nothing beside
    the 331 MB of generated audio already there.
    """
    conn.execute(
        """
        DELETE FROM media
        WHERE collocation_id IS NOT NULL
          AND collocation_id NOT IN (SELECT id FROM collocations)
        """
    )
    _set_version(conn, 46)


def migrate_v46_to_v47(conn: sqlite3.Connection) -> None:
    """A translation OF THE SENTENCE for the LLM cloze tier (``sentence_translation``).

    ``cloze_sentence_cache`` held a sentence and the judge's verdict and nothing
    else, so at mint time the only gloss in scope was the WORD's. The mint used
    it (``ClozeChoice(gloss=unit.translation)``) and ``build_cloze_back_extra``
    wrote that one string into BOTH the ``<i>`` word slot and the
    ``<span class="st">`` sentence slot. 18 of 109 live cloze cards showed the
    same text twice — ``Han ble reddet {{c1::av}} legen.`` rendering as ``of``
    and ``of`` (tunatale-ml06). All 18 were function words, which is the tell:
    they have no usable deck-authored example, so they are exactly the words
    that fall to this tier.

    Data-only — no ``col.scm``, nothing Anki-side. The default is ``''`` rather
    than NULL because an absent translation is a real, expected state (the
    generator can decline) and every reader treats empty as "say nothing",
    which is the honest rendering. A duplicated gloss READS as a translation of
    the sentence and is not.
    """
    cols = {row[1] for row in conn.execute("PRAGMA table_info(cloze_sentence_cache)")}
    if "sentence_translation" not in cols:
        conn.execute("ALTER TABLE cloze_sentence_cache ADD COLUMN sentence_translation TEXT NOT NULL DEFAULT ''")
    _set_version(conn, 47)


def migrate_v47_to_v48(conn: sqlite3.Connection) -> None:
    """Blank the 18 cloze rows whose sentence gloss is a copy of the word gloss.

    The repair half of tunatale-ml06. Before :func:`migrate_v46_to_v47` there
    was nowhere to put a translation OF THE SENTENCE, so the mint passed the
    WORD's and ``build_cloze_back_extra`` wrote that one string into both the
    ``<i>`` slot and the ``<span class="st">`` slot. Measured on the live
    Norwegian deck 2026-09-11: 18 of 109 cloze collocations, every one of them a
    function word — the tell, since those are exactly the words with no usable
    deck-authored example and therefore the ones that reach the LLM tier.

    Blanking rather than guessing: an empty slot says nothing, while a
    duplicated gloss READS as a translation of the sentence and is not, which is
    why this survived four days unnoticed. The next ``prestage_cloze_sentences``
    pass fills them properly, now that the cache can hold one.

    ⚠️ ``dirty_fields`` is MERGED, never replaced — a translation edit still
    waiting to push must not be dropped by this repair. That flag is also what
    carries the fix to Anki: ``sync_push`` rebuilds Back Extra from
    ``sentence_translation``, which is the sanctioned path rather than a bespoke
    collection writer. Data-only, so no ``col.scm`` and no full upload.

    Scoped to ``card_type = 'cloze'``: a vocab row's Back Extra is composed by a
    different path, and its two fields agreeing carries no meaning here.
    """
    conn.execute(
        """
        UPDATE collocations
        SET sentence_translation = '',
            dirty_fields = CASE
                WHEN dirty_fields IS NULL OR dirty_fields = '' THEN 'sentence_translation'
                WHEN ',' || dirty_fields || ',' LIKE '%,sentence_translation,%' THEN dirty_fields
                ELSE dirty_fields || ',sentence_translation'
            END,
            updated_at = datetime('now')
        WHERE card_type = 'cloze'
          AND translation != ''
          AND sentence_translation = translation
        """
    )
    _set_version(conn, 48)


def migrate_v48_to_v49(conn: sqlite3.Connection) -> None:
    """Add ``collocations.card_data`` (tunatale-h0q3.42).

    A card whose content is authored rather than computed from a language
    table, the sentence card (``app.srs.sentence_card``), stores itself here
    as JSON: its cue, speaker, glosses and blank are a course's text, which
    lives only in the learner's database, never in the repo. TT-only: the
    note's fields are built from it, and sync never reads it back from Anki.
    Empty for every existing row.
    """
    if not _column_exists(conn, "collocations", "card_data"):
        conn.execute("ALTER TABLE collocations ADD COLUMN card_data TEXT NOT NULL DEFAULT ''")
    _set_version(conn, 49)


def migrate_v49_to_v50(conn: sqlite3.Connection) -> None:
    """Add ``collocations.sibling_group``: the rows whose cards share one Anki note (tunatale-h0q3.55).

    A lesson line's blanks and its whole-line card are clozes of one "TT Sentence"
    note, so Anki buries them as siblings. TT keeps one row per card, so the row
    id can no longer be the sibling identity: every TT bury test keys on
    ``COALESCE(sibling_group, row id)``, and ``sync_create_new`` mints one note per
    group. A line's group is ``sent:<lesson>:<line>`` (``SentenceCard.line_key``).

    Backfilled for UNLINKED sentence rows only. A linked one sits on a separate
    Cloze note of h0q3.42, a sibling of nothing in Anki; grouping it here would
    bury in TT what Anki serves. The live migration (phase 3) groups those as it
    re-mints them. NULL for every other row.
    """
    if not _column_exists(conn, "collocations", "sibling_group"):
        conn.execute("ALTER TABLE collocations ADD COLUMN sibling_group TEXT")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_collocations_sibling_group ON collocations(sibling_group)")
    rows = conn.execute(
        "SELECT id, card_data FROM collocations "
        "WHERE disambig_key LIKE 'sent:%' AND anki_note_id IS NULL AND sibling_group IS NULL"
    ).fetchall()
    for row_id, raw in rows:
        try:
            card = json.loads(raw)
            group = f"sent:{card['lesson_id']}:{card['line_index']}"
        except ValueError, TypeError, KeyError:
            continue
        conn.execute("UPDATE collocations SET sibling_group = ? WHERE id = ?", (group, row_id))
    _set_version(conn, 50)


def migrate_v50_to_v51(conn: sqlite3.Connection) -> None:
    """Add ``collocation_directions.anki_ord``: the Anki card's ``ord`` (tunatale-h0q3.60, Layer 94).

    Anki's TEMPLATE sort ranks the day's new cards by ``cards.ord``. TT ranked by
    direction (recognition 0, production 1), which is wrong for every card whose
    ord its direction does not imply: a lesson line's cards (all PRODUCTION, ords
    0..N on one note) and an ordinary Cloze card (PRODUCTION, ord 0).

    NULL for every existing row: only the collection knows a card's ord, and the
    next ``sync_pull`` writes it for every linked direction. Until then the queue
    ranks a NULL by direction, as before.
    """
    if not _column_exists(conn, "collocation_directions", "anki_ord"):
        conn.execute("ALTER TABLE collocation_directions ADD COLUMN anki_ord INTEGER")
    _set_version(conn, 51)


def migrate_v51_to_v52(conn: sqlite3.Connection) -> None:
    """Add ``sentence_card_marks``: the lesson cards the learner turned off (tunatale-h0q3.66).

    A row is a card key (``sent:<set>:<line>[:<s>-<e>]``) that ``mint_lesson_cards``
    skips, so a list card turned off stays off at every mint. TT-only: nothing is
    written to Anki, and nothing syncs.
    """
    conn.execute(
        "CREATE TABLE IF NOT EXISTS sentence_card_marks ("
        "card_key TEXT PRIMARY KEY, created_at TEXT NOT NULL DEFAULT (datetime('now')))"
    )
    _set_version(conn, 52)


def migrate_v52_to_v53(conn: sqlite3.Connection) -> None:
    """Add ``audio_reports``: a card's word take the learner said sounds wrong (tunatale-n4hj).

    A row is the take judged wrong (``reported_filename``), what the learner
    heard wrong (``letters`` as indexes into ``word``, ``what`` as chip codes,
    ``heard`` as typed), the take drawn to replace it, and the learner's verdict
    on that take. TT-only: nothing is written to Anki, and nothing syncs. No
    foreign key on purpose: the rows are the labelled set the sound check is
    measured on, so deleting the card must not delete them; ``word`` keeps them
    readable without it.
    """
    conn.execute(
        "CREATE TABLE IF NOT EXISTS audio_reports ("
        "id INTEGER PRIMARY KEY AUTOINCREMENT, "
        "collocation_id INTEGER NOT NULL, "
        "word TEXT NOT NULL, "
        "reported_filename TEXT, "
        "letters TEXT NOT NULL DEFAULT '[]', "
        "what TEXT NOT NULL DEFAULT '[]', "
        "heard TEXT NOT NULL DEFAULT '', "
        "candidate_filename TEXT, "
        "candidate_source TEXT, "
        "candidate_forvo_index INTEGER, "
        "verdict TEXT, "
        "created_at TEXT NOT NULL DEFAULT (datetime('now')), "
        "decided_at TEXT)"
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_audio_reports_collocation ON audio_reports(collocation_id)")
    _set_version(conn, 53)


def migrate_v53_to_v54(conn: sqlite3.Connection) -> None:
    """Add ``media.fingerprint``: a picture's edge hash and colour thumbnail (tunatale-iiwm.15).

    LanGeek serves one drawing under different bytes for near-identical senses,
    which the exact ``sha256`` guard cannot see. ``vocab_media.image_owner``
    compares a new LanGeek drawing with the ones other cards hold by this
    fingerprint (``app.cards.media.fingerprint``). NULL until first needed: the
    check fills a held drawing's fingerprint from its file, once, and ``''``
    records a file that could not be read.
    """
    if not _column_exists(conn, "media", "fingerprint"):
        conn.execute("ALTER TABLE media ADD COLUMN fingerprint TEXT")
    _set_version(conn, 54)


def migrate_v54_to_v55(conn: sqlite3.Connection) -> None:
    """Add ``ui_word_latch``: words whose Understand card reached the UI switch line (tunatale-xqqz.4).

    A UI label switches to the target language when each of its words' recognition
    cards sits in the rail's weeks band or above. Once a card has reached that line
    its labels stay switched through a lapse (owner, 2026-12-05); only a reset (state
    NEW) or deleting the card turns them back. This table remembers who reached it.
    Written only by ``ui_switch.switched_keys`` (design-xqqz4 § Latch storage); a
    trigger on ``collocation_directions`` was rejected because migrations rebuild that
    table by DROP + RENAME, which would drop it silently. TT-only: never synced.
    """
    conn.execute(
        "CREATE TABLE IF NOT EXISTS ui_word_latch ("
        "collocation_id INTEGER PRIMARY KEY REFERENCES collocations(id) ON DELETE CASCADE, "
        "reached_at TEXT NOT NULL)"
    )
    _set_version(conn, 55)


def migrate_v55_to_v56(conn: sqlite3.Connection) -> None:
    """Add ``ui_card_release``: which UI-label cards the daily step has brought in (tunatale-xqqz.4).

    The words the UI labels need come in a few a day (owner, 2026-12-05: "a few a
    day"), so the release phase must know which it has handled and how many it
    handled today. One row per list entry (``card_key`` = ``text|disambig_key``):
    ``released_on`` is the study day, ``action`` is ``added`` or ``moved`` (both
    spend the day's budget) or ``present`` (the card was already studied, so nothing
    was done and nothing spent). TT-only: never synced.
    """
    conn.execute(
        "CREATE TABLE IF NOT EXISTS ui_card_release ("
        "card_key TEXT PRIMARY KEY, released_on TEXT NOT NULL, "
        "action TEXT NOT NULL CHECK (action IN ('added', 'moved', 'present')))"
    )
    _set_version(conn, 56)


def migrate_v56_to_v57(conn: sqlite3.Connection) -> None:
    """Drop the retired Mark-as-Listened tables (tunatale-5i1p.16).

    ``pending_listen_grades`` held the listen popup's staged grades and
    ``lesson_reviews`` its "Check your work" completions. Grade is now the only
    way to mark a lesson studied, and nothing reads or writes either table. Owner,
    2026-12-06: delete them (every live DB held 0 staged rows). TT-only: neither
    was ever synced. ``tt_revlog.budget_neutral`` stays: rows written by Check
    your work still carry it and the review counts still honour it.
    """
    conn.execute("DROP TABLE IF EXISTS pending_listen_grades")
    conn.execute("DROP TABLE IF EXISTS lesson_reviews")
    _set_version(conn, 57)


def migrate_v57_to_v58(conn: sqlite3.Connection) -> None:
    """Add ``production_requests``: words the learner asked to get a production card (tunatale-dvdm.4).

    The reader's no-card produce rail offers *Make a production card*. A request path
    never opens the collection, so the tap is recorded here and the sync's production
    mint serves it (``db_sync._AWAITING_PRODUCTION_WHERE``). The mint deletes a row once it serves the word, and stamps
    ``declined_at`` when the word's notetype can never carry the card, so a request
    neither revives nor reads "asked" forever (PR #582 review F3, F5). TT-only:
    never synced.
    """
    conn.execute(
        "CREATE TABLE IF NOT EXISTS production_requests ("
        "collocation_id INTEGER PRIMARY KEY REFERENCES collocations(id) ON DELETE CASCADE, "
        "requested_at TEXT NOT NULL, declined_at TEXT)"
    )
    _set_version(conn, 58)


def migrate_v58_to_v59(conn: sqlite3.Connection) -> None:
    """Add ``same_meaning_pairs``: words the learner said mean the same (tunatale-fau0.5).

    The picture editor asks, when a picture is already on another card, whether
    the two words share one meaning. A yes is recorded here (owner, 2026-12-15:
    a database table, not the checked-in ``same_meaning.tsv``, which a deployed
    checkout cannot write), and the mint rule reads it beside the TSV, so a
    re-minted word starts with its production card suspended. Casefolded card
    fronts; ``kept`` is the word that kept its production card. TT-only: never
    synced.
    """
    conn.execute(
        "CREATE TABLE IF NOT EXISTS same_meaning_pairs ("
        "language_code TEXT NOT NULL, kept TEXT NOT NULL, other TEXT NOT NULL, recorded_at TEXT NOT NULL, "
        "PRIMARY KEY (language_code, kept, other))"
    )
    _set_version(conn, 59)


def migrate_v59_to_v60(conn: sqlite3.Connection) -> None:
    """Add ``dialogue_familiarity``: how well the learner says they know each dialogue (tunatale-h0q3.119).

    A dialogues-only run plays a dialogue every round, one round in three, or
    not at all by this answer (owner, 2026-12-21). Keyed by day, not lesson id,
    so a corrected lesson keeps it. TT-only: never synced, and no card, grade or
    queue reads it.
    """
    conn.execute(
        "CREATE TABLE IF NOT EXISTS dialogue_familiarity ("
        "curriculum_id TEXT NOT NULL, day INTEGER NOT NULL, "
        "familiarity TEXT NOT NULL CHECK(familiarity IN ('learning','well','by_heart')), "
        "updated_at TEXT NOT NULL, PRIMARY KEY (curriculum_id, day))"
    )
    _set_version(conn, 60)


def migrate_v60_to_v61(conn: sqlite3.Connection) -> None:
    """Add ``media.band``, ``base_filename`` and ``base_sha256``: a sentence band drawn into a picture (tunatale-fau0.7).

    A banded picture is a file of its own, the photo with the line under it. The
    row keeps the line and the photo's own file and digest: to redraw or take off
    the band, and so that the photo still counts as shown on this card
    (``image_digest_owner``). NULL on every row with no band. TT-only: Anki holds
    the finished file.
    """
    for column in ("band", "base_filename", "base_sha256"):
        if not _column_exists(conn, "media", column):
            conn.execute(f"ALTER TABLE media ADD COLUMN {column} TEXT")
    _set_version(conn, 61)


def migrate_v43_to_v44(conn: sqlite3.Connection) -> None:
    """Record that a word's image search came back empty (``image_unavailable_at``).

    The promotion mint used to fetch an image inline and, when the search
    returned nothing, route the word to a cloze on the spot. That fetch was
    tunatale-byw: a measured 10.0s median per image, up to 10 per sync, 88-97%% of
    a 30-160s sync. It now happens only in ``prestage_production_images``, off the
    critical path — which splits one question the mint used to answer in one go.

    "No image in TT" now means either *the pre-stage has not reached this word
    yet* or *this word cannot be pictured*, and those want opposite handling: the
    first must wait, the second must cloze. Clozing on the first would
    permanently mis-shape a word that was merely early. Only the pre-stage knows
    which it is, so it writes the answer here and the mint reads it.

    Second job: without this the pre-stage re-fetches every known-unpicturable
    word on every pass, since nothing records that it already tried.

    Nullable, no backfill. A set marker is short-lived by construction — the next
    mint clozes the word, which removes it from the awaiting-production set for
    good, so nothing needs to clear it.
    """
    if _column_exists(conn, "collocations", "image_unavailable_at"):
        _set_version(conn, 44)
        return
    conn.execute("ALTER TABLE collocations ADD COLUMN image_unavailable_at TEXT")
    _set_version(conn, 44)


_MIGRATIONS = {
    0: migrate_v0_to_v1,
    1: migrate_v1_to_v2,
    2: migrate_v2_to_v3,
    3: migrate_v3_to_v4,
    4: migrate_v4_to_v5,
    5: migrate_v5_to_v6,
    6: migrate_v6_to_v7,
    7: migrate_v7_to_v8,
    8: migrate_v8_to_v9,
    9: migrate_v9_to_v10,
    10: migrate_v10_to_v11,
    11: migrate_v11_to_v12,
    12: migrate_v12_to_v13,
    13: migrate_v13_to_v14,
    14: migrate_v14_to_v15,
    15: migrate_v15_to_v16,
    16: migrate_v16_to_v17,
    17: migrate_v17_to_v18,
    18: migrate_v18_to_v19,
    19: migrate_v19_to_v20,
    20: migrate_v20_to_v21,
    21: migrate_v21_to_v22,
    22: migrate_v22_to_v23,
    23: migrate_v23_to_v24,
    24: migrate_v24_to_v25,
    25: migrate_v25_to_v26,
    26: migrate_v26_to_v27,
    27: migrate_v27_to_v28,
    28: migrate_v28_to_v29,
    29: migrate_v29_to_v30,
    30: migrate_v30_to_v31,
    31: migrate_v31_to_v32,
    32: migrate_v32_to_v33,
    33: migrate_v33_to_v34,
    34: migrate_v34_to_v35,
    35: migrate_v35_to_v36,
    36: migrate_v36_to_v37,
    37: migrate_v37_to_v38,
    38: migrate_v38_to_v39,
    39: migrate_v39_to_v40,
    40: migrate_v40_to_v41,
    41: migrate_v41_to_v42,
    42: migrate_v42_to_v43,
    43: migrate_v43_to_v44,
    44: migrate_v44_to_v45,
    45: migrate_v45_to_v46,
    46: migrate_v46_to_v47,
    47: migrate_v47_to_v48,
    48: migrate_v48_to_v49,
    49: migrate_v49_to_v50,
    50: migrate_v50_to_v51,
    51: migrate_v51_to_v52,
    52: migrate_v52_to_v53,
    53: migrate_v53_to_v54,
    54: migrate_v54_to_v55,
    55: migrate_v55_to_v56,
    56: migrate_v56_to_v57,
    57: migrate_v57_to_v58,
    58: migrate_v58_to_v59,
    59: migrate_v59_to_v60,
    60: migrate_v60_to_v61,
}


def _has_anything_to_lose(conn: sqlite3.Connection) -> bool:
    """Does this database hold data a migration could destroy?

    A freshly bootstrapped file runs the whole v0 → CURRENT_VERSION chain with
    no rows in it, and snapshotting that preserves nothing while littering a
    directory nothing ever prunes. An established deployment that a user has
    simply not added cards to yet is the same case, and skipping it is equally
    correct — the snapshot exists to protect data, so no data means no snapshot.

    ``collocations`` is the right table to ask: it is the v0 base schema's only
    content table, and every other table in the chain hangs off it.
    """
    if not _table_exists(conn, "collocations"):
        return False
    return conn.execute("SELECT EXISTS(SELECT 1 FROM collocations)").fetchone()[0] == 1


def _schema_too_new_message(version: int, db_path: Path | str | None) -> str:
    stem = Path(db_path).stem if db_path is not None else "<db>"
    return (
        f"Database schema is v{version} but this build only understands "
        f"v{CURRENT_VERSION} — the code is OLDER than the database. Refusing to "
        f"start rather than run a newer schema under older code. Either roll the "
        f"code forward to a build with CURRENT_VERSION >= {version}, or restore "
        f"the pre-migration snapshot '{stem}.pre-v{CURRENT_VERSION}.db' that was "
        f"taken before the schema advanced past v{CURRENT_VERSION} (see "
        f"docs/deployment.md, Schema rollback)."
    )


def migrate(
    conn: sqlite3.Connection,
    *,
    db_path: Path | str | None = None,
    pre_migration_backup_dir: Path | None = None,
) -> None:
    """Run every pending migration in order, each inside its own transaction.

    ``BEGIN IMMEDIATE`` — rather than the deferred transaction sqlite3 would open
    on its own — is what makes both halves of that sentence true:

    - *Atomicity.* sqlite3 opens a transaction implicitly only for DML, so
      ``conn.in_transaction`` is still False after an ``ALTER TABLE``. A DDL-only
      migration would otherwise auto-commit statement by statement, and one that
      raised part-way would leave its earlier statements applied — the retry then
      dies on the statement that did land.
    - *Exclusivity.* Reading ``PRAGMA user_version`` and running the migration
      must be one unit. Two processes opening the same file (``app.main``'s
      lifespan opens every DB in ``DATABASE_URLS``, so a second backend migrates
      the first one's file too) would otherwise both pass the same version check
      and both run migration N, and the loser dies on ``duplicate column name``
      / ``table ... already exists``. Taking the write lock up front is also what
      lets the loser *wait*: upgrading a deferred read transaction to a write
      returns BUSY immediately, and ``busy_timeout`` does not apply to that case.

    The loser blocks on the lock, then re-reads the bumped version and skips the
    migration the winner just applied, so the two cooperate through the chain.

    The version check below is deliberately OUTSIDE that lock. Almost every call
    has nothing to do, and taking a write lock just to discover that would make
    merely *opening* an up-to-date database fail whenever anything else held the
    write lock — which breaks read-mostly openers like
    ``replay_fsrs_from_revlog``'s "backend appears live" guard.

    ``db_path`` + ``pre_migration_backup_dir`` (supplied by the app edge, by
    neither in-memory nor unit-test callers) enable the pre-migration snapshot.
    It is taken once, before the first migration body runs and outside the
    write lock, so a migration that dies part-way still leaves it behind — the
    case it most needs to cover. Both arguments are needed: an in-memory DB has
    a configured directory but no file to copy. A database with no rows is
    skipped — see ``_has_anything_to_lose``.
    """
    version = _get_version(conn)
    if version > CURRENT_VERSION:
        raise SchemaTooNewError(_schema_too_new_message(version, db_path))
    if version == CURRENT_VERSION:
        return
    if db_path is not None and pre_migration_backup_dir is not None and _has_anything_to_lose(conn):
        snapshot_before_migration(db_path, pre_migration_backup_dir, from_version=version)
    while _get_version(conn) < CURRENT_VERSION:
        _apply_next_pending_migration(conn)


def _apply_next_pending_migration(conn: sqlite3.Connection) -> None:
    """Apply exactly one pending migration, holding the write lock throughout.

    Does nothing if the version has already advanced — the second half of the
    double-check. A process that lost the ``BEGIN IMMEDIATE`` race re-reads the
    version its winner just bumped and declines to re-run that migration.
    """
    conn.execute("BEGIN IMMEDIATE")
    try:
        version = _get_version(conn)
        if version >= CURRENT_VERSION:
            conn.rollback()
            return
        migration = _MIGRATIONS.get(version)
        if migration is None:
            raise RuntimeError(f"No migration registered for version {version}")
        migration(conn)
        conn.commit()
    except Exception:
        conn.rollback()
        raise
