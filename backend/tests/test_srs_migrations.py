"""Tests for versioned SRS database migrations."""

import sqlite3
import threading
from datetime import date

import pytest

from app.srs.migrations import CURRENT_VERSION, _set_version, migrate


def _make_v1_conn() -> sqlite3.Connection:
    """In-memory DB at schema version 1 (has lemma column, no directions)."""
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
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
            stability REAL NOT NULL DEFAULT 1.0,
            fsrs_difficulty REAL NOT NULL DEFAULT 5.0,
            due_date TEXT NOT NULL,
            reps INTEGER NOT NULL DEFAULT 0,
            lapses INTEGER NOT NULL DEFAULT 0,
            state TEXT NOT NULL DEFAULT 'new',
            last_review TEXT,
            lemma TEXT,
            created_at TEXT DEFAULT (datetime('now')),
            updated_at TEXT DEFAULT (datetime('now'))
        )
    """)
    conn.execute("""
        CREATE TABLE violations (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            collocation_text TEXT NOT NULL,
            day_number INTEGER NOT NULL,
            violation_type TEXT NOT NULL,
            details TEXT,
            created_at TEXT DEFAULT (datetime('now'))
        )
    """)
    conn.execute("PRAGMA user_version = 1")
    conn.commit()
    return conn


def _insert(
    conn,
    text,
    translation="trans",
    language_code="sl",
    stability=3.5,
    fsrs_difficulty=5.0,
    reps=2,
    lapses=0,
    state="review",
    due_date="2026-01-01",
):
    conn.execute(
        """INSERT INTO collocations
           (text, translation, language_code, stability, fsrs_difficulty, reps,
            lapses, state, due_date)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (text, translation, language_code, stability, fsrs_difficulty, reps, lapses, state, due_date),
    )
    conn.commit()


