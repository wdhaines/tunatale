"""Tests pinning `app.srs.direction_fields` as the single source of truth for
the `collocation_directions` field registry.

Two hand-maintained lists currently derive from this schema by hand:
`_DIR_COLUMNS` in `app/srs/db_base.py` and the field-by-field comparison in
`_direction_differs` (`app/plugins/anki_sync/sync_engine.py`, re-exported via
`app.plugins.anki_sync.sync`). Layers 17/35/37 were each a field missing from one of these
hand-maintained lists (`left`, `bury_kind`, `anki_card_mod` respectively).
These tests assert that both derive mechanically from a single
`DIRECTION_FIELDS` registry, so a future field addition can't repeat that
class of bug by being added to the schema/model but forgotten in one of the
consuming lists.
"""

from __future__ import annotations

import dataclasses
from datetime import UTC, datetime, timedelta

from app.models.srs_item import Direction, DirectionState, SRSState
from app.plugins.anki_sync.sync import _direction_differs
from app.srs.database import SRSDatabase
from app.srs.db_base import _DIR_COLUMNS
from app.srs.direction_fields import (
    DIRECTION_FIELDS,
    NEW_CARD_PLACEHOLDER_MODEL_FIELDS,
    NON_STATE_COLUMNS,
    SYNC_COMPARABLE_MODEL_FIELDS,
    SyncDiff,
    is_unscheduled_new,
    sync_diff,
)

_BASE_DUE_AT = datetime(2026, 1, 1, 4, 0, tzinfo=UTC)

# Type-correct replacement values for every DirectionState field the registry
# tracks, each distinct from the base state's default/value below. This is
# the only per-field literal table permitted in this file — everything else
# must be derived from DIRECTION_FIELDS.
_ALTERNATES: dict[str, object] = {
    "stability": 2.5,
    "difficulty": 6.0,
    "due_at": _BASE_DUE_AT + timedelta(days=1),
    "reps": 3,
    "lapses": 1,
    "state": SRSState.REVIEW,
    "last_review": datetime(2026, 1, 1, 12, 0, tzinfo=UTC),
    "last_review_time_ms": 1234,
    "anki_card_id": 123,
    "anki_card_mod": 456,
    "anki_due": 789,
    "anki_ord": 2,
    "dirty_fsrs": True,
    "last_synced_at": "2026-01-01T00:00:00",
    "last_rating": 3,
    "left": 1001,
    "prior_state": SRSState.NEW,
    "prior_left": 2002,
    "prior_stability": 0.5,
    "introduced_at": datetime(2026, 1, 1, 0, 0, tzinfo=UTC),
    "bury_kind": "sched",
    "fsrs_force_next": True,
}


def test_registry_covers_every_table_column(srs_db: SRSDatabase) -> None:
    """Every actual `collocation_directions` column is either a registry
    entry or an explicitly-listed non-state column, and never both."""
    with srs_db._get_conn() as conn:
        actual_columns = {row[1] for row in conn.execute("PRAGMA table_info(collocation_directions)")}

    registry_columns = {f.column for f in DIRECTION_FIELDS}

    assert registry_columns.isdisjoint(NON_STATE_COLUMNS)
    assert registry_columns | NON_STATE_COLUMNS == actual_columns


def test_registry_matches_direction_state_fields() -> None:
    """Every DirectionState field except `direction` itself has a registry
    entry, and vice versa."""
    model_fields = {f.name for f in dataclasses.fields(DirectionState)} - {"direction"}
    registry_model_fields = {f.model_field for f in DIRECTION_FIELDS}

    assert registry_model_fields == model_fields


def test_registry_has_no_duplicates() -> None:
    columns = [f.column for f in DIRECTION_FIELDS]
    model_fields = [f.model_field for f in DIRECTION_FIELDS]

    assert len(columns) == len(set(columns))
    assert len(model_fields) == len(set(model_fields))
    assert all(f.reason for f in DIRECTION_FIELDS)


def test_dir_columns_derived_from_registry() -> None:
    assert tuple(f.column for f in DIRECTION_FIELDS) == _DIR_COLUMNS


def test_sync_comparable_fields_derived() -> None:
    assert tuple(f.model_field for f in DIRECTION_FIELDS if f.sync_comparable) == SYNC_COMPARABLE_MODEL_FIELDS


