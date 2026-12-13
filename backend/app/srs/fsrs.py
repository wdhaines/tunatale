"""FSRS-5 spaced repetition scheduling algorithm.

Reference: https://github.com/open-spaced-repetition/fsrs5
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from functools import cache

import numpy as np

from app.config import ANKI_ROLLOVER_HOUR
from app.models.srs_item import Direction, DirectionState, Rating, RevlogRow, SRSItem, SRSState
from app.srs.anki_mirror._anki_rng import ChaCha12Rng, random_range_f32, random_range_u32
from app.srs.anki_mirror.protobuf_wire import (
    anki_today_col_day,
    col_day_for_review_due_at,
    compute_anki_day_index,
    review_due_at_for_col_day,
)
from app.srs.anki_mirror.rollover import anki_today, due_at_rollover_utc, local_next_rollover

# fsrs-rs (rslib/.../fsrs/model.rs) computes stability + difficulty in f32 end-to-end
# via Burn tensors. TT mirrors that precision by casting all arithmetic operands and
# intermediates to numpy.float32, returning Python f64 only at storage boundaries.
# Without this, replays drift by single ULPs at 4-decimal storage precision
# (~0.0001 at s≈100-200), surfacing as false-positive compare-shadow divergences.
_F32 = np.float32


def _w32(w: tuple[float, ...]) -> tuple:
    """Cast a weights tuple to numpy.float32, matching how fsrs-rs holds parameters."""
    return tuple(_F32(x) for x in w)


@cache
def _fsrs_factor_f32(decay: float) -> np.float32:
    """fsrs-rs power-forgetting-curve factor ``exp(ln(0.9) / decay) - 1`` in f32.

    Cached per distinct ``decay`` — in practice a 1-2 entry table (−0.5 for
    FSRS-5, the learned ``w[20]`` for FSRS-6) — so the two numpy transcendental
    calls don't repeat on every per-card retrievability/interval evaluation on
    the queue-sort path. Bit-identical to the inline ``exp(ln(0.9)/_F32(decay))``.
    """
    return np.exp(np.log(_F32(0.9)) / _F32(decay)) - 1


def _learning_step_fuzz_seconds(anki_card_id: int | None, reps: int, step_seconds: int) -> int:
    """Anki-parity in-seconds learning fuzz, bit-exact with Anki's RNG.

    Returns `step_seconds + uniform_int[0, min(0.25 * step_seconds, 300))`,
    sampled via the same `StdRng::seed_from_u64(seed) → random_range(low..high)`
    chain Anki uses at `learning_ivl_with_fuzz` (rslib/.../answering/learning.rs).
    Seed is `(anki_card_id or 0) + reps` mod 2^64 — same as `get_fuzz_seed_for_id_and_reps`
    (rslib/.../answering/mod.rs:642). The bit-exact port lives in `_anki_rng.py`.

    Without bit-exact RNG parity, lockstep-grading TT vs Anki diverges by up to
    0.25*step on every learning grade because Python's RNG ≠ Rust's even with
    the same seed. With it, TT's `due_at` matches Anki's `cards.due` to the second.
    """
    upper_offset = min(int(step_seconds * 0.25), 300)
    if upper_offset <= 0:
        return step_seconds
    seed = ((anki_card_id or 0) + reps) & 0xFFFFFFFFFFFFFFFF
    rng = ChaCha12Rng(seed)
    return step_seconds + random_range_u32(rng, 0, upper_offset)


def _due_at_after_step(now: datetime, prev: DirectionState, delay_min: float, col_crt: int | None) -> datetime:
    """Schedule a learning-step due_at with Anki-parity fuzz applied to an intraday step.

    Anki's ``apply_learning_state`` (answering/learning.rs) runs
    ``maybe_as_days(secs_until_rollover)`` on the unfuzzed step first: a step that
    reaches the next cutoff is due on a day, ``today + (secs - until) // 86400 + 1``,
    with no fuzz at all. Fuzzing it first moved a step landing within the fuzz before
    04:00 onto the next day (tunatale-ggk1, Layer 107).

    That day is stored as a day-level due (Layer 109): the representative instant
    of ``review_due_at_for_col_day``, which every day-level reader compares by date
    (Anki's queue 3). ``now + step`` falls on the right day but is an instant, which
    the readers served early or late, and which is a day late on a spring-forward
    eve (PR #566 review F1). With no collection (*col_crt* None) the same day is
    named from ``anki_today``: the readers decide day-level from the revlog, not the
    crt, so an instant here was read by its UTC date, a day late (PR #570 review F5),
    as ``_review_due_at_from_interval`` falls back for reviews.
    """
    step_seconds = int(round(delay_min * 60))
    until = secs_until_rollover(now)
    if step_seconds >= until:
        days = (step_seconds - until) // 86400 + 1
        if col_crt is None:
            return due_at_rollover_utc(anki_today(now) + timedelta(days=days))
        return review_due_at_for_col_day(col_crt, anki_today_col_day(col_crt, now) + days)
    fuzzed = _learning_step_fuzz_seconds(prev.anki_card_id, prev.reps, step_seconds)
    return now + timedelta(seconds=fuzzed)


def _review_due_at_from_interval(
    review_date: date,
    interval: int,
    col_crt: int | None,
    now: datetime,
    rollover_hour: int = ANKI_ROLLOVER_HOUR,
) -> datetime:
    """Compute day-level (REVIEW state) due_at, matching sync_pull's convention.

    Layer 49: pre-fix this site used ``datetime.combine(review_date + interval,
    time(0,0), UTC)``, while sync_pull writeback uses 04:00 UTC anchored on
    Anki's col_day arithmetic via ``compute_due_at``. The two paths disagreed by
    4 hours of time-of-day plus any day offset from grades crossing the col_day
    boundary. Both now route through ``review_due_at_for_col_day``.

    When ``col_crt`` is None (no Anki sync yet — TT-only state), falls back to
    legacy UTC-midnight on ``review_date + interval``.
    """
    if col_crt is None:
        return datetime.combine(review_date + timedelta(days=interval), time(0, 0), tzinfo=UTC)
    # The col_day a TT-native grade schedules from. It must be the day ANKI is
    # on: `sync_push` turns the resulting `due_at` into a set-due-date delta
    # against `anki_today()`, so a `today` from the index domain lands the card a
    # day late in BOTH apps for any grade in `[local midnight, 04:00)`.
    #
    # This does not desync from sync writeback: `compute_due_at` never computes a
    # "today" of its own — it converts Anki's own `due_raw`. What the two must
    # share is `review_due_at_for_col_day`, and they still do, so a given col_day
    # still maps to a byte-identical `due_at` (rule 6 / Layer 49,
    # `tests/test_colday_helper_consistency.py`).
    today_col_day = anki_today_col_day(col_crt, now)
    return review_due_at_for_col_day(col_crt, today_col_day + interval, rollover_hour)


_FUZZ_RANGES: tuple[tuple[float, float, float], ...] = (
    (2.5, 7.0, 0.15),
    (7.0, 20.0, 0.10),
    (20.0, float("inf"), 0.05),
)


def _rust_round_half_away(x: float) -> int:
    """Mirror Rust's ``f32::round`` — half away from zero, not banker's rounding."""
    if x >= 0:
        return int(x + 0.5)
    return -int(-x + 0.5)


def _fuzz_delta(interval: float) -> float:
    """Port of ``fuzz_delta`` (rslib/.../states/fuzz.rs:111-119).

    Cumulative ±-band starting at 1.0, accumulating ``range.factor *
    (min(iv, range.end) - range.start).max(0)`` across all three FUZZ_RANGES.
    Not a single-range pick — interval=101 yields delta=7.025, not 5.05.
    """
    if interval < 2.5:
        return 0.0
    delta = 1.0
    for start, end, factor in _FUZZ_RANGES:
        delta += factor * max(0.0, min(interval, end) - start)
    return delta


def _constrained_fuzz_bounds(interval: float, minimum: int, maximum: int) -> tuple[int, int]:
    """Port of ``constrained_fuzz_bounds`` (rslib/.../states/fuzz.rs:82-97)."""
    minimum = min(minimum, maximum)
    interval = max(float(minimum), min(float(maximum), interval))
    delta = _fuzz_delta(interval)
    lower = max(minimum, min(maximum, _rust_round_half_away(interval - delta)))
    upper = max(minimum, min(maximum, _rust_round_half_away(interval + delta)))
    if upper == lower and upper > 2 and upper < maximum:  # pragma: no cover
        # Defensive parity with rslib/.../states/fuzz.rs:92-94. Not reachable
        # with our `_fuzz_delta` (which is either 0 below 2.5 or ≥ 1 above) and
        # `_rust_round_half_away`, but mirrored exactly so source-side changes
        # transfer cleanly.
        upper = lower + 1
    return lower, upper


def _review_interval_fuzz(
    raw_interval_days: float,
    anki_card_id: int | None,
    reps: int,
    max_interval: int = 36500,
) -> int:
    """Mirror Anki's ``with_review_fuzz`` bit-exact (rslib/.../states/fuzz.rs:65-77).

    Seed = ``(anki_card_id or 0) + reps`` mod 2^64 (rslib/.../answering/mod.rs:642-647).
    Factor is sampled via ``ChaCha12Rng(seed).random_range(0.0..1.0)`` for ``f32``;
    ``random_range_f32`` mirrors Rust's canonical 24-bit-mantissa formula.

    ``reps`` is the value at grade time (Anki ``card.reps`` *before* the increment).
    For reschedule of an existing graded row, pass ``current_reps - 1`` to recover
    the at-grade seed (Anki ``for_reschedule=true``).
    """
    lower, upper = _constrained_fuzz_bounds(raw_interval_days, 1, max_interval)
    seed = ((anki_card_id or 0) + reps) & 0xFFFFFFFFFFFFFFFF
    factor = random_range_f32(ChaCha12Rng(seed))
    return lower + int(factor * (1 + upper - lower))


# FSRS-5 default parameters (w vector, 19 values)
_DEFAULT_WEIGHTS: tuple[float, ...] = (
    0.4072,  # w0: initial stability for Again
    1.1829,  # w1: initial stability for Hard
    3.1262,  # w2: initial stability for Good
    15.4722,  # w3: initial stability for Easy
    7.2102,  # w4: initial difficulty
    0.5316,  # w5: initial difficulty decay
    1.0651,  # w6: difficulty mean-reversion weight
    0.0589,  # w7: difficulty update weight
    1.5330,  # w8: stability increase factor
    0.1544,  # w9: stability increase decay
    1.0050,  # w10: stability increase R-factor
    1.9767,  # w11: lapse stability factor
    0.0967,  # w12: lapse stability difficulty decay
    0.2573,  # w13: lapse stability S-factor
    2.2930,  # w14: lapse stability R-factor
    0.5100,  # w15: hard penalty
    2.9898,  # w16: easy bonus
    0.5100,  # w17: (unused in v5)
    0.4350,  # w18: (unused in v5)
)

# NO `FACTOR = 19 / 81` HERE ANY MORE. It was a precomputed approximation of the
# power-forgetting-curve factor, superseded when this module moved to computing
# it exactly as `exp(ln(0.9) / decay) - 1` (see `_factor` above and the
# `power_forgetting_curve` note below). Nothing read it, and leaving it in place
# advertised a constant the scheduler does not use — which is exactly the sort of
# thing test_parity_fsrs_f32.py's prose warns a reader to check when hunting an
# op-order/FACTOR divergence.


@dataclass(frozen=True)
class FSRSParams:
    """FSRS scheduling parameters (weights + desired retention).

    Supports FSRS-5 (19 weights) and FSRS-6 (21 weights).
    ``decay`` and ``version`` are derived from the weight count.
    """

    weights: tuple[float, ...]
    desired_retention: float = 0.9
    decay: float = 0.5
    version: int = 5
    maximum_review_interval: int = 36500

    def __post_init__(self) -> None:
        n = len(self.weights)
        if n == 19:
            object.__setattr__(self, "decay", 0.5)
            object.__setattr__(self, "version", 5)
        elif n == 21:
            object.__setattr__(self, "decay", self.weights[20])
            object.__setattr__(self, "version", 6)
        else:
            raise ValueError(f"FSRSParams requires 19 (FSRS-5) or 21 (FSRS-6) weights, got {n}")


DEFAULT_FSRS5_PARAMS = FSRSParams(weights=_DEFAULT_WEIGHTS)


def _forgetting_curve(elapsed_days: float, stability: float, decay: float = -0.5) -> float:
    """Retrievability at elapsed_days given stability and decay (f32, fsrs-rs op order).

    Mirrors fsrs-rs ``Model::power_forgetting_curve`` (model.rs) bit-exact:
        factor = exp(ln(0.9) / decay) - 1
        retrievability = (t / s * factor + 1)^decay
    The 19/81 constant TT used was a precomputed approximation of the same factor
    that diverges at f32 ULP precision (≈1e-7), enough to flip 4dp rounding.
    """
    e = _F32(elapsed_days)
    s = _F32(stability)
    d = _F32(decay)
    factor = _fsrs_factor_f32(decay)
    return float(np.power(e / s * factor + 1, d))


def is_day_level_last_review(last_review: datetime | date) -> bool:
    """True when *last_review* is `parse_fsrs_data`'s day-level marker.

    A midnight-UTC timestamp (or a bare ``date``) means the value was
    reconstructed day-level from ``due - ivl`` because Anki's ``cards.data``
    had no ``lrt`` — it is NOT a real grade time. TT-native grades always
    stamp ``datetime.now(UTC)`` (sub-second precision), so a genuine grade
    landing exactly on midnight is the same vanishing-probability tradeoff
    the R-branch select below already accepts.

    Shared by `_elapsed_days_for_fsrs` (integer-vs-fractional elapsed branch)
    and sync's `_tt_memory_newer` recency guard (Layer 72: a round-tripped
    day-level value can postdate Anki's real lrt by up to 24h and must not
    read as "TT graded later").
    """
    if isinstance(last_review, datetime):
        return (
            last_review.hour == 0
            and last_review.minute == 0
            and last_review.second == 0
            and last_review.microsecond == 0
        )
    return True


def _day_level_elapsed_days(
    last_review: datetime, ref_now: datetime, col_crt: int, rollover_hour: int = ANKI_ROLLOVER_HOUR
) -> int:
    """Days from a day-level ``last_review`` marker to Anki's today, at *ref_now*.

    Asymmetric ON PURPOSE — the two terms answer different questions. `today` is
    "which study day is it now?", which is Anki's local calendar-date rule
    (`anki_today_col_day`). `review` is "decode the day-level marker
    `_compute_last_review` wrote", and that marker is constructed to invert
    `compute_anki_day_index` exactly, yielding `due_raw - ivl` — the very col-day
    Anki recorded.

    Using `compute_anki_day_index` for the `today` term made this a day too large
    whenever col.crt's time-of-day was not the rollover hour in the reader's zone:
    a real 4 AM-local crt put the skew at `[local midnight, 04:00)` daily, and
    CI's TZ=UTC read of a UTC-5 collection put it at `[04:00, 05:00)` UTC. That
    was fixed for queue-sort R on 2026-09-03 (anki-gates, Anki=127 vs TT=126) and
    missed in the grade-time twin, which carried its own copy of this branch
    until main's CI went red at 00:54 UTC on 2026-10-03 (tunatale-46js). One
    helper, so the two cannot drift apart again.
    """
    today_col_day = anki_today_col_day(col_crt, ref_now)
    review_col_day = compute_anki_day_index(col_crt, rollover_hour, last_review)
    return max(0, today_col_day - review_col_day)


def _elapsed_days_for_fsrs(
    last_review: datetime | date | None,
    ref_now: datetime,
    col_crt: int | None = None,
    rollover_hour: int = ANKI_ROLLOVER_HOUR,
) -> float:
    """Mirror Anki's `extract_fsrs_retrievability` dual branch for elapsed time.

    Anki's lapse + recall stability formulas both feed off `delta_t = now - lrt`
    in fractional days when `cards.data.lrt` is present (FSRS-effective last
    review timestamp), and fall back to integer `today_col_day - (due - ivl)`
    when it isn't.

    TT mirrors via the marker `parse_fsrs_data` sets: midnight UTC `last_review`
    = day-level fallback (no lrt was present); any sub-day component = lrt was
    present and `last_review` carries it.

    The same dual-branch logic also lives in `compute_retrievability` for R-asc
    sort.

    Layer 45: when *col_crt* is provided and the day-level branch is taken,
    compute elapsed as ``today_col_day - review_col_day`` with
    :func:`_day_level_elapsed_days`, shared with the grade-time twin. When
    *col_crt* is ``None`` (pre-sync, no cache), fall back to
    UTC-date subtraction (the legacy behavior, preserved for backward compat).
    """
    if last_review is None:
        return 0.0
    if isinstance(last_review, datetime):
        is_day_level = is_day_level_last_review(last_review)
        if is_day_level and col_crt is not None:
            return _day_level_elapsed_days(last_review, ref_now, col_crt, rollover_hour)
        if is_day_level:
            return max(0, (ref_now.date() - last_review.date()).days)
        return max(0.0, (ref_now - last_review).total_seconds() / 86400.0)
    # `last_review` is a date (no time-of-day at all) — day-level by definition.
    return max(0, (ref_now.date() - last_review).days)


def _grade_elapsed_days(
    last_review: datetime | date | None,
    ref_now: datetime,
    col_crt: int | None = None,
    rollover_hour: int = ANKI_ROLLOVER_HOUR,
) -> int:
    """Layer 50: grade-time ``days_elapsed`` is INTEGER col-day diff.

    Mirrors Anki's answering path: ``next_day_at.elapsed_days_since(lrt)``
    (``rslib/.../scheduler/answering/mod.rs:480-487``), which is u64
    integer division by 86400 (``rslib/.../timestamp.rs:31``). Anki uses
    INTEGER regardless of whether ``cards.data.lrt`` carries sub-day
    precision — the dual fractional/integer branch lives only in
    ``extract_fsrs_retrievability`` (queue-sort R), NOT in the answering
    flow that drives stability_after_success / stability_after_failure.

    Layer 50 finding (2026-05-22 Stage 3b empirical measurement): TT was
    routing grade-time R through ``_elapsed_days_for_fsrs``, which returns
    fractional days for sub-day-precise ``last_review``. This produced
    systematic ~5-7% stability drift on every REVIEW grade. Switching to
    integer col-day diff gave bit-exact match across all 65 single
    REVIEW→REVIEW passing grades in the snapshots.

    Keep ``_elapsed_days_for_fsrs`` for queue-sort R (Layer 11/15 dual
    branch) — that path matches Anki's ``extract_fsrs_retrievability``,
    which IS fractional when lrt is present.
    """
    if last_review is None:
        return 0
    if isinstance(last_review, datetime):
        if col_crt is not None:
            if is_day_level_last_review(last_review):
                # No `lrt` in cards.data — `last_review` is the synthetic marker
                # `_compute_last_review` writes from `due - ivl`, not a real
                # review time.
                #
                # Measured against real Anki (4 stabilities x 4 ratings, twice):
                # with no lrt Anki takes elapsed from the card's LAST REVLOG
                # ENTRY, and falls back to `stability_short_term` (elapsed=0)
                # only when the card has no revlog at all. Both matched to six
                # significant figures. So TT's `due - ivl` agrees with Anki
                # exactly while the card is untouched — the interval IS the gap
                # since the last review — and disagrees after anything that moves
                # `due` without a review: set_due_date, a manual reschedule, an
                # interval edit.
                #
                # ⚠️ An earlier probe concluded Anki always uses short_term here.
                # That was an artifact of a fixture card with NO revlog, which
                # cannot occur in a real collection: a review card has review
                # history by definition. The widened measurement is in
                # tests/test_parity_no_lrt_elapsed.py, which pins both branches.
                #
                # Left as `due - ivl` deliberately. Following the revlog would
                # mean a per-card revlog query on the sync read path and would
                # rewrite `last_review` for every such card, which
                # `_direction_differs` turns into a push. Measured against the
                # real databases: 2 of 3030 review rows are in this branch at
                # all (tunatale-r5d1.4).
                return _day_level_elapsed_days(last_review, ref_now, col_crt, rollover_hour)
            # Real sub-day `lrt`. Anki measures from the NEXT rollover, as a
            # DURATION — `next_day_at.elapsed_days_since(lrt)` — which is neither
            # of TT's day-index domains. Using the index domain on both endpoints
            # (pre-fix) cancels the crt-offset skew only while both sit on the
            # same side of `[local midnight, 04:00)`; when exactly one is inside,
            # it is off by a full day and the resulting stability by 8-9%.
            #
            # Layer 50 was not wrong to call this path bit-exact — its 65 grades
            # simply never had an endpoint in the band. Same shape as the CI
            # measurement that started all this: a sample that misses a one-hour
            # window looks like proof the window does not exist.
            next_day_at = local_next_rollover(ref_now)
            return max(0, int((next_day_at - last_review).total_seconds()) // 86400)
        return max(0, (ref_now.date() - last_review.date()).days)
    return max(0, (ref_now.date() - last_review).days)


def review_interval_for_due(
    last_review: datetime | date | None,
    days_from_today: int,
    col_crt: int | None = None,
    now: datetime | None = None,
) -> int | None:
    """``cards.ivl`` for a review card whose due date is being set by hand or by a push.

    Anki's own Set Due Date keeps the interval meaning "last review to due date":
    it writes the days elapsed since the last review plus the days from today
    (rslib ``Card::set_due_date``), with the elapsed days measured as its
    answering path measures them — which is ``_grade_elapsed_days``. For a grade
    pushed on the day it was made that is just the days from today; pushed three
    days later, it is still the interval the grade scheduled.

    Returns None when there is no last review to count from. Floored at 1, as a
    review card's interval always has been on this path. Pinned against the
    binary by tests/test_parity_set_due_date_interval.py.
    """
    if last_review is None:
        return None
    elapsed = _grade_elapsed_days(last_review, now if now is not None else datetime.now(tz=UTC), col_crt)
    return max(1, elapsed + days_from_today)


def compute_retrievability(
    direction_state: DirectionState,
    today: date,
    now: datetime | None = None,
    desired_retention: float = 0.9,
    decay: float = -0.5,
    col_crt: int | None = None,
) -> float:
    """Return retrievability (0-1) for a direction_state.

    Null stability or null last_review → return ``desired_retention``.
    Empirically Anki places review cards with no memory_state (``data='{}'``) at
    the R-asc position that ``desired_retention`` would occupy, not at the
    SQLite NULLs-first head. The 0.9 default mirrors Anki's app-level default
    when no deck-config value is cached.

    Mirrors Anki's `extract_fsrs_retrievability` (rslib storage/sqlite.rs):
      - When cards.data has `lrt` (FSRS-effective last-review timestamp,
        precise to seconds), Anki uses `now - lrt` in seconds → fractional days.
        TT detects this via a non-midnight time-of-day on `last_review`.
      - When cards.data lacks `lrt` (older cards / pre-FSRS migration), Anki
        falls back to `(today_col_day - (due - ivl)) * 86400` → INTEGER days.
        TT mirrors via `(today - last_review.date()).days` when last_review
        is at midnight UTC (the marker that `parse_fsrs_data` set day-level).
    Using fractional days for non-lrt cards produced a slightly smaller R than
    Anki (e.g. 0.706 vs 0.723), flipping R-asc order against Anki's.
    """
    stability = direction_state.stability
    last_review = direction_state.last_review
    if stability is None or last_review is None:
        return desired_retention
    if isinstance(last_review, datetime):
        ref_now = now if now is not None else datetime.now(UTC)
        elapsed = _elapsed_days_for_fsrs(last_review, ref_now, col_crt=col_crt)
    else:
        elapsed = max(0, (today - last_review).days)
    return _forgetting_curve(elapsed, stability, decay)


def _next_interval(stability: float, desired_retention: float, decay: float = -0.5) -> int:
    """Days until next review at the given desired_retention (f32, fsrs-rs op order)."""
    s = _F32(stability)
    dr = _F32(desired_retention)
    d = _F32(decay)
    factor = _fsrs_factor_f32(decay)
    interval = float(s / factor * (np.power(dr, 1 / d) - 1))
    return max(1, min(_rust_round_half_away(interval), 36500))


def stability_for_interval(target_interval: int, desired_retention: float, decay: float = -0.5) -> float:
    """Inverse of _next_interval: return the stability that yields target_interval.

    Algebraic inverse of ``_next_interval``, using f32 throughout for consistency:
        stability = target_interval * factor / (dr^(1/decay) - 1)
    """
    dr = _F32(desired_retention)
    d = _F32(decay)
    factor = _fsrs_factor_f32(decay)
    return float(_F32(target_interval) * factor / (np.power(dr, 1 / d) - 1))


def _minimum_review_fuzz_interval(interval: float, previous_interval: int, maximum_interval: int) -> int:
    """Port of Anki 26.08+ ``minimum_review_fuzz_interval`` (rslib/.../states/fuzz.rs).

    The floor a passing review's fuzz may not go below, from the previously
    scheduled interval: one more than it once the rounded interval has grown
    past it; the previous interval itself while it is still inside the fuzz
    range (so fuzz cannot shrink an interval that barely grew); otherwise 0
    (the interval shrank, e.g. after an FSRS parameter or retention change).

    It replaced ``greater_than_last``, which had only the first and last
    branches. That older rule left a review answered on the day its card
    graduated a day short (tunatale-4vik, Layer 106). AnkiDroid's older backend
    still runs ``greater_than_last``; TT mirrors desktop.
    """
    rounded = _rust_round_half_away(interval)
    _, upper = _constrained_fuzz_bounds(interval, 1, maximum_interval)
    if rounded > previous_interval:
        return previous_interval + 1
    if previous_interval <= upper:
        return previous_interval
    return 0


def _passing_intervals_with_fuzz(
    raw_hard: float,
    raw_good: float,
    raw_easy: float,
    scheduled_days: int,
    anki_card_id: int | None,
    reps: int,
    max_interval: int = 36500,
    *,
    load_balancer: object | None = None,
    note_id: int | None = None,
) -> tuple[int, int, int]:
    """Mirror Anki's interleaved cascade + fuzz pipeline (Layer 51).

    Anki's ``passing_fsrs_review_intervals`` (rslib/.../states/review.rs:178-211)
    computes for each rating in (hard, good, easy) order:
        ``minimum = max(minimum_review_fuzz_interval(raw_i, scheduled_days), prev_fuzzed + 1)``
        ``result_i = with_review_fuzz(raw_i_float, minimum, max_interval)``

    The same ``fuzz_factor`` (sampled once via ``ChaCha12Rng(card.id + reps)``)
    is reused across all three ratings — ``ctx.fuzz_factor`` is set once per
    ``card_state_updater`` (rslib/.../answering/mod.rs:92, 517) and then
    threaded into each ``with_review_fuzz`` call.

    Pre-Layer-51, TT applied ``_constrain_passing_intervals`` as a pure-integer
    cascade first, then ``_review_interval_fuzz`` with ``minimum=1`` on the
    chosen rating's cascade output. The cascade floor was thus NOT carried into
    the fuzz lower bound — for low ChaCha factors, fuzz could drop the
    interval back below the cascade floor. Produced systematic off-by-1-day
    drift in 34/65 single-grade REVIEW→REVIEW cases (Stage 3b 2026-05-22
    measurement, post Layer 50). Anki bit-exact across all 65 with this fix.
    """
    seed = ((anki_card_id or 0) + reps) & 0xFFFFFFFFFFFFFFFF
    factor = random_range_f32(ChaCha12Rng(seed))

    def _fuzz(interval_raw: float, minimum: int) -> int:
        # Anki's `with_review_fuzz` (fuzz.rs:36-42) tries the load balancer first
        # and only falls back to pure fuzz when it's absent / out of range.
        if load_balancer is not None:
            balanced = load_balancer.find_interval(interval_raw, minimum, max_interval, seed, note_id)
            if balanced is not None:
                return balanced
        lower, upper = _constrained_fuzz_bounds(interval_raw, minimum, max_interval)
        return lower + int(factor * (1 + upper - lower))

    hard_min = max(_minimum_review_fuzz_interval(raw_hard, scheduled_days, max_interval), 1)
    hard = _fuzz(raw_hard, hard_min)
    good_min = max(_minimum_review_fuzz_interval(raw_good, scheduled_days, max_interval), hard + 1)
    good = _fuzz(raw_good, good_min)
    easy_min = max(_minimum_review_fuzz_interval(raw_easy, scheduled_days, max_interval), good + 1)
    easy = _fuzz(raw_easy, easy_min)
    return (hard, good, easy)


def _next_interval_raw(stability: float, desired_retention: float, decay: float = -0.5) -> float:
    """Raw FSRS interval (Layer 51, f32, fsrs-rs op order). Layer 48's ``_next_interval``
    rounds to integer for the cascade path; Anki passes the *float* interval into
    ``with_review_fuzz`` so the fuzz_delta computation uses unrounded input.
    """
    s = _F32(stability)
    dr = _F32(desired_retention)
    d = _F32(decay)
    factor = _fsrs_factor_f32(decay)
    return float(s / factor * (np.power(dr, 1 / d) - 1))


def _graduation_intervals_with_fuzz(
    raw_hard: float,
    raw_good: float,
    raw_easy: float,
    anki_card_id: int | None,
    reps: int,
    max_interval: int = 36500,
    *,
    load_balancer: object | None = None,
    note_id: int | None = None,
) -> tuple[int, int, int]:
    """Mirror Anki's graduation fuzz pipeline (Layer 52).

    Anki's LEARNING/RELEARNING graduation (rslib/.../states/learning.rs:86-178
    and relearning.rs:104-184) does NOT apply the passing-review cascade. Each
    rating's fuzz call uses ``minimum=1`` directly:

        hard = with_review_fuzz(round(raw_hard).max(1.0), 1, max)
        good = with_review_fuzz(round(raw_good).max(1.0), 1, max)
        # EASY is the only rating that floors against good:
        good_for_easy = with_review_fuzz(raw_good, 1, max)  # float interval
        easy = with_review_fuzz(round(raw_easy).max(1.0), good_for_easy + 1, max)

    Note the EASY-only asymmetry: it computes a SEPARATE good_for_easy using
    the FLOAT raw_good (NOT rounded), then uses good_for_easy + 1 as the floor
    for EASY. The chosen-rating GOOD output still uses the rounded raw_good.

    All four fuzz calls reuse the same ``ChaCha12Rng(card.id + reps)`` factor.

    Pre-Layer-52 TT routed graduation through ``_passing_intervals_with_fuzz``
    (with ``scheduled_days=0``), applying the passing-review cascade
    (``good_min = max(gtl, hard_fuzzed + 1)``). For graduation scenarios where
    hard_fuzzed + 1 > 1 AND the fuzz factor would otherwise place good below
    that floor, TT shifted good up by +1 day. Surfaced via the multi-grade
    drill (2026-05-23): 28/40 REVIEW→AGAIN→GOOD-graduation cases showed
    systematic +1 day relative to Anki's stored ``cards.ivl``.
    """
    seed = ((anki_card_id or 0) + reps) & 0xFFFFFFFFFFFFFFFF
    factor = random_range_f32(ChaCha12Rng(seed))

    def _fuzz(interval_in: float, minimum: int) -> int:
        if load_balancer is not None:
            balanced = load_balancer.find_interval(interval_in, minimum, max_interval, seed, note_id)
            if balanced is not None:
                return balanced
        lower, upper = _constrained_fuzz_bounds(interval_in, minimum, max_interval)
        return lower + int(factor * (1 + upper - lower))

    # HARD: round(raw_hard).max(1.0), min=1
    hard = _fuzz(max(1.0, float(_rust_round_half_away(raw_hard))), 1)
    # GOOD (chosen-rating): round(raw_good).max(1.0), min=1
    good = _fuzz(max(1.0, float(_rust_round_half_away(raw_good))), 1)
    # EASY: floor against good_for_easy = fuzz(raw_good_float, min=1).
    # NOTE: this good_for_easy uses the FLOAT raw_good (not rounded); differs
    # from the chosen-rating GOOD output above. Both reuse the same factor.
    good_for_easy = _fuzz(raw_good, 1)
    easy = _fuzz(max(1.0, float(_rust_round_half_away(raw_easy))), good_for_easy + 1)
    return (hard, good, easy)


def _due_moved_by_tt_since_sync(prev: DirectionState, col_crt: int) -> bool:
    """Whether a TT grade moved this review card's due after the last sync read
    ``anki_due`` (tunatale-byzl, PR #563 review F4).

    Only sync writes ``anki_due``, so after a TT grade it names the pre-grade due
    while ``due_at`` holds the new one. ``dirty_fsrs`` also marks rows TT changed
    without regrading (an unsuspend); for those, and for every clean row, the
    pull wrote ``due_at`` as the representative of ``anki_due``, so both branches
    of ``_scheduled_days_for_grade`` agree (both decode the last answer's day the
    same way since review F1 of PR #564). The due comparison keeps such rows on
    Anki's own value. A row graded during a push stays dirty (Layer 99) and is
    read here as TT's.
    """
    return prev.dirty_fsrs and col_day_for_review_due_at(col_crt, prev.due_at) != prev.anki_due


def _scheduled_days_for_grade(prev: DirectionState, col_crt: int | None) -> int:
    """Layer 51 (companion to interleaved fuzz). Mirror Anki's ``ReviewState
    .scheduled_days = card.interval`` (rslib/.../answering/current.rs:107):
    the previous-grade chosen interval, used as the floor input for the
    cascade.

    TT doesn't store ``ivl`` separately. The reconstruction is
    ``anki_due - col_day(last_review)``, where the last answer's day is counted
    in the index domain for the pull's day marker and on Anki's study day for a
    real answer time (PR #564 review F1). With ``anki_due`` available (synced),
    this matches ``card.ivl`` at sync time.

    Pre-Layer-51 used ``(prev.due_at - prev.last_review).days``. That formula
    truncates ~32 hours to 1 day for sub-day-precise lrt + Layer 49's 04:00
    UTC due_at anchor — off by 1 for every sub-day-precise card. Fine before
    Layer 51 (cascade floor wasn't carried into fuzz), bad after.

    Fallback when ``anki_due`` is unset (TT-only state pre-sync), or stale
    because a TT grade moved the due since the last sync: the due is
    TT's own representative (``review_due_at_for_col_day``), so with ``col_crt``
    it is counted in col_days from the grade's study day; without one, the
    legacy timestamp-diff.
    """
    if prev.last_review is None:
        return 0
    lr = (
        prev.last_review
        if isinstance(prev.last_review, datetime)
        else datetime.combine(prev.last_review, time(0, 0), tzinfo=UTC)
    )
    if col_crt is not None:
        # The study day of the last answer. The pull's midnight-UTC day marker
        # decodes only in the index domain (it is that function's inverse); a real
        # answer time (Anki's lrt, or TT's own grade) is counted as Anki counts
        # today. The index domain read one made in [local midnight, 04:00) a day
        # late, a floor one short of card.ivl (PR #564 review F1).
        review_col_day = (
            compute_anki_day_index(col_crt, 4, lr)
            if is_day_level_last_review(prev.last_review)
            else anki_today_col_day(col_crt, lr)
        )
    if col_crt is not None and prev.anki_due is not None and not _due_moved_by_tt_since_sync(prev, col_crt):
        return max(0, prev.anki_due - review_col_day)
    if col_crt is not None:
        # Graded in TT, not synced yet: the due is TT's own day-level
        # representative, so count col_days on it (tunatale-ux66.6). A
        # wall-clock floor to it was a day short for a real 04:00-local crt.
        # A synced card graded in TT lands here too (tunatale-byzl): its
        # anki_due is the pre-grade value until the next sync writes it.
        return max(0, col_day_for_review_due_at(col_crt, prev.due_at) - review_col_day)
    return max(0, (prev.due_at - lr).days)


def _round_to_places_f32(value: float, decimal_places: int) -> float:
    """Mirror Rust's ``round_to_places`` rounding direction bit-exact
    (rslib/src/storage/card/data.rs:80-83):
        value = (value * 10^dp).round() / 10^dp  — in f32, with half-away-from-zero.

    NOT equivalent to Python's ``round(x, n)``: (a) f32 multiplication by 10^dp can
    introduce ULPs that tip the rounding direction; (b) Rust's ``f32::round`` is
    half-away-from-zero, Python/numpy is banker's. Both differences flip exact-tie
    boundary cases (.5 in the scaled domain) by 1 ULP at 4dp storage precision.

    Returns the clean Python-float 4dp representation (matches what serde_json
    serializes Anki's f32 ``cards.data.s`` as, and what the oracle's ``round(s, n)``
    surfaces). Skips storing the f32-widened bits like 0.002400000113993883.
    """
    factor_f32 = _F32(10) ** _F32(decimal_places)
    scaled = _F32(value) * factor_f32
    # Rust's f32::round = half-away-from-zero. Implement via floor(x + 0.5) / ceil(x - 0.5).
    rounded = np.floor(scaled + _F32(0.5)) if scaled >= 0 else np.ceil(scaled - _F32(0.5))
    # Collapse f32-widened result (e.g. 28.70050048828125) to clean f64 4dp (28.7005)
    # to match Anki's JSON-roundtripped value on the read side.
    return round(float(rounded / factor_f32), decimal_places)


# fsrs-rs clamps every post-grade stability to [S_MIN, S_MAX] inside Model::step
# (model.rs:178 `stability: new_s.clamp(S_MIN, S_MAX)`); constants live in
# fsrs-rs/src/simulation.rs:41-42. The lower bound is reachable — the lapse
# formula's own floor (`new_s / exp(w17*w18)`) drops below 0.001 near the
# minimum-stability regime — so an Again on a floor card must clamp up to S_MIN
# rather than store a sub-floor value (Layer 63). The upper bound is effectively
# unreachable in practice but mirrored for faithfulness.
_S_MIN = 0.001
_S_MAX = 36500.0


def _clamp_stability(s: float) -> float:
    """Clamp stability to ``[S_MIN, S_MAX]`` in f32, matching fsrs-rs ``step``."""
    return float(min(_F32(_S_MAX), max(_F32(_S_MIN), _F32(s))))


def _quantize_stability(s: float) -> float:
    return _round_to_places_f32(s, 4)


def _quantize_difficulty(d: float) -> float:
    return _round_to_places_f32(d, 3)


def _init_stability(rating: Rating, w: tuple[float, ...]) -> float:
    return w[rating.value - 1]


def _init_difficulty(rating: Rating, w: tuple[float, ...]) -> float:
    w32 = _w32(w)
    d = w32[4] - np.exp(w32[5] * (rating.value - 1)) + 1
    return float(max(_F32(1.0), min(_F32(10.0), d)))


def _next_difficulty(d: float, rating: Rating, w: tuple[float, ...]) -> float:
    # Mirrors fsrs-rs (model.rs) bit-exact: next_difficulty → mean_reversion → clamp.
    # Op order pinned to fsrs-rs's `linear_damping = (-old_d + 10.0) * (delta_d / 9.0)`:
    # the delta_d / 9 step happens BEFORE multiplying by (10 - d), not after. The
    # alternative `(10 - d) / 9 * delta_d` shifts the f32 result by 1 ULP for
    # certain (d, rating) pairs (e.g. d=5.0 HARD/EASY).
    # init_difficulty(EASY) is called unclamped from mean_reversion — only the
    # final post-mean-reversion result is clamped.
    w32 = _w32(w)
    d32 = _F32(d)
    delta_d = -w32[6] * (rating.value - 3)
    next_d = d32 + (-d32 + 10) * (delta_d / 9)
    easy_init = w32[4] - np.exp(w32[5] * (Rating.EASY.value - 1)) + 1
    next_d = w32[7] * (easy_init - next_d) + next_d
    return float(max(_F32(1.0), min(_F32(10.0), next_d)))


def _next_stability_recall(d: float, s: float, r: float, rating: Rating, w: tuple[float, ...]) -> float:
    # Mirrors fsrs-rs `stability_after_success` bit-exact (model.rs):
    #   last_s * (exp(w[8]) * (-d + 11) * s^(-w[9]) * (exp((-r + 1) * w[10]) - 1) * hp * eb + 1)
    w32 = _w32(w)
    d32, s32, r32 = _F32(d), _F32(s), _F32(r)
    hard_penalty = w32[15] if rating == Rating.HARD else _F32(1.0)
    easy_bonus = w32[16] if rating == Rating.EASY else _F32(1.0)
    return float(
        s32
        * (
            np.exp(w32[8])
            * (-d32 + 11)
            * np.power(s32, -w32[9])
            * (np.exp((-r32 + 1) * w32[10]) - 1)
            * hard_penalty
            * easy_bonus
            + 1
        )
    )


def _next_stability_lapse(d: float, s: float, r: float, w: tuple[float, ...]) -> float:
    # Mirrors fsrs-rs `stability_after_failure` bit-exact (model.rs:91-105):
    #   new_s = w[11] * d^(-w[12]) * ((s+1)^w[13] - 1) * exp((-r + 1) * w[14])
    #   new_s_min = s / exp(w[17] * w[18])
    #   return min(new_s, new_s_min)  -- the ceiling caps overshoot for low-s
    # cards (surfaced as Layer 42 via the test_parity_fsrs_schedule harness).
    w32 = _w32(w)
    d32, s32, r32 = _F32(d), _F32(s), _F32(r)
    new_s = w32[11] * np.power(d32, -w32[12]) * (np.power(s32 + 1, w32[13]) - 1) * np.exp((-r32 + 1) * w32[14])
    new_s_min = s32 / np.exp(w32[17] * w32[18])
    return float(min(new_s, new_s_min))


def _stability_short_term(last_s: float, rating: Rating, params: FSRSParams) -> float:
    """FSRS short-term stability update for same-day grades (f32 throughout).

    Mirrors ``model.rs`` in fsrs-rs:
      ``sinc = exp(w[17] * (rating - 3 + w[18])) * last_s^(-w[19])``
      ``if rating >= 2: sinc = max(sinc, 1.0)``
      ``new_s = last_s * sinc``

    For FSRS-5 the ``last_s^(-w[19])`` term vanishes (``w[19]`` effectively 0).
    For FSRS-6 ``w[19]`` is a learned parameter.

    ⚠️ The clamp covers HARD as of 2026-08-31 — it read ``rating >= 3`` until
    then, so a same-day HARD grade could DECREASE stability. Upstream fsrs made
    ``SInc(Hard)`` non-decreasing, and desktop Anki adopted it in **26.08.1**;
    26.05 still had the old behaviour. Since TT mirrors the Anki we sync with
    (``.claude/rules/anki-queue-parity.md``, "trust the binary"), this moved when
    the pin moved, not before.

    Derived from the oracle rather than from the upstream diff. Anki 26.08.1
    returns EXACTLY ``last_s`` for HARD at every probed state — 0.5, 2.0, 10.0
    (at d=4 and d=8), 100.0, 365.0 — while ``again``/``good``/``easy`` are
    bit-identical between 26.05 and 26.08.1. That is ``max(sinc, 1.0)`` binding
    for HARD, because FSRS-5's HARD ``sinc`` is always < 1.

    Note the clamp is on ``sinc``, not on the result: under FSRS-6 a large
    ``w[19]`` can push HARD's ``sinc`` above 1, and then it applies unchanged.
    AGAIN is deliberately still unclamped — a lapse must be able to reduce
    stability.
    """
    w32 = _w32(params.weights)
    last_s32 = _F32(last_s)
    w19 = w32[19] if params.version == 6 else _F32(0.0)
    sinc = np.exp(w32[17] * (rating.value - 3 + w32[18])) * np.power(last_s32, -w19)
    if rating.value >= 2:
        sinc = max(sinc, _F32(1.0))
    return float(last_s32 * sinc)


def _next_stability_for_grade(
    prev: DirectionState,
    rating: Rating,
    last_review_dt: datetime,
    params: FSRSParams,
    col_crt: int | None,
) -> float:
    """FSRS memory-state stability update for a card with prior FSRS state.

    Mirrors fsrs-rs ``step`` (``model.rs:159-166``): the ``stability_short_term``
    override applies ONLY when ``delta_t == 0`` (a same-day grade); for
    ``delta_t > 0`` the memory state routes through ``stability_after_success``
    (passing) or ``stability_after_failure`` (AGAIN) with the actual
    retrievability. The update is purely a function of ``(delta_t, rating)`` and
    is identical whether the card stays in a learning step or graduates — so
    both ``_schedule_with_steps`` and ``_graduate_to_review`` call this.

    Layer 57 fix: graduation/step paths previously hard-coded
    ``_stability_short_term`` (assuming sub-day learning steps are always
    same-day), which landed ~9x low when a learning card graduated on a LATER
    day (the poletje compare-soak finding: interday EASY graduation).
    ``delta_t`` is the integer col-day diff (Layer 50's ``_grade_elapsed_days``),
    matching Anki's answering-path ``next_day_at.elapsed_days_since(lrt)``.
    """
    w = params.weights
    last = prev.last_review or last_review_dt
    elapsed = _grade_elapsed_days(last, last_review_dt, col_crt=col_crt)
    if elapsed == 0:
        raw = _stability_short_term(prev.stability, rating, params)
    else:
        r = _forgetting_curve(elapsed, prev.stability, -params.decay)
        if rating == Rating.AGAIN:
            raw = _next_stability_lapse(prev.difficulty, prev.stability, r, w)
        else:
            raw = _next_stability_recall(prev.difficulty, prev.stability, r, rating, w)
    # fsrs-rs Model::step clamps the post-grade stability to [S_MIN, S_MAX]
    # (model.rs:178) regardless of which formula produced it (Layer 63).
    return _clamp_stability(raw)


def _parse_left(left: int | None) -> int:
    """Decode Anki's `cards.left` to total_remaining steps.

    Anki stores left as `today_left * 1000 + total_remaining`. Only the low 3
    digits drive the state machine — `Card::remaining_steps()` in
    rslib/src/card/mod.rs:218 always returns `self.remaining_steps % 1000`.
    The high digits are a queue-bookkeeping count for "how many more times
    today" and don't change which learn step the card is on.

    Returns 0 for None / 0, which the caller treats as "no left tracked yet"
    (typically a fresh entry, normalized to total_steps = full count).
    """
    if not left:
        return 0
    return left % 1000


def _pack_left(total_remaining: int) -> int:
    """Encode total_remaining steps into Anki's `cards.left` format.

    Modern Anki writes the count directly (no `today_left` prefix); the legacy
    `today_left * 1000 + total_remaining` form is still accepted on read but
    not produced. Anki's `Card.remaining_steps % 1000` decodes both.
    """
    return total_remaining


_DAY_SECS = 86_400


def _step_secs(minutes: float) -> int:
    """Anki's ``to_secs``: a step in minutes to whole seconds, ``(v * 60.0) as u32`` (states/steps.rs).

    The multiply is f32, as Anki's is, and the steps TT holds are the deck config's f32
    values: a 50 s step is 0.8333333135 min, which f64 multiplies to 49.9999988 and
    truncates to 49, where f32 rounds the product to 50.0.
    """
    return int(np.float32(minutes) * np.float32(60.0))


def _maybe_round_in_days(secs: int) -> int:
    """Anki's ``maybe_round_in_days`` (states/steps.rs): past one day, round to whole days.

    Applied only to the Hard-on-first-step delay. ``f32::round`` rounds half away
    from zero, so 1.5 days becomes 2.
    """
    if secs > _DAY_SECS:
        return math.floor(secs / _DAY_SECS + 0.5) * _DAY_SECS
    return secs


def learning_step_delay_secs(steps: list[float], left: int | None, rating: Rating) -> int | None:
    """The unfuzzed delay Anki's ``LearningSteps`` gives *rating* on a card at *left* (pre-answer).

    Mirrors states/steps.rs: Again is the first step; Hard is the current step, except
    on the first step, where it is the average of the first two steps or, with one
    step, 50% more than it but at most a day more, either way rounded to whole days
    past a day; Good is the next step, None when it graduates. The step index strips
    Anki's ``today_left`` thousands and clamps into range (``get_index``). The fuzz
    Anki adds to the card's due (``_learning_step_fuzz_seconds``) is not in it.
    """
    total = len(steps)
    if not total:
        return None
    idx = min(max(total - _parse_left(left), 0), total - 1)
    if rating == Rating.AGAIN:
        return _step_secs(steps[0])
    if rating == Rating.HARD:
        current = _step_secs(steps[idx])
        if idx > 0:
            return current
        if total > 1:
            return _maybe_round_in_days((current + _step_secs(steps[1])) // 2)
        return _maybe_round_in_days(min(current * 3 // 2, current + _DAY_SECS))
    if idx + 1 < total:
        return _step_secs(steps[idx + 1])
    return None


def scheduled_step_secs(steps: list[float], left: int | None, last_rating: int | None) -> int | None:
    """The unfuzzed delay a (re)learning card at *left* was last scheduled with.

    Anki keeps it as ``LearnState.scheduled_secs``; TT reads it back from the state the
    answer left: ``left`` names the step, and ``last_rating`` says whether it was the
    Hard delay (an Again or a Good lands on the step's own delay). None when there is
    no ``left`` to read or no steps.
    """
    if not left or not steps:
        return None
    if last_rating == Rating.HARD.value:
        return learning_step_delay_secs(steps, left, Rating.HARD)
    total = len(steps)
    return _step_secs(steps[min(max(total - _parse_left(left), 0), total - 1)])


def secs_until_rollover(now: datetime) -> int:
    """Anki's ``secs_until_rollover``: whole seconds from *now* to the next day cutoff (answering/mod.rs)."""
    return int(local_next_rollover(now).timestamp()) - int(now.timestamp())


def revlog_secs_interval(secs: int, until_rollover: int | None) -> int:
    """A (re)learning delay as Anki's revlog writes it: ``maybe_as_days`` then ``as_revlog_interval``.

    A delay that reaches the next day cutoff is written in days, ``(secs - until) //
    86400 + 1``; a shorter one as negative seconds (states/interval_kind.rs). With no
    answer time to measure from (*until_rollover* None), it stays in seconds.
    """
    if until_rollover is not None and secs >= until_rollover:
        return (secs - until_rollover) // _DAY_SECS + 1
    return -secs


def _grade_prior_state(prev: DirectionState, new_state: SRSState) -> SRSState:
    """Compute `prior_state` for a graded direction.

    Sticky-NEW semantic: when a card was introduced today
    (`prior_state='new'` set by sync's NEW→graded transition or by an
    in-session first grade), keep `prior_state='new'` across every grade
    on the card's intro arc — learning steps **and** graduation to REVIEW.
    Anki's `newToday` counter increments on first grade and never
    decrements during the day; `count_new_introduced_today` must mirror
    that, which requires the marker to survive the LEARNING→REVIEW
    transition.

    The only release is REVIEW→RELEARNING (a lapse). The lapse revlog
    must record `prior_state='review'` so Anki's `revlog.type` is 1
    (Review). After a lapse, the card has effectively "left" its intro
    arc — losing the marker here is acceptable; revlog correctness wins.

    For all other transitions, `prior_state` captures the immediately-
    previous state — what `_derive_revlog_shape` needs for revlog `type`.
    """
    if prev.prior_state == SRSState.NEW and new_state != SRSState.RELEARNING:
        return SRSState.NEW
    return prev.state


def _get_steps_for_state(state: SRSState) -> tuple[list[float], str]:
    """Anki's default steps for *state*, used when a caller injects none.

    Returns (steps_list, source).

    Deliberately resolves NO database. This used to call
    ``resolve_learning_steps()`` / ``resolve_relearning_steps()`` with no db,
    which built one from ``settings.database_url`` — the SINGULAR setting, i.e.
    one fixed language regardless of the card being scheduled. A caller that
    forgot to inject steps therefore graded a Norwegian card on Slovene steps,
    silently (Layer 82). Every production ``schedule()`` call site injects steps
    resolved from the request's own db; these constants are the honest default
    for everyone else, and they are what the pre-existing behaviour already
    produced under test (conftest pins the singular setting at an empty tmp db,
    so the cache lookup always missed).
    """
    from app.srs.anki_mirror.queue_stats import _DEFAULT_LEARN_STEPS, _DEFAULT_RELEARN_STEPS

    if state == SRSState.RELEARNING:
        return (_DEFAULT_RELEARN_STEPS, "default")
    return (_DEFAULT_LEARN_STEPS, "default")


def schedule(
    item: SRSItem,
    rating: Rating,
    review_date: date | None = None,
    direction: Direction = Direction.RECOGNITION,
    params: FSRSParams = DEFAULT_FSRS5_PARAMS,
    time_ms: int = 0,
    now: datetime | None = None,
    col_crt: int | None = None,
    load_balancer: object | None = None,
    learn_steps: list[float] | None = None,
    relearn_steps: list[float] | None = None,
) -> SRSItem:
    """Apply a review rating to the given direction of an SRSItem.

    Updates only the specified direction; the other is left untouched.
    Marks `dirty_fsrs=True` on the updated direction so the Anki-sync layer
    can later push the change.

    Implements Anki-parity learning steps:
    - NEW + AGAIN/HARD → LEARNING (step 0)
    - NEW + GOOD → LEARNING (step 1) or graduate if 1-step deck
    - NEW + EASY → graduate immediately to REVIEW (FSRS init at EASY weights)
    - LEARNING/RELEARNING + AGAIN → reset to step 0
    - LEARNING/RELEARNING + HARD → same step
    - LEARNING/RELEARNING + GOOD → next step, or graduate if last
    - LEARNING/RELEARNING + EASY → graduate immediately
    - REVIEW + AGAIN → RELEARNING (step 0)
    - REVIEW + HARD/GOOD/EASY → REVIEW (FSRS interval)

    `learn_steps` / `relearn_steps`, when given, are the steps this grade
    walks instead of whatever the (db-less) resolver would return — the
    caller that holds the request's db resolves them and injects them, the
    same way `params` is injected. `None` keeps the historical db-less
    resolution for callers that never thread a db.
    """
    # Anki-day rollover, not local midnight, for BOTH the default and the
    # "is this a live grade" comparison below — they must use the same clock.
    # Using date.today() for one and anki_today() for the other would
    # misclassify a live grade made in the [midnight, 4 AM) local window as a
    # backdated review, stamping last_review_dt from a midnight-combine
    # instead of `now`.
    if review_date is None:
        review_date = anki_today()

    # A caller that passes `now` knows the grade's instant, so the grade happened
    # then (tunatale-8yy2). The midnight-combine is only for a bare `review_date`.
    # `rebuild_from_revlog` passes each row's exact instant with an earlier
    # `review_date`; stamping it 00:00 UTC (19:00 local the evening before, in
    # America/New_York) made `_grade_elapsed_days` measure to the review day's own
    # rollover, one day short, for any 04:00-19:00 review replayed on a later day.
    if now is not None:
        last_review_dt = now
    else:
        now = datetime.now(tz=UTC)
        if review_date == anki_today():
            last_review_dt = now
        else:
            last_review_dt = datetime.combine(review_date, datetime.min.time(), tzinfo=UTC)

    from dataclasses import replace

    w = params.weights
    neg_decay = -params.decay
    prev = item.directions[direction]

    # Handle learning step semantics for LEARNING and RELEARNING states
    if prev.state in (SRSState.LEARNING, SRSState.RELEARNING):
        return _schedule_with_steps(
            item,
            prev,
            rating,
            review_date,
            direction,
            params,
            time_ms,
            now,
            last_review_dt,
            col_crt=col_crt,
            load_balancer=load_balancer,
            learn_steps=learn_steps,
            relearn_steps=relearn_steps,
        )

    # Handle NEW state with learning steps (Anki parity)
    if prev.state == SRSState.NEW:
        return _schedule_new(
            item,
            prev,
            rating,
            direction,
            time_ms,
            now,
            last_review_dt,
            params,
            review_date=review_date,
            col_crt=col_crt,
            load_balancer=load_balancer,
            learn_steps=learn_steps,
        )

    # REVIEW state logic
    else:
        if rating == Rating.AGAIN:
            return _schedule_review_again(
                item,
                prev,
                rating,
                review_date,
                direction,
                params,
                time_ms,
                now,
                last_review_dt,
                col_crt=col_crt,
                load_balancer=load_balancer,
                relearn_steps=relearn_steps,
            )
        else:
            # REVIEW + HARD/GOOD/EASY. Layer 62: route the cascade stabilities
            # through `_next_stability_for_grade` (TT's fsrs-rs `step()`-equivalent)
            # rather than calling `_next_stability_recall` directly. fsrs-rs's `step`
            # overrides success/failure with `stability_short_term` whenever
            # `delta_t == 0` — for EVERY rating, not just Again (model.rs:163:
            # `mask_where(delta_t.equal_elem(0), stability_short_term)`). A same-day
            # re-review of a REVIEW card (delta_t==0) must therefore use the
            # short-term stability, not the recall (interday) formula. The
            # REVIEW+AGAIN branch already did this via `_schedule_review_again`; this
            # path forgot. For delta_t>0 `_next_stability_for_grade` reduces to the
            # prior `_next_stability_recall(prev.difficulty, prev.stability, r, ...)`
            # with the same integer-col-day `r` (Layer 50), so synced/interday
            # grades are unchanged.
            s_hard = _next_stability_for_grade(prev, Rating.HARD, last_review_dt, params, col_crt)
            s_good = _next_stability_for_grade(prev, Rating.GOOD, last_review_dt, params, col_crt)
            s_easy = _next_stability_for_grade(prev, Rating.EASY, last_review_dt, params, col_crt)
            rating_to_s = {Rating.HARD: s_hard, Rating.GOOD: s_good, Rating.EASY: s_easy}
            new_stability = rating_to_s[rating]
            new_difficulty = _next_difficulty(prev.difficulty, rating, w)
            new_reps = prev.reps + 1
            new_lapses = prev.lapses
            new_state = SRSState.REVIEW

    # fsrs-rs S_MIN = 0.001 (fsrs-rs/src/simulation.rs:41); 4dp/3dp rounding
    # mirrors Anki's per-grade quantization in cards.data.
    new_stability = _quantize_stability(max(0.001, new_stability))
    new_difficulty = _quantize_difficulty(max(1.0, min(10.0, new_difficulty)))
    # Anki parity cascade: each rating's interval must beat scheduled_days and
    # the next-easier rating (rslib/.../states/review.rs:constrain_passing_interval).
    # Layer 51 (scheduled_days fix): mirror Anki's `card.interval` via
    # `anki_due - col_day(last_review)` instead of `(due_at - last_review).days`.
    scheduled_days = _scheduled_days_for_grade(prev, col_crt)
    # Layer 51: Anki interleaves cascade + fuzz — minimum from minimum_review_fuzz_interval (Layer 106)
    # is passed into with_review_fuzz, which clamps the fuzz lower bound. TT's
    # pre-Layer-51 two-step (cascade first, then fuzz with minimum=1) let fuzz
    # drop intervals below the cascade floor. Pass pre-fuzz floats (Anki's
    # `states.X.interval` is float; rounding happens inside fuzz_bounds).
    raw_hard_f = _next_interval_raw(_quantize_stability(max(0.001, s_hard)), params.desired_retention, neg_decay)
    raw_good_f = _next_interval_raw(_quantize_stability(max(0.001, s_good)), params.desired_retention, neg_decay)
    raw_easy_f = _next_interval_raw(_quantize_stability(max(0.001, s_easy)), params.desired_retention, neg_decay)
    fuzzed = _passing_intervals_with_fuzz(
        raw_hard_f,
        raw_good_f,
        raw_easy_f,
        scheduled_days,
        prev.anki_card_id,
        prev.reps,
        params.maximum_review_interval,
        load_balancer=load_balancer,
        note_id=item.anki_note_id,
    )
    interval = {Rating.HARD: fuzzed[0], Rating.GOOD: fuzzed[1], Rating.EASY: fuzzed[2]}[rating]
    new_due_at = _review_due_at_from_interval(review_date, interval, col_crt, now)

    new_dir = replace(
        prev,
        stability=new_stability,
        difficulty=new_difficulty,
        due_at=new_due_at,
        reps=new_reps,
        lapses=new_lapses,
        state=new_state,
        last_review=last_review_dt,
        last_review_time_ms=time_ms,
        dirty_fsrs=True,
        last_rating=rating.value,
        prior_state=_grade_prior_state(prev, new_state),
        prior_left=prev.left,
        prior_stability=prev.stability,
    )
    new_directions = dict(item.directions)
    new_directions[direction] = new_dir
    return SRSItem(
        syntactic_unit=item.syntactic_unit,
        directions=new_directions,
        guid=item.guid,
        anki_note_id=item.anki_note_id,
    )


def _schedule_new(
    item: SRSItem,
    prev: DirectionState,
    rating: Rating,
    direction: Direction,
    time_ms: int,
    now: datetime,
    last_review_dt: datetime,
    params: FSRSParams = DEFAULT_FSRS5_PARAMS,
    review_date: date | None = None,
    col_crt: int | None = None,
    load_balancer: object | None = None,
    learn_steps: list[float] | None = None,
) -> SRSItem:
    """NEW + any rating: walk learn_steps like Anki.

    AGAIN/HARD → step 0; GOOD → step 1 (or graduate if last); EASY → graduate immediately.
    """
    from dataclasses import replace

    if rating == Rating.EASY:
        return _graduate_to_review(
            item,
            prev,
            rating,
            direction,
            time_ms,
            now,
            last_review_dt,
            params,
            review_date=review_date,
            col_crt=col_crt,
            load_balancer=load_balancer,
        )

    if learn_steps is not None:
        steps = learn_steps
    else:
        steps, _ = _get_steps_for_state(SRSState.LEARNING)
    if not steps:
        return _graduate_to_review(
            item,
            prev,
            rating,
            direction,
            time_ms,
            now,
            last_review_dt,
            params,
            review_date=review_date,
            col_crt=col_crt,
            load_balancer=load_balancer,
        )

    total_steps = len(steps)
    if rating == Rating.GOOD:
        # Advance to step 1; graduate if only one step total
        if total_steps == 1:
            return _graduate_to_review(
                item,
                prev,
                rating,
                direction,
                time_ms,
                now,
                last_review_dt,
                params,
                review_date=review_date,
                col_crt=col_crt,
                load_balancer=load_balancer,
            )
        step_index = 1
    else:  # AGAIN or HARD: stay at step 0
        step_index = 0

    # First grade out of NEW: seed stability from w[0..3] (matches Anki's
    # fsrs-rs `step()` with `state=None`). DirectionState.stability defaults
    # to 1.0, so we can't infer "no prior FSRS" from stability alone —
    # `_schedule_new` is only called when prev.state == NEW, so the seed
    # branch is unconditional here.
    w = params.weights
    new_stability = _quantize_stability(_init_stability(rating, w))
    new_difficulty = _quantize_difficulty(_init_difficulty(rating, w))

    # total_remaining = steps left until graduation = total_steps - step_index
    new_left = _pack_left(total_steps - step_index)
    # The delay is Anki's LearningSteps rule (learning_step_delay_secs), including
    # Hard-on-first-step: avg of the first two steps ([1,10] → 330s), or with one
    # step min(again*1.5, again + 1 day) ([10] → 900s), rounded to days past a day.
    # A NEW card stands before its first step: all of them remain (Anki's
    # remaining_steps on a new card), so Again/Hard read step 0 and Good step 1.
    delay_secs = learning_step_delay_secs(steps, total_steps, rating)
    new_due_at = _due_at_after_step(now, prev, delay_secs / 60, col_crt)

    new_dir = replace(
        prev,
        state=SRSState.LEARNING,
        due_at=new_due_at,
        left=new_left,
        stability=new_stability,
        difficulty=new_difficulty,
        reps=prev.reps + 1,
        lapses=prev.lapses,
        last_review=last_review_dt,
        last_review_time_ms=time_ms,
        dirty_fsrs=True,
        last_rating=rating.value,
        prior_state=_grade_prior_state(prev, SRSState.LEARNING),
        prior_left=prev.left,
        prior_stability=prev.stability,
        # Layer 26: stamp the first-grade event so count_new_introduced_today
        # reflects Anki's `newToday` increment exactly once per intro arc.
        introduced_at=last_review_dt,
    )
    new_directions = dict(item.directions)
    new_directions[direction] = new_dir
    return SRSItem(
        syntactic_unit=item.syntactic_unit,
        directions=new_directions,
        guid=item.guid,
        anki_note_id=item.anki_note_id,
    )


def _schedule_review_again(
    item: SRSItem,
    prev: DirectionState,
    rating: Rating,
    review_date: date,
    direction: Direction,
    params: FSRSParams,
    time_ms: int,
    now: datetime,
    last_review_dt: datetime,
    col_crt: int | None = None,
    load_balancer: object | None = None,
    relearn_steps: list[float] | None = None,
) -> SRSItem:
    """Handle REVIEW + AGAIN: enter RELEARNING with relearning steps."""
    from dataclasses import replace

    w = params.weights
    # Layer 50: grade-time elapsed is INTEGER col-day diff (Anki's answering
    # path uses `next_day_at.elapsed_days_since(lrt)`, u64 integer div by
    # 86400). The fractional-from-lrt branch lives in queue-sort R only,
    # not here. See `_grade_elapsed_days`.
    last = prev.last_review or last_review_dt
    elapsed = _grade_elapsed_days(last, last_review_dt, col_crt=col_crt)
    # fsrs-rs model.rs:154-163: short-term stability overrides the lapse formula
    # when delta_t == 0 (same-day grade). The deck option only governs card-state
    # transitions, not memory_state — so this branch is not flag-gated.
    if elapsed == 0 and prev.stability is not None:
        new_stability = _stability_short_term(prev.stability, Rating.AGAIN, params)
        new_difficulty = _next_difficulty(prev.difficulty, rating, w)
    else:
        r = _forgetting_curve(elapsed, prev.stability, -params.decay) if prev.stability > 0 else 1.0
        new_stability = _next_stability_lapse(prev.difficulty, prev.stability, r, w)
        new_difficulty = _next_difficulty(prev.difficulty, rating, w)
    # fsrs-rs Model::step clamps the result to [S_MIN, S_MAX] (model.rs:178); the
    # lapse floor can fall below S_MIN near the minimum-stability regime (Layer 63).
    new_stability = _quantize_stability(_clamp_stability(new_stability))
    new_difficulty = _quantize_difficulty(new_difficulty)

    if relearn_steps is not None:
        steps = relearn_steps
    else:
        steps, _ = _get_steps_for_state(SRSState.RELEARNING)

    if not steps:
        # Empty steps = graduate immediately (same as Anki)
        return _graduate_to_review(
            item,
            prev,
            rating,
            direction,
            time_ms,
            now,
            last_review_dt,
            params,
            review_date=review_date,
            col_crt=col_crt,
            load_balancer=load_balancer,
        )

    # Start at step 0 of relearning: total_remaining = full count
    total_steps = len(steps)
    new_left = _pack_left(total_steps)
    new_due_at = _due_at_after_step(now, prev, steps[0], col_crt)

    new_dir = replace(
        prev,
        stability=new_stability,
        difficulty=new_difficulty,
        state=SRSState.RELEARNING,
        due_at=new_due_at,
        left=new_left,
        reps=prev.reps + 1,
        lapses=prev.lapses + 1,
        last_review=last_review_dt,
        last_review_time_ms=time_ms,
        dirty_fsrs=True,
        last_rating=rating.value,
        prior_state=_grade_prior_state(prev, SRSState.RELEARNING),
        prior_left=prev.left,
        prior_stability=prev.stability,
    )
    new_directions = dict(item.directions)
    new_directions[direction] = new_dir
    return SRSItem(
        syntactic_unit=item.syntactic_unit,
        directions=new_directions,
        guid=item.guid,
        anki_note_id=item.anki_note_id,
    )


def _schedule_with_steps(
    item: SRSItem,
    prev: DirectionState,
    rating: Rating,
    review_date: date,
    direction: Direction,
    params: FSRSParams,
    time_ms: int,
    now: datetime,
    last_review_dt: datetime,
    col_crt: int | None = None,
    load_balancer: object | None = None,
    learn_steps: list[float] | None = None,
    relearn_steps: list[float] | None = None,
) -> SRSItem:
    """Handle LEARNING/RELEARNING with step semantics."""
    from dataclasses import replace

    if prev.state == SRSState.RELEARNING:
        if relearn_steps is not None:
            steps = relearn_steps
        else:
            steps, _ = _get_steps_for_state(SRSState.RELEARNING)
    else:
        if learn_steps is not None:
            steps = learn_steps
        else:
            steps, _ = _get_steps_for_state(SRSState.LEARNING)

    if not steps:
        # Empty steps list = graduate immediately
        return _graduate_to_review(
            item,
            prev,
            rating,
            direction,
            time_ms,
            now,
            last_review_dt,
            params,
            review_date=review_date,
            col_crt=col_crt,
            load_balancer=load_balancer,
        )

    total_steps = len(steps)
    total_remaining = _parse_left(prev.left)
    # Heal cards with absent or out-of-range `left` (legacy data, sync gaps):
    # treat as fresh entry with all steps still ahead.
    if total_remaining <= 0 or total_remaining > total_steps:
        total_remaining = total_steps
    # The step index (Anki's get_index, states/steps.rs) is read from total_remaining
    # inside learning_step_delay_secs.

    # Memory-state update (Anki: learning.rs:40 sets memory_state unconditionally
    # from fsrs_next_states). The fsrsShortTermWithStepsEnabled deck option only
    # governs card-state transitions, not memory_state itself. Layer 57: route
    # through `_next_stability_for_grade` so an interday learning grade (delta_t>0)
    # uses the recall/lapse formula instead of the same-day short-term override.
    w = params.weights
    if prev.stability is not None:
        new_stability = _quantize_stability(_next_stability_for_grade(prev, rating, last_review_dt, params, col_crt))
        new_difficulty = _quantize_difficulty(_next_difficulty(prev.difficulty, rating, w))
    else:
        new_stability = prev.stability
        new_difficulty = prev.difficulty

    if rating == Rating.AGAIN:
        # Reset to step 0 (all steps remaining)
        new_left = _pack_left(total_steps)
        new_due_at = _due_at_after_step(
            now, prev, learning_step_delay_secs(steps, total_remaining, rating) / 60, col_crt
        )

        new_dir = replace(
            prev,
            due_at=new_due_at,
            left=new_left,
            stability=new_stability,
            difficulty=new_difficulty,
            reps=prev.reps + 1,
            lapses=prev.lapses + (1 if prev.state == SRSState.REVIEW else 0),
            last_review=last_review_dt,
            last_review_time_ms=time_ms,
            dirty_fsrs=True,
            last_rating=rating.value,
            prior_state=_grade_prior_state(prev, prev.state),
            prior_left=prev.left,
            prior_stability=prev.stability,
        )

    elif rating == Rating.HARD:
        # Stay on same step — total_remaining unchanged. The delay is the current
        # step, or Anki's Hard-on-first-step special case on step 0 (see
        # learning_step_delay_secs; Anki unit test
        # `assert_delay_secs!([10.0], 1, Some(600), Some(900), None)`, states/steps.rs).
        new_left = _pack_left(total_remaining)
        new_due_at = _due_at_after_step(
            now, prev, learning_step_delay_secs(steps, total_remaining, rating) / 60, col_crt
        )

        new_dir = replace(
            prev,
            due_at=new_due_at,
            left=new_left,
            stability=new_stability,
            difficulty=new_difficulty,
            reps=prev.reps + 1,
            lapses=prev.lapses,
            last_review=last_review_dt,
            last_review_time_ms=time_ms,
            dirty_fsrs=True,
            last_rating=rating.value,
            prior_state=_grade_prior_state(prev, prev.state),
            prior_left=prev.left,
            prior_stability=prev.stability,
        )

    elif rating == Rating.GOOD:
        # Advance one step. Anki's good_delay_secs returns None when the next
        # index is past the last step, which is exactly the graduation case
        # (rslib/.../states/steps.rs:68). Equivalent: total_remaining == 1.
        if total_remaining <= 1:
            # On last step: graduate to REVIEW
            # Anki's 0.5-day short-term rule only applies when relearn_steps is empty
            # or fsrs_short_term_with_steps_enabled is true (relearning.rs:119-130);
            # for non-empty relearn_steps (the common case), we graduate directly.
            return _graduate_to_review(
                item,
                prev,
                rating,
                direction,
                time_ms,
                now,
                last_review_dt,
                params,
                review_date=review_date,
                col_crt=col_crt,
                load_balancer=load_balancer,
            )

        # Decrement total_remaining; advance to next step.
        new_left = _pack_left(total_remaining - 1)
        new_due_at = _due_at_after_step(
            now, prev, learning_step_delay_secs(steps, total_remaining, rating) / 60, col_crt
        )

        new_dir = replace(
            prev,
            due_at=new_due_at,
            left=new_left,
            stability=new_stability,
            difficulty=new_difficulty,
            reps=prev.reps + 1,
            lapses=prev.lapses,
            last_review=last_review_dt,
            last_review_time_ms=time_ms,
            dirty_fsrs=True,
            last_rating=rating.value,
            prior_state=_grade_prior_state(prev, prev.state),
            prior_left=prev.left,
            prior_stability=prev.stability,
        )

    else:  # Rating.EASY
        # Graduate immediately
        return _graduate_to_review(
            item,
            prev,
            rating,
            direction,
            time_ms,
            now,
            last_review_dt,
            params,
            review_date=review_date,
            col_crt=col_crt,
            load_balancer=load_balancer,
        )

    new_directions = dict(item.directions)
    new_directions[direction] = new_dir
    return SRSItem(
        syntactic_unit=item.syntactic_unit,
        directions=new_directions,
        guid=item.guid,
        anki_note_id=item.anki_note_id,
    )


def _graduate_to_review(
    item: SRSItem,
    prev: DirectionState,
    rating: Rating,
    direction: Direction,
    time_ms: int,
    now: datetime,
    last_review_dt: datetime,
    params: FSRSParams = DEFAULT_FSRS5_PARAMS,
    review_date: date | None = None,
    col_crt: int | None = None,
    load_balancer: object | None = None,
) -> SRSItem:
    """Graduate from LEARNING/RELEARNING to REVIEW with FSRS init."""
    from dataclasses import replace

    w = params.weights
    neg_decay = -params.decay

    if prev.state == SRSState.NEW:
        new_stability = _init_stability(rating, w)
        new_difficulty = _init_difficulty(rating, w)
    else:
        # LEARNING/RELEARNING graduation. fsrs-rs `step()` overrides
        # success/failure with `stability_short_term` only when `delta_t == 0`
        # (model.rs:163); for an interday graduation (delta_t > 0) it routes
        # through stability_after_success/failure. Layer 57: `_next_stability_for_grade`
        # makes that branch (was unconditionally short-term → ~9x low interday).
        new_stability = _next_stability_for_grade(prev, rating, last_review_dt, params, col_crt)
        new_difficulty = _next_difficulty(prev.difficulty, rating, w)

    # fsrs-rs S_MIN = 0.001 (fsrs-rs/src/simulation.rs:41); 4dp/3dp rounding
    # mirrors Anki's per-grade quantization in cards.data.
    new_stability = _quantize_stability(max(0.001, new_stability))
    new_difficulty = _quantize_difficulty(max(1.0, min(10.0, new_difficulty)))
    if rating in {Rating.HARD, Rating.GOOD, Rating.EASY}:
        # Anki parity cascade (graduation: scheduled_days=0, no prior review interval)
        s_hard = (
            _init_stability(Rating.HARD, w)
            if prev.state == SRSState.NEW
            else _next_stability_for_grade(prev, Rating.HARD, last_review_dt, params, col_crt)
        )
        s_good = (
            _init_stability(Rating.GOOD, w)
            if prev.state == SRSState.NEW
            else _next_stability_for_grade(prev, Rating.GOOD, last_review_dt, params, col_crt)
        )
        s_easy = (
            _init_stability(Rating.EASY, w)
            if prev.state == SRSState.NEW
            else _next_stability_for_grade(prev, Rating.EASY, last_review_dt, params, col_crt)
        )
        q_hard = _quantize_stability(max(0.001, s_hard))
        q_good = _quantize_stability(max(0.001, s_good))
        q_easy = _quantize_stability(max(0.001, s_easy))
        # Layer 52: graduation uses simple per-rating fuzz (min=1 for HARD/GOOD;
        # EASY floors against good_for_easy = fuzz(raw_good_float, 1)). NOT
        # the passing-review cascade. Anki path: rslib/.../states/learning.rs
        # + relearning.rs answer_hard/good/easy. See `_graduation_intervals_with_fuzz`.
        raw_hard_f = _next_interval_raw(q_hard, params.desired_retention, neg_decay)
        raw_good_f = _next_interval_raw(q_good, params.desired_retention, neg_decay)
        raw_easy_f = _next_interval_raw(q_easy, params.desired_retention, neg_decay)
        fuzzed = _graduation_intervals_with_fuzz(
            raw_hard_f,
            raw_good_f,
            raw_easy_f,
            prev.anki_card_id,
            prev.reps,
            params.maximum_review_interval,
            load_balancer=load_balancer,
            note_id=item.anki_note_id,
        )
        interval = {Rating.HARD: fuzzed[0], Rating.GOOD: fuzzed[1], Rating.EASY: fuzzed[2]}[rating]
    else:
        raw_interval = _next_interval(new_stability, params.desired_retention, neg_decay)
        interval = _review_interval_fuzz(raw_interval, prev.anki_card_id, prev.reps, params.maximum_review_interval)
    new_due_at = _review_due_at_from_interval(review_date, interval, col_crt, now)

    new_dir = replace(
        prev,
        stability=new_stability,
        difficulty=new_difficulty,
        due_at=new_due_at,
        left=None,  # No longer in learning
        reps=prev.reps + 1,
        # prev.lapses already reflects the post-lapse count from the prior REVIEW+AGAIN rating
        state=SRSState.REVIEW,
        last_review=last_review_dt,
        last_review_time_ms=time_ms,
        dirty_fsrs=True,
        last_rating=rating.value,
        prior_state=_grade_prior_state(prev, SRSState.REVIEW),
        prior_left=prev.left,
        prior_stability=prev.stability,
        # Layer 26: NEW + EASY skips _schedule_new and lands here directly. Stamp
        # introduced_at on the first NEW→REVIEW transition; preserve on later
        # LEARNING/RELEARNING → REVIEW graduations.
        introduced_at=(last_review_dt if prev.state == SRSState.NEW else prev.introduced_at),
    )
    new_directions = dict(item.directions)
    new_directions[direction] = new_dir
    return SRSItem(
        syntactic_unit=item.syntactic_unit,
        directions=new_directions,
        guid=item.guid,
        anki_note_id=item.anki_note_id,
    )


def _compute_review_kind(prev_state: SRSState) -> int:
    """Derive Anki revlog.type from the PRE-answer state (Layer 78).

    0=Learn 1=Review 2=Relearn 4=Manual. Anki builds the revlog entry from
    ``current.revlog_kind()`` — the state the card was answered FROM, never the
    next state (``RevlogEntryPartial::new`` in answering/revlog.rs:18-33). So a
    lapse (REVIEW→relearning) logs Review=1 (states/review.rs:56-62) and a
    graduating answer (LEARNING→review) logs Learning=0; Relearning=2 applies
    only to presses on a card already in relearn steps (relearning.rs:23-25).
    Same mapping as ``_derive_revlog_shape`` (sync_engine.py), keyed there on
    ``prior_state``.
    """
    if prev_state in (SRSState.NEW, SRSState.LEARNING):
        return 0
    if prev_state == SRSState.RELEARNING:
        return 2
    return 1


def _learning_revlog_interval(
    state: SRSState,
    left: int | None,
    last_rating: int | None,
    learn_steps: list[float],
    relearn_steps: list[float],
    now: datetime | None,
) -> int | None:
    """A (re)learning state's revlog interval: its unfuzzed step through ``maybe_as_days``.

    The one encoder for a learning ``ivl`` / ``lastIvl``: TT's own rows
    (``build_revlog_row``) and the sync fallback (``sync_engine._derive_revlog_shape``)
    both call it. Anki writes ``LearnState::interval_kind()``, the scheduled step
    without the fuzz its due carries, and converts a step that reaches the next
    cutoff to days (answering/revlog.rs). *now* is the answer time. None when the
    step cannot be read (no ``left``).
    """
    steps = relearn_steps if state == SRSState.RELEARNING else learn_steps
    secs = scheduled_step_secs(steps, left, last_rating)
    if secs is None:
        return None
    return revlog_secs_interval(secs, secs_until_rollover(now) if now is not None else None)


def _compute_revlog_interval(
    new_dir: DirectionState,
    now: datetime,
    learn_steps: list[float] | None = None,
    relearn_steps: list[float] | None = None,
    col_crt: int | None = None,
) -> int:
    """Compute interval for tt_revlog: +days for review, the step for (re)learning.

    Mirrors Anki's ``revlog.ivl`` — the **new** interval this grade assigns. A review
    interval is col_days from the grade's study day to the due's, the value the load-balancer session
    replay (``get_load_balancer_session_replay``) reads as the card's day offset. A
    (re)learning one is the unfuzzed step (``_learning_revlog_interval``): negative
    seconds, or days once it reaches the next cutoff. Measured against Anki 26.09.5 in
    ``test_parity_revlog_interval.py``; it used to be ``due_at - now``, which carried
    the learning fuzz (-74 for a 1m step) and stayed in seconds past a day.

    Anchored on ``now`` (== ``new_dir.last_review`` after ``schedule``), NOT the
    *previous* review. The previous interval belongs in ``last_interval``
    (``_compute_revlog_last_interval``); folding the elapsed time into ``ivl``
    double-counted it (a 30-day review answered 10 days late stored 40), placing
    the card at the wrong histogram day — or, when the doubled value exceeded
    ``LOAD_BALANCE_DAYS``, dropping it from the histogram entirely.
    """
    if new_dir.state in (SRSState.LEARNING, SRSState.RELEARNING):
        learn = learn_steps if learn_steps is not None else _get_steps_for_state(SRSState.LEARNING)[0]
        relearn = relearn_steps if relearn_steps is not None else _get_steps_for_state(SRSState.RELEARNING)[0]
        step = _learning_revlog_interval(new_dir.state, new_dir.left, new_dir.last_rating, learn, relearn, now)
        if step is not None:
            return step
        delta_s = (new_dir.due_at - now).total_seconds()
        return -max(1, int(delta_s))
    if col_crt is not None:
        # Anki logs InDays(scheduled_days). TT's review due_at is a day-level
        # representative (04:00 UTC of the due date), so count col_days to it:
        # a wall-clock floor was a day short for a real 04:00-local crt.
        return max(1, col_day_for_review_due_at(col_crt, new_dir.due_at) - anki_today_col_day(col_crt, now))
    # No crt: schedule() wrote UTC midnight of anki_today() + interval.
    return max(1, (new_dir.due_at.astimezone(UTC).date() - anki_today(now)).days)


def _compute_revlog_last_interval(
    prev: DirectionState,
    col_crt: int | None = None,
    *,
    now: datetime | None = None,
    learn_steps: list[float] | None = None,
    relearn_steps: list[float] | None = None,
) -> int:
    """Compute last_interval for tt_revlog from the pre-answer state.

    Mirrors Anki's ``lastIvl``: ``current.interval_kind()`` through ``maybe_as_days``
    and ``as_revlog_interval`` (answering/revlog.rs, interval_kind.rs) — days-positive
    for a card on interday footing, seconds-negative for an intraday step.

    A (re)learning card's is the step at its index (``_learning_revlog_interval``
    with no rating: Anki's ``current_delay_secs``, so a Hard answered again logs the
    step, not the Hard delay), measured against the cutoff from *now*, the answer
    time, exactly as the next interval is.

    Layer 78: a REVIEW card's interval kind is ``InDays(card.interval)``
    (states/review.rs:50-54), always >= 1 — NOT the wall-clock ``due_at -
    last_review`` delta. TT's review ``due_at`` is day-granular
    (``review_due_at_for_col_day``), so a card graded late in the local day can
    sit < 24h before its due boundary; the old delta formula flipped that to
    negative seconds, and ``count_reviews_completed_today``'s
    ``last_interval >= 1`` filter then missed the answer (review budget never
    charged — the frozen review badge). Reconstruct ``card.ivl`` via
    ``_scheduled_days_for_grade`` (the Layer 51 helper) instead, floored at 1.
    """
    if prev.state == SRSState.REVIEW:
        return max(1, _scheduled_days_for_grade(prev, col_crt))
    if prev.state in (SRSState.LEARNING, SRSState.RELEARNING):
        learn = learn_steps if learn_steps is not None else _get_steps_for_state(SRSState.LEARNING)[0]
        relearn = relearn_steps if relearn_steps is not None else _get_steps_for_state(SRSState.RELEARNING)[0]
        # No rating: Anki rebuilds the current state from the card row, whose delay is
        # the step at its index (current.rs: current_delay_secs), never the Hard delay
        # the last answer used.
        step = _learning_revlog_interval(prev.state, prev.left, None, learn, relearn, now)
        if step is not None:
            return step
    if prev.last_review and prev.due_at:
        days = (prev.due_at - prev.last_review).days
        if days >= 1:
            return days
        delta_s = (prev.due_at - prev.last_review).total_seconds()
        return -max(1, int(delta_s))
    return 0


def build_revlog_row(
    collocation_id: int,
    direction: Direction,
    prev: DirectionState,
    new_dir: DirectionState,
    rating: Rating,
    time_ms: int,
    *,
    now: datetime | None = None,
    col_crt: int | None = None,
    review_kind: int | None = None,
    budget_neutral: bool = False,
    learn_steps: list[float] | None = None,
    relearn_steps: list[float] | None = None,
) -> RevlogRow:
    """Construct a RevlogRow from the outcome of a ``schedule()`` call.

    PK matches Anki's ``revlog.id`` convention: wall-clock milliseconds since
    epoch, taken from ``now``. ``time_ms`` is the elapsed time the user spent
    on the card (Anki's ``revlog.time``) and goes into ``taken_millis``.
    The caller persists the result via ``SRSDatabase.append_revlog()``.

    When *review_kind* is ``None`` (the default), it is computed via
    ``_compute_review_kind`` from the previous state — the standard path.
    Callers may override it (e.g. ``3`` for Anki's ``Filtered`` /
    review-ahead kind).

    *budget_neutral* marks a lesson "Check your work" re-grade of a card the
    listen already reviewed today (no caller passes it since Check your work
    retired in tunatale-5i1p.16): the row replays through FSRS and syncs
    normally, but ``count_reviews_completed_today`` excludes it so the daily
    review budget is not charged twice for the same card.

    *learn_steps* / *relearn_steps* are the steps the grade was scheduled with
    (pass what ``schedule()`` got): a (re)learning interval is read off them.
    """
    if now is None:
        now = datetime.now(tz=UTC)
    # Anki writes factor = round(difficulty_shifted × 1000) where
    # difficulty_shifted = (difficulty − 1.0)/9.0 + 0.1, computed from the
    # post-answer FSRS difficulty (rslib/src/card/mod.rs:115-125,
    # scheduler/answering/review.rs:29-36).  Use the f32 rounding helper
    # (Layer 59) for bit-exact parity.
    difficulty_shifted = (new_dir.difficulty - 1.0) / 9.0 + 0.1
    factor = int(_round_to_places_f32(difficulty_shifted * 1000, 0))
    return RevlogRow(
        id=int(now.timestamp() * 1000),
        collocation_id=collocation_id,
        direction=direction,
        button_chosen=rating.value,
        interval=_compute_revlog_interval(new_dir, now, learn_steps, relearn_steps, col_crt),
        last_interval=_compute_revlog_last_interval(
            prev, col_crt, now=now, learn_steps=learn_steps, relearn_steps=relearn_steps
        ),
        factor=factor,
        taken_millis=time_ms,
        review_kind=review_kind if review_kind is not None else _compute_review_kind(prev.state),
        anki_card_id=prev.anki_card_id,
        budget_neutral=budget_neutral,
    )


MANUAL_REVIEW_KIND = 4


def manual_revlog_factor(difficulty: float) -> int:
    """``revlog.factor`` for a manual (``type = 4``) row: difficulty_shifted × 1000, TRUNCATED.

    Anki's ``log_scheduled_review`` casts ``difficulty_shifted() * 1000.0`` to
    ``u16`` (rslib/src/revlog/mod.rs), where the grade path rounds
    (``build_revlog_row``). The arithmetic is f32: at d = 2.8 the binary writes 299
    and f64 gives 300.

    The value is never 0, and that matters more than its exact size: ``type = 4``
    with ``factor = 0`` is the marker Anki writes for Forget
    (``RevlogEntry::is_reset``), and its FSRS code discards a card's review
    history before such a row. FSRS difficulty lives in [1, 10], which gives
    [100, 1100]; a value outside that range is clamped into it so that no input
    can produce the marker. Pinned against the binary by
    tests/test_parity_manual_revlog_row.py.
    """
    shifted = (_F32(min(max(difficulty, 1.0), 10.0)) - _F32(1.0)) / _F32(9.0) + _F32(0.1)
    return int(shifted * _F32(1000.0))


def manual_revlog_row(*, ivl_before: int, ivl_after: int, difficulty: float) -> dict[str, int]:
    """The revlog columns Anki writes for a schedule change that is not a review.

    This is the row of Anki's own Set Due Date: no button, no time on the card,
    the interval on each side of the change. Keys are Anki's column names.
    """
    return {
        "ease": 0,
        "ivl": ivl_after,
        "lastIvl": ivl_before,
        "factor": manual_revlog_factor(difficulty),
        "time": 0,
        "type": MANUAL_REVIEW_KIND,
    }