class TestMigrations:
    def test_current_version(self):
        assert CURRENT_VERSION == 60

    def test_migrates_v42_to_v43_adds_base_collocation_id(self, tmp_path):
        """The link that stops a cloze-covered word reading as two words.

        A base cloze is a separate note on Anki's Cloze notetype, so it must keep
        its own collocation — `sync_pull` resolves notes through
        `get_collocation_by_anki_note_id`, one note to one row. This column is
        what lets the READER put the two back together without guessing from a
        shared lemma, which could not distinguish a homograph or match a NULL one.
        """
        from app.srs.migrations import _set_version, migrate_v42_to_v43

        conn = sqlite3.connect(str(tmp_path / "v43.db"))
        _set_version(conn, 42)
        conn.execute("CREATE TABLE collocations (id INTEGER PRIMARY KEY, text TEXT, card_type TEXT)")
        assert "base_collocation_id" not in {r[1] for r in conn.execute("PRAGMA table_info(collocations)")}

        migrate_v42_to_v43(conn)

        cols = {r[1] for r in conn.execute("PRAGMA table_info(collocations)")}
        assert "base_collocation_id" in cols
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 43

    def test_migrates_v42_to_v43_idempotent(self, tmp_path):
        from app.srs.migrations import _set_version, migrate_v42_to_v43

        conn = sqlite3.connect(str(tmp_path / "v43b.db"))
        _set_version(conn, 42)
        conn.execute("CREATE TABLE collocations (id INTEGER PRIMARY KEY, text TEXT, card_type TEXT)")

        migrate_v42_to_v43(conn)
        migrate_v42_to_v43(conn)  # second call must not raise

        assert conn.execute("PRAGMA user_version").fetchone()[0] == 43

    def test_migrates_v42_to_v43_defaults_existing_rows_to_null(self, tmp_path):
        """Nothing is inferred for rows that predate the link.

        There are zero minted base clozes in the real Norwegian DB today, which
        is why this ships with no backfill — a backfill would have to guess the
        pairing from text, which is exactly what the column exists to replace.
        """
        from app.srs.migrations import _set_version, migrate_v42_to_v43

        conn = sqlite3.connect(str(tmp_path / "v43c.db"))
        _set_version(conn, 42)
        conn.execute("CREATE TABLE collocations (id INTEGER PRIMARY KEY, text TEXT, card_type TEXT)")
        conn.execute("INSERT INTO collocations (id, text, card_type) VALUES (1, 'foran', 'cloze')")

        migrate_v42_to_v43(conn)

        assert conn.execute("SELECT base_collocation_id FROM collocations WHERE id = 1").fetchone()[0] is None

    def test_migrates_v40_to_v41_creates_pending_listen_grades_table(self, tmp_path):
        from app.srs.migrations import _set_version, migrate_v40_to_v41

        conn = sqlite3.connect(str(tmp_path / "test.db"))
        _set_version(conn, 40)
        assert not any(
            r[0] == "pending_listen_grades"
            for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        )

        migrate_v40_to_v41(conn)

        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        assert "pending_listen_grades" in tables
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 41

        indexes = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='index'").fetchall()}
        assert "idx_pending_listen_grades_lesson_id" in indexes

        # Verify column shape
        cols = {r[1] for r in conn.execute("PRAGMA table_info(pending_listen_grades)").fetchall()}
        assert "id" in cols
        assert "lesson_id" in cols
        assert "collocation_id" in cols
        assert "direction" in cols
        assert "rating" in cols
        assert "grade_class" in cols
        assert "created_at" in cols

    def test_migrates_v40_to_v41_idempotent(self, tmp_path):
        from app.srs.migrations import _set_version, migrate_v40_to_v41

        conn = sqlite3.connect(str(tmp_path / "test2.db"))
        _set_version(conn, 40)

        migrate_v40_to_v41(conn)
        migrate_v40_to_v41(conn)  # second call must not raise

        assert conn.execute("PRAGMA user_version").fetchone()[0] == 41
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        assert "pending_listen_grades" in tables

    def test_migrates_v40_to_v41_unique_constraint(self, tmp_path):
        from app.srs.migrations import _set_version, migrate_v40_to_v41

        conn = sqlite3.connect(str(tmp_path / "test3.db"))
        _set_version(conn, 40)
        migrate_v40_to_v41(conn)

        conn.execute(
            "INSERT INTO pending_listen_grades (lesson_id, collocation_id, direction, rating, created_at) "
            "VALUES ('l1', 1, 'recognition', 'good', '2026-07-23T00:00:00')"
        )
        conn.execute(
            "INSERT INTO pending_listen_grades (lesson_id, collocation_id, direction, rating, created_at) "
            "VALUES ('l1', 1, 'production', 'good', '2026-07-23T00:00:00')"
        )
        # Same (collocation_id, direction) violates UNIQUE
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO pending_listen_grades (lesson_id, collocation_id, direction, rating, created_at) "
                "VALUES ('l2', 1, 'recognition', 'good', '2026-07-23T00:00:00')"
            )

    def test_migrates_v39_to_v40_adds_budget_neutral_column(self, tmp_path):
        """v40 adds tt_revlog.budget_neutral (default 0) — the flag that lets a
        lesson 'Check your work' re-grade update FSRS state without re-charging
        the daily review budget for a card the listen already reviewed today."""
        import sqlite3

        from app.srs.migrations import _column_exists, _set_version, migrate_v39_to_v40

        conn = sqlite3.connect(str(tmp_path / "test.db"))
        conn.execute(
            "CREATE TABLE tt_revlog ("
            "id INTEGER PRIMARY KEY, collocation_id INTEGER, direction TEXT, "
            "button_chosen INTEGER, interval INTEGER, last_interval INTEGER, "
            "factor INTEGER, taken_millis INTEGER, review_kind INTEGER, anki_card_id INTEGER)"
        )
        _set_version(conn, 39)
        assert not _column_exists(conn, "tt_revlog", "budget_neutral")

        migrate_v39_to_v40(conn)

        assert _column_exists(conn, "tt_revlog", "budget_neutral")
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 40

        # Existing rows default to 0 (budget-charging, the normal case).
        conn.execute(
            "INSERT INTO tt_revlog (id, collocation_id, direction, button_chosen, "
            "interval, last_interval, factor, taken_millis, review_kind) "
            "VALUES (1, 1, 'recognition', 3, 30, 20, 0, 1500, 1)"
        )
        assert conn.execute("SELECT budget_neutral FROM tt_revlog").fetchone()[0] == 0

        # Idempotent.
        migrate_v39_to_v40(conn)
        assert _column_exists(conn, "tt_revlog", "budget_neutral")

    def test_migrates_v35_to_v36_reclassifies_variant_cards(self, tmp_path):
        """v36 resets word_count=1 for comma-separated spelling-variant fronts.

        A front like Norwegian 'mot, imot' (two spellings of one word) was imported
        as a multi-word collocation (word_count = comma-parts). The structural test
        'word_count == comma-count + 1' identifies exactly such variant lists (every
        comma-part is a single token) and leaves genuine phrases untouched.
        """
        import sqlite3

        from app.srs.migrations import _set_version, migrate_v35_to_v36

        conn = sqlite3.connect(str(tmp_path / "test.db"))
        conn.row_factory = sqlite3.Row
        conn.execute("CREATE TABLE collocations (id INTEGER PRIMARY KEY, text TEXT, word_count INTEGER)")
        # Variant lists — must become word_count=1.
        conn.execute("INSERT INTO collocations VALUES (1, 'mot, imot', 2)")
        conn.execute("INSERT INTO collocations VALUES (2, 'a, b, c', 3)")
        # Genuine multi-word phrase (no comma) — must stay word_count=2.
        conn.execute("INSERT INTO collocations VALUES (3, 'god morgen', 2)")
        # Phrase that merely contains a comma but has a multi-word part — stays as-is.
        conn.execute("INSERT INTO collocations VALUES (4, 'hei, hvordan går det', 4)")
        # Already single-word — untouched.
        conn.execute("INSERT INTO collocations VALUES (5, 'politiet', 1)")
        _set_version(conn, 35)

        migrate_v35_to_v36(conn)

        counts = {r["id"]: r["word_count"] for r in conn.execute("SELECT id, word_count FROM collocations")}
        assert counts == {1: 1, 2: 1, 3: 2, 4: 4, 5: 1}
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 36

        # Idempotent
        migrate_v35_to_v36(conn)
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 36

    def test_migrates_v34_to_v35_normalises_legacy_rows(self, tmp_path, caplog):
        """v35 CHECK constraints would reject case-variant prior_state and
        out-of-domain bury_kind. The migration lowercases case-variant
        prior_state and NULLs truly out-of-domain values before the INSERT.
        """
        import sqlite3

        from app.srs.migrations import _set_version, migrate_v34_to_v35

        conn = sqlite3.connect(str(tmp_path / "test.db"))
        conn.row_factory = sqlite3.Row
        conn.execute("""CREATE TABLE collocations (
            id INTEGER PRIMARY KEY,
            text TEXT UNIQUE NOT NULL
        )""")
        conn.execute("""CREATE TABLE collocation_directions (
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
            known_prior_state TEXT,
            known_prior_stability REAL,
            known_prior_due_at TEXT,
            fsrs_force_next INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY (collocation_id, direction)
        )""")
        conn.execute("INSERT INTO collocations (id, text) VALUES (1, 'test')")
        conn.execute("INSERT INTO collocations (id, text) VALUES (2, 'test2')")
        conn.execute("INSERT INTO collocations (id, text) VALUES (3, 'test3')")
        conn.execute("INSERT INTO collocations (id, text) VALUES (4, 'test4')")
        conn.execute("INSERT INTO collocations (id, text) VALUES (5, 'test5')")
        # Row 1: normal valid values — unchanged.
        conn.execute(
            "INSERT INTO collocation_directions "
            "(collocation_id, direction, due_at, state, prior_state, bury_kind) "
            "VALUES (1, 'recognition', '04:00:00+00:00', 'review', 'new', NULL)"
        )
        # Row 2: case-variant prior_state — lowercased to 'review'.
        conn.execute(
            "INSERT INTO collocation_directions "
            "(collocation_id, direction, due_at, state, prior_state, bury_kind) "
            "VALUES (2, 'recognition', '04:00:00+00:00', 'review', 'REVIEW', NULL)"
        )
        # Row 3: titlecase prior_state + valid bury_kind — lowercased, bury_kind unchanged.
        conn.execute(
            "INSERT INTO collocation_directions "
            "(collocation_id, direction, due_at, state, prior_state, bury_kind) "
            "VALUES (3, 'recognition', '04:00:00+00:00', 'new', 'New', 'user')"
        )
        # Row 4: out-of-domain prior_state — NULLed.
        conn.execute(
            "INSERT INTO collocation_directions "
            "(collocation_id, direction, due_at, state, prior_state, bury_kind) "
            "VALUES (4, 'recognition', '04:00:00+00:00', 'new', 'INVALID', NULL)"
        )
        # Row 5: out-of-domain bury_kind — NULLed.
        conn.execute(
            "INSERT INTO collocation_directions "
            "(collocation_id, direction, due_at, state, prior_state, bury_kind) "
            "VALUES (5, 'recognition', '04:00:00+00:00', 'buried', 'review', 'always')"
        )
        _set_version(conn, 34)

        # Must not raise IntegrityError
        migrate_v34_to_v35(conn)

        rows = {
            r["collocation_id"]: r
            for r in conn.execute("SELECT collocation_id, prior_state, bury_kind FROM collocation_directions")
        }
        assert rows[1]["prior_state"] == "new"
        assert rows[1]["bury_kind"] is None
        assert rows[2]["prior_state"] == "review"
        assert rows[2]["bury_kind"] is None
        assert rows[3]["prior_state"] == "new"
        assert rows[3]["bury_kind"] == "user"
        assert rows[4]["prior_state"] is None
        assert rows[4]["bury_kind"] is None
        assert rows[5]["prior_state"] == "review"
        assert rows[5]["bury_kind"] is None
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 35

        # WARNING logged with normalisation counts
        assert any(
            "v35 migration normalised legacy data" in rec.message
            and "lowercased 2 prior_state" in rec.message
            and "NULLed 1 prior_state" in rec.message
            and "NULLed 1 bury_kind" in rec.message
            for rec in caplog.records
            if rec.levelname == "WARNING"
        )

        # Idempotent
        migrate_v34_to_v35(conn)
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 35

    def test_migrates_v27_to_v28_adds_lemma_key_column(self, tmp_path):
        """v28 adds collocations.lemma_key (space-joined lemma tuple for span matching)."""
        import sqlite3

        from app.srs.migrations import _column_exists, _set_version, migrate_v27_to_v28

        conn = sqlite3.connect(str(tmp_path / "test.db"))
        conn.execute("CREATE TABLE collocations (id INTEGER PRIMARY KEY, text TEXT)")
        _set_version(conn, 27)
        assert not _column_exists(conn, "collocations", "lemma_key")

        migrate_v27_to_v28(conn)

        assert _column_exists(conn, "collocations", "lemma_key")
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 28

        # Defaults to NULL (lazily populated at read/write time).
        conn.execute("INSERT INTO collocations (id, text) VALUES (1, 'dober dan')")
        assert conn.execute("SELECT lemma_key FROM collocations").fetchone()[0] is None

        # Idempotent.
        migrate_v27_to_v28(conn)
        assert _column_exists(conn, "collocations", "lemma_key")

    def test_migrates_v28_to_v29_backfills_inflection_grammar(self, tmp_path):
        """v29 backfills the grammar column for inflection clozes with empty grammar."""
        import sqlite3

        from app.srs.migrations import _set_version, migrate_v28_to_v29

        conn = sqlite3.connect(str(tmp_path / "test.db"))
        conn.execute(
            """CREATE TABLE collocations (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                text TEXT UNIQUE NOT NULL,
                lemma TEXT,
                disambig_key TEXT NOT NULL DEFAULT '',
                card_type TEXT DEFAULT 'vocab',
                grammar TEXT DEFAULT '',
                language_code TEXT NOT NULL DEFAULT 'sl'
            )"""
        )
        # Seed: inflection cloze with null grammar → should be backfilled
        conn.execute(
            "INSERT INTO collocations (text, lemma, disambig_key, card_type, grammar) "
            "VALUES ('sem', 'biti', 'morph:verb-1sg', 'cloze', NULL)"
        )
        # Seed: inflection cloze with empty grammar → should be backfilled
        conn.execute(
            "INSERT INTO collocations (text, lemma, disambig_key, card_type, grammar) "
            "VALUES ('mesto', 'mesto', 'morph:noun-acc-sg', 'cloze', '')"
        )
        # Seed: inflection cloze that already has grammar → should not be touched
        conn.execute(
            "INSERT INTO collocations (text, lemma, disambig_key, card_type, grammar) "
            "VALUES ('psa', 'pes', 'morph:noun-acc-sg', 'cloze', 'pes, accusative singular')"
        )
        # Seed: non-inflection cloze (no morph:) → should not be touched
        conn.execute(
            "INSERT INTO collocations (text, lemma, disambig_key, card_type, grammar) "
            "VALUES ('some text', NULL, '', 'cloze', NULL)"
        )
        # Seed: unrecognized morphology with null lemma → format_morphology_hint returns ""
        conn.execute(
            "INSERT INTO collocations (text, lemma, disambig_key, card_type, grammar) "
            "VALUES ('xyz', NULL, 'morph:unknown', 'cloze', NULL)"
        )
        # Seed: vocab card (not cloze) → should not be touched
        conn.execute(
            "INSERT INTO collocations (text, lemma, disambig_key, card_type, grammar) "
            "VALUES ('hiša', NULL, '', 'vocab', NULL)"
        )
        # Seed: a Norwegian inflection cloze → the hint is rendered in the
        # language's own vocabulary, not Slovene's
        conn.execute(
            "INSERT INTO collocations (text, lemma, disambig_key, card_type, grammar, language_code) "
            "VALUES ('bilen', 'bil', 'morph:noun-def-sg', 'cloze', NULL, 'no')"
        )

        _set_version(conn, 28)
        migrate_v28_to_v29(conn)

        conn.row_factory = sqlite3.Row
        rows = {
            r["text"]: r["grammar"]
            for r in conn.execute("SELECT text, grammar FROM collocations ORDER BY text").fetchall()
        }
        assert rows["sem"] == "biti, 1st person singular", f"got {rows['sem']!r}"
        assert rows["mesto"] == "mesto, accusative singular", f"got {rows['mesto']!r}"
        assert rows["psa"] == "pes, accusative singular", "existing grammar should be preserved"
        assert rows["bilen"] == "bil, definite singular", f"got {rows['bilen']!r}"
        assert rows["some text"] is None, "non-morph clozes should not be affected"
        assert rows["hiša"] is None, "vocab cards should not be affected"
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 29

        # Idempotent.
        migrate_v28_to_v29(conn)
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 29
        # (data already validated above)

    def test_migrates_v26_to_v27_adds_replay_shadow_columns(self, tmp_path):
        """v27 adds Stage-3b shadow columns (stability_replayed, fsrs_difficulty_replayed)."""
        import sqlite3

        from app.srs.migrations import _column_exists, _set_version, migrate_v26_to_v27

        conn = sqlite3.connect(str(tmp_path / "test.db"))
        conn.execute(
            "CREATE TABLE collocation_directions ("
            "collocation_id INTEGER, direction TEXT, "
            "stability REAL, fsrs_difficulty REAL)"
        )
        _set_version(conn, 26)
        assert not _column_exists(conn, "collocation_directions", "stability_replayed")
        assert not _column_exists(conn, "collocation_directions", "fsrs_difficulty_replayed")

        migrate_v26_to_v27(conn)

        assert _column_exists(conn, "collocation_directions", "stability_replayed")
        assert _column_exists(conn, "collocation_directions", "fsrs_difficulty_replayed")
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 27

        # Shadow columns default to NULL (write-only-from-replay).
        conn.execute("INSERT INTO collocation_directions (collocation_id, direction) VALUES (1, 'recognition')")
        row = conn.execute("SELECT stability_replayed, fsrs_difficulty_replayed FROM collocation_directions").fetchone()
        assert row == (None, None)

        # Idempotent.
        migrate_v26_to_v27(conn)
        assert _column_exists(conn, "collocation_directions", "stability_replayed")

    def test_migrates_v15_to_v16_deletes_phantom_directions(self, tmp_path):
        """v16 deletes direction rows that were auto-filled by the pre-fix
        _build_directions when the Anki notetype had no card at that ord
        (e.g. phonics on the "Basic" notetype). User-added rows pending
        their first sync are preserved.
        """
        import sqlite3

        from app.srs.migrations import _set_version, migrate_v15_to_v16

        conn = sqlite3.connect(str(tmp_path / "test.db"))
        conn.row_factory = sqlite3.Row
        conn.execute("CREATE TABLE collocations (id INTEGER PRIMARY KEY, text TEXT, anki_note_id INTEGER)")
        conn.execute(
            "CREATE TABLE collocation_directions ("
            "collocation_id INTEGER, direction TEXT, anki_card_id INTEGER, "
            "reps INTEGER DEFAULT 0, dirty_fsrs INTEGER DEFAULT 0, state TEXT DEFAULT 'new', "
            "PRIMARY KEY (collocation_id, direction))"
        )
        # Phonics-style: synced from Anki, only recognition card, phantom production row.
        conn.execute("INSERT INTO collocations (id, text, anki_note_id) VALUES (1, 'How is č pronounced?', 1001)")
        conn.execute("INSERT INTO collocation_directions VALUES (1, 'recognition', 1001, 1, 0, 'review')")
        conn.execute("INSERT INTO collocation_directions VALUES (1, 'production', NULL, 0, 0, 'new')")
        # User-added: not yet synced, both directions phantom-looking but legitimate.
        conn.execute("INSERT INTO collocations (id, text, anki_note_id) VALUES (2, 'krava', NULL)")
        conn.execute("INSERT INTO collocation_directions VALUES (2, 'recognition', NULL, 0, 0, 'new')")
        conn.execute("INSERT INTO collocation_directions VALUES (2, 'production', NULL, 0, 0, 'new')")
        # Synced, reviewed: must NOT be deleted even though anki_card_id IS NULL.
        # (Edge case: shouldn't happen in practice but the safety filter covers it.)
        conn.execute("INSERT INTO collocations (id, text, anki_note_id) VALUES (3, 'dober dan', 1002)")
        conn.execute("INSERT INTO collocation_directions VALUES (3, 'recognition', NULL, 5, 0, 'review')")
        # Synced, dirty (pending push): must NOT be deleted.
        conn.execute("INSERT INTO collocations (id, text, anki_note_id) VALUES (4, 'svinjina', 1003)")
        conn.execute("INSERT INTO collocation_directions VALUES (4, 'recognition', NULL, 0, 1, 'new')")
        _set_version(conn, 15)

        migrate_v15_to_v16(conn)

        survivors = {
            (r["collocation_id"], r["direction"])
            for r in conn.execute("SELECT collocation_id, direction FROM collocation_directions").fetchall()
        }
        assert (1, "production") not in survivors  # phantom — deleted
        assert (1, "recognition") in survivors  # has anki_card_id — kept
        assert (2, "recognition") in survivors  # user-added — kept
        assert (2, "production") in survivors  # user-added — kept
        assert (3, "recognition") in survivors  # has reps>0 — kept
        assert (4, "recognition") in survivors  # dirty_fsrs=1 — kept
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 16

        # Idempotent
        migrate_v15_to_v16(conn)
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 16

    def test_migrates_v16_to_v17_adds_created_at_index(self, tmp_path):
        """v17 creates idx_collocations_created_at for recency-prioritized new queue."""
        import sqlite3

        from app.srs.migrations import _set_version, migrate_v16_to_v17

        conn = sqlite3.connect(str(tmp_path / "test.db"))
        conn.row_factory = sqlite3.Row
        conn.execute("CREATE TABLE collocations (id INTEGER PRIMARY KEY, created_at TEXT DEFAULT (datetime('now')))")
        _set_version(conn, 16)

        migrate_v16_to_v17(conn)

        row = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='index' AND name='idx_collocations_created_at'"
        ).fetchone()
        assert row is not None, "idx_collocations_created_at index must exist"
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 17

        # Idempotent
        migrate_v16_to_v17(conn)
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 17

    def test_migrates_v17_to_v18_adds_introduced_at_column(self, tmp_path):
        """v18 adds collocation_directions.introduced_at for first-grade tracking."""
        import sqlite3

        from app.srs.migrations import _set_version, migrate_v17_to_v18

        conn = sqlite3.connect(str(tmp_path / "test.db"))
        conn.row_factory = sqlite3.Row
        conn.execute(
            """CREATE TABLE collocation_directions (
                collocation_id INTEGER,
                direction TEXT,
                state TEXT,
                last_review TEXT,
                prior_state TEXT,
                reps INTEGER DEFAULT 0
            )"""
        )
        conn.execute(
            "INSERT INTO collocation_directions (collocation_id, direction, state, prior_state, reps) "
            "VALUES (1, 'recognition', 'review', 'new', 3)"
        )
        _set_version(conn, 17)

        migrate_v17_to_v18(conn)

        cols = {r[1] for r in conn.execute("PRAGMA table_info(collocation_directions)")}
        assert "introduced_at" in cols
        # Pre-existing rows must keep introduced_at=NULL (we don't backfill — Anki
        # revlog reconstruction is the source of truth for old rows post-sync).
        row = conn.execute("SELECT introduced_at FROM collocation_directions").fetchone()
        assert row["introduced_at"] is None
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 18

        # Idempotent
        migrate_v17_to_v18(conn)
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 18

    def test_migrates_v18_to_v19_adds_card_type_column(self, tmp_path):
        """v19 adds collocations.card_type for Phase F cloze cards."""
        import sqlite3

        from app.srs.migrations import _set_version, migrate_v18_to_v19

        conn = sqlite3.connect(str(tmp_path / "test.db"))
        conn.row_factory = sqlite3.Row
        conn.execute(
            """CREATE TABLE collocations (
                id INTEGER PRIMARY KEY,
                text TEXT,
                translation TEXT
            )"""
        )
        conn.execute("INSERT INTO collocations (id, text, translation) VALUES (1, 'test', 'test')")
        _set_version(conn, 18)

        migrate_v18_to_v19(conn)

        cols = {r[1] for r in conn.execute("PRAGMA table_info(collocations)")}
        assert "card_type" in cols
        # DEFAULT 'vocab' should apply to existing rows
        row = conn.execute("SELECT card_type FROM collocations WHERE id = 1").fetchone()
        assert row["card_type"] == "vocab"
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 19

        # Idempotent
        migrate_v18_to_v19(conn)
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 19

    def test_migrates_v19_to_v20_adds_bury_kind_and_backfills(self, tmp_path):
        """v20 adds collocation_directions.bury_kind and marks pre-existing buried rows as 'user'.

        Backfilling state='buried' rows as 'user' is the safe default: prior
        to this migration, every buried row was wiped by unbury_if_needed
        regardless of source. Marking them 'user' preserves whatever Anki had
        sync_pulled as queue=-2/-3 — sibling-buries from earlier today
        would lose their auto-unbury at next rollover, but the user can
        manually unbury or wait for the next sync_pull to overwrite the kind.
        """
        import sqlite3

        from app.srs.migrations import _set_version, migrate_v19_to_v20

        conn = sqlite3.connect(str(tmp_path / "test.db"))
        conn.row_factory = sqlite3.Row
        conn.execute(
            """CREATE TABLE collocation_directions (
                collocation_id INTEGER, direction TEXT, state TEXT
            )"""
        )
        conn.executemany(
            "INSERT INTO collocation_directions (collocation_id, direction, state) VALUES (?, ?, ?)",
            [
                (1, "recognition", "buried"),
                (2, "production", "buried"),
                (3, "recognition", "review"),
                (4, "recognition", "new"),
            ],
        )
        _set_version(conn, 19)

        migrate_v19_to_v20(conn)

        cols = {r[1] for r in conn.execute("PRAGMA table_info(collocation_directions)")}
        assert "bury_kind" in cols
        rows = conn.execute(
            "SELECT collocation_id, state, bury_kind FROM collocation_directions ORDER BY collocation_id"
        ).fetchall()
        # Buried rows → 'user' (preserved across rollover)
        assert rows[0]["bury_kind"] == "user"
        assert rows[1]["bury_kind"] == "user"
        # Non-buried rows → NULL
        assert rows[2]["bury_kind"] is None
        assert rows[3]["bury_kind"] is None
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 20

        # Idempotent
        migrate_v19_to_v20(conn)
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 20

    def test_migrates_v20_to_v21_adds_sentence_translation(self, tmp_path):
        """v21 adds sentence_translation column to collocations with default ''."""
        import sqlite3

        from app.srs.migrations import _set_version, migrate_v20_to_v21

        conn = sqlite3.connect(str(tmp_path / "test.db"))
        conn.row_factory = sqlite3.Row
        conn.execute("""CREATE TABLE collocations (
            id INTEGER PRIMARY KEY, text TEXT, source_sentence TEXT NOT NULL DEFAULT ''
        )""")
        conn.execute("INSERT INTO collocations (id, text, source_sentence) VALUES (1, 'test', 'Kje je banka?')")
        _set_version(conn, 20)

        migrate_v20_to_v21(conn)

        cols = {r[1] for r in conn.execute("PRAGMA table_info(collocations)")}
        assert "sentence_translation" in cols
        row = conn.execute("SELECT sentence_translation FROM collocations WHERE id = 1").fetchone()
        assert row["sentence_translation"] == ""
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 21

        # Idempotent
        migrate_v20_to_v21(conn)
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 21

    def test_migrates_v21_to_v22_expands_media_kind(self, tmp_path):
        """v22 recreates media table without CHECK constraint, allowing audio_tts_sentence."""
        import sqlite3

        from app.srs.migrations import _set_version, migrate_v21_to_v22

        conn = sqlite3.connect(str(tmp_path / "test.db"))
        conn.row_factory = sqlite3.Row
        conn.execute("""CREATE TABLE media (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            collocation_id INTEGER,
            kind TEXT NOT NULL CHECK(kind IN ('image','audio_forvo','audio_tts')),
            filename TEXT NOT NULL,
            path TEXT,
            anki_filename TEXT,
            sha256 TEXT,
            bytes INTEGER,
            created_at TEXT DEFAULT (datetime('now'))
        )""")
        conn.execute("INSERT INTO media (kind, filename) VALUES ('audio_tts', 'tts_test.mp3')")
        _set_version(conn, 21)

        migrate_v21_to_v22(conn)

        # Verify we can insert audio_tts_sentence now
        conn.execute(
            "INSERT INTO media (collocation_id, kind, filename) VALUES (1, 'audio_tts_sentence', 'tts_sentence_abc.mp3')",
        )
        rows = conn.execute("SELECT kind FROM media WHERE kind = 'audio_tts_sentence'").fetchall()
        assert len(rows) == 1
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 22

        # Idempotent
        migrate_v21_to_v22(conn)
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 22

    def test_migrate_v22_to_v23_marks_audio_dirty_on_synthesized_cloze(self, tmp_path):
        """v23 marks audio dirty on cloze rows with sentence audio + anki_note_id."""
        import sqlite3

        from app.srs.migrations import _set_version, migrate_v22_to_v23

        conn = sqlite3.connect(str(tmp_path / "test.db"))
        conn.row_factory = sqlite3.Row
        conn.execute("""
            CREATE TABLE collocations (
                id INTEGER PRIMARY KEY,
                guid TEXT,
                card_type TEXT,
                anki_note_id INTEGER,
                dirty_fields TEXT
            )
        """)
        conn.execute("""
            CREATE TABLE media (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                collocation_id INTEGER,
                kind TEXT
            )
        """)
        # Cloze with audio + anki_note_id → should be marked
        conn.execute(
            "INSERT INTO collocations (id, guid, card_type, anki_note_id, dirty_fields) VALUES (1, 'g1', 'cloze', 100, '')"
        )
        # Cloze without audio → should NOT be marked
        conn.execute(
            "INSERT INTO collocations (id, guid, card_type, anki_note_id, dirty_fields) VALUES (2, 'g2', 'cloze', 101, '')"
        )
        # Vocab with audio → should NOT be marked
        conn.execute(
            "INSERT INTO collocations (id, guid, card_type, anki_note_id, dirty_fields) VALUES (3, 'g3', 'vocab', 102, '')"
        )
        # Cloze with audio but no anki_note_id → should NOT be marked
        conn.execute(
            "INSERT INTO collocations (id, guid, card_type, anki_note_id, dirty_fields) VALUES (4, 'g4', 'cloze', NULL, '')"
        )
        conn.execute("INSERT INTO media (collocation_id, kind) VALUES (1, 'audio_tts_sentence')")
        _set_version(conn, 22)

        migrate_v22_to_v23(conn)

        rows = {
            r["id"]: r["dirty_fields"] for r in conn.execute("SELECT id, dirty_fields FROM collocations").fetchall()
        }
        assert rows[1] == "audio"  # cloze + audio + anki_note_id
        assert rows[2] == ""  # cloze + no audio
        assert rows[3] == ""  # vocab
        assert rows[4] == ""  # cloze + no anki_note_id
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 23

    def test_migrate_v22_to_v23_idempotent(self, tmp_path):
        """Running v23 migration twice leaves dirty_fields unchanged."""
        import sqlite3

        from app.srs.migrations import _set_version, migrate_v22_to_v23

        conn = sqlite3.connect(str(tmp_path / "test2.db"))
        conn.row_factory = sqlite3.Row
        conn.execute("""
            CREATE TABLE collocations (
                id INTEGER PRIMARY KEY,
                guid TEXT,
                card_type TEXT,
                anki_note_id INTEGER,
                dirty_fields TEXT
            )
        """)
        conn.execute("""
            CREATE TABLE media (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                collocation_id INTEGER,
                kind TEXT
            )
        """)
        conn.execute(
            "INSERT INTO collocations (id, guid, card_type, anki_note_id, dirty_fields) VALUES (1, 'g1', 'cloze', 100, '')"
        )
        conn.execute("INSERT INTO media (collocation_id, kind) VALUES (1, 'audio_tts_sentence')")
        _set_version(conn, 22)

        migrate_v22_to_v23(conn)
        migrate_v22_to_v23(conn)

        rows = conn.execute("SELECT dirty_fields FROM collocations WHERE id = 1").fetchall()
        assert rows[0]["dirty_fields"] == "audio"
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 23

    def test_migrates_v14_to_v15_fills_null_lemma(self, tmp_path):
        """v15 fills lemma for single-word rows that have lemma=NULL."""
        import sqlite3

        from app.srs.migrations import _set_version, migrate_v14_to_v15

        conn = sqlite3.connect(str(tmp_path / "test.db"))
        conn.row_factory = sqlite3.Row
        conn.execute("CREATE TABLE collocations (id INTEGER PRIMARY KEY, text TEXT, word_count INTEGER, lemma TEXT)")
        conn.execute("INSERT INTO collocations (text, word_count, lemma) VALUES ('banka', 1, NULL)")
        conn.execute("INSERT INTO collocations (text, word_count, lemma) VALUES ('dober dan', 2, NULL)")
        _set_version(conn, 14)

        migrate_v14_to_v15(conn)

        rows = {r["text"]: r["lemma"] for r in conn.execute("SELECT text, lemma FROM collocations").fetchall()}
        assert rows["banka"] == "banka"  # single-word: filled
        assert rows["dober dan"] is None  # multi-word: left as NULL
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 15

        # Idempotent
        migrate_v14_to_v15(conn)
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 15

    def test_migrates_v13_to_v14_adds_anki_card_mod(self, tmp_path):
        """v14 adds anki_card_mod to mirror Anki's cards.mod for fnvhash tiebreak."""
        import sqlite3

        from app.srs.migrations import _column_exists, _set_version, migrate_v13_to_v14

        conn = sqlite3.connect(str(tmp_path / "test.db"))
        conn.execute(
            "CREATE TABLE collocation_directions ("
            "collocation_id INTEGER, direction TEXT, "
            "anki_card_id INTEGER, anki_due INTEGER)"
        )
        _set_version(conn, 13)
        assert not _column_exists(conn, "collocation_directions", "anki_card_mod")

        migrate_v13_to_v14(conn)

        assert _column_exists(conn, "collocation_directions", "anki_card_mod")
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 14

        # Idempotent
        migrate_v13_to_v14(conn)
        assert _column_exists(conn, "collocation_directions", "anki_card_mod")

    def test_migrates_from_v1_to_v2(self):
        from app.srs.migrations import migrate_v1_to_v2

        conn = _make_v1_conn()
        _insert(conn, "banka")
        migrate_v1_to_v2(conn)
        conn.commit()
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 2

    def test_two_direction_rows_per_collocation(self):
        conn = _make_v1_conn()
        _insert(conn, "banka")
        migrate(conn)
        rows = conn.execute("SELECT * FROM collocation_directions").fetchall()
        assert len(rows) == 2
        directions = {r["direction"] for r in rows}
        assert directions == {"recognition", "production"}

    def test_recognition_copies_v1_fsrs_state(self):
        conn = _make_v1_conn()
        _insert(conn, "banka", stability=3.5, reps=2, state="review")
        migrate(conn)
        row = conn.execute("SELECT * FROM collocation_directions WHERE direction = 'recognition'").fetchone()
        assert row["stability"] == 3.5
        assert row["reps"] == 2
        assert row["state"] == "review"

    def test_production_seeded_with_new_state(self):
        conn = _make_v1_conn()
        _insert(conn, "banka", stability=3.5, reps=2, state="review")
        migrate(conn)
        row = conn.execute("SELECT * FROM collocation_directions WHERE direction = 'production'").fetchone()
        assert row["state"] == "new"
        assert row["reps"] == 0
        assert row["stability"] == 1.0
        assert row["fsrs_difficulty"] == 5.0

    def test_guid_populated_after_migration(self):
        conn = _make_v1_conn()
        _insert(conn, "banka")
        migrate(conn)
        row = conn.execute("SELECT guid FROM collocations WHERE text = 'banka'").fetchone()
        assert row["guid"] is not None
        assert len(row["guid"]) == 16

    def test_guid_deterministic_matches_compute_guid(self):
        from app.common.guid import compute_guid

        conn = _make_v1_conn()
        _insert(conn, "banka", language_code="sl")
        migrate(conn)
        row = conn.execute("SELECT guid FROM collocations WHERE text = 'banka'").fetchone()
        assert row["guid"] == compute_guid("banka", "sl")

    def test_media_table_created(self):
        conn = _make_v1_conn()
        migrate(conn)
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        assert "media" in tables

    def test_collocation_tags_table_created(self):
        conn = _make_v1_conn()
        migrate(conn)
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        assert "collocation_tags" in tables

    def test_production_due_ats_seeded_to_today(self):
        conn = _make_v1_conn()
        for i in range(3):
            _insert(conn, f"word{i}", due_date="2026-01-01")
        migrate(conn)
        today_iso = date.today().isoformat()
        rows = conn.execute("SELECT due_at FROM collocation_directions WHERE direction = 'production'").fetchall()
        assert len(rows) == 3
        for row in rows:
            assert row["due_at"].startswith(today_iso), (
                f"production due_at should start with today, got {row['due_at']}"
            )

    def test_idempotent_on_rerun(self):
        conn = _make_v1_conn()
        _insert(conn, "banka")
        migrate(conn)
        migrate(conn)  # should not raise or duplicate rows
        rows = conn.execute("SELECT * FROM collocation_directions").fetchall()
        assert len(rows) == 2

    def test_v23_to_v24_learning_state_uses_midnight_due_at(self, monkeypatch):
        """Learning/relearning rows reconstruct due_at at midnight (sub-day
        precision is lost — the safest start-of-day fallback)."""
        from app.srs import migrations as M

        conn = _make_v1_conn()
        _insert(conn, "lstep", state="learning", due_date="2026-05-01")
        # Migrate up to v23 only, then exercise v23_to_v24 in isolation so the
        # later v24→v25 doesn't tighten due_at NOT NULL on the rows we want to
        # null out.
        monkeypatch.setattr(M, "CURRENT_VERSION", 23)
        migrate(conn)
        conn.execute(
            "UPDATE collocation_directions SET due_at = NULL, state='learning' WHERE direction = 'recognition'"
        )
        conn.commit()
        M.migrate_v23_to_v24(conn)
        row = conn.execute("SELECT due_at FROM collocation_directions WHERE direction='recognition'").fetchone()
        assert row["due_at"].endswith("T00:00:00+00:00"), row["due_at"]

    def test_v24_to_v25_no_op_when_due_date_already_dropped(self):
        """Idempotency: re-running v24→v25 on a DB where due_date is gone is a no-op."""
        from app.srs.migrations import migrate_v24_to_v25

        conn = _make_v1_conn()
        _insert(conn, "banka")
        migrate(conn)  # gets us to current_version (25) — due_date is already dropped
        # Pretend we're at v24 with due_date already missing (inconsistent but possible
        # if migrations were rolled forward and back).
        conn.execute("PRAGMA user_version = 24")
        conn.commit()
        migrate_v24_to_v25(conn)  # should detect missing due_date and short-circuit
        ver = conn.execute("PRAGMA user_version").fetchone()[0]
        assert ver == 25

    def test_multiple_collocations(self):
        conn = _make_v1_conn()
        for text in ["banka", "hiša", "avto"]:
            _insert(conn, text)
        migrate(conn)
        n_parents = conn.execute("SELECT COUNT(*) FROM collocations").fetchone()[0]
        n_dirs = conn.execute("SELECT COUNT(*) FROM collocation_directions").fetchone()[0]
        assert n_parents == 3
        assert n_dirs == 6

    def test_v0_to_v1_skips_alter_when_lemma_already_present(self):
        """migrate_v0_to_v1 is a no-op for the ALTER when lemma column exists."""
        from app.srs.migrations import migrate_v0_to_v1

        conn = sqlite3.connect(":memory:")
        conn.row_factory = sqlite3.Row
        conn.execute("""
            CREATE TABLE collocations (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                text TEXT UNIQUE NOT NULL,
                due_date TEXT NOT NULL,
                stability REAL NOT NULL DEFAULT 1.0,
                fsrs_difficulty REAL NOT NULL DEFAULT 5.0,
                reps INTEGER NOT NULL DEFAULT 0,
                lapses INTEGER NOT NULL DEFAULT 0,
                state TEXT NOT NULL DEFAULT 'new',
                last_review TEXT,
                lemma TEXT
            )
        """)
        conn.execute("PRAGMA user_version = 0")
        conn.commit()
        migrate_v0_to_v1(conn)
        conn.commit()
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 1

    def test_v1_to_v2_short_circuits_if_direction_table_already_exists(self):
        """Defensive branch: collocation_directions exists but user_version < 2."""
        from app.srs.migrations import migrate_v1_to_v2

        conn = _make_v1_conn()
        conn.execute("""
            CREATE TABLE collocation_directions (
                collocation_id INTEGER,
                direction TEXT,
                stability REAL,
                fsrs_difficulty REAL,
                due_date TEXT NOT NULL,
                reps INTEGER,
                lapses INTEGER,
                state TEXT,
                last_review TEXT,
                anki_card_id INTEGER,
                dirty_fsrs INTEGER,
                last_synced_at TEXT,
                PRIMARY KEY (collocation_id, direction)
            )
        """)
        conn.commit()
        migrate_v1_to_v2(conn)
        conn.commit()
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 2

    def test_migrate_rolls_back_on_error(self, monkeypatch):
        """If a migration raises, the transaction is rolled back and error propagates."""
        import app.srs.migrations as migrations

        conn = _make_v1_conn()

        def boom(_conn):
            raise RuntimeError("simulated failure")

        original = dict(migrations._MIGRATIONS)
        monkeypatch.setattr(migrations, "_MIGRATIONS", {**original, 1: boom})
        with pytest.raises(RuntimeError, match="simulated failure"):
            migrate(conn)

    def test_migrate_raises_for_unregistered_version(self, monkeypatch):
        """migrate() raises RuntimeError when no migration is registered for a version."""
        import app.srs.migrations as migrations

        conn = _make_v1_conn()
        monkeypatch.setattr(migrations, "_MIGRATIONS", {})
        with pytest.raises(RuntimeError, match="No migration registered for version 1"):
            migrate(conn)

    def test_v2_to_v3_short_circuits_if_disambig_key_already_present(self):
        """Idempotency guard: if disambig_key exists, just bump version."""
        from app.srs.migrations import migrate_v2_to_v3

        conn = _make_v1_conn()
        _insert(conn, "banka")
        # Run v1→v2 first to get the v2 schema
        from app.srs.migrations import migrate_v1_to_v2

        migrate_v1_to_v2(conn)
        conn.commit()
        # Manually add disambig_key to simulate an already-migrated state
        conn.execute("ALTER TABLE collocations ADD COLUMN disambig_key TEXT NOT NULL DEFAULT ''")
        conn.execute("PRAGMA user_version = 2")
        conn.commit()
        migrate_v2_to_v3(conn)
        conn.commit()
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 3

    def test_v2_to_v3_strips_suffix_from_homonym_text(self):
        """Rows with 'word (disambig)' text get bare text + disambig_key populated."""
        from app.srs.migrations import migrate_v1_to_v2, migrate_v2_to_v3

        conn = _make_v1_conn()
        _insert(conn, "barva (color)")
        migrate_v1_to_v2(conn)
        conn.commit()
        migrate_v2_to_v3(conn)
        conn.commit()
        row = conn.execute("SELECT text, disambig_key FROM collocations").fetchone()
        assert row["text"] == "barva"
        assert row["disambig_key"] == "color"

    def test_v2_to_v3_nested_paren_suffix_is_split(self):
        """'star (old (≠new))' → bare='star', disambig_key='old (≠new)'."""
        from app.srs.migrations import migrate_v1_to_v2, migrate_v2_to_v3

        conn = _make_v1_conn()
        _insert(conn, "star (old (≠new))")
        migrate_v1_to_v2(conn)
        conn.commit()
        migrate_v2_to_v3(conn)
        conn.commit()
        row = conn.execute("SELECT text, disambig_key FROM collocations").fetchone()
        assert row["text"] == "star"
        assert row["disambig_key"] == "old (≠new)"

    def test_v2_to_v3_two_homonym_rows_produce_distinct_pairs(self):
        """Two rows sharing bare text but different disambig survive with distinct (text, disambig_key)."""
        from app.common.guid import compute_guid
        from app.srs.migrations import migrate_v1_to_v2, migrate_v2_to_v3

        conn = _make_v1_conn()
        _insert(conn, "barva (color)", language_code="sl")
        _insert(conn, "barva (paint)", language_code="sl")
        migrate_v1_to_v2(conn)
        conn.commit()
        migrate_v2_to_v3(conn)
        conn.commit()
        rows = conn.execute("SELECT text, disambig_key, guid FROM collocations ORDER BY disambig_key").fetchall()
        assert len(rows) == 2
        assert rows[0]["text"] == "barva"
        assert rows[0]["disambig_key"] == "color"
        assert rows[1]["text"] == "barva"
        assert rows[1]["disambig_key"] == "paint"
        assert rows[0]["guid"] != rows[1]["guid"]
        assert rows[0]["guid"] == compute_guid("barva", "sl", "color")
        assert rows[1]["guid"] == compute_guid("barva", "sl", "paint")