def test_direction_differs_per_field_matches_registry() -> None:
    """`_direction_differs` flags a change in field X iff the registry marks
    X as `sync_comparable`. A field missing from the diff (Layers 17/35/37)
    or a stray field that shouldn't be there both fail this test."""
    base = DirectionState(direction=Direction.RECOGNITION, due_at=_BASE_DUE_AT)
    # A scheduled base too: on a NEW base a placeholder field alone is not a
    # change (Layer 110), so the NEW loop alone would never see it compared.
    scheduled = DirectionState(
        direction=Direction.RECOGNITION, due_at=_BASE_DUE_AT, state=SRSState.LEARNING, reps=1, left=1002
    )

    for b in (base, scheduled):
        assert _direction_differs(b, dataclasses.replace(b)) is False

    for f in DIRECTION_FIELDS:
        mutated = dataclasses.replace(base, **{f.model_field: _ALTERNATES[f.model_field]})
        expected = f.sync_comparable and not f.new_card_placeholder
        assert _direction_differs(base, mutated) == expected, (
            f"field {f.model_field!r} (column {f.column!r}): expected "
            f"_direction_differs to return {expected} on a NEW base — {f.reason}"
        )
        mutated = dataclasses.replace(scheduled, **{f.model_field: _ALTERNATES[f.model_field]})
        assert _direction_differs(scheduled, mutated) == f.sync_comparable, (
            f"field {f.model_field!r} (column {f.column!r}): expected "
            f"_direction_differs to return {f.sync_comparable} on a scheduled base — {f.reason}"
        )


# ── Layer 110: a new card's placeholder due_at (tunatale-n3ti) ───────────────


def test_only_due_at_is_a_new_card_placeholder() -> None:
    """The reader writes a placeholder only for ``due_at`` (``compute_due_at``'s
    queue-0 branch); every other field of a new card is real. Pinned so a second
    placeholder field is a deliberate registry decision, not a drive-by."""
    assert NEW_CARD_PLACEHOLDER_MODEL_FIELDS == ("due_at",)
    assert tuple(f.model_field for f in DIRECTION_FIELDS if f.new_card_placeholder) == NEW_CARD_PLACEHOLDER_MODEL_FIELDS
    # A placeholder flag on a field the diff never compares would mean nothing.
    assert all(f.sync_comparable for f in DIRECTION_FIELDS if f.new_card_placeholder)


_SEEDED_LR = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)


def test_is_unscheduled_new_truth_table() -> None:
    """NEW always; buried or suspended only with no schedule underneath, the rule
    ``unbury_if_needed`` and ``set_suspended`` use to send a row back to NEW."""
    d = Direction.RECOGNITION
    cases = [
        (DirectionState(direction=d, due_at=_BASE_DUE_AT, state=SRSState.NEW), True),
        (
            DirectionState(direction=d, due_at=_BASE_DUE_AT, state=SRSState.NEW, reps=2),
            True,
        ),  # Anki Forget keeping its count
        (DirectionState(direction=d, due_at=_BASE_DUE_AT, state=SRSState.BURIED, bury_kind="sched"), True),
        (DirectionState(direction=d, due_at=_BASE_DUE_AT, state=SRSState.SUSPENDED), True),
        (DirectionState(direction=d, due_at=_BASE_DUE_AT, state=SRSState.BURIED, bury_kind="sched", reps=3), False),
        (
            DirectionState(direction=d, due_at=_BASE_DUE_AT, state=SRSState.SUSPENDED, last_review=_SEEDED_LR),
            False,
        ),  # seeded starter
        (DirectionState(direction=d, due_at=_BASE_DUE_AT, state=SRSState.LEARNING, reps=1), False),
        (DirectionState(direction=d, due_at=_BASE_DUE_AT, state=SRSState.REVIEW, reps=3), False),
        (DirectionState(direction=d, due_at=_BASE_DUE_AT, state=SRSState.KNOWN), False),
    ]
    for ds, expected in cases:
        assert is_unscheduled_new(ds) is expected, ds


def test_sync_diff_classifies_a_placeholder_only_difference() -> None:
    d = Direction.RECOGNITION
    new = DirectionState(direction=d, due_at=_BASE_DUE_AT, anki_due=10)
    next_day = _BASE_DUE_AT + timedelta(days=1)

    assert sync_diff(new, dataclasses.replace(new)) is SyncDiff.SAME
    assert sync_diff(new, dataclasses.replace(new, due_at=next_day)) is SyncDiff.PLACEHOLDER_ONLY
    buried = dataclasses.replace(new, state=SRSState.BURIED, bury_kind="sched")
    assert sync_diff(buried, dataclasses.replace(buried, due_at=next_day)) is SyncDiff.PLACEHOLDER_ONLY
    # The placeholder moves along with a real change: the real change wins.
    assert sync_diff(new, dataclasses.replace(new, due_at=next_day, anki_due=11)) is SyncDiff.CHANGED
    # One side scheduled: the due is a real one.
    learning = dataclasses.replace(new, due_at=next_day, state=SRSState.LEARNING, reps=1)
    assert sync_diff(new, learning) is SyncDiff.CHANGED
    assert sync_diff(learning, new) is SyncDiff.CHANGED
    # Buried with a schedule underneath: its due_at is Anki's real due.
    buried_review = dataclasses.replace(buried, reps=4)
    assert sync_diff(buried_review, dataclasses.replace(buried_review, due_at=next_day)) is SyncDiff.CHANGED
    # Buried-new released to new: the state moved.
    assert sync_diff(buried, dataclasses.replace(new, due_at=next_day)) is SyncDiff.CHANGED
