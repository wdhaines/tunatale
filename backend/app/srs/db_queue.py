"""Queue-gather mixin for SRSDatabase.

Extracted verbatim from app/srs/database.py (god-module split, stage 5).
Queue gather queries (due/new/learning pools, graded-today listers) and
the daily unbury sweep. Anki-parity danger zone — get_new_items carries
the Layer 25/65 ORDER BY + Phase-3 introduction gate; see
.claude/rules/anki-queue-parity.md before changing anything here.
"""

from collections.abc import Iterable
from datetime import date, datetime, time
from typing import NamedTuple

from app.models.srs_item import Direction, SRSItem
from app.srs.db_base import (
    _IN_CHUNK,
    _LEARNING_STATES,
    _NON_REVIEWABLE_STATES,
    _anki_day_bounds_utc,
)


class NewCardPosition(NamedTuple):
    """What the gather order reads from a NEW direction (a slice of ``DirectionState``)."""

    anki_due: int | None
    anki_card_id: int | None
    anki_ord: int | None


class NewCardKey(NamedTuple):
    """A NEW card's sort keys, shaped like the ``SRSItem`` the queue sorts (tunatale-xnv9.6)."""

    anki_note_id: int | None
    directions: dict[Direction, NewCardPosition]


def _introduction_gate(direction: Direction) -> str:
    """The SQL clause that withholds a NEW card from the pool; shared by every read of it."""
    # Phase 3 introduction gate (TT-only): a PRODUCTION new card is not
    # introducible until its recognition sibling has graduated past the
    # learning arc (recognition state not in new/learning/relearning). This
    # makes TT introduce recognition before production — which is what Anki
    # does too: Anki is direction-agnostic and orders new cards by deck
    # position, and `create_note` places the recognition card (ord 0) at a
    # lower position than production (ord 1), so recognition surfaces first
    # (empirically 604/36 across the user's paired notes — the prior
    # "production-first" parity assumption was wrong). A cloze note has no
    # recognition direction, so NOT EXISTS is true and it stays introducible.
    # The recognition direction is never gated. See
    # ~/.claude/plans/word-learning-state-machine.md Phase 3 and
    # docs/anki-parity-layers.md.
    if direction != Direction.PRODUCTION:
        return ""
    return """
                  AND NOT EXISTS (
                    SELECT 1 FROM collocation_directions r
                    WHERE r.collocation_id = c.id
                      AND r.direction = 'recognition'
                      AND r.state IN ('new', 'learning', 'relearning')
                  )"""