# ---------------------------------------------------------------------------
# Helpers for v3→v4 tests
# ---------------------------------------------------------------------------

_BROKEN_CD_DDL = """\
    CREATE TABLE collocation_directions (
        collocation_id INTEGER NOT NULL REFERENCES "_collocations_v2"(id) ON DELETE CASCADE,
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
    )"""

_BROKEN_MEDIA_DDL = """\
    CREATE TABLE media (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        collocation_id INTEGER REFERENCES "_collocations_v2"(id) ON DELETE CASCADE,
        kind TEXT NOT NULL CHECK(kind IN ('image','audio_forvo','audio_tts')),
        filename TEXT NOT NULL,
        path TEXT,
        anki_filename TEXT,
        sha256 TEXT,
        bytes INTEGER,
        created_at TEXT DEFAULT (datetime('now'))
    )"""

_BROKEN_CT_DDL = """\
    CREATE TABLE collocation_tags (
        collocation_id INTEGER NOT NULL REFERENCES "_collocations_v2"(id) ON DELETE CASCADE,
        tag TEXT NOT NULL,
        PRIMARY KEY (collocation_id, tag)
    )"""

_CLEAN_CD_DDL = """\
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
    )"""

_CLEAN_MEDIA_DDL = """\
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
    )"""

_CLEAN_CT_DDL = """\
    CREATE TABLE collocation_tags (
        collocation_id INTEGER NOT NULL REFERENCES collocations(id) ON DELETE CASCADE,
        tag TEXT NOT NULL,
        PRIMARY KEY (collocation_id, tag)
    )"""

