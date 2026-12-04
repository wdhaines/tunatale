"""'Sounds wrong' reports on a card's word audio (tunatale-n4hj).

Each row is a take the learner judged wrong, what they heard wrong, the take
drawn to replace it and their verdict on it. TT-only: never synced. The rows
are the labelled set the sound check is measured on, so they carry the word and
outlive the card.
"""

from __future__ import annotations

import json
from dataclasses import dataclass


@dataclass(frozen=True)
class AudioReport:
    id: int
    collocation_id: int
    word: str
    reported_filename: str | None
    letters: list[int]
    what: list[str]
    heard: str
    candidate_filename: str | None
    candidate_source: str | None
    candidate_forvo_index: int | None
    verdict: str | None
    created_at: str
    decided_at: str | None


class DbAudioReportsMixin:
    """audio_reports accessors. Mixed into SRSDatabase."""

    def add_audio_report(
        self,
        collocation_id: int,
        *,
        word: str,
        reported_filename: str | None,
        letters: list[int],
        what: list[str],
        heard: str,
    ) -> int:
        with self._get_conn() as conn:
            cur = conn.execute(
                "INSERT INTO audio_reports (collocation_id, word, reported_filename, letters, what, heard) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (collocation_id, word, reported_filename, json.dumps(letters), json.dumps(what), heard),
            )
            self._commit(conn)
            return int(cur.lastrowid)

    def get_audio_report(self, report_id: int) -> AudioReport | None:
        with self._get_conn() as conn:
            row = conn.execute("SELECT * FROM audio_reports WHERE id = ?", (report_id,)).fetchone()
        if row is None:
            return None
        values = dict(row)
        values["letters"] = json.loads(values["letters"])
        values["what"] = json.loads(values["what"])
        return AudioReport(**values)

    def set_audio_report_candidate(
        self, report_id: int, *, filename: str, source: str, forvo_index: int | None
    ) -> None:
        with self._get_conn() as conn:
            conn.execute(
                "UPDATE audio_reports SET candidate_filename = ?, candidate_source = ?, candidate_forvo_index = ? "
                "WHERE id = ?",
                (filename, source, forvo_index, report_id),
            )
            self._commit(conn)

    def set_audio_report_verdict(self, report_id: int, verdict: str) -> None:
        with self._get_conn() as conn:
            conn.execute(
                "UPDATE audio_reports SET verdict = ?, decided_at = datetime('now') WHERE id = ?",
                (verdict, report_id),
            )
            self._commit(conn)

    def highest_forvo_index_tried(self, collocation_id: int) -> int:
        """The highest Forvo speaker drawn for this card; 0, the speaker every card starts on, when none."""
        with self._get_conn() as conn:
            row = conn.execute(
                "SELECT MAX(candidate_forvo_index) FROM audio_reports WHERE collocation_id = ?", (collocation_id,)
            ).fetchone()
        return int(row[0] or 0)
