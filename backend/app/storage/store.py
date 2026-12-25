"""SQLite repository for curricula, lessons, and audio file mappings.

Supports ":memory:" for in-memory test databases.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Sequence
from contextlib import contextmanager
from pathlib import Path

from app.audio.model_pin import LEGACY_GEMINI_MODEL, stored_lesson_uses_gemini
from app.audio.paths import resolve_audio_path
from app.common.connection_scope import lent_connection
from app.models.curriculum import Curriculum
from app.models.lesson import Lesson

_CREATE_CURRICULA = """
CREATE TABLE IF NOT EXISTS curricula (
    id TEXT PRIMARY KEY,
    data_json TEXT NOT NULL,
    created_at TEXT DEFAULT (datetime('now'))
)
"""

_CREATE_LESSONS = """
CREATE TABLE IF NOT EXISTS lessons (
    id TEXT PRIMARY KEY,
    curriculum_id TEXT NOT NULL,
    day INTEGER NOT NULL,
    data_json TEXT NOT NULL,
    created_at TEXT DEFAULT (datetime('now'))
)
"""

_CREATE_AUDIO_FILES = """
CREATE TABLE IF NOT EXISTS audio_files (
    id TEXT PRIMARY KEY,
    lesson_id TEXT NOT NULL,
    file_path TEXT,
    section_index INTEGER,
    section_type TEXT,
    created_at TEXT DEFAULT (datetime('now'))
)
"""

_CREATE_REVIEW_SESSIONS = """
CREATE TABLE IF NOT EXISTS review_sessions (
    id TEXT PRIMARY KEY,
    language_code TEXT NOT NULL,
    session_date TEXT NOT NULL,
    title TEXT NOT NULL,
    data_json TEXT NOT NULL,
    review_requested_json TEXT,
    review_used_json TEXT,
    created_at TEXT DEFAULT (datetime('now'))
)
"""

# Columns added after initial schema — applied via migration in _init_schema
_AUDIO_FILES_MIGRATION_COLUMNS = [
    ("section_index", "INTEGER"),
    ("section_type", "TEXT"),
    ("cues_json", "TEXT"),
]


class ContentStore:
    """SQLite-backed store for curricula, lessons, and audio files.

    Use `:memory:` as db_path for in-memory test databases.
    """

    def __init__(self, db_path: str = ":memory:") -> None:
        self._in_memory = db_path == ":memory:"
        if self._in_memory:
            self._conn = sqlite3.connect(":memory:", check_same_thread=False)
            self._conn.row_factory = sqlite3.Row
            self._init_schema(self._conn)
        else:
            if str(db_path).startswith("sqlite:"):
                # Path() would treat the URL as a relative directory and create
                # `sqlite:/.../x.db` beside the CWD: a silent throwaway store
                # (tunatale-zjjo, twice). Refuse rather than strip, so the
                # caller's bug surfaces.
                raise ValueError(
                    f"ContentStore wants a filesystem path, got a URL {db_path!r}; "
                    "convert it with app.languages.resolve_db_path"
                )
            path = Path(db_path)
            path.parent.mkdir(parents=True, exist_ok=True)
            self._path = str(path)
            self._conn = None
            with self._file_conn() as conn:
                self._init_schema(conn)

    def _init_schema(self, conn: sqlite3.Connection) -> None:
        conn.execute(_CREATE_CURRICULA)
        conn.execute(_CREATE_LESSONS)
        conn.execute(_CREATE_AUDIO_FILES)
        conn.execute(_CREATE_REVIEW_SESSIONS)
        conn.execute("CREATE INDEX IF NOT EXISTS idx_lessons_curriculum_id ON lessons(curriculum_id)")
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_review_sessions_language"
            " ON review_sessions(language_code, session_date DESC)"
        )
        self._migrate_audio_files(conn)
        self._normalize_audio_paths(conn)
        self._pin_legacy_gemini_models(conn)
        conn.commit()

    def _migrate_audio_files(self, conn: sqlite3.Connection) -> None:
        """Bring an existing audio_files table up to the current schema (idempotent).

        Two steps, in this order. Missing columns are added first, so a database
        mid-way through the column history reaches the rebuild with the full set
        and the copy below cannot silently drop one.

        Then ``file_path`` loses its NOT NULL. A render produces only the section
        files, so the full-lesson row keeps its timeline (``cues_json``) and has
        no file — and SQLite cannot drop a constraint in place, so the table is
        rebuilt. Every current column is carried into the replacement and every
        row copied verbatim; the second open finds notnull=0 and does nothing.
        """
        existing = {row[1] for row in conn.execute("PRAGMA table_info(audio_files)").fetchall()}
        for col_name, col_type in _AUDIO_FILES_MIGRATION_COLUMNS:
            if col_name not in existing:
                conn.execute(f"ALTER TABLE audio_files ADD COLUMN {col_name} {col_type}")
        self._relax_audio_files_file_path(conn)

    def _relax_audio_files_file_path(self, conn: sqlite3.Connection) -> None:
        """Rebuild audio_files so file_path may be NULL, keeping every row.

        Atomic by SAVEPOINT, and it has to be an EXPLICIT one. The caller's
        transaction does not cover this: Python's ``sqlite3`` opens its implicit
        transaction only before INSERT/UPDATE/DELETE/REPLACE, so the ALTER TABLE
        and the CREATE TABLE here would each commit themselves in autocommit.
        A process killed between them leaves no ``audio_files`` table, and the
        next open's ``CREATE TABLE IF NOT EXISTS`` then makes an EMPTY one —
        every lesson in the database silently loses its audio rows, with no
        error raised anywhere. This runs against the user's live database and
        the production one, so the rebuild takes its own transaction and rolls
        back to the intact original on any failure.

        The replacement is declared from the live table's own
        ``PRAGMA table_info`` rather than from a restatement of the schema here,
        which is what makes the rebuild safe against a database at any point in
        the column history. Everything the rest of the store depends on survives
        it: the ``id`` primary key (``INSERT OR REPLACE`` on a table without one
        would append a duplicate row instead of replacing), each column's
        NOT NULL, and its DEFAULT.
        """
        info = conn.execute("PRAGMA table_info(audio_files)").fetchall()
        # (name, type, notnull, dflt_value, pk)
        columns = [(row[1], row[2], row[3], row[4], row[5]) for row in info]
        if not any(name == "file_path" and notnull for name, _type, notnull, _dflt, _pk in columns):
            return
        defs = []
        for name, col_type, notnull, dflt, pk in columns:
            piece = f"{name} {col_type}"
            if pk:
                # table_info reports the key as a flag, not as an inline clause.
                piece += " PRIMARY KEY"
            # The one thing this rebuild changes: file_path keeps its column,
            # its type and its rows, and loses only the NOT NULL.
            if notnull and name != "file_path":
                piece += " NOT NULL"
            if dflt is not None:
                # table_info reports the default as a bare expression
                # (``datetime('now')``), which is only valid re-declared in
                # parentheses — hence the wrap rather than the verbatim text.
                piece += f" DEFAULT ({dflt})"
            defs.append(piece)
        names = [name for name, *_rest in columns]
        column_list = ", ".join(names)
        # A SAVEPOINT rather than BEGIN: this runs inside _init_schema, which
        # may already be inside the caller's transaction, and a nested BEGIN
        # would commit the caller's work out from under it.
        conn.execute("SAVEPOINT audio_files_relax")
        try:
            conn.execute("ALTER TABLE audio_files RENAME TO audio_files_pre_relax")
            conn.execute(f"CREATE TABLE audio_files ({', '.join(defs)})")
            conn.execute(f"INSERT INTO audio_files ({column_list}) SELECT {column_list} FROM audio_files_pre_relax")
            conn.execute("DROP TABLE audio_files_pre_relax")
        except BaseException:
            # ROLLBACK TO undoes the rename and the create together, which is
            # what leaves the ORIGINAL table — name, schema and rows — in place.
            conn.execute("ROLLBACK TO audio_files_relax")
            conn.execute("RELEASE audio_files_relax")
            raise
        conn.execute("RELEASE audio_files_relax")

    def _normalize_audio_paths(self, conn: sqlite3.Connection) -> None:
        """Reduce any ``audio_files.file_path`` carrying a directory to its basename.

        Self-healing on open rather than a one-shot migration, and the
        difference is the whole point: the failure this guards is a database
        that has MOVED MACHINE, and the production box restores from a backup
        taken before the write side was fixed (tunatale-kbb.15). A one-shot that
        had already run on the author's laptop would never run there.

        Idempotent, and the common case is a read: the SELECT matches nothing
        once the data is clean, so no write is issued. ``LIKE '%/%'`` is the
        whole test — both broken shapes carry a separator
        (``/Users/…/x.opus`` and ``output/audio/x.opus``) and the correct one
        cannot. A NULL is not matched by ``LIKE`` at all, so a full-lesson row
        with no file is skipped here exactly as it should be.
        """
        rows = conn.execute("SELECT id, file_path FROM audio_files WHERE file_path LIKE '%/%'").fetchall()
        for row in rows:
            conn.execute(
                "UPDATE audio_files SET file_path = ? WHERE id = ?",
                (Path(row["file_path"]).name, row["id"]),
            )

    def _pin_legacy_gemini_models(self, conn: sqlite3.Connection) -> None:
        """Pin every lesson stored before ``Lesson.gemini_model`` existed (tunatale-tegj.4).

        Those lessons were all rendered on :data:`LEGACY_GEMINI_MODEL`, and the
        owner's rule is one model per lesson, so a lesson with a Gemini voice is
        pinned to it; one without gets an explicit null. Self-healing on open,
        like ``_normalize_audio_paths`` and for its reason: a database restored
        from a backup taken before this change is pinned when it opens, wherever
        that is. A row that already carries the key, null included, is a lesson
        made after the pin existed and is never touched, so the common case is
        a SELECT that matches nothing.

        Only the one key is written: the body is never re-serialised through
        ``Lesson``, which would drop anything it does not know.
        """
        rows = conn.execute(
            "SELECT id, data_json FROM lessons WHERE json_type(data_json, '$.gemini_model') IS NULL"
        ).fetchall()
        for row in rows:
            data = json.loads(row["data_json"])
            data["gemini_model"] = LEGACY_GEMINI_MODEL if stored_lesson_uses_gemini(data) else None
            conn.execute(
                "UPDATE lessons SET data_json = ? WHERE id = ?",
                (json.dumps(data, ensure_ascii=False), row["id"]),
            )

    def _connect(self) -> sqlite3.Connection:
        """A new connection to the database file, set up as every call expects it."""
        conn = sqlite3.connect(self._path, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout=5000")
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
    def _get_conn(self):
        if self._in_memory:
            yield self._conn
        else:
            with lent_connection(self, self._connect) as conn:
                yield conn

    def close(self) -> None:
        if self._in_memory and self._conn is not None:
            self._conn.close()
            self._conn = None

    def __enter__(self) -> ContentStore:
        return self

    def __exit__(self, *_) -> None:
        self.close()

    # ── Curricula ─────────────────────────────────────────────────────────

    def save_curriculum(self, curriculum_id: str, curriculum: Curriculum) -> None:
        with self._get_conn() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO curricula (id, data_json) VALUES (?, ?)",
                (curriculum_id, curriculum.to_json()),
            )
            if self._in_memory:
                conn.commit()

    def get_curriculum(self, curriculum_id: str) -> Curriculum | None:
        with self._get_conn() as conn:
            row = conn.execute("SELECT data_json FROM curricula WHERE id = ?", (curriculum_id,)).fetchone()
        if row is None:
            return None
        return Curriculum.from_json(row["data_json"])

    def list_curricula(self) -> list[dict]:
        """Curricula newest-first. The rowid tie-break is load-bearing.

        ``created_at`` defaults to ``datetime('now')``, which has SECOND
        granularity, so two curricula saved in the same second carry identical
        timestamps and ``ORDER BY created_at DESC`` alone has nothing to order
        them by — SQLite then returns insertion order, i.e. OLDEST first, the
        exact reverse of what every caller reads this for.
        ``course_level.py::learner_level`` takes the first, and pitched
        a review session at the older plan's level because of it. Found 2026-09-12
        when a prompt-token trim removed the padding that made its regression
        test vacuous. ``rowid`` ascends with insertion, so DESC breaks the tie
        toward the most recently saved row.
        """
        with self._get_conn() as conn:
            rows = conn.execute(
                "SELECT id, data_json, created_at FROM curricula ORDER BY created_at DESC, rowid DESC"
            ).fetchall()
        result = []
        for row in rows:
            c = Curriculum.from_json(row["data_json"])
            result.append({"id": row["id"], "topic": c.topic, "created_at": row["created_at"]})
        return result

    def delete_curriculum(self, curriculum_id: str) -> list[Path] | None:
        """Delete a curriculum and everything under it; return the orphaned audio paths.

        ``None`` means no such curriculum (the caller's 404), a list means
        deleted — possibly empty, for a plan that was never rendered.

        Returns the paths for the same reason :meth:`delete_lessons_for_day`
        does: the storage layer owns rows, the caller owns the filesystem. This
        used to return ``bool``, so the endpoint had nothing to unlink and every
        deleted curriculum left its whole render set on disk — the same leak
        found at day granularity, one level up.
        """
        with self._get_conn() as conn:
            paths = [
                resolve_audio_path(row["file_path"])
                for row in conn.execute(
                    "SELECT file_path FROM audio_files"
                    " WHERE lesson_id IN (SELECT id FROM lessons WHERE curriculum_id = ?)",
                    (curriculum_id,),
                )
                if row["file_path"] is not None
            ]
            conn.execute(
                "DELETE FROM audio_files WHERE lesson_id IN (SELECT id FROM lessons WHERE curriculum_id = ?)",
                (curriculum_id,),
            )
            conn.execute("DELETE FROM lessons WHERE curriculum_id = ?", (curriculum_id,))
            deleted = conn.execute("DELETE FROM curricula WHERE id = ?", (curriculum_id,)).rowcount > 0
            conn.commit()
        return paths if deleted else None

    # ── Lessons ───────────────────────────────────────────────────────────

    def save_lesson(self, lesson_id: str, curriculum_id: str, day: int, lesson: Lesson) -> None:
        with self._get_conn() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO lessons (id, curriculum_id, day, data_json) VALUES (?, ?, ?, ?)",
                (lesson_id, curriculum_id, day, lesson.to_json()),
            )
            if self._in_memory:
                conn.commit()

    def update_lesson_data(self, lesson_id: str, lesson: Lesson) -> bool:
        """Rewrite an existing lesson's blob in place; ``False`` if it is absent.

        Distinct from :meth:`save_lesson` on purpose. That one is
        ``INSERT OR REPLACE``, so it assigns a NEW rowid and resets
        ``created_at`` to now — correct for "here is a newer lesson for this
        day", wrong for "fix the blob of this row". :meth:`get_lesson_days`
        picks a day's lesson by ``MAX(rowid)``, so a blanket re-save can change
        which lesson the UI shows on a day that has more than one version.
        """
        with self._get_conn() as conn:
            cursor = conn.execute(
                "UPDATE lessons SET data_json = ? WHERE id = ?",
                (lesson.to_json(), lesson_id),
            )
            if self._in_memory:
                conn.commit()
            return cursor.rowcount > 0

    def get_lesson(self, lesson_id: str) -> Lesson | None:
        with self._get_conn() as conn:
            row = conn.execute("SELECT data_json FROM lessons WHERE id = ?", (lesson_id,)).fetchone()
        if row is None:
            return None
        return Lesson.from_json(row["data_json"])

    def get_lesson_row(self, lesson_id: str) -> dict | None:
        """Return the raw lesson row as a dict (id, curriculum_id, day, data_json), or None."""
        with self._get_conn() as conn:
            row = conn.execute(
                "SELECT id, curriculum_id, day, data_json FROM lessons WHERE id = ?",
                (lesson_id,),
            ).fetchone()
        if row is None:
            return None
        return dict(row)

    def days_of_lessons(self, lesson_ids: list[str]) -> list[tuple[str, int]]:
        """Each ``(curriculum_id, day)`` *lesson_ids* are versions of, once, in their order; an id no lesson has is left out."""
        with self._get_conn() as conn:
            rows = conn.execute("SELECT id, curriculum_id, day FROM lessons").fetchall()
        day_of = {r["id"]: (r["curriculum_id"], r["day"]) for r in rows}
        return list(dict.fromkeys(day_of[lesson_id] for lesson_id in lesson_ids if lesson_id in day_of))

    def get_latest_lesson_by_day(self, curriculum_id: str, day: int) -> tuple[str, Lesson] | None:
        """Return the most recent (lesson_id, Lesson) for a given curriculum day, or None."""
        with self._get_conn() as conn:
            row = conn.execute(
                "SELECT id, data_json FROM lessons"
                " WHERE curriculum_id = ? AND day = ?"
                " ORDER BY created_at DESC, rowid DESC LIMIT 1",
                (curriculum_id, day),
            ).fetchone()
        if row is None:
            return None
        return row["id"], Lesson.from_json(row["data_json"])

    def get_latest_lessons_by_day(self, curriculum_id: str) -> dict[int, tuple[str, bool]]:
        """``{day: (lesson_id, has_audio)}`` for each day's latest lesson, in one query.

        "Latest" is ordered exactly as :meth:`get_latest_lesson_by_day` orders it
        (``created_at``, then ``rowid``), not by ``rowid`` alone as
        :meth:`get_lesson_days` does. The pipeline poll reads this once per tick
        instead of a lesson blob and every cue blob per day (tunatale-xnv9.5).
        """
        with self._get_conn() as conn:
            rows = conn.execute(
                "SELECT day, id,"
                " EXISTS (SELECT 1 FROM audio_files a WHERE a.lesson_id = latest.id) AS has_audio"
                " FROM ("
                "   SELECT id, day, ROW_NUMBER() OVER ("
                "     PARTITION BY day ORDER BY created_at DESC, rowid DESC"
                "   ) AS rn"
                "   FROM lessons WHERE curriculum_id = ?"
                " ) latest WHERE rn = 1",
                (curriculum_id,),
            ).fetchall()
        return {row["day"]: (row["id"], bool(row["has_audio"])) for row in rows}

    def lesson_ids_with_audio(self, lesson_ids: list[str]) -> set[str]:
        """The subset of *lesson_ids* that has at least one audio row, in one query."""
        if not lesson_ids:
            return set()
        placeholders = ",".join("?" * len(lesson_ids))
        with self._get_conn() as conn:
            rows = conn.execute(
                f"SELECT DISTINCT lesson_id FROM audio_files WHERE lesson_id IN ({placeholders})",
                lesson_ids,
            ).fetchall()
        return {row["lesson_id"] for row in rows}

    def get_lesson_days(self, curriculum_id: str) -> list[dict]:
        """Return [{day, lesson_id}, ...] for each day with a lesson (latest per day)."""
        with self._get_conn() as conn:
            rows = conn.execute(
                "SELECT l.day, l.id AS lesson_id"
                " FROM lessons l"
                " INNER JOIN ("
                "   SELECT day, MAX(rowid) AS max_rowid"
                "   FROM lessons WHERE curriculum_id = ?"
                "   GROUP BY day"
                " ) latest ON l.rowid = latest.max_rowid"
                " ORDER BY l.day ASC",
                (curriculum_id,),
            ).fetchall()
        return [{"day": row["day"], "lesson_id": row["lesson_id"]} for row in rows]

    def current_titles_by_card_set(self, card_sets: set[str]) -> dict[str, str]:
        """``{card set: title}`` of the newest lesson whose card list has that ``set``; a set no lesson has is left out."""
        if not card_sets:
            return {}
        placeholders = ",".join("?" * len(card_sets))
        with self._get_conn() as conn:
            rows = conn.execute(
                "SELECT json_extract(data_json, '$.generation_metadata.story.cards.set') AS card_set,"
                " json_extract(data_json, '$.title') AS title"
                f" FROM lessons WHERE card_set IN ({placeholders}) ORDER BY created_at, rowid",
                sorted(card_sets),
            ).fetchall()
        return {r["card_set"]: r["title"] for r in rows}

    def lesson_ids_newest_first(self) -> list[str]:
        """Every lesson's id, newest first, without reading the lessons themselves."""
        with self._get_conn() as conn:
            rows = conn.execute("SELECT id FROM lessons ORDER BY created_at DESC, rowid DESC").fetchall()
        return [r["id"] for r in rows]

    def list_lessons(self) -> list[tuple[str, str, int, Lesson]]:
        """Every lesson as ``(lesson_id, curriculum_id, day, Lesson)``, oldest first.

        Used by one-shot migrations that need to walk and rewrite all lessons.
        """
        with self._get_conn() as conn:
            rows = conn.execute("SELECT id, curriculum_id, day, data_json FROM lessons ORDER BY created_at").fetchall()
        return [(r["id"], r["curriculum_id"], r["day"], Lesson.from_json(r["data_json"])) for r in rows]

    def get_all_token_glosses(self) -> dict[str, str]:
        """Merge token_glosses from all stored lessons into a single dict.

        Later lessons (higher rowid) win on duplicate lemmas.
        """
        with self._get_conn() as conn:
            rows = conn.execute("SELECT data_json FROM lessons ORDER BY rowid ASC").fetchall()
        glosses: dict[str, str] = {}
        for row in rows:
            lesson = Lesson.from_json(row["data_json"])
            glosses.update(lesson.generation_metadata.get("token_glosses", {}))
        return glosses

    # ── Audio files ───────────────────────────────────────────────────────

    def save_audio_file(
        self,
        audio_id: str,
        lesson_id: str,
        file_path: str | None,
        *,
        section_index: int | None = None,
        section_type: str | None = None,
        cues_json: str | None = None,
    ) -> None:
        """Persist one audio row. A relative *file_path* is stored absolute.

        The DIRECTORY part is what does not survive leaving this machine, and it
        carries no information: the render tree is flat (``<uuid>.opus``) and
        ``app.audio.paths.resolve_audio_path`` already looks a row up by
        basename under ``settings.audio_dir``. Measured on the real Norwegian DB
        (tunatale-kbb.15): 100 of 104 rows named ``/Users/<author>/…`` and every
        one of them 404'd on the Linux box, while the 4 relative ones resolved
        against the container's CWD and also missed.

        ⚠️ This REVERSES tunatale-c7tx, which normalised toward ABSOLUTE. That was
        to remove an ambiguity for ffmpeg's concat demuxer — it resolves a
        relative list entry against the LIST FILE's directory rather than the
        CWD, which silently truncated four lessons. The concat now reads through
        ``resolve_audio_path`` (9e9bc09), so the absolute form buys nothing there
        and costs portability everywhere else.

        Normalised here rather than at the call sites because the storage layer
        is the one choke point every writer already passes through. Taking the
        basename also sidesteps ``resolve()``, which would rewrite a symlinked
        root (``/tmp`` -> ``/private/tmp`` on macOS) that was correct as recorded.

        ``file_path`` may be None, and None is stored as NULL rather than
        coerced: a full-lesson row that keeps its timeline but has no encoded
        file is exactly that, and the directory guard below has nothing to say
        about a value that is not a path.
        """
        stored = None if file_path is None else Path(file_path).name
        with self._get_conn() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO audio_files (id, lesson_id, file_path, section_index, section_type, cues_json)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                (audio_id, lesson_id, stored, section_index, section_type, cues_json),
            )
            if self._in_memory:
                conn.commit()

    def get_audio_file_row(self, audio_id: str) -> dict | None:
        """Return all fields for an audio_files row, or None if not found."""
        with self._get_conn() as conn:
            row = conn.execute(
                "SELECT id, lesson_id, file_path, section_index, section_type, cues_json FROM audio_files WHERE id = ?",
                (audio_id,),
            ).fetchone()
        if row is None:
            return None
        return dict(row)

    def list_audio_files_for_lesson(self, lesson_id: str) -> list[dict]:
        """Return all audio file rows for a lesson.

        Ordering: full-lesson row first (section_index IS NULL), then sections
        in ascending section_index order.
        """
        with self._get_conn() as conn:
            rows = conn.execute(
                "SELECT id, lesson_id, file_path, section_index, section_type, cues_json FROM audio_files"
                " WHERE lesson_id = ?"
                " ORDER BY section_index IS NOT NULL, section_index ASC",
                (lesson_id,),
            ).fetchall()
        return [dict(r) for r in rows]

    def delete_audio_files_for_lesson(self, lesson_id: str) -> list[Path]:
        """Drop a lesson's audio rows, KEEPING the lesson; return the paths.

        Re-render replaces by id, so the previous render's rows must go while
        the lesson row itself stays. Rows here, files by the caller — the same
        split :meth:`delete_review_session_audio` uses.

        A row with a NULL ``file_path`` is deleted but contributes no path: it
        is a full-lesson row that keeps its timeline and has no file, and there
        is nothing on the filesystem for the caller to unlink.
        """
        with self._get_conn() as conn:
            paths = [
                resolve_audio_path(row["file_path"])
                for row in conn.execute("SELECT file_path FROM audio_files WHERE lesson_id = ?", (lesson_id,))
                if row["file_path"] is not None
            ]
            conn.execute("DELETE FROM audio_files WHERE lesson_id = ?", (lesson_id,))
            conn.commit()
        return paths

    def delete_lesson(self, lesson_id: str) -> list[Path]:
        """Delete ONE lesson version and its audio rows; return the orphaned paths.

        Distinct from :meth:`delete_lessons_for_day`, which removes every
        version for a day — right for "regenerate this day", useless for "drop
        the superseded copy". A day can hold several rows and
        :meth:`get_lesson_days` surfaces only ``MAX(rowid)``, so the older ones
        are invisible in the UI while still holding audio on disk; without this
        there is no way to remove one without taking the live lesson, and its
        review and listen history, along with it.

        Files are not unlinked here. The storage layer owns rows and the caller
        owns the filesystem — the same split ``render_service.render_lesson_audio``
        uses when it replaces a lesson's audio.
        """
        with self._get_conn() as conn:
            rows = conn.execute("SELECT file_path FROM audio_files WHERE lesson_id = ?", (lesson_id,)).fetchall()
            paths = [resolve_audio_path(row["file_path"]) for row in rows if row["file_path"] is not None]
            conn.execute("DELETE FROM audio_files WHERE lesson_id = ?", (lesson_id,))
            conn.execute("DELETE FROM lessons WHERE id = ?", (lesson_id,))
            conn.commit()
        return paths

    def delete_lessons_for_day(self, curriculum_id: str, day: int) -> list[Path]:
        """Delete every lesson row for a day; return the orphaned audio paths.

        There can be multiple lesson versions per day; every one is removed.

        Returns the paths for the same reason :meth:`delete_lesson` does — the
        storage layer owns rows, the caller owns the filesystem. It used to
        return ``None``, so the one caller had nothing to unlink and every
        deleted day left its renders on disk forever. Audited on a real store:
        33 unreferenced files, 19 MB, reachable by nothing.
        """
        with self._get_conn() as conn:
            rows = conn.execute(
                "SELECT id FROM lessons WHERE curriculum_id = ? AND day = ?",
                (curriculum_id, day),
            ).fetchall()
            lesson_ids = [row["id"] for row in rows]
            paths: list[Path] = []
            for lesson_id in lesson_ids:
                paths += [
                    resolve_audio_path(r["file_path"])
                    for r in conn.execute("SELECT file_path FROM audio_files WHERE lesson_id = ?", (lesson_id,))
                    if r["file_path"] is not None
                ]
                conn.execute("DELETE FROM audio_files WHERE lesson_id = ?", (lesson_id,))
            conn.execute("DELETE FROM lessons WHERE curriculum_id = ? AND day = ?", (curriculum_id, day))
            conn.commit()
        return paths

    # ── review sessions ──────────────────────────────────────────────────────
    #
    # A review session is NOT a curriculum day, and the absence of a `day` and a
    # `curriculum_id` column is the point rather than an oversight: it has no
    # theme, no position in a sequence, and its content is drawn from the whole
    # language deck rather than one plan (bd tunatale-9p9d, decided by the user
    # from four mocked placements).
    #
    # It gets its own table rather than nullable columns on `lessons` because
    # `lessons.curriculum_id` and `lessons.day` are both NOT NULL, SQLite has no
    # DROP NOT NULL, and widening them meant a twelve-step rebuild of the table
    # holding every real lesson. The cost accepted in exchange is this parallel
    # read path. `audio_files` needs nothing — it joins on an id, and a session
    # id is an id.

    def save_review_session(
        self,
        session_id: str,
        language_code: str,
        session_date: str,
        lesson: Lesson,
        *,
        review_requested: Sequence[str] | None = None,
        review_used: Sequence[str] | None = None,
    ) -> None:
        """Store one review session, dated rather than numbered.

        ⚠️ ``None`` and ``[]`` mean different things for the coverage pair and
        must not be collapsed. ``None`` is "never measured" and renders as no
        readout at all; ``[]`` is a measured zero. Storing the first as the
        second would put a permanent "reused 0 of 0" on anything generated
        before the meter existed — the same empty-versus-zero distinction the
        lesson readout already makes.

        ``title`` is denormalised out of the blob so :meth:`list_review_sessions`
        can render a dated list without deserialising a Lesson per row.
        """
        with self._get_conn() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO review_sessions"
                " (id, language_code, session_date, title, data_json, review_requested_json, review_used_json)"
                " VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    session_id,
                    language_code,
                    session_date,
                    lesson.title,
                    lesson.to_json(),
                    _dump_words(review_requested),
                    _dump_words(review_used),
                ),
            )
            if self._in_memory:
                conn.commit()

    def update_review_session_data(self, session_id: str, lesson: Lesson) -> bool:
        """Rewrite an existing session's blob and title in place; ``False`` if absent.

        The narrow counterpart to :meth:`update_lesson_data`, and it exists for
        a sharper reason than that one. :meth:`save_review_session` is
        ``INSERT OR REPLACE`` over the WHOLE row and takes the coverage pair as
        arguments, so re-saving a session to change its body writes NULL over
        ``review_requested_json`` / ``review_used_json``. Per that method's own
        docstring ``None`` is "never measured" and renders as no readout at all,
        so the loss is invisible — the meter simply stops appearing.

        A one-shot migration that rewrites bodies (``regen_key_phrases.py``)
        must therefore not use the save path. ``title`` is rewritten too because
        :meth:`list_review_sessions` reads the denormalised column rather than
        deserialising a Lesson per row.
        """
        with self._get_conn() as conn:
            cursor = conn.execute(
                "UPDATE review_sessions SET data_json = ?, title = ? WHERE id = ?",
                (lesson.to_json(), lesson.title, session_id),
            )
            if self._in_memory:
                conn.commit()
            return cursor.rowcount > 0

    def get_review_session(self, session_id: str) -> Lesson | None:
        with self._get_conn() as conn:
            row = conn.execute("SELECT data_json FROM review_sessions WHERE id = ?", (session_id,)).fetchone()
        if row is None:
            return None
        return Lesson.from_json(row["data_json"])

    def get_readable_content(self, content_id: str) -> Lesson | None:
        """A lesson OR a review session, whichever holds this id.

        ⚠️ THE SAME OBSTACLE APPEARED FIVE TIMES BEFORE THIS EXISTED. Rendering,
        the transcript, listen, the review queue and the listen preview each did
        exactly one lesson-specific thing — ``get_lesson(id)`` — and everything
        after it operated on a ``Lesson``, which is precisely how a review
        session is stored. Four of those were worked around one at a time; this
        is the general fix, and the reason the ``/api/srs/content/{id}/...``
        routes can serve both.

        Lessons are checked first, so a lesson wins an id collision. Ids are
        minted from titles and a clash is possible in principle; the order is a
        decision, not an accident.
        """
        return self.get_lesson(content_id) or self.get_review_session(content_id)

    def get_review_session_row(self, session_id: str) -> dict | None:
        """The session's metadata without its body, or ``None`` if absent."""
        with self._get_conn() as conn:
            row = conn.execute(
                "SELECT id, language_code, session_date, title, review_requested_json, review_used_json"
                " FROM review_sessions WHERE id = ?",
                (session_id,),
            ).fetchone()
        if row is None:
            return None
        return _session_row(row)

    def list_review_sessions(self, language_code: str) -> list[dict]:
        """Every session in one language, newest first.

        Scoped by language deliberately: a Norwegian session listed under
        Slovene has no visible symptom — it reads perfectly well and simply
        drills the wrong deck.

        ``rowid`` breaks ties so two sessions on one date come back in a stable
        order. A date is not a key; nothing stops a learner reviewing twice.
        """
        with self._get_conn() as conn:
            rows = conn.execute(
                "SELECT id, language_code, session_date, title, review_requested_json, review_used_json"
                " FROM review_sessions WHERE language_code = ?"
                " ORDER BY session_date DESC, rowid DESC",
                (language_code,),
            ).fetchall()
        return [_session_row(row) for row in rows]

    def delete_review_session_audio(self, session_id: str) -> list[Path]:
        """Drop one session's audio rows, KEEPING the session; return the paths.

        Regeneration rewrites a session in place, so the renders of the previous
        dialogue have to go while the id and date — the two things regeneration
        preserves, and what the session's URL and dated list are keyed on —
        stay. :meth:`delete_review_session` cannot serve that: it takes the row
        with it.

        Rows here, files by the caller, the same split :meth:`delete_lesson`
        uses.
        """
        with self._get_conn() as conn:
            paths = [
                resolve_audio_path(row["file_path"])
                for row in conn.execute("SELECT file_path FROM audio_files WHERE lesson_id = ?", (session_id,))
                if row["file_path"] is not None
            ]
            conn.execute("DELETE FROM audio_files WHERE lesson_id = ?", (session_id,))
            conn.commit()
        return paths

    def delete_review_session(self, session_id: str) -> list[Path]:
        """Drop one session and its audio rows; return the orphaned paths.

        Rows here, files by the caller — the same split :meth:`delete_lesson`
        uses, and for the same reason.
        """
        with self._get_conn() as conn:
            paths = [
                resolve_audio_path(row["file_path"])
                for row in conn.execute("SELECT file_path FROM audio_files WHERE lesson_id = ?", (session_id,))
                if row["file_path"] is not None
            ]
            conn.execute("DELETE FROM audio_files WHERE lesson_id = ?", (session_id,))
            conn.execute("DELETE FROM review_sessions WHERE id = ?", (session_id,))
            conn.commit()
        return paths


def _dump_words(words: Sequence[str] | None) -> str | None:
    """``None`` stays NULL; a list — empty included — becomes JSON."""
    return None if words is None else json.dumps(list(words))


def _load_words(raw: str | None) -> list[str] | None:
    return None if raw is None else json.loads(raw)


def _session_row(row: sqlite3.Row) -> dict:
    return {
        "id": row["id"],
        "language_code": row["language_code"],
        "session_date": row["session_date"],
        "title": row["title"],
        "review_requested": _load_words(row["review_requested_json"]),
        "review_used": _load_words(row["review_used_json"]),
    }