_V3_COLLOCATIONS_DDL = """\
    CREATE TABLE collocations (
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
    )"""


def _make_v3_broken_fk_conn() -> sqlite3.Connection:
    """v3 DB where all three child tables reference the non-existent _collocations_v2."""
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = OFF")
    conn.execute(_V3_COLLOCATIONS_DDL)
    conn.execute(_BROKEN_CD_DDL)
    conn.execute(_BROKEN_MEDIA_DDL)
    conn.execute(_BROKEN_CT_DDL)
    conn.execute("PRAGMA user_version = 3")
    conn.commit()
    return conn


def _make_v3_partial_broken_fk_conn() -> sqlite3.Connection:
    """v3 DB where only media has the broken FK; cd and ct are correct."""
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = OFF")
    conn.execute(_V3_COLLOCATIONS_DDL)
    conn.execute(_CLEAN_CD_DDL)
    conn.execute(_BROKEN_MEDIA_DDL)
    conn.execute(_CLEAN_CT_DDL)
    conn.execute("PRAGMA user_version = 3")
    conn.commit()
    return conn


def _insert_v3(conn, text="banka", translation="bank", language_code="sl") -> int:
    """Insert a v3-schema collocations row; return its id."""
    from app.common.guid import compute_guid

    guid = compute_guid(text, language_code)
    cursor = conn.execute(
        "INSERT INTO collocations (text, translation, language_code, guid) VALUES (?, ?, ?, ?)",
        (text, translation, language_code, guid),
    )
    conn.commit()
    return cursor.lastrowid


# ---------------------------------------------------------------------------
# v3→v4 tests
# ---------------------------------------------------------------------------


class TestMigrateV3ToV4:
    def test_v3_to_v4_detects_broken_fks(self):
        conn = _make_v3_broken_fk_conn()
        rows = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND sql LIKE '%_collocations_v2%'"
        ).fetchall()
        assert len(rows) == 3

    def test_v3_to_v4_repairs_fk_references(self):
        from app.srs.migrations import migrate_v3_to_v4

        conn = _make_v3_broken_fk_conn()
        migrate_v3_to_v4(conn)
        conn.commit()
        rows = conn.execute("SELECT name FROM sqlite_master WHERE sql LIKE '%_collocations_v2%'").fetchall()
        assert rows == []

    def test_v3_to_v4_bumps_version(self):
        from app.srs.migrations import migrate_v3_to_v4

        conn = _make_v3_broken_fk_conn()
        migrate_v3_to_v4(conn)
        conn.commit()
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 4

    def test_v3_to_v4_insert_works_after_repair(self):
        from app.srs.migrations import migrate_v3_to_v4

        conn = _make_v3_broken_fk_conn()
        migrate_v3_to_v4(conn)
        conn.commit()
        conn.execute("PRAGMA foreign_keys = ON")
        parent_id = _insert_v3(conn)
        conn.execute(
            "INSERT INTO collocation_directions "
            "(collocation_id, direction, due_date) VALUES (?, 'recognition', '2026-01-01')",
            (parent_id,),
        )
        conn.commit()

    def test_v3_to_v4_idempotent_when_fks_already_correct(self):
        from app.srs.migrations import migrate_v1_to_v2, migrate_v2_to_v3, migrate_v3_to_v4

        conn = _make_v1_conn()
        _insert(conn, "banka")
        migrate_v1_to_v2(conn)
        conn.commit()
        migrate_v2_to_v3(conn)
        conn.commit()
        # Clean v3 — no broken FK
        migrate_v3_to_v4(conn)
        conn.commit()
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 4
        assert conn.execute("SELECT name FROM sqlite_master WHERE sql LIKE '%_collocations_v2%'").fetchall() == []

    def test_v3_to_v4_data_preserved(self):
        from app.srs.migrations import migrate_v3_to_v4

        conn = _make_v3_broken_fk_conn()
        parent_id = _insert_v3(conn, "hiša")
        # Insert child rows with FK off (conn is still FK-off from helper)
        conn.execute(
            "INSERT INTO collocation_directions "
            "(collocation_id, direction, due_date, stability) VALUES (?, 'recognition', '2026-01-01', 3.5)",
            (parent_id,),
        )
        conn.execute(
            "INSERT INTO collocation_tags (collocation_id, tag) VALUES (?, 'noun')",
            (parent_id,),
        )
        conn.commit()
        migrate_v3_to_v4(conn)
        conn.commit()
        dir_rows = conn.execute("SELECT * FROM collocation_directions").fetchall()
        tag_rows = conn.execute("SELECT * FROM collocation_tags").fetchall()
        assert len(dir_rows) == 1
        assert dir_rows[0]["stability"] == 3.5
        assert len(tag_rows) == 1
        assert tag_rows[0]["tag"] == "noun"

    def test_v3_to_v4_foreign_key_check_passes(self):
        from app.srs.migrations import migrate_v3_to_v4

        conn = _make_v3_broken_fk_conn()
        parent_id = _insert_v3(conn, "miza")
        conn.execute(
            "INSERT INTO collocation_directions "
            "(collocation_id, direction, due_date) VALUES (?, 'production', '2026-02-01')",
            (parent_id,),
        )
        conn.commit()
        migrate_v3_to_v4(conn)
        conn.commit()
        conn.execute("PRAGMA foreign_keys = ON")
        fk_issues = conn.execute("PRAGMA foreign_key_check").fetchall()
        assert fk_issues == []

    def test_v3_to_v4_handles_partial_corruption(self):
        from app.srs.migrations import migrate_v3_to_v4

        conn = _make_v3_partial_broken_fk_conn()
        migrate_v3_to_v4(conn)
        conn.commit()
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 4
        assert conn.execute("SELECT name FROM sqlite_master WHERE sql LIKE '%_collocations_v2%'").fetchall() == []

    def test_v3_to_v4_raises_if_fk_check_fails_after_rebuild(self):
        """Defensive RuntimeError fires when rebuilt table has a dangling FK reference."""
        from app.srs.migrations import migrate_v3_to_v4

        conn = _make_v3_broken_fk_conn()
        # Insert a direction row pointing to a non-existent parent (id=999).
        # FK enforcement is off so this succeeds; after rebuild the FK check catches it.
        conn.execute(
            "INSERT INTO collocation_directions "
            "(collocation_id, direction, due_date) VALUES (999, 'recognition', '2026-01-01')"
        )
        conn.commit()
        with pytest.raises(RuntimeError, match="FK check failed"):
            migrate_v3_to_v4(conn)

    def _make_v4_conn(self) -> sqlite3.Connection:
        """In-memory DB at schema version 4 (collocation_directions without last_rating)."""
        conn = sqlite3.connect(":memory:")
        conn.row_factory = sqlite3.Row
        conn.executescript("""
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
                disambig_key TEXT NOT NULL DEFAULT '',
                anki_note_id INTEGER,
                dirty_fields TEXT NOT NULL DEFAULT '',
                last_synced_at TEXT,
                created_at TEXT DEFAULT (datetime('now')),
                updated_at TEXT DEFAULT (datetime('now')),
                UNIQUE(text, disambig_key)
            );
            CREATE TABLE collocation_directions (
                collocation_id INTEGER NOT NULL REFERENCES collocations(id) ON DELETE CASCADE,
                direction TEXT NOT NULL CHECK(direction IN ('recognition','production')),
                stability REAL NOT NULL DEFAULT 1.0,
                fsrs_difficulty REAL NOT NULL DEFAULT 5.0,
                due_date TEXT NOT NULL DEFAULT (date('now')),
                reps INTEGER NOT NULL DEFAULT 0,
                lapses INTEGER NOT NULL DEFAULT 0,
                state TEXT NOT NULL DEFAULT 'new',
                last_review TEXT,
                anki_card_id INTEGER,
                dirty_fsrs INTEGER NOT NULL DEFAULT 0,
                last_synced_at TEXT,
                PRIMARY KEY (collocation_id, direction)
            );
            PRAGMA user_version = 4;
        """)
        conn.execute(
            "INSERT INTO collocations (text, translation, guid, disambig_key) VALUES ('banka','bank','abc','');"
        )
        conn.execute(
            "INSERT INTO collocation_directions (collocation_id, direction, due_date) VALUES (1,'recognition',date('now'));"
        )
        conn.execute(
            "INSERT INTO collocation_directions (collocation_id, direction, due_date) VALUES (1,'production',date('now'));"
        )
        conn.commit()
        return conn

    def test_v4_to_v5_adds_last_rating_column(self):
        """migrate_v4_to_v5 adds last_rating INTEGER to collocation_directions."""
        from app.srs.migrations import migrate_v4_to_v5

        conn = self._make_v4_conn()
        migrate_v4_to_v5(conn)
        conn.commit()

        cols = {r[1] for r in conn.execute("PRAGMA table_info(collocation_directions)").fetchall()}
        assert "last_rating" in cols

    def test_v4_to_v5_existing_rows_have_null_last_rating(self):
        """After v4→v5 migration, existing rows have NULL last_rating (nullable column)."""
        from app.srs.migrations import migrate_v4_to_v5

        conn = self._make_v4_conn()
        migrate_v4_to_v5(conn)
        conn.commit()

        rows = conn.execute("SELECT last_rating FROM collocation_directions").fetchall()
        assert len(rows) == 2
        assert all(r["last_rating"] is None for r in rows)

    def test_v4_to_v5_idempotent(self):
        """Running migrate_v4_to_v5 twice does not raise or duplicate data."""
        from app.srs.migrations import migrate_v4_to_v5

        conn = self._make_v4_conn()
        migrate_v4_to_v5(conn)
        conn.commit()
        migrate_v4_to_v5(conn)  # second call — must not raise
        conn.commit()
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 5


