"""Badge-counter mixin for SRSDatabase.

Extracted verbatim from app/srs/database.py (god-module split, stage 5).
The new/learning/review badge counters that mirror Anki's deck-browser
counts. Anki-parity danger zone — Layers 26/56/64/67/73 live here; see
.claude/rules/anki-queue-parity.md before changing anything here.
"""

from datetime import UTC, date, datetime, time, timedelta

from app.models.srs_item import Direction
from app.srs.db_base import (
    _LEARNING_STATES,
    _NON_REVIEWABLE_STATES,
    _anki_day_bounds_utc,
)
from app.srs.drill_card import is_drill_key

#: Every direction with its card's sibling identity, ``sib``: the row's
#: ``sibling_group`` when it has one (a lesson line's cards share one "TT Sentence"
#: note, tunatale-h0q3.55), else the row itself (one note per row). Anki buries by
#: note, so every sibling test below keys on ``sib``, never on ``collocation_id``.
_WITH_SIBLING_KEY = """
    WITH d AS (
        SELECT cd.*, COALESCE(c.sibling_group, 'id:' || c.id) AS sib
        FROM collocation_directions cd JOIN collocations c ON c.id = cd.collocation_id
    )
"""


def day_level_answer_sql(collocation: str, direction: str, before_id: str | None = None) -> str:
    """Whether a direction's latest answer (before *before_id*, when given) was day-level: SQL, 1/0/NULL.

    Anki's own decision at that answer: ``maybe_as_days`` turned the step into days
    (a positive ``ivl``; seconds are negative, states/interval_kind.rs), so the card
    went to queue 3 (DayLearn). ``tt_revlog`` holds TT's grades and every pulled Anki
    answer (``_ingest_anki_revlog_for_card`` copies them before the merge), so phone
    answers count too. A preview (type 3, factor 0, ``RevlogEntry::is_cramming``)
    leaves the card where it was and is never the witness (PR #567 review F3).
    NULL when there is no such answer. Shared by the review count (Layer 108, the
    answer before the one counted) and every day-level reader (Layer 109); the
    stored ``due_at`` cannot say it, because a day-level due is a representative
    instant and the span ``due_at - last_review`` misses a 1-day step answered the
    evening before (tunatale-pvqn D1).
    """
    before = f"AND p.id < {before_id}" if before_id else ""
    return f"""(SELECT p.interval > 0 FROM tt_revlog AS p
                WHERE p.collocation_id = {collocation}
                  AND p.direction = {direction}
                  {before}
                  AND NOT (p.review_kind = 3 AND p.factor = 0)
                ORDER BY p.id DESC LIMIT 1)"""


