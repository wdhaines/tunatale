"""Lesson-listens mixin for SRSDatabase.

TT-only state: per-lesson 'listened' tracking. Not involved in sync,
FSRS, or queue assembly.
"""

from datetime import UTC, datetime

from app.srs.anki_mirror.rollover import anki_today


class DbListensMixin:
    """lesson_listens accessors. Mixed into SRSDatabase; relies on SRSDatabaseBase infra."""

    def record_listen(self, lesson_id: str, source: str = "listen", *, at: datetime | None = None) -> None:
        """Append one row to lesson_listens, stamped *at* (default: now, UTC)."""
        listened_at = (at or datetime.now(UTC)).isoformat()
        with self._get_conn() as conn:
            conn.execute(
                "INSERT INTO lesson_listens (lesson_id, listened_at, source) VALUES (?, ?, ?)",
                (lesson_id, listened_at, source),
            )
            self._commit(conn)

    def record_study(self, lesson_id: str, *, at: datetime | None = None) -> bool:
        """Record a study of *lesson_id* unless it already has one on that learner day.

        A study counts once per lesson per day, however many Saves (tunatale-u3th,
        owner 2026-12-10). The day is the learner day, turning at the 04:00 local
        rollover, the same day the affix gate reads listens by. Returns whether a
        row was added.
        """
        at = at or datetime.now(UTC)
        if self.studied_today(lesson_id, at=at):
            return False
        self.record_listen(lesson_id, at=at)
        return True

    def studied_today(self, lesson_id: str, *, at: datetime | None = None) -> bool:
        """Whether *lesson_id* already has a study on the learner day of *at* (default: now).

        The day ``record_study`` counts by, so a Save that day records nothing
        more; the Grade page says so (tunatale-zkgh).
        """
        day = anki_today(at or datetime.now(UTC))
        with self._get_conn() as conn:
            stamps = conn.execute("SELECT listened_at FROM lesson_listens WHERE lesson_id = ?", (lesson_id,)).fetchall()
        return any(anki_today(datetime.fromisoformat(r[0])) == day for r in stamps)

    def has_listen(self, lesson_id: str) -> bool:
        """Return True if at least one listen exists for the given lesson."""
        with self._get_conn() as conn:
            row = conn.execute(
                "SELECT 1 FROM lesson_listens WHERE lesson_id = ? LIMIT 1",
                (lesson_id,),
            ).fetchone()
        return row is not None

    def count_listens(self, lesson_id: str) -> int:
        """Return the number of listens recorded for the given lesson."""
        with self._get_conn() as conn:
            row = conn.execute(
                "SELECT COUNT(*) FROM lesson_listens WHERE lesson_id = ?",
                (lesson_id,),
            ).fetchone()
        return row[0]

    def last_listen_at(self, lesson_id: str) -> str | None:
        """The newest listen's ISO stamp for *lesson_id*, or None if it has none."""
        with self._get_conn() as conn:
            row = conn.execute(
                "SELECT MAX(listened_at) FROM lesson_listens WHERE lesson_id = ?",
                (lesson_id,),
            ).fetchone()
        return row[0]

    def get_listened_lessons(self) -> list[dict]:
        """Return one dict per distinct lesson_id, sorted by last_listened_at DESC.

        Each dict: {"lesson_id": str, "listen_count": int, "last_listened_at": str}.
        """
        with self._get_conn() as conn:
            rows = conn.execute(
                """
                SELECT lesson_id,
                       COUNT(*) AS listen_count,
                       MAX(listened_at) AS last_listened_at
                FROM lesson_listens
                GROUP BY lesson_id
                ORDER BY last_listened_at DESC, lesson_id
                """
            ).fetchall()
        return [
            {"lesson_id": r["lesson_id"], "listen_count": r["listen_count"], "last_listened_at": r["last_listened_at"]}
            for r in rows
        ]

    def get_listens(self) -> list[tuple[str, str]]:
        """Every listen as ``(lesson_id, listened_at)``, oldest first."""
        with self._get_conn() as conn:
            rows = conn.execute("SELECT lesson_id, listened_at FROM lesson_listens ORDER BY listened_at, id").fetchall()
        return [(r["lesson_id"], r["listened_at"]) for r in rows]

    # ── How well the learner knows each dialogue (tunatale-h0q3.119) ──────

    def dialogue_familiarity(self, curriculum_id: str) -> dict[int, str]:
        """``{day: answer}`` for the days of *curriculum_id* the learner has answered for."""
        with self._get_conn() as conn:
            rows = conn.execute(
                "SELECT day, familiarity FROM dialogue_familiarity WHERE curriculum_id = ?", (curriculum_id,)
            ).fetchall()
        return {r["day"]: r["familiarity"] for r in rows}

    def set_dialogue_familiarity(self, curriculum_id: str, day: int, familiarity: str) -> None:
        """Store the learner's answer for one day, over any earlier one."""
        with self._get_conn() as conn:
            conn.execute(
                "INSERT INTO dialogue_familiarity (curriculum_id, day, familiarity, updated_at) VALUES (?, ?, ?, ?)"
                " ON CONFLICT (curriculum_id, day) DO UPDATE"
                " SET familiarity = excluded.familiarity, updated_at = excluded.updated_at",
                (curriculum_id, day, familiarity, datetime.now(UTC).isoformat()),
            )
            self._commit(conn)

    def clear_dialogue_familiarity(self, curriculum_id: str, day: int | None = None) -> None:
        """Drop one day's answer, or with no *day* the whole course's."""
        with self._get_conn() as conn:
            conn.execute(
                "DELETE FROM dialogue_familiarity WHERE curriculum_id = ? AND (? IS NULL OR day = ?)",
                (curriculum_id, day, day),
            )
            self._commit(conn)