class TestMigrateV5ToV6:
    def _make_v5_conn(self) -> sqlite3.Connection:
        """In-memory DB at schema version 5 (collocation_directions with last_rating)."""
        from app.srs.migrations import migrate_v1_to_v2, migrate_v2_to_v3, migrate_v3_to_v4, migrate_v4_to_v5

        conn = _make_v1_conn()
        _insert(conn, "banka")
        migrate_v1_to_v2(conn)
        conn.commit()
        migrate_v2_to_v3(conn)
        conn.commit()
        migrate_v3_to_v4(conn)
        conn.commit()
        migrate_v4_to_v5(conn)
        conn.commit()
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 5
        return conn

    def test_migrates_from_v5_to_v6_adds_anki_due_column(self):
        """migrate_v5_to_v6 adds anki_due INTEGER column to collocation_directions."""
        from app.srs.migrations import migrate_v5_to_v6

        conn = self._make_v5_conn()
        migrate_v5_to_v6(conn)
        conn.commit()
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 6
        cols = {r[1] for r in conn.execute("PRAGMA table_info(collocation_directions)").fetchall()}
        assert "anki_due" in cols

    def test_v5_to_v6_idempotent(self):
        """Running migrate_v5_to_v6 twice does not raise or lose data."""
        from app.srs.migrations import migrate_v5_to_v6

        conn = self._make_v5_conn()
        migrate_v5_to_v6(conn)
        conn.commit()
        migrate_v5_to_v6(conn)  # second call — must not raise
        conn.commit()
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 6
        cols = {r[1] for r in conn.execute("PRAGMA table_info(collocation_directions)").fetchall()}
        assert "anki_due" in cols

    def test_v5_to_v6_preserves_existing_data(self):
        """After v5→v6 migration, existing row data is unchanged (anki_due is NULL)."""
        from app.srs.migrations import migrate_v5_to_v6

        conn = self._make_v5_conn()
        migrate_v5_to_v6(conn)
        conn.commit()
        # Check both directions exist and anki_due is NULL for all
        rows = conn.execute(
            "SELECT last_rating, state, anki_card_id, due_date, anki_due FROM collocation_directions"
        ).fetchall()
        assert len(rows) == 2
        for row in rows:
            assert row["anki_due"] is None
            assert row["due_date"] is not None

    def test_full_migrate_includes_v6(self):
        """migrate() runs all migrations including v5→v6 and ends at CURRENT_VERSION."""
        conn = _make_v1_conn()
        _insert(conn, "banka")
        migrate(conn)
        assert conn.execute("PRAGMA user_version").fetchone()[0] == CURRENT_VERSION
        cols = {r[1] for r in conn.execute("PRAGMA table_info(collocation_directions)").fetchall()}
        assert "anki_due" in cols
        assert "left" in cols
        assert "due_at" in cols


class TestMigrationV6ToV7:
    """Migration v6→v7 adds grammar and note columns to collocations."""

    def test_adds_grammar_column(self):
        from app.srs.migrations import migrate_v6_to_v7

        conn = sqlite3.connect(":memory:")
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA user_version = 6")
        conn.commit()
        # Need a minimal collocations table at v6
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
        conn.commit()
        migrate_v6_to_v7(conn)
        cols = {r[1] for r in conn.execute("PRAGMA table_info(collocations)").fetchall()}
        assert "grammar" in cols
        assert "note" in cols
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 7

    def test_grammar_defaults_to_empty_string(self):
        from app.srs.migrations import migrate_v6_to_v7

        conn = sqlite3.connect(":memory:")
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA user_version = 6")
        conn.execute("""
            CREATE TABLE collocations (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                text TEXT UNIQUE NOT NULL,
                translation TEXT NOT NULL DEFAULT ''
            )
        """)
        conn.commit()
        migrate_v6_to_v7(conn)
        conn.execute("INSERT INTO collocations (text, translation) VALUES ('test', 't')")
        row = conn.execute("SELECT grammar, note FROM collocations").fetchone()
        assert row["grammar"] == ""
        assert row["note"] == ""

    def test_full_migrate_includes_v7(self):
        conn = _make_v1_conn()
        _insert(conn, "banka")
        migrate(conn)
        assert conn.execute("PRAGMA user_version").fetchone()[0] == CURRENT_VERSION


class TestMigrationV6ToV7Detailed:
    """Detailed tests for v6->v7 migration."""

    def test_adds_grammar_and_note_columns(self, tmp_path):
        """migrate_v6_to_v7 adds grammar and note columns."""
        import sqlite3

        conn = sqlite3.connect(":memory:")
        conn.row_factory = sqlite3.Row
        # Create v6 schema (without grammar/note)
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
        conn.execute("PRAGMA user_version = 6")
        conn.commit()

        from app.srs.migrations import migrate_v6_to_v7

        migrate_v6_to_v7(conn)

        assert conn.execute("PRAGMA user_version").fetchone()[0] == 7
        cols = {r[1] for r in conn.execute("PRAGMA table_info(collocations)").fetchall()}
        assert "grammar" in cols
        assert "note" in cols


class TestMigrationV7ToV8:
    """Migration v7→v8 adds source context columns to collocations."""

    def _make_v7_conn(self) -> sqlite3.Connection:
        """In-memory DB at schema version 7 (with grammar and note columns)."""
        conn = sqlite3.connect(":memory:")
        conn.row_factory = sqlite3.Row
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
                disambig_key TEXT NOT NULL DEFAULT '',
                grammar TEXT NOT NULL DEFAULT '',
                note TEXT NOT NULL DEFAULT '',
                anki_note_id INTEGER,
                dirty_fields TEXT NOT NULL DEFAULT '',
                last_synced_at TEXT,
                created_at TEXT DEFAULT (datetime('now')),
                updated_at TEXT DEFAULT (datetime('now'))
            )
        """)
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
                last_rating INTEGER,
                anki_due INTEGER,
                PRIMARY KEY (collocation_id, direction)
            )
        """)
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
        conn.execute("""
            CREATE TABLE collocation_tags (
                collocation_id INTEGER NOT NULL REFERENCES collocations(id) ON DELETE CASCADE,
                tag TEXT NOT NULL,
                PRIMARY KEY (collocation_id, tag)
            )
        """)
        conn.execute("PRAGMA user_version = 7")
        conn.commit()
        return conn

    def test_adds_source_sentence_column(self):
        """migrate_v7_to_v8 adds source_sentence TEXT column."""
        from app.srs.migrations import migrate_v7_to_v8

        conn = self._make_v7_conn()
        migrate_v7_to_v8(conn)
        cols = {r[1] for r in conn.execute("PRAGMA table_info(collocations)").fetchall()}
        assert "source_sentence" in cols

    def test_source_sentence_defaults_to_empty_string(self):
        """New source_sentence column defaults to empty string."""
        from app.srs.migrations import migrate_v7_to_v8

        conn = self._make_v7_conn()
        migrate_v7_to_v8(conn)
        conn.execute("INSERT INTO collocations (text, translation) VALUES ('test', 't')")
        row = conn.execute("SELECT source_sentence FROM collocations").fetchone()
        assert row["source_sentence"] == ""

    def test_adds_source_lesson_id_column(self):
        """migrate_v7_to_v8 adds source_lesson_id TEXT column (nullable)."""
        from app.srs.migrations import migrate_v7_to_v8

        conn = self._make_v7_conn()
        migrate_v7_to_v8(conn)
        cols = {r[1] for r in conn.execute("PRAGMA table_info(collocations)").fetchall()}
        assert "source_lesson_id" in cols

    def test_source_lesson_id_allows_null(self):
        """source_lesson_id column is nullable."""
        from app.srs.migrations import migrate_v7_to_v8

        conn = self._make_v7_conn()
        migrate_v7_to_v8(conn)
        conn.execute("INSERT INTO collocations (text, translation) VALUES ('test', 't')")
        row = conn.execute("SELECT source_lesson_id FROM collocations").fetchone()
        assert row["source_lesson_id"] is None

    def test_adds_source_line_index_column(self):
        """migrate_v7_to_v8 adds source_line_index INTEGER column (nullable)."""
        from app.srs.migrations import migrate_v7_to_v8

        conn = self._make_v7_conn()
        migrate_v7_to_v8(conn)
        cols = {r[1] for r in conn.execute("PRAGMA table_info(collocations)").fetchall()}
        assert "source_line_index" in cols

    def test_source_line_index_allows_null(self):
        """source_line_index column is nullable."""
        from app.srs.migrations import migrate_v7_to_v8

        conn = self._make_v7_conn()
        migrate_v7_to_v8(conn)
        conn.execute("INSERT INTO collocations (text, translation) VALUES ('test', 't')")
        row = conn.execute("SELECT source_line_index FROM collocations").fetchone()
        assert row["source_line_index"] is None

    def test_bumps_version_to_8(self):
        """migrate_v7_to_v8 bumps user_version to 8."""
        from app.srs.migrations import migrate_v7_to_v8

        conn = self._make_v7_conn()
        migrate_v7_to_v8(conn)
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 8

    def test_idempotent(self):
        """Running migrate_v7_to_v8 twice does not raise."""
        from app.srs.migrations import migrate_v7_to_v8

        conn = self._make_v7_conn()
        migrate_v7_to_v8(conn)
        migrate_v7_to_v8(conn)  # second call should not raise
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 8

    def test_full_migrate_includes_v9(self):
        """migrate() runs all migrations including v8→v9 and ends at CURRENT_VERSION=10."""
        from app.srs.migrations import CURRENT_VERSION, migrate

        conn = self._make_v7_conn()
        migrate(conn)
        assert conn.execute("PRAGMA user_version").fetchone()[0] == CURRENT_VERSION

    def test_grammar_default_empty_string(self, tmp_path):
        """New rows get empty string for grammar/note."""
        import sqlite3

        conn = sqlite3.connect(":memory:")
        conn.row_factory = sqlite3.Row
        conn.execute("""
            CREATE TABLE collocations (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                text TEXT UNIQUE NOT NULL,
                translation TEXT NOT NULL DEFAULT '',
                language_code TEXT NOT NULL DEFAULT 'sl'
            )
        """)
        conn.execute("PRAGMA user_version = 6")
        conn.commit()

        from app.srs.migrations import migrate_v6_to_v7

        migrate_v6_to_v7(conn)

        conn.execute("INSERT INTO collocations (text, translation) VALUES ('test', 't')")
        row = conn.execute("SELECT grammar, note FROM collocations").fetchone()
        assert row["grammar"] == ""
        assert row["note"] == ""

    def test_idempotent_v6_to_v7(self, tmp_path):
        """Running migrate_v6_to_v7 twice does not raise."""
        import sqlite3

        conn = sqlite3.connect(":memory:")
        conn.row_factory = sqlite3.Row
        conn.execute("""
            CREATE TABLE collocations (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                text TEXT UNIQUE NOT NULL,
                translation TEXT NOT NULL DEFAULT ''
            )
        """)
        conn.execute("PRAGMA user_version = 6")
        conn.commit()

        from app.srs.migrations import migrate_v6_to_v7

        migrate_v6_to_v7(conn)
        migrate_v6_to_v7(conn)  # second call should not raise
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 7


class TestMigrateV10ToV11:
    """Tests for migration from v10 to v11 (add left and due_at columns)."""

    def _make_v10_conn(self):
        """Create an in-memory DB with v10 schema."""
        import sqlite3

        conn = sqlite3.connect(":memory:")
        conn.row_factory = sqlite3.Row

        # Create collocations table (v1)
        conn.execute("""
            CREATE TABLE collocations (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                text TEXT UNIQUE NOT NULL,
                translation TEXT NOT NULL DEFAULT '',
                language_code TEXT NOT NULL DEFAULT 'sl'
            )
        """)

        # Create collocation_directions table (v3 schema, before v10)
        conn.execute("""
            CREATE TABLE collocation_directions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                collocation_id INTEGER NOT NULL,
                direction TEXT NOT NULL,
                due_date TEXT,
                stability REAL NOT NULL DEFAULT 0,
                difficulty REAL NOT NULL DEFAULT 0,
                reps INTEGER NOT NULL DEFAULT 0,
                lapses INTEGER NOT NULL DEFAULT 0,
                state TEXT NOT NULL DEFAULT 'new',
                last_review TEXT,
                anki_card_id INTEGER,
                anki_due INTEGER,
                dirty_fsrs BOOLEAN NOT NULL DEFAULT 0,
                last_synced_at TEXT,
                last_rating INTEGER,
                FOREIGN KEY (collocation_id) REFERENCES collocations(id)
            )
        """)

        # Add v9 column (last_review_time_ms)
        conn.execute("ALTER TABLE collocation_directions ADD COLUMN last_review_time_ms INTEGER NOT NULL DEFAULT 0")

        conn.execute("PRAGMA user_version = 10")
        conn.commit()
        return conn

    def test_adds_left_and_due_at_columns(self, tmp_path):
        """migrate_v10_to_v11 adds left INTEGER and due_at TEXT columns."""
        from app.srs.migrations import migrate_v10_to_v11

        conn = self._make_v10_conn()
        migrate_v10_to_v11(conn)

        columns = [row[1] for row in conn.execute("PRAGMA table_info(collocation_directions)").fetchall()]
        assert "left" in columns, f"left column not found in {columns}"
        assert "due_at" in columns, f"due_at column not found in {columns}"
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 11

    def test_idempotent_v10_to_v11(self, tmp_path):
        """Running migrate_v10_to_v11 twice does not raise."""
        from app.srs.migrations import migrate_v10_to_v11

        conn = self._make_v10_conn()
        migrate_v10_to_v11(conn)
        migrate_v10_to_v11(conn)  # second call should not raise
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 11


class TestMigrateV11ToV12:
    """Tests for migration from v11 to v12 (repair state='new' + last_review invariant)."""

    def _make_v11_conn(self):
        import sqlite3

        conn = sqlite3.connect(":memory:")
        conn.row_factory = sqlite3.Row
        conn.execute("""
            CREATE TABLE collocation_directions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                collocation_id INTEGER NOT NULL,
                direction TEXT NOT NULL,
                state TEXT NOT NULL DEFAULT 'new',
                reps INTEGER NOT NULL DEFAULT 0,
                last_review TEXT
            )
        """)
        conn.execute("PRAGMA user_version = 11")
        conn.commit()
        return conn

    def test_clears_last_review_on_invariant_violations(self):
        from app.srs.migrations import migrate_v11_to_v12

        conn = self._make_v11_conn()
        # Bad row: state=new with last_review set and reps=0 — the bug pattern.
        conn.execute(
            "INSERT INTO collocation_directions (collocation_id, direction, state, reps, last_review) "
            "VALUES (1, 'production', 'new', 0, '2026-05-05T12:00:00+00:00')"
        )
        # Healthy review row — must be untouched.
        conn.execute(
            "INSERT INTO collocation_directions (collocation_id, direction, state, reps, last_review) "
            "VALUES (2, 'production', 'review', 1, '2026-05-05T12:00:00+00:00')"
        )
        # Healthy new row — must be untouched.
        conn.execute(
            "INSERT INTO collocation_directions (collocation_id, direction, state, reps, last_review) "
            "VALUES (3, 'production', 'new', 0, NULL)"
        )

        migrate_v11_to_v12(conn)

        rows = {r["collocation_id"]: r for r in conn.execute("SELECT * FROM collocation_directions")}
        assert rows[1]["last_review"] is None  # repaired
        assert rows[2]["last_review"] == "2026-05-05T12:00:00+00:00"  # untouched
        assert rows[3]["last_review"] is None  # untouched
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 12

    def test_idempotent_v11_to_v12(self):
        from app.srs.migrations import migrate_v11_to_v12

        conn = self._make_v11_conn()
        migrate_v11_to_v12(conn)
        migrate_v11_to_v12(conn)  # second call must not raise or change state
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 12