class DbCountsMixin:
    """Badge counters. Mixed into SRSDatabase; relies on SRSDatabaseBase infra."""

    def count_new_available(self) -> int:
        """Count all collocation_directions rows in the NEW state (both directions).

        Raw, bury-unaware total: the badge's count when ``bury_new`` is off. With
        it on, the badge uses ``count_new_available_collocations`` instead.
        """
        with self._get_conn() as conn:
            return conn.execute("SELECT COUNT(*) FROM collocation_directions WHERE state = 'new'").fetchone()[0]

    def count_new_available_collocations(self, today: date) -> int:
        """Count distinct collocations with a NEW direction Anki would NOT bury
        out of today's new queue. Mirror image of ``count_review_due_collocations``.

        Anki buries a new card at queue-build when ``bury_new`` is set and a
        sibling was already gathered into today's queue. Gather order is
        learning → review → new (`builder/gathering.rs:14-21`), so a new card is
        buried whenever a sibling is:

        1. **Graded today** — grading any sibling buries the new card with
           ``queue=-2`` at grade time; that bury persists until the day
           rollover, so it still applies even when the graded sibling's review
           was pushed to a *future* due date (the ``last_review today`` clause).
        2. **In learning/relearning** — learning cards are gathered first
           (`add_new_card` then sees the note as already-seen and buries it).
        3. **A review due today** — gathered in the review phase, so the new
           sibling is buried. A *future*-due review sibling is NOT gathered and
           does NOT bury (verified against the Anki binary): pushing the
           sibling's ``due`` forward flips Anki's ``counts.new`` 0 → 1.

        ``COUNT(DISTINCT sib)`` collapses a both-new note to one (and a lesson
        line's new cards, which share a note), mirroring Anki burying the second
        new sibling. Only meaningful when
        ``bury_new`` is set — the caller falls back to ``count_new_available``
        otherwise. (`_compute_live_main` already applies the same bury to the
        served queue; this keeps the badge consistent with it.)
        """
        start_iso, end_iso = _anki_day_bounds_utc(today)
        # Naive local-date cutoff: a due-DATE <= today check that relies on the
        # 04:00-UTC due_at convention (rollover.py::due_at_rollover_utc) — see
        # count_review_due_collocations for the full constraint.
        end_of_day_utc = datetime.combine(today, time.max).isoformat()
        with self._get_conn() as conn:
            return conn.execute(
                _WITH_SIBLING_KEY
                + """
                SELECT COUNT(DISTINCT d.sib) FROM d
                WHERE d.state = 'new'
                  AND d.sib NOT IN (
                    SELECT sib FROM d
                    WHERE (length(last_review) > 10 AND last_review >= ? AND last_review < ?)
                       OR (length(last_review) = 10 AND last_review = ?)
                       OR state IN ('learning', 'relearning')
                       OR (state = 'review' AND due_at <= ?)
                  )
                """,
                (start_iso, end_iso, today.isoformat(), end_of_day_utc),
            ).fetchone()[0]

    def count_learning(self, today: date | None = None) -> int:
        """Count every learning/relearning direction (Anki red badge).

        Matches Anki deck-browser semantics: every queue=1 card is counted,
        regardless of due_date or whether the next step has elapsed. This is the
        same filter as `get_learning_items` — the count and the list must agree.

        Given *today* (the badge), a day-level row (queue 3,
        :func:`day_level_answer_sql`) is counted only when due on or before it, as
        Anki gathers queue 3 and as ``assemble_review_queue`` drops the rest (PR
        #570 review F6: "Done for today" beside a learning badge of 1). Without it
        (the planner prompt's vocabulary count) every row counts.
        """
        placeholders = ",".join("?" * len(_LEARNING_STATES))
        not_tomorrow = ""
        params: tuple = _LEARNING_STATES
        if today is not None:
            not_tomorrow = f"""AND NOT (d.due_at IS NOT NULL AND date(d.due_at) > ?
                     AND COALESCE({day_level_answer_sql("d.collocation_id", "d.direction")}, 0))"""
            params = (*_LEARNING_STATES, today.isoformat())
        with self._get_conn() as conn:
            return conn.execute(
                f"SELECT COUNT(*) FROM collocation_directions AS d WHERE d.state IN ({placeholders}) {not_tomorrow}",
                params,
            ).fetchone()[0]

    def count_review_due_collocations(self, today: date) -> int:
        """Count distinct collocations with at least one review-state direction
        due today, excluding those Anki would bury out of today's review pool.

        Anki's `bury_reviews=true` removes a note from today's review pool when
        any sibling is active. Two triggers mirror that:

        1. **Graded today** — once any direction is graded, the un-graded
           sibling goes to queue=-2 until tomorrow. Exclude collocations whose
           `last_review` for any direction falls within today's local day, so
           the badge decrements by 1 (not 2) when one direction of a dual
           note is graded.
        2. **Sibling in the learning queue** — Anki also buries the review
           card whenever its sibling sits in learning/relearning (queue=1/3),
           *including interday learning steps graded on a prior day*. The
           "graded today" filter alone misses those, over-counting the badge
           (the observed 214→208 gap was exactly the notes with a learning
           sibling). Exclude collocations with any direction in
           learning/relearning regardless of when it was last graded.

        Together these match Anki's deck-overview review count when both apps
        share the same data.

        No TT-only clause excludes a due card (F-14, 2026-08-05): Layer 81 once
        held a card with a staged listen grade out of the badge, which made TT's
        count diverge from Anki's. Staging itself retired with Mark as Listened
        (tunatale-5i1p.16).
        """
        start_iso, end_iso = _anki_day_bounds_utc(today)
        # Naive local-date cutoff string. Correct ONLY because REVIEW-state
        # due_at is date-encoded at 04:00 UTC (rollover.py::due_at_rollover_utc),
        # making the lexicographic compare a due-DATE <= today check. Do NOT
        # seed tests with instant-flavored due_ats (now-1h): past 20:00 local
        # (UTC-4) their UTC date exceeds `today` and they read as not-due.
        # `srs.py::_review_is_due` shares this exact boundary — keep them identical.
        end_of_day_utc = datetime.combine(today, time.max).isoformat()
        with self._get_conn() as conn:
            return conn.execute(
                _WITH_SIBLING_KEY
                + """
                SELECT COUNT(DISTINCT d.sib) FROM d
                WHERE d.due_at <= ? AND d.state = 'review'
                  AND d.sib NOT IN (
                    SELECT sib FROM d
                    WHERE (length(last_review) > 10 AND last_review >= ? AND last_review < ?)
                       OR (length(last_review) = 10 AND last_review = ?)
                       OR state IN ('learning', 'relearning')
                  )
                """,
                (end_of_day_utc, start_iso, end_iso, today.isoformat()),
            ).fetchone()[0]

    def count_new_introduced_today(self, today: date) -> int:
        """Count distinct collocations whose first NEW→non-NEW transition fell today.

        Filters on the explicit `introduced_at` column written once by the grade
        endpoint (`app.srs.fsrs.schedule`) and by `sync_pull` on the first
        introduction event. Mirrors Anki's `newToday` counter, which increments
        only on that first grade — subsequent reviews of the same card on later
        days do NOT bump it.

        Pre-Layer-26 rows that were introduced before `introduced_at` existed
        have NULL and naturally fall out of the count. Going forward, every new
        grade populates the column.
        """
        start_iso, end_iso = _anki_day_bounds_utc(today)
        with self._get_conn() as conn:
            row = conn.execute(
                """
                SELECT COUNT(DISTINCT collocation_id) FROM collocation_directions
                WHERE introduced_at IS NOT NULL
                  AND introduced_at >= ?
                  AND introduced_at < ?
                """,
                (start_iso, end_iso),
            ).fetchone()
            return row[0] if row else 0

    def count_drill_cards_created_today(self, today: date) -> int:
        """Lesson drill cards added in *today*'s Anki day, by a Save or by the sync (tunatale-h0q3.117)."""
        start_iso, end_iso = _anki_day_bounds_utc(today)
        with self._get_conn() as conn:
            rows = conn.execute(
                "SELECT disambig_key FROM collocations WHERE created_at >= datetime(?) AND created_at < datetime(?)",
                (start_iso, end_iso),
            ).fetchall()
        return sum(is_drill_key(r["disambig_key"] or "") for r in rows)

    def has_unseen_drill_card(self) -> bool:
        """Whether a drill card in the deck still waits for its first review, buried for today or not."""
        with self._get_conn() as conn:
            rows = conn.execute(
                "SELECT c.disambig_key FROM collocations c JOIN collocation_directions d ON d.collocation_id = c.id "
                "WHERE d.reps = 0 AND d.state IN ('new', 'buried') AND c.disambig_key LIKE 'sent:%'"
            ).fetchall()
        return any(is_drill_key(r["disambig_key"]) for r in rows)

    def count_new_created_today(self, today: date) -> int:
        """Count distinct collocations created inside today's Anki-day window
        that still have at least one NEW direction.

        Input to the per-Save creation budget (Grade's New cards): cards created
        by an earlier Save today that nobody has graded yet keep charging the
        budget, so a same-day second Save creates ~0 more. A card introduced the
        same day it was created drops out here and charges the budget via
        ``count_new_introduced_today`` instead — never both, even while its other
        direction is still NEW (tunatale-h0q3.115).

        ``collocations.created_at`` is stored in SQLite ``datetime('now')``
        format (UTC, space-separated); ``datetime(?)`` normalizes the ISO
        bounds to the same shape so the string comparison is valid.
        """
        start_iso, end_iso = _anki_day_bounds_utc(today)
        with self._get_conn() as conn:
            row = conn.execute(
                """
                SELECT COUNT(DISTINCT c.id)
                FROM collocations c
                JOIN collocation_directions d ON d.collocation_id = c.id
                WHERE d.state = 'new'
                  AND c.created_at >= datetime(?)
                  AND c.created_at < datetime(?)
                  AND NOT EXISTS (
                      SELECT 1 FROM collocation_directions i
                      WHERE i.collocation_id = c.id AND i.introduced_at >= ? AND i.introduced_at < ?
                  )
                """,
                (start_iso, end_iso, start_iso, end_iso),
            ).fetchone()
            return row[0] if row else 0

    def list_new_cards_charged_today(self, today: date) -> list[tuple[bool, str, str | None]]:
        """``(made today, source, source_lesson_id)`` for each card that charged today's new-card budget.

        One row per collocation, in either of ``count_new_introduced_today`` and
        ``count_new_created_today``: the row count is their sum (tunatale-h0q3.116).
        """
        start_iso, end_iso = _anki_day_bounds_utc(today)
        with self._get_conn() as conn:
            rows = conn.execute(
                """
                SELECT c.created_at >= datetime(:start) AND c.created_at < datetime(:end) AS made_today,
                       c.source, c.source_lesson_id
                FROM collocations c
                WHERE EXISTS (
                      SELECT 1 FROM collocation_directions d
                      WHERE d.collocation_id = c.id AND d.introduced_at >= :start AND d.introduced_at < :end
                  )
                  OR (made_today AND EXISTS (
                      SELECT 1 FROM collocation_directions d WHERE d.collocation_id = c.id AND d.state = 'new'
                  ))
                ORDER BY c.id
                """,
                {"start": start_iso, "end": end_iso},
            ).fetchall()
        return [(bool(r["made_today"]), r["source"], r["source_lesson_id"]) for r in rows]

    def count_reviews_completed_today(self, today: date) -> int:
        """Count today's review answers, mirroring Anki's per-deck ``review_today``.

        Anki increments ``review_today`` from the card's **pre-answer queue**:
        ``CardQueue::Review | CardQueue::DayLearn => review_delta += 1``
        (``rslib/.../answering/mod.rs``, verified against Anki 25.09). ``DayLearn``
        is the *interday* (re)learning queue — interday learning and interday
        relearning both count; *intraday* (re)learning does not. The revlog `type`
        alone can't reproduce this (a lapse writes type=1, interday relearn type=2,
        interday learn type=0 — all increment), so the discriminator is the
        pre-answer queue, read off the revlog.

        Layer 108 (tunatale-01y8): a review row (kind 1) is always answered from
        the Review queue, so it is always charged, even with ``last_interval`` 0
        (Set Due Date "0" on a new card under FSRS; PR #567 review F2). A (re)learning row (kind 0 or
        2) was answered from DayLearn exactly when the card's PREVIOUS row (same
        collocation and direction) has a positive ``interval``: Anki queues
        DayLearn when ``maybe_as_days`` turned that answer's step into days, the
        same decision that wrote its ``ivl`` in days (TT's rows carry it since
        Layer 104). The row's own ``last_interval`` is ``maybe_as_days`` at the
        *current* answer's time, so it was the wrong witness both ways: an
        intraday step answered once it reached the cutoff reads 1 (Anki does not
        charge it), and a DayLearn step answered the next day reads negative
        seconds (Anki charges it). A (re)learning row with ``last_interval = 0``
        was answered from New (Anki logs ``NewState`` as ``InSecs(0)``) and is
        never charged, whatever came before: a Cards-page reset writes no revlog
        row, so the pre-reset review is still the previous row (PR #567 review F1).
        A preview answer (type 3, factor 0, Anki's own
        ``RevlogEntry::is_cramming()``, rslib/src/revlog/mod.rs) is never the
        previous row: emptying the no-reschedule filtered deck puts the card
        back in the home queue it had before (PR #567 review F3, measured on
        the binary). With no previous row, ``last_interval >= 1`` decides. The Anki-side twin, which writes the deck's ``review_today``, is
        ``OfflineWriter.count_reviews_today_for_deck``; keep the two in step.
        Three filtered-deck gaps are dormant, since the live collection had no
        filtered deck on 2026-12-13 (tunatale-kjv0): Grade Now on a suspended or
        buried card (Anki charges nothing; both twins count 1); a type-3 answer in a
        filtered deck nested under the home deck (Anki charges home; both twins one
        short); any answer in a top-level rescheduling filtered deck (Anki charges
        the filtered deck; both twins one over). A type-3 row with a real factor on
        a home-deck card is TT's own review-ahead grade
        (``api/srs.py::_review_ahead_kind``), deliberately uncharged: Anki never
        logs type 3 from a normal deck, because ``current.rs::current_card_state``
        clamps a review card's due to today there.
        ``tt_revlog`` holds both TT-native grades (written at grade time) and
        Anki-pulled grades (ingested in ``sync_pull``), so this needs no
        ``last_rating`` and no ``introduced_at`` exclusion — a new-card intro is
        ``last_interval=0`` and falls out naturally. Counts **rows** (per-answer,
        as Anki increments), not distinct cards.

        Layer 73: supersedes the old ``collocation_directions`` state heuristic,
        which over-counted intraday relearning (every ``state='relearning'`` graded
        today) and under-counted interday learning (``state='learning'`` excluded) —
        both invisible from current direction state, which holds the *post*-grade
        interval, not the pre-grade one.

        ``budget_neutral = 0`` excludes the TT-only lesson "Check your work"
        re-grade of a card the listen already reviewed that day. Check your work
        retired with Mark as Listened (tunatale-5i1p.16), so nothing writes such
        a row now, but rows written before still carry the flag: each still
        replays through FSRS and syncs to Anki as an ordinary review, and must
        not charge its day's review budget twice for the same card. Anki
        never emits a second same-day answer for one card, so this doesn't touch
        the row-counting parity pinned by ``test_counts_rows_not_distinct_cards``.
        """
        start_iso, end_iso = _anki_day_bounds_utc(today)
        start_ms = int(datetime.fromisoformat(start_iso).timestamp() * 1000)
        end_ms = int(datetime.fromisoformat(end_iso).timestamp() * 1000)
        with self._get_conn() as conn:
            row = conn.execute(
                f"""
                SELECT COUNT(*) FROM tt_revlog AS r
                WHERE r.id >= ? AND r.id < ?
                  AND r.review_kind IN (0, 1, 2)
                  AND r.budget_neutral = 0
                  AND CASE
                    WHEN r.review_kind = 1 THEN 1
                    WHEN r.last_interval = 0 THEN 0
                    ELSE COALESCE(
                      {day_level_answer_sql("r.collocation_id", "r.direction", "r.id")},
                      r.last_interval >= 1)
                  END
                """,
                (start_ms, end_ms),
            ).fetchone()
            return row[0] if row else 0

    def count_interday_learning_due(self, today: date) -> int:
        """Count interday (re)learning directions due today — Anki's queue=3.

        Layer 79: Anki gathers day-scale learning steps under the REVIEW limit
        (``gather_due_cards`` hardcodes ``LimitKind::Review`` for
        ``DueCardKind::Learning``, gathering.rs:35-61), so each one due today
        consumes the review-per-day budget exactly like a review card — while
        still displaying in the *learning* count (``day_learning`` feeds
        ``learn_count``, builder/mod.rs:189-218). Oracle-pinned by
        ``test_parity_daily_caps.py::test_anki_interday_learning_charges_review_limit``.

        Day-level is the row's latest answer (:func:`day_level_answer_sql`, Layer
        109): sub-day steps are queue=1 (intraday), exempt from the budget, and a
        row with no answer (listen-first ``promote_to_learning``) stays out — Anki
        keeps those at queue=0. Read by DATE, as Anki gathers queue 3
        (``due <= today``): a day-level ``due_at`` is the representative 04:00 UTC
        on its due date, anchored on crt's local date like ``today`` itself, so
        its UTC date is the due date. Until Layer 109 the test was the span
        ``due_at - last_review >= 1 day`` against the end of today's window, which
        missed a 1-day step answered the evening before and a 10-minute step that
        crossed 04:00, and charged a 2-day step due tomorrow (tunatale-pvqn D1).
        """

        with self._get_conn() as conn:
            row = conn.execute(
                f"""
                SELECT COUNT(*) FROM collocation_directions AS d
                WHERE d.state IN ('learning', 'relearning')
                  AND d.due_at IS NOT NULL
                  AND date(d.due_at) <= ?
                  AND {day_level_answer_sql("d.collocation_id", "d.direction")}
                """,
                (today.isoformat(),),
            ).fetchone()
            return row[0] if row else 0

    def day_level_directions(self, collocation_ids) -> set[tuple[int, Direction]]:
        """The (re)learning ``(collocation_id, direction)`` pairs among *collocation_ids* whose latest answer was day-level.

        One query for a reader that classifies many rows (the Grade page, the
        queue's learning split); the witness is :func:`day_level_answer_sql`.
        """
        ids = list(collocation_ids)
        if not ids:
            return set()
        marks = ",".join("?" * len(ids))
        with self._get_conn() as conn:
            rows = conn.execute(
                f"""
                SELECT d.collocation_id, d.direction FROM collocation_directions AS d
                WHERE d.collocation_id IN ({marks})
                  AND d.state IN ('learning', 'relearning')
                  AND {day_level_answer_sql("d.collocation_id", "d.direction")}
                """,
                ids,
            ).fetchall()
        return {(r[0], Direction(r[1])) for r in rows}

    def count_due_collocations(
        self,
        as_of: date,
        direction: Direction = Direction.RECOGNITION,
    ) -> int:
        placeholders = ",".join("?" * len(_NON_REVIEWABLE_STATES))
        # End-of-day cutoff: any due_at strictly before (as_of + 1 day) midnight UTC counts.
        cutoff = datetime.combine(as_of + timedelta(days=1), time(0, 0), tzinfo=UTC).isoformat()
        with self._get_conn() as conn:
            return conn.execute(
                f"""
                SELECT COUNT(DISTINCT c.id) FROM collocations c
                JOIN collocation_directions d ON d.collocation_id = c.id
                WHERE d.direction = ?
                  AND d.due_at < ?
                  AND d.state NOT IN ({placeholders})
                """,
                (direction.value, cutoff, *_NON_REVIEWABLE_STATES),
            ).fetchone()[0]