class DbQueueMixin:
    """Queue gather + unbury sweep. Mixed into SRSDatabase; relies on SRSDatabaseBase infra."""

    def get_due_items(
        self,
        as_of: date,
        direction: Direction = Direction.RECOGNITION,
    ) -> list[tuple[int, SRSItem, str]]:
        """Like get_due_collocations but returns (id, SRSItem, language_code) tuples."""
        placeholders = ",".join("?" * len(_NON_REVIEWABLE_STATES))
        end_of_day = datetime.combine(as_of, time.max).isoformat()
        with self._get_conn() as conn:
            rows = conn.execute(
                f"""
                SELECT c.* FROM collocations c
                JOIN collocation_directions d ON d.collocation_id = c.id
                WHERE d.direction = ?
                  AND d.due_at <= ?
                  AND d.state NOT IN ({placeholders})
                ORDER BY d.due_at ASC, d.stability ASC NULLS LAST, d.anki_card_id ASC NULLS LAST, c.id ASC
                """,
                (direction.value, end_of_day, *_NON_REVIEWABLE_STATES),
            ).fetchall()
            items = self._rows_to_items(conn, rows)
            return [(r["id"], item, r["language_code"]) for r, item in zip(rows, items, strict=True)]

    def get_learning_items(
        self,
        direction: Direction = Direction.RECOGNITION,
    ) -> list[tuple[int, SRSItem, str]]:
        """Return all rows in LEARNING/RELEARNING state for the given direction.

        Unlike get_due_items, this does NOT filter by due_date — Anki's queue=1
        dispatcher operates on per-card due_at (sub-day) and surfaces every
        learning card regardless of which calendar day its due_date lands on.
        Important when the FSRS engine schedules a 10-min step that crosses UTC
        midnight: due_date jumps to tomorrow but the user is still on today.
        """
        placeholders = ",".join("?" * len(_LEARNING_STATES))
        with self._get_conn() as conn:
            rows = conn.execute(
                f"""
                SELECT c.* FROM collocations c
                JOIN collocation_directions d ON d.collocation_id = c.id
                WHERE d.direction = ?
                  AND d.state IN ({placeholders})
                ORDER BY d.due_at ASC NULLS LAST, d.anki_due ASC NULLS LAST,
                         d.stability ASC NULLS LAST, d.anki_card_id ASC NULLS LAST, c.id ASC
                """,
                (direction.value, *_LEARNING_STATES),
            ).fetchall()
            items = self._rows_to_items(conn, rows)
            return [(r["id"], item, r["language_code"]) for r, item in zip(rows, items, strict=True)]

    def get_new_items(
        self,
        limit: int = 10,
        direction: Direction = Direction.RECOGNITION,
        *,
        gather_descending: bool | None = None,
    ) -> list[tuple[int, SRSItem, str]]:
        """Return new-state cards in the deck's Anki gather order.

        Position order follows the deck's mirrored ``new_card_gather_priority``:

        1. `d.anki_due` ASC, or DESC under HighestPosition — NULLS FIRST either way.
           Unsynced rows (anki_due NULL) sit above every synced row so /listen
           auto-adds surface immediately, before they're pushed to Anki. That half
           is TT-only: Anki has no opinion about a card it has never seen.
        2. `c.created_at DESC NULLS LAST` — within the unsynced batch, newer wins.
        3. `d.anki_card_id ASC NULLS LAST`, `c.id ASC` — deterministic tiebreakers.

        ⚠️ The direction used to be hardcoded DESC, citing
        `NewCardGatherPriority::HighestPosition` (`due DESC, ord ASC`,
        `rslib/src/storage/card/mod.rs:923`) as Anki parity. That was true of the
        deck it was written for and not of the next one: read on 2026-08-22, the
        Slovene deck's preset carries field 34 = 2 (HighestPosition, the setting
        Layer 25 describes the user flipping), and the Norwegian deck's has it
        absent, i.e. DECK — ascending position. It is a per-deck setting, so it is
        mirrored per deck now rather than compiled in (tunatale-qf6.13). Layer 25's
        reason for the DESC lead key — keeping fresh TT-only rows up front —
        survives in the NULLS FIRST clause, which is independent of the direction.

        ``gather_descending`` overrides the mirrored setting; tests use it to pin
        both directions against one fixture.
        """
        gate = _introduction_gate(direction)
        if gather_descending is None:
            # Lazy import: anki_mirror.queue_stats imports the database package, so a
            # module-level import here would close the cycle.
            from app.srs.anki_mirror.queue_stats import new_cards_gather_descending

            gather_descending = new_cards_gather_descending(self)
        position_order = "DESC NULLS FIRST" if gather_descending else "ASC NULLS FIRST"

        with self._get_conn() as conn:
            rows = conn.execute(
                f"""
                SELECT c.* FROM collocations c
                JOIN collocation_directions d ON d.collocation_id = c.id
                WHERE d.direction = ? AND d.state = 'new'{gate}
                 ORDER BY d.anki_due {position_order},
                          c.created_at DESC NULLS LAST,
                          d.anki_card_id ASC NULLS LAST,
                          c.id ASC
                 LIMIT ?
                """,
                (direction.value, limit),
            ).fetchall()
            items = self._rows_to_items(conn, rows)
            return [(r["id"], item, r["language_code"]) for r, item in zip(rows, items, strict=True)]

    def list_new_card_keys(self, direction: Direction) -> list[tuple[int, NewCardKey, str]]:
        """Every NEW card :meth:`get_new_items` could return for *direction*, as sort keys only.

        The review queue orders and buries the whole pool to serve the day's few new
        cards, after every grade. Building an ``SRSItem`` for each of them was most of
        that request on the live Norwegian deck (2,600 cards, tunatale-xnv9.6); it builds
        the survivors with :meth:`get_items_by_ids`. In id order: the caller sorts
        (``queue_engine._merge_directions``, whose key ends in the id).
        """
        with self._get_conn() as conn:
            rows = conn.execute(
                f"""
                SELECT c.id, c.anki_note_id, c.language_code, d.anki_due, d.anki_card_id, d.anki_ord
                FROM collocations c
                JOIN collocation_directions d ON d.collocation_id = c.id
                WHERE d.direction = ? AND d.state = 'new'{_introduction_gate(direction)}
                ORDER BY c.id
                """,
                (direction.value,),
            ).fetchall()
        return [
            (row_id, NewCardKey(note_id, {direction: NewCardPosition(due, card_id, ord_)}), lang)
            for row_id, note_id, lang, due, card_id, ord_ in rows
        ]

    def get_items_by_ids(self, row_ids: Iterable[int]) -> dict[int, SRSItem]:
        """The items of *row_ids*, by id; an id with no row is absent."""
        ids = list(dict.fromkeys(row_ids))
        out: dict[int, SRSItem] = {}
        with self._get_conn() as conn:
            for start in range(0, len(ids), _IN_CHUNK):
                chunk = ids[start : start + _IN_CHUNK]
                rows = conn.execute(
                    f"SELECT * FROM collocations WHERE id IN ({','.join('?' * len(chunk))})", chunk
                ).fetchall()
                out.update(zip((r["id"] for r in rows), self._rows_to_items(conn, rows), strict=True))
        return out

    def list_anki_cards_graded_today(self, today: date) -> list[tuple[int, str]]:
        """Return (anki_card_id, state) for every direction with last_review today.

        Used by sync_push (Layer 47) to backfill sibling-bury writes into Anki.
        Returns directions regardless of dirty_fsrs — covers cases where a
        previous sync_push cleaned the direction without firing bury.

        Filter mirrors ``list_collocations_reviewed_today``: date-aware on
        local-day bounds, tolerant of both full-ISO and legacy date-only
        timestamps.
        """
        start_iso, end_iso = _anki_day_bounds_utc(today)
        with self._get_conn() as conn:
            rows = conn.execute(
                """
                SELECT anki_card_id, state FROM collocation_directions
                WHERE anki_card_id IS NOT NULL
                  AND last_review IS NOT NULL
                  AND ((length(last_review) > 10 AND last_review >= ? AND last_review < ?)
                       OR (length(last_review) = 10 AND last_review = ?))
                """,
                (start_iso, end_iso, today.isoformat()),
            ).fetchall()
            return [(int(r[0]), r[1]) for r in rows]

    def sibling_groups(self) -> dict[int, str]:
        """``{row id: sibling_group}`` for every row that has one (tunatale-h0q3.55).

        Rows of one group are cards of one Anki note, so the queue buries them as
        siblings; a row missing here is its own note (``queue_engine._sibling_key``).
        """
        with self._get_conn() as conn:
            rows = conn.execute("SELECT id, sibling_group FROM collocations WHERE sibling_group IS NOT NULL")
            return {r[0]: r[1] for r in rows}

    def list_collocations_reviewed_today(self, today: date) -> set[int]:
        """Return set of collocation IDs reviewed during the local day `today`.

        last_review is stored as a tz-aware UTC ISO datetime by FSRS write
        paths, but legacy migrations preserved date-only strings ('YYYY-MM-DD')
        from the pre-direction schema. We bucket by the *local* day:

        - Datetimes: range-compare against UTC bounds of the local day.
          (`date(last_review)` returns the UTC date, which mis-buckets reviews
          near midnight whenever local and UTC dates differ — e.g., 23:30 PDT =
          06:30 UTC next day.)
        - Legacy date-only: direct equality with the local-day ISO date.
        """
        start_iso, end_iso = _anki_day_bounds_utc(today)
        with self._get_conn() as conn:
            rows = conn.execute(
                """
                SELECT DISTINCT collocation_id FROM collocation_directions
                WHERE (length(last_review) > 10 AND last_review >= ? AND last_review < ?)
                   OR (length(last_review) = 10 AND last_review = ?)
                """,
                (start_iso, end_iso, today.isoformat()),
            ).fetchall()
            return {r[0] for r in rows}

    def unbury_if_needed(self, today: date) -> int:
        """Anki-parity daily unbury sweep — restores stale sched-buried rows.

        Anki has two buried queues, ``queue=-3`` and ``queue=-2``, and its
        ``unbury_on_day_rollover`` releases both. Sync maps both to
        ``bury_kind = 'sched'`` (``_bury_kind_from_queue``, Layer 39), so every
        bury that arrives from Anki is released here. Only ``'sched'`` rows are
        touched: a ``bury_kind = 'user'`` row survives the sweep. Nothing writes
        ``'user'`` today; the rows that carry it came from the one-time Layer 35
        backfill in ``migrations.py``.

        Tracked via ``anki_state_cache['last_unbury_day']``. Idempotent within a
        local day — subsequent calls today return 0 without touching anything,
        which is important because sync_pull within the same day may land new
        ``state='buried'`` rows for today's sibling-buries that must stick.

        Returns the number of rows unburied.
        """
        cached = self.get_anki_state_cache("last_unbury_day")
        today_iso = today.isoformat()
        if cached and cached[0] == today_iso:
            return 0
        with self._get_conn() as conn:
            cursor = conn.execute(
                # Layer 35: filter on bury_kind='sched' so 'user' rows survive.
                # A seeded starter card has a schedule and no reps; last_review is
                # what marks it (seed_review_state), as Anki's card type does.
                """
                UPDATE collocation_directions
                SET state = CASE WHEN reps > 0 OR last_review IS NOT NULL THEN 'review' ELSE 'new' END,
                    bury_kind = NULL
                WHERE state = 'buried' AND bury_kind = 'sched'
                """
            )
            rowcount = cursor.rowcount
            self._commit(conn)
        self.set_anki_state_cache("last_unbury_day", today_iso)
        return rowcount