class TestMigrateV12ToV13:
    """Tests for migration from v12 to v13 (add prior_state/prior_left/prior_stability)."""

    def _make_v12_conn(self):
        import sqlite3

        conn = sqlite3.connect(":memory:")
        conn.row_factory = sqlite3.Row
        conn.execute("""
            CREATE TABLE collocation_directions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                collocation_id INTEGER NOT NULL,
                direction TEXT NOT NULL,
                state TEXT NOT NULL DEFAULT 'new',
                reps INTEGER NOT NULL DEFAULT 0
            )
        """)
        conn.execute("PRAGMA user_version = 12")
        conn.commit()
        return conn

    def test_adds_prior_state_columns(self):
        from app.srs.migrations import migrate_v12_to_v13

        conn = self._make_v12_conn()
        migrate_v12_to_v13(conn)

        cols = {r[1] for r in conn.execute("PRAGMA table_info(collocation_directions)").fetchall()}
        assert "prior_state" in cols
        assert "prior_left" in cols
        assert "prior_stability" in cols
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 13

    def test_idempotent_v12_to_v13(self):
        """Re-running the migration on a partially-migrated DB skips the existing columns."""
        from app.srs.migrations import migrate_v12_to_v13

        conn = self._make_v12_conn()
        migrate_v12_to_v13(conn)
        migrate_v12_to_v13(conn)  # second call exercises the column-already-exists branches
        cols = {r[1] for r in conn.execute("PRAGMA table_info(collocation_directions)").fetchall()}
        assert "prior_state" in cols
        assert "prior_left" in cols
        assert "prior_stability" in cols
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 13

    def test_v25_to_v26_creates_tt_revlog_table(self):
        """migrate_v25_to_v26 creates the tt_revlog table and bumps version to 26."""
        from app.srs.migrations import migrate_v25_to_v26

        conn = _make_v1_conn()
        _insert(conn, "banka")
        migrate(conn)  # rolls up to v25
        conn.execute("PRAGMA user_version = 25")
        conn.commit()

        migrate_v25_to_v26(conn)

        ver = conn.execute("PRAGMA user_version").fetchone()[0]
        assert ver == 26

        cols = {r[1] for r in conn.execute("PRAGMA table_info(tt_revlog)").fetchall()}
        assert "id" in cols
        assert "collocation_id" in cols
        assert "direction" in cols
        assert "button_chosen" in cols
        assert "interval" in cols
        assert "last_interval" in cols
        assert "factor" in cols
        assert "taken_millis" in cols
        assert "review_kind" in cols
        assert "anki_card_id" in cols

    def test_v25_to_v26_idempotent(self):
        """Re-running v25→v26 on a DB that already has tt_revlog is a no-op."""
        from app.srs.migrations import migrate_v25_to_v26

        conn = _make_v1_conn()
        _insert(conn, "banka")
        migrate(conn)
        conn.execute("PRAGMA user_version = 25")
        conn.commit()
        migrate_v25_to_v26(conn)
        migrate_v25_to_v26(conn)  # second call — guard clause fires
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 26

    def test_v25_to_v26_foreign_key(self):
        """tt_revlog.collocation_id references collocations.id."""
        from app.srs.migrations import migrate_v25_to_v26

        conn = _make_v1_conn()
        _insert(conn, "banka")
        migrate(conn)
        conn.execute("PRAGMA user_version = 25")
        conn.commit()
        migrate_v25_to_v26(conn)

        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("INSERT INTO tt_revlog (id, collocation_id, direction) VALUES (1, 999, 'recognition')")

    def test_migrates_v29_to_v30_creates_ignored_lemmas_table(self, tmp_path):
        """v30 creates the ignored_lemmas table."""
        import sqlite3

        from app.srs.migrations import _set_version, migrate_v29_to_v30

        conn = sqlite3.connect(str(tmp_path / "test.db"))
        _set_version(conn, 29)
        migrate_v29_to_v30(conn)

        # Table exists and accepts data
        conn.execute("INSERT INTO ignored_lemmas (language_code, lemma) VALUES ('sl', 'beseda')")
        row = conn.execute("SELECT language_code, lemma FROM ignored_lemmas").fetchone()
        assert row == ("sl", "beseda")
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 30

        # Idempotent.
        migrate_v29_to_v30(conn)
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 30


class TestMigrateV30ToV31:
    """Tests for v30→v31 (reversible-known snapshot + fsrs_force_next columns)."""

    def _make_v30_conn(self):
        import sqlite3

        conn = sqlite3.connect(":memory:")
        conn.row_factory = sqlite3.Row
        conn.execute("""
            CREATE TABLE collocation_directions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                collocation_id INTEGER NOT NULL,
                direction TEXT NOT NULL,
                state TEXT NOT NULL DEFAULT 'new',
                stability REAL NOT NULL DEFAULT 1.0,
                due_at TEXT,
                reps INTEGER NOT NULL DEFAULT 0
            )
        """)
        conn.execute("PRAGMA user_version = 30")
        conn.commit()
        return conn

    def test_adds_snapshot_and_force_columns(self):
        from app.srs.migrations import migrate_v30_to_v31

        conn = self._make_v30_conn()
        migrate_v30_to_v31(conn)

        cols = {r[1] for r in conn.execute("PRAGMA table_info(collocation_directions)").fetchall()}
        assert "known_prior_state" in cols
        assert "known_prior_stability" in cols
        assert "known_prior_due_at" in cols
        assert "fsrs_force_next" in cols
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 31

    def test_fsrs_force_next_defaults_to_zero(self):
        from app.srs.migrations import migrate_v30_to_v31

        conn = self._make_v30_conn()
        conn.execute("INSERT INTO collocation_directions (collocation_id, direction) VALUES (1, 'recognition')")
        conn.commit()
        migrate_v30_to_v31(conn)
        row = conn.execute(
            "SELECT fsrs_force_next, known_prior_state, known_prior_stability, known_prior_due_at "
            "FROM collocation_directions"
        ).fetchone()
        assert row["fsrs_force_next"] == 0
        assert row["known_prior_state"] is None
        assert row["known_prior_stability"] is None
        assert row["known_prior_due_at"] is None

    def test_idempotent_v30_to_v31(self):
        from app.srs.migrations import migrate_v30_to_v31

        conn = self._make_v30_conn()
        migrate_v30_to_v31(conn)
        migrate_v30_to_v31(conn)  # second call exercises the column-already-exists branches
        cols = {r[1] for r in conn.execute("PRAGMA table_info(collocation_directions)").fetchall()}
        assert "fsrs_force_next" in cols
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 31


class TestMigrateV31ToV32:
    """Tests for v31→v32 (drop the Stage-3b compare-mode shadow columns)."""

    def _make_v31_conn(self):
        import sqlite3

        conn = sqlite3.connect(":memory:")
        conn.row_factory = sqlite3.Row
        conn.execute("""
            CREATE TABLE collocation_directions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                collocation_id INTEGER NOT NULL,
                direction TEXT NOT NULL,
                stability REAL NOT NULL DEFAULT 1.0,
                fsrs_difficulty REAL NOT NULL DEFAULT 5.0,
                stability_replayed REAL,
                fsrs_difficulty_replayed REAL
            )
        """)
        conn.execute("PRAGMA user_version = 31")
        conn.commit()
        return conn

    def test_drops_shadow_columns(self):
        from app.srs.migrations import migrate_v31_to_v32

        conn = self._make_v31_conn()
        migrate_v31_to_v32(conn)

        cols = {r[1] for r in conn.execute("PRAGMA table_info(collocation_directions)").fetchall()}
        assert "stability_replayed" not in cols
        assert "fsrs_difficulty_replayed" not in cols
        # Authoritative FSRS columns untouched.
        assert "stability" in cols
        assert "fsrs_difficulty" in cols
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 32

    def test_idempotent_v31_to_v32(self):
        from app.srs.migrations import migrate_v31_to_v32

        conn = self._make_v31_conn()
        migrate_v31_to_v32(conn)
        migrate_v31_to_v32(conn)  # second call exercises the column-already-dropped branch
        cols = {r[1] for r in conn.execute("PRAGMA table_info(collocation_directions)").fetchall()}
        assert "stability_replayed" not in cols
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 32


class TestMigrateV32ToV33:
    """Tests for v32→v33 (add ``collocations.article`` for the gender article)."""

    def _make_v32_conn(self):
        import sqlite3

        conn = sqlite3.connect(":memory:")
        conn.row_factory = sqlite3.Row
        conn.execute("""
            CREATE TABLE collocations (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                text TEXT UNIQUE NOT NULL,
                disambig_key TEXT NOT NULL DEFAULT ''
            )
        """)
        conn.execute("PRAGMA user_version = 32")
        conn.commit()
        return conn

    def test_adds_article_column_defaulting_to_empty(self):
        from app.srs.migrations import migrate_v32_to_v33

        conn = self._make_v32_conn()
        conn.execute("INSERT INTO collocations (text) VALUES ('orden')")
        conn.commit()
        migrate_v32_to_v33(conn)

        cols = {r[1] for r in conn.execute("PRAGMA table_info(collocations)").fetchall()}
        assert "article" in cols
        assert conn.execute("SELECT article FROM collocations WHERE text='orden'").fetchone()[0] == ""
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 33

    def test_idempotent_v32_to_v33(self):
        from app.srs.migrations import migrate_v32_to_v33

        conn = self._make_v32_conn()
        migrate_v32_to_v33(conn)
        migrate_v32_to_v33(conn)  # second call exercises the column-already-exists branch
        cols = {r[1] for r in conn.execute("PRAGMA table_info(collocations)").fetchall()}
        assert "article" in cols
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 33


class TestMigrateV33ToV34:
    """Tests for v33→v34 (add ``collocations.extras`` for rich back-of-card fields)."""

    def _make_v33_conn(self):
        import sqlite3

        conn = sqlite3.connect(":memory:")
        conn.row_factory = sqlite3.Row
        conn.execute("""
            CREATE TABLE collocations (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                text TEXT UNIQUE NOT NULL,
                article TEXT NOT NULL DEFAULT ''
            )
        """)
        conn.execute("PRAGMA user_version = 33")
        conn.commit()
        return conn

    def test_adds_extras_column_defaulting_to_empty(self):
        from app.srs.migrations import migrate_v33_to_v34

        conn = self._make_v33_conn()
        conn.execute("INSERT INTO collocations (text) VALUES ('være')")
        conn.commit()
        migrate_v33_to_v34(conn)

        cols = {r[1] for r in conn.execute("PRAGMA table_info(collocations)").fetchall()}
        assert "extras" in cols
        assert conn.execute("SELECT extras FROM collocations WHERE text='være'").fetchone()[0] == ""
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 34

    def test_idempotent_v33_to_v34(self):
        from app.srs.migrations import migrate_v33_to_v34

        conn = self._make_v33_conn()
        migrate_v33_to_v34(conn)
        migrate_v33_to_v34(conn)  # second call exercises the column-already-exists branch
        cols = {r[1] for r in conn.execute("PRAGMA table_info(collocations)").fetchall()}
        assert "extras" in cols
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 34


class TestMigrateV37ToV38:
    """Tests for v37→v38 (lesson_listens table + index)."""

    def test_current_version_bumped(self):
        assert CURRENT_VERSION == 60

    def test_v37_to_v38_creates_lesson_listens_table_and_index(self):
        from app.srs.migrations import migrate_v37_to_v38

        conn = _make_v1_conn()
        _insert(conn, "banka")
        migrate(conn)  # rolls up to v37
        conn.execute("PRAGMA user_version = 37")
        conn.commit()

        migrate_v37_to_v38(conn)

        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        assert "lesson_listens" in tables
        idx = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='index' AND name='idx_lesson_listens_lesson_id'"
        ).fetchone()
        assert idx is not None
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 38

    def test_v37_to_v38_idempotent(self):
        from app.srs.migrations import migrate_v37_to_v38

        conn = _make_v1_conn()
        _insert(conn, "banka")
        migrate(conn)
        conn.execute("PRAGMA user_version = 37")
        conn.commit()

        migrate_v37_to_v38(conn)
        migrate_v37_to_v38(conn)  # must not raise
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 38
        count = conn.execute("SELECT COUNT(*) FROM lesson_listens").fetchone()[0]
        assert count == 0

    def test_fresh_srs_database_has_lesson_listens(self):
        from app.srs.database import SRSDatabase

        db = SRSDatabase(":memory:")
        try:
            tables = {r[0] for r in db._conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
            assert "lesson_listens" in tables
            assert db._conn.execute("PRAGMA user_version").fetchone()[0] == CURRENT_VERSION
        finally:
            db.close()

    def test_check_constraint_rejects_invalid_source(self):
        import sqlite3

        from app.srs.migrations import migrate_v37_to_v38

        conn = _make_v1_conn()
        _insert(conn, "banka")
        migrate(conn)
        conn.execute("PRAGMA user_version = 37")
        conn.commit()
        migrate_v37_to_v38(conn)
        conn.commit()

        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO lesson_listens (lesson_id, listened_at, source) VALUES ('x', '2026-01-01T00:00:00', 'garbage')"
            )


class TestMigrateV38ToV39:
    """Tests for v38→v39 (lesson_reviews table + index)."""

    def test_current_version_bumped(self):
        assert CURRENT_VERSION == 60

    def test_v38_to_v39_creates_lesson_reviews_table_and_index(self):
        from app.srs.migrations import migrate_v38_to_v39

        conn = _make_v1_conn()
        _insert(conn, "banka")
        migrate(conn)  # rolls up to v38
        conn.execute("PRAGMA user_version = 38")
        conn.commit()

        migrate_v38_to_v39(conn)

        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        assert "lesson_reviews" in tables
        idx = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='index' AND name='idx_lesson_reviews_lesson_id'"
        ).fetchone()
        assert idx is not None
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 39

    def test_v38_to_v39_idempotent(self):
        from app.srs.migrations import migrate_v38_to_v39

        conn = _make_v1_conn()
        _insert(conn, "banka")
        migrate(conn)
        conn.execute("PRAGMA user_version = 38")
        conn.commit()

        migrate_v38_to_v39(conn)
        migrate_v38_to_v39(conn)  # must not raise
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 39
        count = conn.execute("SELECT COUNT(*) FROM lesson_reviews").fetchone()[0]
        assert count == 0

    def test_v37_to_v39_migration_chain(self):
        """Migrating from v37 to the end keeps lesson_listens; lesson_reviews comes and goes (v57)."""
        conn = _make_v1_conn()
        _insert(conn, "banka")
        migrate(conn)
        conn.execute("PRAGMA user_version = 37")
        conn.commit()

        migrate(conn)

        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        assert "lesson_listens" in tables
        assert "lesson_reviews" not in tables
        assert conn.execute("PRAGMA user_version").fetchone()[0] == CURRENT_VERSION


class TestMigrationDriverAtomicity:
    """`migrate()`'s contract: each migration runs inside its own transaction.

    Python's sqlite3 does NOT open a transaction for DDL — `in_transaction` is
    False after an `ALTER TABLE` (verified on 3.14.2 / SQLite 3.50.4). So without
    an explicit `BEGIN IMMEDIATE`, a DDL-only migration auto-commits statement by
    statement and the docstring's promise does not hold: a failure part-way leaves
    the earlier statements applied, and two processes can both pass the same
    `PRAGMA user_version` check and both run the same migration.
    """

    def test_a_migration_that_raises_part_way_applies_nothing(self, monkeypatch):
        """A half-applied DDL migration is worse than a failed one: the retry
        then dies on the statement that DID land ('duplicate column name')."""
        from app.srs import migrations as m

        def _half_failing(conn: sqlite3.Connection) -> None:
            conn.execute("ALTER TABLE collocations ADD COLUMN landed_first INTEGER NOT NULL DEFAULT 0")
            raise RuntimeError("migration blew up after its first statement")

        conn = _make_v1_conn()
        migrate(conn)
        monkeypatch.setitem(m._MIGRATIONS, CURRENT_VERSION, _half_failing)
        monkeypatch.setattr(m, "CURRENT_VERSION", CURRENT_VERSION + 1)

        with pytest.raises(RuntimeError, match="blew up"):
            migrate(conn)

        cols = {r[1] for r in conn.execute("PRAGMA table_info(collocations)")}
        assert "landed_first" not in cols, "the failed migration left a committed partial schema"
        assert conn.execute("PRAGMA user_version").fetchone()[0] == CURRENT_VERSION

    def test_losing_the_lock_race_declines_to_rerun_the_winners_migration(self):
        """The second half of the double-check, exercised directly.

        In the wild this is the loser of `BEGIN IMMEDIATE` waking up after the
        winner committed: it re-reads the bumped version under the lock and must
        return rather than re-run a migration that has already been applied.
        Calling it on an up-to-date connection reaches the same branch without
        needing two threads to interleave a particular way.
        """
        from app.srs.migrations import _apply_next_pending_migration

        conn = _make_v1_conn()
        migrate(conn)
        assert conn.execute("PRAGMA user_version").fetchone()[0] == CURRENT_VERSION

        _apply_next_pending_migration(conn)

        assert conn.execute("PRAGMA user_version").fetchone()[0] == CURRENT_VERSION
        assert not conn.in_transaction, "the declined attempt must release its write lock"

    def test_migrate_does_not_take_a_write_lock_when_up_to_date(self, tmp_path):
        """Opening an up-to-date DB must not need the write lock.

        `replay_fsrs_from_revlog` detects a live backend by trying to write and
        reporting 'Backend appears live'. If merely constructing SRSDatabase took
        a write lock, that guard would instead die with a bare 'database is
        locked' from inside migrate().
        """
        from app.srs.database import SRSDatabase

        path = str(tmp_path / "uptodate.db")
        SRSDatabase(path)

        blocker = sqlite3.connect(path)
        blocker.execute("PRAGMA busy_timeout = 0")
        blocker.execute("BEGIN IMMEDIATE")
        try:
            SRSDatabase(path)
        finally:
            blocker.rollback()
            blocker.close()

    def test_two_connections_migrating_one_file_both_succeed(self, tmp_path):
        """Two backends opening the same DB with migrations pending.

        app.main's lifespan opens EVERY database named in DATABASE_URLS, so a
        second backend process migrates the first one's file too. Both used to
        read the same stale `user_version` and run the same migration; the loser
        died with 'duplicate column name: last_review_time_ms', 'no such column:
        due_date', or 'table _collocations_v3 already exists'.

        Rounds, not one shot: the collision is timing-dependent (measured 7/8 with
        real processes), so a single round can pass by luck even unfixed.
        """
        from app.srs.database import SRSDatabase

        def _open(target: str, gate: threading.Barrier, sink: list[BaseException]) -> None:
            """Params, not closure: a nested function capturing the loop's
            variables trips ruff B023 (late binding)."""
            try:
                gate.wait(timeout=10)
                SRSDatabase(target)
            except BaseException as exc:
                sink.append(exc)

        for round_ in range(8):
            path = str(tmp_path / f"round{round_}.db")
            barrier = threading.Barrier(2)
            failures: list[BaseException] = []

            threads = [threading.Thread(target=_open, args=(path, barrier, failures)) for _ in range(2)]
            for t in threads:
                t.start()
            for t in threads:
                t.join(timeout=30)

            assert not failures, f"round {round_}: concurrent migration failed with {failures!r}"

            probe = sqlite3.connect(path)
            try:
                assert probe.execute("PRAGMA user_version").fetchone()[0] == CURRENT_VERSION
            finally:
                probe.close()


class TestMigrateV41ToV42:
    """F-23: `pending_listen_grades` gains `lesson_id` in its uniqueness key.

    SQLite cannot alter a UNIQUE constraint in place, so this is a table rebuild
    over live user data — 144 rows were staged on day-5 when the change was
    written.
    """

    def _v41_conn(self, tmp_path) -> sqlite3.Connection:
        from app.srs.migrations import migrate_v40_to_v41

        conn = sqlite3.connect(str(tmp_path / "plg.db"))
        conn.row_factory = sqlite3.Row
        _set_version(conn, 40)
        migrate_v40_to_v41(conn)
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 41
        return conn

    def test_staged_rows_survive_the_rebuild(self, tmp_path):
        """The whole risk of a CREATE/copy/DROP/RENAME is losing the payload."""
        from app.srs.migrations import migrate_v41_to_v42

        conn = self._v41_conn(tmp_path)
        for cid in range(1, 145):
            conn.execute(
                """INSERT INTO pending_listen_grades
                   (lesson_id, collocation_id, direction, rating, grade_class, created_at)
                   VALUES ('day-5', ?, 'recognition', 'good', 'due', '2026-08-05T00:00:00+00:00')""",
                (cid,),
            )
        conn.commit()
        before = [tuple(r) for r in conn.execute("SELECT * FROM pending_listen_grades ORDER BY id")]

        migrate_v41_to_v42(conn)

        after = [tuple(r) for r in conn.execute("SELECT * FROM pending_listen_grades ORDER BY id")]
        assert after == before, "the rebuild must preserve every column of every staged row"
        assert len(after) == 144
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 42

    def test_the_same_card_may_now_be_staged_under_two_lessons(self, tmp_path):
        """The point of the change. Pre-v42 the second INSERT hit the global
        UNIQUE and the upsert re-parented the row to day-4."""
        from app.srs.migrations import migrate_v41_to_v42

        conn = self._v41_conn(tmp_path)
        migrate_v41_to_v42(conn)

        for lesson in ("day-5", "day-4"):
            conn.execute(
                """INSERT INTO pending_listen_grades
                   (lesson_id, collocation_id, direction, rating, grade_class, created_at)
                   VALUES (?, 9, 'recognition', 'good', 'due', '2026-08-11T00:00:00+00:00')""",
                (lesson,),
            )
        conn.commit()

        assert conn.execute("SELECT COUNT(*) FROM pending_listen_grades WHERE collocation_id = 9").fetchone()[0] == 2

    def test_the_new_key_still_rejects_a_duplicate_within_one_lesson(self, tmp_path):
        """Weakening the key must not make it vacuous — a re-stage inside one
        lesson still has exactly one row to conflict with."""
        from app.srs.migrations import migrate_v41_to_v42

        conn = self._v41_conn(tmp_path)
        migrate_v41_to_v42(conn)

        conn.execute(
            """INSERT INTO pending_listen_grades
               (lesson_id, collocation_id, direction, rating, grade_class, created_at)
               VALUES ('day-5', 9, 'recognition', 'good', 'due', '2026-08-11T00:00:00+00:00')"""
        )
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                """INSERT INTO pending_listen_grades
                   (lesson_id, collocation_id, direction, rating, grade_class, created_at)
                   VALUES ('day-5', 9, 'recognition', 'again', 'due', '2026-08-11T00:00:00+00:00')"""
            )

    def test_the_lesson_index_survives(self, tmp_path):
        """`get_pending_grades` / `count_pending_grades` are lesson-scoped reads;
        a DROP TABLE takes the index with it."""
        from app.srs.migrations import migrate_v41_to_v42

        conn = self._v41_conn(tmp_path)
        migrate_v41_to_v42(conn)

        indexes = {
            r[0]
            for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='index' AND tbl_name='pending_listen_grades'"
            )
        }
        assert "idx_pending_listen_grades_lesson_id" in indexes

    def test_rerun_is_a_no_op(self, tmp_path):
        """Every migration in this file tolerates a re-run; a rebuild that didn't
        would drop the rebuilt table's rows on the second pass."""
        from app.srs.migrations import migrate_v41_to_v42

        conn = self._v41_conn(tmp_path)
        conn.execute(
            """INSERT INTO pending_listen_grades
               (lesson_id, collocation_id, direction, rating, grade_class, created_at)
               VALUES ('day-5', 9, 'recognition', 'good', 'due', '2026-08-11T00:00:00+00:00')"""
        )
        conn.commit()
        migrate_v41_to_v42(conn)

        migrate_v41_to_v42(conn)

        assert conn.execute("SELECT COUNT(*) FROM pending_listen_grades").fetchone()[0] == 1
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 42


class TestMigrateV45ToV46:
    """Sweep media rows whose collocation is gone (2026-09-06).

    Eight of them on the Norwegian deck, including two copies each of
    ``img_alibi.jpg`` / ``img_Lund.jpg`` / ``img_Hansen.jpg`` — debris from the
    2026-07-29 ignore-list incident.

    ⚠️ Debris, NOT an ongoing leak — which is why this is a migration and not a
    change to ``delete_collocation``. Verified by control before the migration
    was written: seed a collocation with an image row, call
    ``delete_collocation``, count what survives (0). The FK is
    ``ON DELETE CASCADE`` and ``db_base`` sets ``PRAGMA foreign_keys = ON``. The
    orphans predate that; several migrations here rebuild tables under
    ``PRAGMA foreign_keys = OFF``, where rows can outlive their parent.
    """

    def _orphaned_conn(self):
        conn = _make_v1_conn()
        _insert(conn, "banka")
        migrate(conn)
        live = conn.execute("SELECT id FROM collocations WHERE text = 'banka'").fetchone()[0]
        # One live row, one pointing nowhere. Inserted with FKs off, which is how
        # the real ones arrived — a table rebuild, not an ordinary delete.
        conn.execute("PRAGMA foreign_keys = OFF")
        for coll_id, name in ((live, "img_bank_aaaaaaaa.jpg"), (999_999, "img_alibi.jpg")):
            conn.execute(
                "INSERT INTO media (collocation_id, kind, filename, path, anki_filename, sha256, bytes) "
                "VALUES (?, 'image', ?, ?, ?, ?, ?)",
                (coll_id, name, f"media/{name}", name, "0" * 64, 1),
            )
        conn.execute("PRAGMA user_version = 45")
        conn.commit()
        return conn, live

    def test_deletes_the_orphan_and_keeps_the_live_row(self):
        from app.srs.migrations import migrate_v45_to_v46

        conn, live = self._orphaned_conn()
        assert conn.execute("SELECT COUNT(*) FROM media").fetchone()[0] == 2

        migrate_v45_to_v46(conn)

        rows = conn.execute("SELECT collocation_id, filename FROM media").fetchall()
        assert [tuple(r) for r in rows] == [(live, "img_bank_aaaaaaaa.jpg")]
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 46

    def test_is_idempotent(self):
        from app.srs.migrations import migrate_v45_to_v46

        conn, live = self._orphaned_conn()
        migrate_v45_to_v46(conn)
        conn.execute("PRAGMA user_version = 45")
        migrate_v45_to_v46(conn)

        assert conn.execute("SELECT COUNT(*) FROM media").fetchone()[0] == 1

    def test_a_null_collocation_id_is_not_swept(self):
        """A media row with no owner at all is a different thing from one whose
        owner was deleted, and this migration makes no claim about it."""
        from app.srs.migrations import migrate_v45_to_v46

        conn, _live = self._orphaned_conn()
        conn.execute(
            "INSERT INTO media (collocation_id, kind, filename, path, anki_filename, sha256, bytes) "
            "VALUES (NULL, 'image', 'img_unowned.jpg', 'media/x', 'x', ?, 1)",
            ("0" * 64,),
        )

        migrate_v45_to_v46(conn)

        names = {r[0] for r in conn.execute("SELECT filename FROM media")}
        assert "img_unowned.jpg" in names
        assert "img_alibi.jpg" not in names

    def test_the_cascade_still_covers_an_ordinary_delete(self):
        """The control that made this a migration rather than a code change.

        If this ever goes red, the orphans are a live leak and
        ``delete_collocation`` is where the fix belongs — not here.
        """
        from app.models.syntactic_unit import SyntacticUnit
        from app.srs.database import SRSDatabase

        db = SRSDatabase(":memory:")
        db.add_collocation(
            SyntacticUnit(text="prøve", translation="try", word_count=1, difficulty=1, source="anki", lemma="prøve"),
            language_code="no",
        )
        coll_id = db.get_collocation_id_by_guid(db.get_collocation_by_lemma("prøve").guid)
        db.add_media(coll_id, "image", "img_try_deadbeef.jpg", "media/x.jpg", "x.jpg", "0" * 64, 10)
        assert db.get_image_filename(coll_id) is not None

        db.delete_collocation(coll_id)

        with db._get_conn() as conn:
            assert conn.execute("SELECT COUNT(*) FROM media WHERE collocation_id = ?", (coll_id,)).fetchone()[0] == 0


class TestMigrateV46ToV47ClozeSentenceTranslationColumn:
    """``cloze_sentence_cache`` gains a translation OF THE SENTENCE (tunatale-ml06)."""

    def test_adds_the_column_with_an_empty_default(self):
        from app.srs.database import SRSDatabase
        from app.srs.migrations import migrate_v46_to_v47

        db = SRSDatabase(":memory:")
        with db._get_conn() as conn:
            conn.execute("ALTER TABLE cloze_sentence_cache DROP COLUMN sentence_translation")
            conn.execute("PRAGMA user_version = 46")

            migrate_v46_to_v47(conn)

            cols = {r[1] for r in conn.execute("PRAGMA table_info(cloze_sentence_cache)")}
            assert "sentence_translation" in cols
            assert conn.execute("PRAGMA user_version").fetchone()[0] == 47

    def test_is_idempotent(self):
        """Re-running must not fail on a column that is already there."""
        from app.srs.database import SRSDatabase
        from app.srs.migrations import migrate_v46_to_v47

        db = SRSDatabase(":memory:")
        with db._get_conn() as conn:
            conn.execute("PRAGMA user_version = 46")
            migrate_v46_to_v47(conn)
            conn.execute("PRAGMA user_version = 46")
            migrate_v46_to_v47(conn)
            assert conn.execute("PRAGMA user_version").fetchone()[0] == 47


class TestMigrateV47ToV48BlanksDuplicatedClozeGlosses:
    """The 18 live cloze cards that showed the same text twice (tunatale-ml06).

    ``Han ble reddet {{c1::av}} legen.`` rendered as ``of`` in the word slot and
    ``of`` again where the sentence translation belongs, because the mint had
    only the WORD's gloss in scope and ``build_cloze_back_extra`` wrote it into
    both. Blanking is the honest repair: an empty slot says nothing, a
    duplicated one READS as a translation of the sentence and is not.

    Marking ``sentence_translation`` dirty is what carries the repair to Anki —
    ``sync_push`` rebuilds Back Extra from that flag, which is the sanctioned
    path rather than a bespoke collection writer.
    """

    def _seeded(self):
        from app.srs.database import SRSDatabase

        db = SRSDatabase(":memory:")
        with db._get_conn() as conn:
            rows = [
                # (guid, card_type, translation, sentence_translation, dirty_fields)
                ("g-dup", "cloze", "of", "of", ""),
                ("g-dup-dirty", "cloze", "and", "and", "translation"),
                ("g-good", "cloze", "decision", "We made a decision yesterday.", ""),
                ("g-empty", "cloze", "but", "", ""),
                ("g-vocab", "vocab", "house", "house", ""),
            ]
            for i, (guid, ctype, tr, st, dirty) in enumerate(rows):
                conn.execute(
                    "INSERT INTO collocations (guid, language_code, text, translation, word_count,"
                    " unit_difficulty, source, card_type, sentence_translation, dirty_fields)"
                    " VALUES (?, 'no', ?, ?, 1, 1, 'anki', ?, ?, ?)",
                    (guid, f"w{i}", tr, ctype, st, dirty),
                )
            conn.execute("PRAGMA user_version = 47")
            conn.commit()
        return db

    def _read(self, db):
        with db._get_conn() as conn:
            return {
                r["guid"]: (r["sentence_translation"], r["dirty_fields"] or "")
                for r in conn.execute("SELECT guid, sentence_translation, dirty_fields FROM collocations")
            }

    def test_blanks_the_duplicate_and_marks_it_for_push(self):
        from app.srs.migrations import migrate_v47_to_v48

        db = self._seeded()
        with db._get_conn() as conn:
            migrate_v47_to_v48(conn)
            conn.commit()

        st, dirty = self._read(db)["g-dup"]
        assert st == ""
        assert "sentence_translation" in dirty.split(",")

    def test_merges_rather_than_replaces_existing_dirty_fields(self):
        """A translation edit still waiting to push must survive the repair."""
        from app.srs.migrations import migrate_v47_to_v48

        db = self._seeded()
        with db._get_conn() as conn:
            migrate_v47_to_v48(conn)
            conn.commit()

        _st, dirty = self._read(db)["g-dup-dirty"]
        assert set(dirty.split(",")) == {"translation", "sentence_translation"}

    def test_leaves_a_real_sentence_translation_alone(self):
        """The control: 88 of the 109 rows were always right and must not move."""
        from app.srs.migrations import migrate_v47_to_v48

        db = self._seeded()
        with db._get_conn() as conn:
            migrate_v47_to_v48(conn)
            conn.commit()

        assert self._read(db)["g-good"] == ("We made a decision yesterday.", "")

    def test_leaves_an_already_empty_row_alone(self):
        """3 rows were already empty. Touching them would push a no-op edit to Anki."""
        from app.srs.migrations import migrate_v47_to_v48

        db = self._seeded()
        with db._get_conn() as conn:
            migrate_v47_to_v48(conn)
            conn.commit()

        assert self._read(db)["g-empty"] == ("", "")

    def test_does_not_touch_a_vocab_row(self):
        """Scoped to cloze. A vocab row's Back Extra is built by a different
        path and its two fields carrying the same text means nothing here."""
        from app.srs.migrations import migrate_v47_to_v48

        db = self._seeded()
        with db._get_conn() as conn:
            migrate_v47_to_v48(conn)
            conn.commit()

        assert self._read(db)["g-vocab"] == ("house", "")

    def test_is_idempotent(self):
        from app.srs.migrations import migrate_v47_to_v48

        db = self._seeded()
        with db._get_conn() as conn:
            migrate_v47_to_v48(conn)
            conn.execute("PRAGMA user_version = 47")
            migrate_v47_to_v48(conn)
            conn.commit()

        _st, dirty = self._read(db)["g-dup"]
        assert dirty.split(",").count("sentence_translation") == 1


class TestMigrateV48ToV49AddsCardData:
    """v48 → v49: ``collocations.card_data``, the sentence card's authored content (tunatale-h0q3.42)."""

    def _v48(self):
        conn = _make_v1_conn()
        _insert(conn, "banka")
        migrate(conn)
        conn.execute("ALTER TABLE collocations DROP COLUMN card_data")
        conn.execute("PRAGMA user_version = 48")
        conn.commit()
        return conn

    def test_adds_the_column_empty_for_existing_rows(self):
        from app.srs.migrations import migrate_v48_to_v49

        conn = self._v48()
        migrate_v48_to_v49(conn)
        assert [tuple(r) for r in conn.execute("SELECT card_data FROM collocations")] == [("",)]
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 49

    def test_is_idempotent(self):
        from app.srs.migrations import migrate_v48_to_v49

        conn = self._v48()
        migrate_v48_to_v49(conn)
        conn.execute("PRAGMA user_version = 48")
        migrate_v48_to_v49(conn)
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 49


class TestMigrateV49ToV50AddsSiblingGroup:
    """v49 → v50: ``collocations.sibling_group``, the cards of one Anki note (tunatale-h0q3.55)."""

    def _v49(self):
        import json

        conn = _make_v1_conn()
        _insert(conn, "banka")
        migrate(conn)
        conn.execute("DROP INDEX idx_collocations_sibling_group")
        conn.execute("ALTER TABLE collocations DROP COLUMN sibling_group")
        conn.execute("PRAGMA user_version = 49")
        card = json.dumps({"lesson_id": "wolff-1", "line_index": 4})
        for i, (key, note_id) in enumerate(
            [("sent:wolff-1:4:0-3", None), ("sent:wolff-1:4", None), ("sent:wolff-1:5", 1234)]
        ):
            conn.execute(
                "INSERT INTO collocations (text, translation, language_code, guid, disambig_key, card_type, "
                "card_data, anki_note_id) VALUES (?, '', 'ceb', ?, ?, 'cloze', ?, ?)",
                (f"line {i}", f"g-{i}", key, card, note_id),
            )
        conn.commit()
        return conn

    def _groups(self, conn) -> dict[str, str | None]:
        return dict(conn.execute("SELECT text, sibling_group FROM collocations").fetchall())

    def test_backfills_unlinked_sentence_rows_only(self):
        """A linked row's note is a separate Cloze note (h0q3.42), so it is not a sibling of
        anything in Anki; grouping it would bury what Anki serves. Phase 3 groups those as it
        re-mints them."""
        from app.srs.migrations import migrate_v49_to_v50

        conn = self._v49()
        migrate_v49_to_v50(conn)
        assert self._groups(conn) == {
            "banka": None,
            "line 0": "sent:wolff-1:4",
            "line 1": "sent:wolff-1:4",
            "line 2": None,
        }
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 50

    def test_skips_a_row_whose_card_data_is_not_a_card(self):
        from app.srs.migrations import migrate_v49_to_v50

        conn = self._v49()
        conn.execute("UPDATE collocations SET card_data = 'not json' WHERE text = 'line 0'")
        migrate_v49_to_v50(conn)
        assert self._groups(conn)["line 0"] is None

    def test_is_idempotent(self):
        from app.srs.migrations import migrate_v49_to_v50

        conn = self._v49()
        migrate_v49_to_v50(conn)
        conn.execute("PRAGMA user_version = 49")
        migrate_v49_to_v50(conn)
        assert self._groups(conn)["line 1"] == "sent:wolff-1:4"
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 50


class TestMigrateV50ToV51AddsAnkiOrd:
    """v50 → v51: ``collocation_directions.anki_ord``, the Anki card's ord (tunatale-h0q3.60)."""

    def _v50(self):
        conn = _make_v1_conn()
        _insert(conn, "banka")
        migrate(conn)
        conn.execute("ALTER TABLE collocation_directions DROP COLUMN anki_ord")
        conn.execute("PRAGMA user_version = 50")
        conn.commit()
        return conn

    def test_adds_the_column_and_leaves_it_null(self):
        """Only the collection knows a card's ord; the next pull fills it in."""
        from app.srs.migrations import migrate_v50_to_v51

        conn = self._v50()
        migrate_v50_to_v51(conn)
        ords = [r[0] for r in conn.execute("SELECT anki_ord FROM collocation_directions")]
        assert ords and set(ords) == {None}
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 51

    def test_is_idempotent(self):
        from app.srs.migrations import migrate_v50_to_v51

        conn = self._v50()
        migrate_v50_to_v51(conn)
        conn.execute("PRAGMA user_version = 50")
        migrate_v50_to_v51(conn)
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 51


class TestMigrateV56ToV57:
    """v56→v57 drops the retired Mark-as-Listened tables (tunatale-5i1p.16).

    ``pending_listen_grades`` held the popup's staged grades and ``lesson_reviews``
    its "Check your work" completions. Owner, 2026-12-06: delete them; every live
    DB held 0 staged rows.
    """

    RETIRED = {"pending_listen_grades", "lesson_reviews"}

    def _at_v56(self):
        from app.srs.migrations import _MIGRATIONS

        conn = _make_v1_conn()
        _insert(conn, "banka")
        while (version := conn.execute("PRAGMA user_version").fetchone()[0]) < 56:
            _MIGRATIONS[version](conn)
        conn.commit()
        return conn

    def _tables(self, conn) -> set[str]:
        return {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}

    def test_v56_has_the_retired_tables(self):
        """Control: the drop below is measured against a DB that has both tables."""
        conn = self._at_v56()
        assert self._tables(conn) >= self.RETIRED

    def test_drops_both_tables_and_keeps_the_rest(self):
        from app.srs.migrations import migrate_v56_to_v57

        conn = self._at_v56()
        conn.execute("INSERT INTO lesson_reviews (lesson_id, reviewed_at) VALUES ('l1', '2026-11-01T00:00:00+00:00')")
        before = self._tables(conn)
        migrate_v56_to_v57(conn)
        assert self._tables(conn) == before - self.RETIRED
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 57
        assert conn.execute("SELECT COUNT(*) FROM collocations").fetchone()[0] == 1

    def test_idempotent(self):
        from app.srs.migrations import migrate_v56_to_v57

        conn = self._at_v56()
        migrate_v56_to_v57(conn)
        migrate_v56_to_v57(conn)
        assert not self.RETIRED & self._tables(conn)

    def test_fresh_database_has_neither(self):
        from app.srs.database import SRSDatabase

        db = SRSDatabase(":memory:")
        try:
            assert not self.RETIRED & self._tables(db._conn)
            assert db._conn.execute("PRAGMA user_version").fetchone()[0] == CURRENT_VERSION
        finally:
            db.close()


class TestMigrateV57ToV58:
    """v57→v58 adds ``production_requests`` (tunatale-dvdm.4)."""

    def _at_v57(self):
        from app.srs.migrations import _MIGRATIONS

        conn = _make_v1_conn()
        _insert(conn, "banka")
        while (version := conn.execute("PRAGMA user_version").fetchone()[0]) < 57:
            _MIGRATIONS[version](conn)
        conn.commit()
        return conn

    def _tables(self, conn) -> set[str]:
        return {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}

    def test_adds_the_table_and_keeps_the_rows(self):
        from app.srs.migrations import migrate_v57_to_v58

        conn = self._at_v57()
        assert "production_requests" not in self._tables(conn)
        migrate_v57_to_v58(conn)
        assert "production_requests" in self._tables(conn)
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 58
        assert conn.execute("SELECT COUNT(*) FROM collocations").fetchone()[0] == 1

    def test_idempotent(self):
        from app.srs.migrations import migrate_v57_to_v58

        conn = self._at_v57()
        conn.execute("PRAGMA foreign_keys = OFF")
        migrate_v57_to_v58(conn)
        conn.execute(
            "INSERT INTO production_requests (collocation_id, requested_at) VALUES (1, '2026-12-14T00:00:00+00:00')"
        )
        migrate_v57_to_v58(conn)
        assert conn.execute("SELECT COUNT(*) FROM production_requests").fetchone()[0] == 1


class TestMigrateV58ToV59:
    """v58→v59 adds ``same_meaning_pairs``: the pairs the picture editor records (tunatale-fau0.5)."""

    def _at_v58(self):
        from app.srs.migrations import _MIGRATIONS

        conn = _make_v1_conn()
        _insert(conn, "banka")
        while (version := conn.execute("PRAGMA user_version").fetchone()[0]) < 58:
            _MIGRATIONS[version](conn)
        conn.commit()
        return conn

    def _tables(self, conn) -> set[str]:
        return {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}

    def test_adds_the_table_and_keeps_the_rows(self):
        from app.srs.migrations import migrate_v58_to_v59

        conn = self._at_v58()
        assert "same_meaning_pairs" not in self._tables(conn)
        migrate_v58_to_v59(conn)
        assert "same_meaning_pairs" in self._tables(conn)
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 59
        assert conn.execute("SELECT COUNT(*) FROM collocations").fetchone()[0] == 1

    def test_idempotent(self):
        from app.srs.migrations import migrate_v58_to_v59

        conn = self._at_v58()
        migrate_v58_to_v59(conn)
        conn.execute(
            "INSERT INTO same_meaning_pairs (language_code, kept, other, recorded_at) "
            "VALUES ('no', 'bil', 'vogn', '2026-12-15T00:00:00+00:00')"
        )
        migrate_v58_to_v59(conn)
        assert conn.execute("SELECT COUNT(*) FROM same_meaning_pairs").fetchone()[0] == 1


class TestMigrateV59ToV60:
    """v59→v60 adds ``dialogue_familiarity``: how well the learner knows each dialogue (tunatale-h0q3.119)."""

    def _at_v59(self):
        from app.srs.migrations import _MIGRATIONS

        conn = _make_v1_conn()
        _insert(conn, "banka")
        while (version := conn.execute("PRAGMA user_version").fetchone()[0]) < 59:
            _MIGRATIONS[version](conn)
        conn.commit()
        return conn

    def _tables(self, conn) -> set[str]:
        return {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}

    def test_adds_the_table_and_keeps_the_rows(self):
        from app.srs.migrations import migrate_v59_to_v60

        conn = self._at_v59()
        assert "dialogue_familiarity" not in self._tables(conn)
        migrate_v59_to_v60(conn)
        assert "dialogue_familiarity" in self._tables(conn)
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 60
        assert conn.execute("SELECT COUNT(*) FROM collocations").fetchone()[0] == 1

    def test_idempotent(self):
        from app.srs.migrations import migrate_v59_to_v60

        conn = self._at_v59()
        migrate_v59_to_v60(conn)
        conn.execute(
            "INSERT INTO dialogue_familiarity (curriculum_id, day, familiarity, updated_at) "
            "VALUES ('c', 1, 'well', '2026-12-21T00:00:00+00:00')"
        )
        migrate_v59_to_v60(conn)
        assert conn.execute("SELECT COUNT(*) FROM dialogue_familiarity").fetchone()[0] == 1
