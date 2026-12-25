"""Resolve the daily new-card cap and FSRS params from the Anki state cache or config fallbacks."""

from __future__ import annotations

import json
import logging
import sqlite3
import struct
from collections.abc import Collection
from datetime import UTC, date, datetime, timedelta
from typing import TYPE_CHECKING

from app.config import settings
from app.srs.anki_mirror.protobuf_wire import (
    anki_today_col_day,
    decode_varint,
    find_fixed32_field,
    find_len_field,
    find_varint_field,
    skip_field,
)
from app.srs.anki_mirror.rollover import local_next_rollover
from app.srs.fsrs import DEFAULT_FSRS5_PARAMS, FSRSParams

_log = logging.getLogger(__name__)

if TYPE_CHECKING:
    from app.srs.database import SRSDatabase


def _config_row_fresh(db: SRSDatabase, key: str, updated_at: str) -> bool:
    """Whether a mirrored config row is young enough to use.

    The max age is the key's ``cache_registry`` ``max_age_days`` — the only
    source of it, so the registry and the resolvers cannot disagree again. A
    deck that can never sync (``db.anki_config_expires`` False) never ages its
    config out: nothing would re-stamp it, and defaults are not its settings
    (tunatale-98zf.5). Raises what ``fromisoformat`` raises on a bad stamp; the
    callers already treat that as "not usable".
    """
    from app.srs.anki_mirror.cache_registry import REGISTRY

    max_age_days = REGISTRY[key].max_age_days
    if max_age_days is None or not db.anki_config_expires:
        return True
    age = datetime.now(UTC) - datetime.fromisoformat(updated_at).replace(tzinfo=UTC)
    return age < timedelta(days=max_age_days)


# Field numbers in DeckConfig.Config protobuf (Anki ≥24.04)
_LEARN_STEPS_FIELD = 1  # VARINT uint32 → packed float (learn steps in minutes)
_RELEARN_STEPS_FIELD = 2  # VARINT uint32 → packed float (relearn steps in minutes)
_EASY_DAYS_FIELD = 4  # LEN-delimited packed f32; 7 per-weekday load percentages (FSRS load balancer)
_FSRS5_WEIGHTS_FIELD = 5  # LEN-delimited packed f32; 19 floats for FSRS-5
_FSRS6_WEIGHTS_FIELD = 6  # LEN-delimited packed f32; 21 floats for FSRS-6
_NEW_PER_DAY_FIELD = 9  # VARINT uint32
_REVIEWS_PER_DAY_FIELD = 10  # VARINT uint32
_BURY_NEW_FIELD = 27  # VARINT bool
_BURY_REVIEW_FIELD = 28  # VARINT bool
_NEW_SPREAD_FIELD = 30  # VARINT uint32 (0=mix, 1=after_reviews, 2=before_reviews)
_NEW_CARD_SORT_ORDER_FIELD = 32  # VARINT enum NewCardSortOrder
_NEW_CARD_GATHER_PRIORITY_FIELD = 34  # VARINT enum NewCardGatherPriority
_DESIRED_RETENTION_FIELD = 37  # FIXED32 float — per /tmp/anki-source/proto/anki/deck_config.proto:188
_MAX_REVIEW_INTERVAL_FIELD = 16  # VARINT uint32
# Field 40 is historical_retention; pre-2026-05-16 code read 40 thinking it was desired_retention.

# Protobuf wire types
_WIRE_TYPE_VARINT = 0
_WIRE_TYPE_FIXED32 = 5

# Default values (Anki's built-in defaults, used when no cache or config override is available)
_DEFAULT_NEW_PER_DAY = 20
_DEFAULT_REVIEWS_PER_DAY = 200
_DEFAULT_NEW_SPREAD = 0

# NewCardSortOrder (deck_config field 32). Anki's app default is TEMPLATE — every
# ord=0 card ranks ahead of every ord=1 card, whatever their positions. That single
# fact is why no production card had ever been served (tunatale-uze6).
_SORT_ORDER_TEMPLATE = 0
_SORT_ORDER_NO_SORT = 1
_SORT_ORDER_TEMPLATE_THEN_RANDOM = 2
_SORT_ORDER_RANDOM_NOTE_THEN_TEMPLATE = 3
_SORT_ORDER_RANDOM_CARD = 4
_DEFAULT_NEW_CARD_SORT_ORDER = _SORT_ORDER_TEMPLATE
#: The orders whose ranking begins with the card template. The two random variants
#: still rank by template first; TT mirrors that half and not their randomisation.
_TEMPLATE_RANKED_SORT_ORDERS = frozenset(
    {_SORT_ORDER_TEMPLATE, _SORT_ORDER_TEMPLATE_THEN_RANDOM, _SORT_ORDER_RANDOM_NOTE_THEN_TEMPLATE}
)

# NewCardGatherPriority (deck_config field 34). Anki's app default is DECK, which
# for a single deck walks its new cards in ASCENDING position.
_GATHER_DECK = 0
_GATHER_LOWEST_POSITION = 1
_GATHER_HIGHEST_POSITION = 2
_GATHER_RANDOM_NOTES = 3
_GATHER_RANDOM_CARDS = 4
_GATHER_DECK_THEN_RANDOM_NOTES = 5
_DEFAULT_NEW_CARD_GATHER_PRIORITY = _GATHER_DECK
#: Only HighestPosition walks positions downward. Everything else — including the
#: random variants, whose randomisation TT does not mirror — walks upward.
_DESCENDING_GATHER_PRIORITIES = frozenset({_GATHER_HIGHEST_POSITION})
_DEFAULT_BURY_NEW = True
_DEFAULT_BURY_REVIEW = True
_DEFAULT_LEARN_STEPS: list[float] = [1.0, 10.0]
_DEFAULT_RELEARN_STEPS: list[float] = [10.0]
_DEFAULT_LOAD_BALANCER_ENABLED = False
# Anki's "New cards ignore review limit" deck option. Default OFF, matching Anki
# (rslib/src/decks/limits.rs:106 — `if !new_cards_ignore_review_limit`).
_DEFAULT_NEW_CARDS_IGNORE_REVIEW_LIMIT = False


def _read_conf_id_for_deck(conn: sqlite3.Connection, deck_name: str) -> int | None:
    """Return the conf_id for the given deck name, or None if not found.

    Reads decks.kind blob → NormalKind (field 1 LEN) → conf_id (field 1 VARINT).
    """
    deck_row = conn.execute("SELECT kind FROM decks WHERE name = ?", (deck_name,)).fetchone()
    if deck_row is None or not deck_row[0]:
        return None

    kind_blob = bytes(deck_row[0]) if isinstance(deck_row[0], memoryview) else deck_row[0]
    normal_kind_bytes = find_len_field(kind_blob, 1)
    if normal_kind_bytes is None:
        return None

    return find_varint_field(normal_kind_bytes, 1)


def _read_config_value_from_deck_config_table(
    conn: sqlite3.Connection,
    deck_name: str,
    *,
    proto_field: int,
    wire_type: int,
    legacy_keys: tuple[str, str] | None = None,
    absent: int | None = None,
) -> int | float | None:
    """Read a deck-config value from Anki's collection.

    Tries the legacy JSON format (col.dconf) first when *legacy_keys* is set,
    then falls back to the modern protobuf format (deck_config table, Anki >=2.1.55).

    For VARINT fields (*wire_type* 0) returns ``int | None``.
    For FIXED32 fields (*wire_type* 5) returns ``float | None``.

    *absent* is what a VARINT field missing from a found config means. DeckConfig.Config
    is proto3 with implicit presence, so a value at its default (0) is not on the wire:
    pass ``absent=0`` for a field where 0 is a real setting (new cards/day). Left None,
    a missing field reads as unknown, for fields whose 0 means nothing (tunatale-6kl).
    """
    # Legacy JSON path (pre-2.1.55 Anki)
    if legacy_keys is not None:
        row = conn.execute("SELECT decks, dconf FROM col LIMIT 1").fetchone()
        if row is None:
            return None

        dconf_raw = row[1] if row[1] else ""
        if dconf_raw:
            try:
                decks = json.loads(row[0] or "{}")
                dconf_json = json.loads(dconf_raw)
            except json.JSONDecodeError, TypeError:
                return None

            deck_info = next(
                (v for v in decks.values() if isinstance(v, dict) and v.get("name") == deck_name),
                None,
            )
            if deck_info is not None:
                conf_id = str(deck_info.get("conf", 1))
                deck_conf = dconf_json.get(conf_id)
                if isinstance(deck_conf, dict):
                    try:
                        val = deck_conf
                        for key in legacy_keys:
                            val = val[key]
                        return int(val)
                    except KeyError, TypeError, ValueError:
                        pass

    # Modern protobuf path (deck_config table)
    try:
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
    except sqlite3.Error:
        return None

    if "deck_config" not in tables or "decks" not in tables:
        return None

    conf_id = _read_conf_id_for_deck(conn, deck_name)
    if conf_id is None:
        return None

    config_row = conn.execute("SELECT config FROM deck_config WHERE id = ?", (conf_id,)).fetchone()
    if config_row is None or not config_row[0]:
        return None

    config_blob = bytes(config_row[0]) if isinstance(config_row[0], memoryview) else config_row[0]

    if wire_type == _WIRE_TYPE_VARINT:
        found = find_varint_field(config_blob, proto_field)
        return absent if found is None else found
    if wire_type == _WIRE_TYPE_FIXED32:
        return find_fixed32_field(config_blob, proto_field)
    return None


def _pb_find_packed_float_field(data: bytes, target_field: int) -> list[float] | None:
    """Scan protobuf bytes for a LEN-delimited packed-float field."""
    if isinstance(data, memoryview):
        data = bytes(data)
    pos = 0
    while pos < len(data):
        try:
            tag, pos = decode_varint(data, pos)
        # Unreachable: decode_varint is total on bytes (bounded loop; truncation
        # returns early, never raises). Guard kept for parser robustness only.
        except Exception:  # pragma: no cover
            return None  # pragma: no cover
        field_num = tag >> 3
        wire_type = tag & 0x7
        if field_num == target_field and wire_type == 2:
            try:
                length, pos = decode_varint(data, pos)
                if length % 4 != 0:
                    return None
                return list(struct.unpack(f"<{length // 4}f", data[pos : pos + length]))
            except Exception:
                return None
        try:
            pos = skip_field(data, pos, wire_type)
        # Unreachable: skip_field advances/returns within bounds for every wire
        # type and never raises on bytes input. Guard kept for robustness only.
        except Exception:  # pragma: no cover
            return None  # pragma: no cover
    return None


def _pb_find_fixed32_float_field(data: bytes, target_field: int) -> float | None:
    """Scan protobuf bytes for a FIXED32 field and return its value as a float."""
    if isinstance(data, memoryview):
        data = bytes(data)
    pos = 0
    while pos < len(data):
        try:
            tag, pos = decode_varint(data, pos)
        # Unreachable: decode_varint is total on bytes (bounded loop; truncation
        # returns early, never raises). Guard kept for parser robustness only.
        except Exception:  # pragma: no cover
            return None  # pragma: no cover
        field_num = tag >> 3
        wire_type = tag & 0x7
        if field_num == target_field and wire_type == 5:
            if pos + 4 > len(data):
                return None
            return struct.unpack("<f", data[pos : pos + 4])[0]
        try:
            pos = skip_field(data, pos, wire_type)
        # Unreachable: skip_field advances/returns within bounds for every wire
        # type and never raises on bytes input. Guard kept for robustness only.
        except Exception:  # pragma: no cover
            return None  # pragma: no cover
    return None


def _read_fsrs_params_from_deck_config_table(conn: sqlite3.Connection, deck_name: str) -> FSRSParams | None:
    """Return FSRSParams from Anki's deck_config protobuf, or None if absent."""
    try:
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
    except sqlite3.Error:
        return None

    if "deck_config" not in tables or "decks" not in tables:
        return None

    conf_id = _read_conf_id_for_deck(conn, deck_name)
    if conf_id is None:
        return None

    config_row = conn.execute("SELECT config FROM deck_config WHERE id = ?", (conf_id,)).fetchone()
    if config_row is None or not config_row[0]:
        return None

    config_blob = config_row[0]
    config_blob = bytes(config_blob) if isinstance(config_blob, memoryview) else config_blob

    # Try field 6 first (FSRS-6: 21 floats)
    weights_6 = _pb_find_packed_float_field(config_blob, _FSRS6_WEIGHTS_FIELD)
    if weights_6 is not None and len(weights_6) == 21:
        retention_raw = _pb_find_fixed32_float_field(config_blob, _DESIRED_RETENTION_FIELD)
        retention = float(retention_raw) if retention_raw is not None else 0.9
        try:
            return FSRSParams(weights=tuple(weights_6), desired_retention=retention)
        # Unreachable: len(weights_6) == 21 is checked above and FSRSParams only
        # raises on wrong length. Guard kept for robustness only.
        except ValueError, TypeError:  # pragma: no cover
            pass  # fall through to field 5

    # Fall back to field 5 (FSRS-5: 19 floats)
    weights_5 = _pb_find_packed_float_field(config_blob, _FSRS5_WEIGHTS_FIELD)
    if weights_5 is not None and len(weights_5) == 19:
        retention_raw = _pb_find_fixed32_float_field(config_blob, _DESIRED_RETENTION_FIELD)
        retention = float(retention_raw) if retention_raw is not None else 0.9
        try:
            return FSRSParams(weights=tuple(weights_5), desired_retention=retention)
        # Unreachable: len(weights_5) == 19 is checked above and FSRSParams only
        # raises on wrong length. Guard kept for robustness only.
        except ValueError, TypeError:  # pragma: no cover
            return None  # pragma: no cover

    return None


def _read_new_per_day_from_anki(conn: sqlite3.Connection, deck_name: str) -> int | None:
    """Return new-cards-per-day from Anki's deck config, or None if unavailable.

    Tries the legacy JSON format (col.dconf) first, then the modern protobuf
    format (deck_config table, Anki =2.1.55).
    """
    return _read_config_value_from_deck_config_table(
        conn,
        deck_name,
        proto_field=_NEW_PER_DAY_FIELD,
        wire_type=_WIRE_TYPE_VARINT,
        legacy_keys=("new", "perDay"),
        # 0 new cards/day is a real setting, and proto3 leaves it off the wire: the
        # owner's Norwegian preset at 0 read as None, and a stale 10 survived (2026-10-27)
        absent=0,
    )


def refresh_daily_new_cap(db: SRSDatabase, conn: sqlite3.Connection, deck_name: str) -> None:
    """Read the new-per-day cap from collection.anki2 and write it to the cache."""
    cap = _read_new_per_day_from_anki(conn, deck_name)
    if cap is not None:
        db.set_anki_state_cache("daily_new_cap", str(cap))


def _read_reviews_per_day_from_anki(conn: sqlite3.Connection, deck_name: str) -> int | None:
    """Return reviews-per-day from Anki's deck config, or None if unavailable.

    Tries the legacy JSON format (col.dconf) first, then the modern protobuf
    format (deck_config table, Anki =2.1.55). Mirrors _read_new_per_day_from_anki
    but reads rev.perDay instead of new.perDay.
    """
    return _read_config_value_from_deck_config_table(
        conn,
        deck_name,
        proto_field=_REVIEWS_PER_DAY_FIELD,
        wire_type=_WIRE_TYPE_VARINT,
        legacy_keys=("rev", "perDay"),
        absent=0,  # as new cards/day: 0 is a real setting and is not on the wire
    )


# Layer 36: daily review cap (render-only).
def refresh_daily_review_cap(db: SRSDatabase, conn: sqlite3.Connection, deck_name: str) -> None:
    """Read the reviews-per-day cap from collection.anki2 and write it to the cache."""
    cap = _read_reviews_per_day_from_anki(conn, deck_name)
    if cap is not None:
        db.set_anki_state_cache("daily_review_cap", str(cap))


def _read_desired_retention_from_deck_config_table(conn: sqlite3.Connection, deck_name: str) -> float | None:
    """Read FSRS desired_retention (field 37 FIXED32) from deck_config.config."""
    return _read_config_value_from_deck_config_table(
        conn, deck_name, proto_field=_DESIRED_RETENTION_FIELD, wire_type=_WIRE_TYPE_FIXED32
    )


def refresh_desired_retention(db: SRSDatabase, conn: sqlite3.Connection, deck_name: str) -> None:
    """Read FSRS desired_retention from collection.anki2 and write it to the cache."""
    dr = _read_desired_retention_from_deck_config_table(conn, deck_name)
    if dr is not None:
        db.set_anki_state_cache("desired_retention", repr(dr))


def resolve_daily_review_cap(db: SRSDatabase) -> tuple[int, str]:
    """Return (cap, source) where source is 'cache', 'config', or 'default'.

    Priority:
    1. anki_state_cache (written during sync) — 'cache'
    2. settings.anki_reviews_per_day_default — 'config'
    3. Hard default 200 — 'default'
    """
    row = db.get_anki_state_cache("daily_review_cap")
    if row is not None:
        value_str, updated_at = row
        try:
            if _config_row_fresh(db, "daily_review_cap", updated_at):
                return (int(value_str), "cache")
        except ValueError, TypeError, OverflowError:
            pass

    config_default = getattr(settings, "anki_reviews_per_day_default", 0)
    if config_default:
        return (config_default, "config")

    return (_DEFAULT_REVIEWS_PER_DAY, "default")


def effective_review_budget(
    review_cap: int,
    reviews_today: int,
    introduced_today: int,
    *,
    interday_learning_due: int = 0,
    new_cards_ignore_review_limit: bool = False,
) -> int:
    """Remaining review-per-day budget, charging today's new-card intros against it.

    Anki's daily review limit is consumed by BOTH reviews done today AND new
    cards introduced today (unless `new_cards_ignore_review_limit` is set, which
    defaults off). Mirror of `rslib/src/decks/limits.rs:104-108` (Anki 26.05)::

        review_limit -= review_today_count;      # reviews done
        if !new_cards_ignore_review_limit {
            review_limit -= new_today_count;      # new cards introduced
        }

    `reviews_today` is `count_reviews_completed_today` (genuine reviews only —
    new-card intros are `last_interval=0`, excluded, Layer 73) and
    `introduced_today` is `count_new_introduced_today` (Anki's `newToday`,
    Layer 26); the two sets are disjoint, so subtracting both never
    double-counts. Layers 76/77.

    Brief #4a: when the collection's `new_cards_ignore_review_limit` option is ON
    (resolved from `newCardsIgnoreReviewLimit` in Anki's config table via
    `resolve_new_cards_ignore_review_limit`), new-card intros do NOT charge the
    review budget — keep the single-source shape by branching here, not at call
    sites. Defaults off (Anki's default).

    Layer 79: `interday_learning_due` (`count_interday_learning_due`) charges the
    budget too — Anki gathers queue=3 day-learning under `LimitKind::Review`
    (gathering.rs:35-61) BEFORE reviews, and that decrement is NOT gated on
    `new_cards_ignore_review_limit` (limits.rs:136 gates only the new re-min).
    Disjoint from `reviews_today`: an interday card *answered* today moved its
    due date out of today's window, so it can't appear in both terms.
    """
    budget = review_cap - reviews_today - interday_learning_due
    if not new_cards_ignore_review_limit:
        budget -= introduced_today
    return max(0, budget)


def refresh_review_settings(db: SRSDatabase, conn: sqlite3.Connection, deck_name: str) -> None:
    """Read newSpread, bury flags and new-card display order from deck_config into the cache."""
    try:
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
    except sqlite3.Error:
        return

    if "deck_config" not in tables or "decks" not in tables:
        return

    conf_id = _read_conf_id_for_deck(conn, deck_name)
    if conf_id is None:
        return

    config_row = conn.execute("SELECT config FROM deck_config WHERE id = ?", (conf_id,)).fetchone()
    if config_row is None or not config_row[0]:
        return

    config_blob = bytes(config_row[0]) if isinstance(config_row[0], memoryview) else config_row[0]

    # DeckConfig.Config is proto3 with implicit presence (no field below is declared
    # `optional`; the file does use `optional` elsewhere, so this is a deliberate
    # choice, not an omission). prost therefore omits a field holding its default,
    # making "absent" wire-identical to "default". Skipping the write on absence let a
    # stale cache value survive forever once the user set the value back to its default
    # — see anki/proto/anki/deck_config.proto (tag 26.05) and tunatale-6kl.
    new_spread = find_varint_field(config_blob, _NEW_SPREAD_FIELD)
    if new_spread is None:
        new_spread = _DEFAULT_NEW_SPREAD
    if new_spread in (0, 1, 2):
        db.set_anki_state_cache("new_spread", str(new_spread))

    # bool fields: absent == false. bool(None) is already False, so the write is
    # unconditional — do not restore an `is not None` guard here.
    bury_new_raw = find_varint_field(config_blob, _BURY_NEW_FIELD)
    db.set_anki_state_cache("bury_new", str(bool(bury_new_raw)))

    bury_reviews_raw = find_varint_field(config_blob, _BURY_REVIEW_FIELD)
    db.set_anki_state_cache("bury_review", str(bool(bury_reviews_raw)))

    # Display order (fields 32/34). Both were hardcoded in TT — TEMPLATE and
    # HighestPosition — until 2026-08-22, when reading the collection showed the two
    # decks disagree: Slovene carries 34 = 2 (HighestPosition, the setting Layer 25
    # describes the user flipping), Norwegian has it absent, i.e. DECK. A per-deck
    # setting cannot be a constant (tunatale-qf6.13). Absent means the proto default
    # here too, so the write is unconditional; the range check only rejects a value
    # from an Anki newer than this enum.
    sort_order = find_varint_field(config_blob, _NEW_CARD_SORT_ORDER_FIELD)
    if sort_order is None:
        sort_order = _DEFAULT_NEW_CARD_SORT_ORDER
    if _SORT_ORDER_TEMPLATE <= sort_order <= _SORT_ORDER_RANDOM_CARD:
        db.set_anki_state_cache("new_card_sort_order", str(sort_order))

    gather_priority = find_varint_field(config_blob, _NEW_CARD_GATHER_PRIORITY_FIELD)
    if gather_priority is None:
        gather_priority = _DEFAULT_NEW_CARD_GATHER_PRIORITY
    if _GATHER_DECK <= gather_priority <= _GATHER_DECK_THEN_RANDOM_NOTES:
        db.set_anki_state_cache("new_card_gather_priority", str(gather_priority))


def resolve_daily_new_cap(db: SRSDatabase) -> tuple[int, str]:
    """Return (cap, source) where source is 'cache', 'config', or 'default'.

    Priority:
    1. anki_state_cache (written during sync) — 'cache'
    2. settings.anki_new_per_day_default — 'config'
    3. Hard default 20 — 'default'
    """
    row = db.get_anki_state_cache("daily_new_cap")
    if row is not None:
        value_str, updated_at = row
        try:
            if _config_row_fresh(db, "daily_new_cap", updated_at):
                return (int(value_str), "cache")
        except ValueError, TypeError, OverflowError:
            pass

    config_default = getattr(settings, "anki_new_per_day_default", 0)
    if config_default:
        return (config_default, "config")

    return (_DEFAULT_NEW_PER_DAY, "default")


def new_card_budget_left(db: SRSDatabase, today: date) -> int:
    """How many of *today*'s new cards are not used yet: the cap less what was introduced or created today."""
    cap, _ = resolve_daily_new_cap(db)
    return max(0, cap - db.count_new_introduced_today(today) - db.count_new_created_today(today))


def resolve_new_spread(db: SRSDatabase) -> tuple[int, str]:
    """Return (new_spread, source) where source is 'cache' or 'default'.

    new_spread: 0=mix, 1=after_reviews, 2=before_reviews
    Default is 0 (mix).
    """
    row = db.get_anki_state_cache("new_spread")
    if row is not None:
        value_str, updated_at = row
        try:
            if _config_row_fresh(db, "new_spread", updated_at):
                val = int(value_str)
                if val in (0, 1, 2):
                    return (val, "cache")
        except ValueError, TypeError, OverflowError:
            pass

    return (_DEFAULT_NEW_SPREAD, "default")


def _resolve_cached_enum(db: SRSDatabase, key: str, valid: range, default: int) -> tuple[int, str]:
    """Return (value, 'cache') for a fresh in-range cached enum, else (default, 'default')."""
    row = db.get_anki_state_cache(key)
    if row is not None:
        value_str, updated_at = row
        try:
            if _config_row_fresh(db, key, updated_at):
                val = int(value_str)
                if val in valid:
                    return (val, "cache")
        except ValueError, TypeError, OverflowError:
            pass
    return (default, "default")


def resolve_new_card_sort_order(db: SRSDatabase) -> tuple[int, str]:
    """Return (NewCardSortOrder, source). Default TEMPLATE, Anki's own app default."""
    return _resolve_cached_enum(
        db,
        "new_card_sort_order",
        range(_SORT_ORDER_TEMPLATE, _SORT_ORDER_RANDOM_CARD + 1),
        _DEFAULT_NEW_CARD_SORT_ORDER,
    )


def resolve_new_card_gather_priority(db: SRSDatabase) -> tuple[int, str]:
    """Return (NewCardGatherPriority, source). Default DECK, Anki's own app default."""
    return _resolve_cached_enum(
        db,
        "new_card_gather_priority",
        range(_GATHER_DECK, _GATHER_DECK_THEN_RANDOM_NOTES + 1),
        _DEFAULT_NEW_CARD_GATHER_PRIORITY,
    )


def new_cards_gather_descending(db: SRSDatabase) -> bool:
    """True when the deck gathers new cards from the HIGHEST position downward.

    The one question the queue needs answered about gather priority: which end of
    the position range does the next new card come from. TT does not mirror the
    random gather variants' randomisation — they walk upward here.
    """
    priority, _ = resolve_new_card_gather_priority(db)
    return priority in _DESCENDING_GATHER_PRIORITIES


def new_cards_ranked_by_template(db: SRSDatabase) -> bool:
    """True when the deck ranks ord=0 ahead of ord=1 regardless of position.

    Under TEMPLATE (Anki's default) a production card can only be served once the
    recognition new pool is empty — the whole of tunatale-uze6. Under NO_SORT the
    gathered order stands and position decides.
    """
    sort_order, _ = resolve_new_card_sort_order(db)
    return sort_order in _TEMPLATE_RANKED_SORT_ORDERS


def resolve_bury_new(db: SRSDatabase) -> tuple[bool, str]:
    """Return (bury_new, source) where source is 'cache' or 'default'.

    Default is True (bury new siblings).
    """
    row = db.get_anki_state_cache("bury_new")
    if row is not None:
        value_str, updated_at = row
        try:
            if _config_row_fresh(db, "bury_new", updated_at):
                return (value_str == "True", "cache")
        except ValueError, TypeError, OverflowError:
            pass

    return (_DEFAULT_BURY_NEW, "default")


def resolve_bury_review(db: SRSDatabase) -> tuple[bool, str]:
    """Return (bury_review, source) where source is 'cache' or 'default'.

    Default is True (bury review siblings).
    """
    row = db.get_anki_state_cache("bury_review")
    if row is not None:
        value_str, updated_at = row
        try:
            if _config_row_fresh(db, "bury_review", updated_at):
                return (value_str == "True", "cache")
        except ValueError, TypeError, OverflowError:
            pass

    return (_DEFAULT_BURY_REVIEW, "default")


def refresh_col_crt(db: SRSDatabase, conn: sqlite3.Connection) -> None:
    """Read ``col.crt`` from collection.anki2 and write it to ``anki_state_cache``.

    Used by Layer 45's col-day-aware elapsed calculation so request handlers
    don't open ``collection.anki2``.
    """
    try:
        row = conn.execute("SELECT crt FROM col LIMIT 1").fetchone()
        if row:
            db.set_anki_state_cache("col_crt", str(row[0]))
    except sqlite3.Error:
        pass


def resolve_col_crt(db: SRSDatabase) -> int | None:
    """Return the cached ``col.crt`` (epoch seconds), or *None* if unavailable.

    Pre-sync (no cache entry) or a corrupt value falls through to *None*;
    callers must accept the UTC-date fallback.
    """
    row = db.get_anki_state_cache("col_crt")
    if row is None:
        return None
    try:
        return int(row[0])
    except ValueError, TypeError:
        return None


_LEARNING_CUTOFF_KEY = "learning_cutoff"


def resolve_learning_cutoff(db: SRSDatabase, fallback: datetime) -> datetime:
    """Return the snapshot time used to split learning cards into ready vs pending buckets.

    Mirrors Anki's `current_learning_cutoff` (rslib scheduler/queue/mod.rs): a frozen
    timestamp that only advances on grade events (and on sync ingest of remote revlogs).
    Between grades, intraday-learning cards whose due timer expires are NOT preempted
    into the head of the queue — they remain pending until the next grade advances the
    cutoff. Without this snapshot, TT recomputes ready/pending against live `now` on every
    poll and surfaces past-due learning cards mid-screen, diverging from Anki.

    `fallback` is used when no cutoff is cached (no grades or sync ingests yet); typical
    callers pass the current UTC time.
    """
    row = db.get_anki_state_cache(_LEARNING_CUTOFF_KEY)
    if row is None:
        return fallback
    value_str, _ = row
    try:
        return datetime.fromisoformat(value_str)
    except ValueError, TypeError:
        return fallback


def advance_learning_cutoff(db: SRSDatabase, when: datetime) -> None:
    """Advance the cached learning cutoff to `when`, never moving it backwards.

    Called from the feedback endpoint after each grade and from sync ingest after each
    Anki revlog row is applied locally. Idempotent: a stale `when` is silently ignored.
    """
    row = db.get_anki_state_cache(_LEARNING_CUTOFF_KEY)
    if row is not None and when <= datetime.fromisoformat(row[0]):
        return
    db.set_anki_state_cache(_LEARNING_CUTOFF_KEY, when.isoformat())


_SESSION_MAIN_QUEUE_KEY = "session_main_queue"


def get_session_main_queue(db: SRSDatabase, today: date) -> list[tuple[int, str]] | None:
    """Return the cached frozen main-queue order (review+new mix) if it was built today.

    Mirrors Anki's behavior of building `main` once at deck-open and popping from
    the head as cards are graded — the intersperser order does not change between
    grades. Without this freeze, TT recomputes the order on every `/review-queue`
    call and always serves the lowest-R review next, diverging from Anki whenever
    the intersperser would have placed a new card mid-sequence.

    Validates both the day (implicit invalidation at rollover) and the logic_version
    (explicit invalidation when queue-assembly algorithm changes). A mismatch on either
    triggers a rebuild path (returns None).

    Returns a list of `(collocation_id, direction_str)` keys in build-time order,
    or None if no cache exists for today (caller should build and cache).
    """
    from app.srs.anki_mirror.cache_registry import REGISTRY

    row = db.get_anki_state_cache(_SESSION_MAIN_QUEUE_KEY)
    if row is None:
        return None
    try:
        data = json.loads(row[0])
    except json.JSONDecodeError, TypeError:
        return None
    if data.get("day") != today.isoformat():
        return None

    # Validate logic_version: mismatch triggers rebuild (same as day mismatch)
    expected_version = REGISTRY["session_main_queue"].logic_version
    if data.get("v") != expected_version:
        return None

    items = data.get("items", [])
    return [(int(item["cid"]), str(item["dir"])) for item in items]


def set_session_main_queue(db: SRSDatabase, today: date, items: list[tuple[int, str]]) -> None:
    """Cache the frozen main-queue order keyed by today's date.

    Stamps the payload with logic_version from the registry. When queue-assembly
    logic changes, bump session_main_queue's logic_version in cache_registry.py;
    stale cached queues will be invalidated (treated like day mismatch → rebuild).
    """
    from app.srs.anki_mirror.cache_registry import REGISTRY

    logic_version = REGISTRY["session_main_queue"].logic_version
    payload = {
        "v": logic_version,
        "day": today.isoformat(),
        "items": [{"cid": cid, "dir": d} for cid, d in items],
    }
    db.set_anki_state_cache(_SESSION_MAIN_QUEUE_KEY, json.dumps(payload))


def clear_session_main_queue(db: SRSDatabase) -> None:
    """Invalidate the frozen main-queue cache so the next /review-queue rebuilds.

    Mirrors Anki's `requires_study_queue_rebuild` (queue/mod.rs:211-215) which
    flags a rebuild on sync completion, deck-config change, deck switch, and
    options changes. TT call sites: sync_pull (post-ingest), deck-config writes.
    Idempotent — safe to call when no cache exists.
    """
    db.delete_anki_state_cache(_SESSION_MAIN_QUEUE_KEY)


def refresh_fsrs_params(db: SRSDatabase, conn: sqlite3.Connection, deck_name: str) -> None:
    """Read FSRS params from collection.anki2 and write them to the cache."""
    # Check if decks table exists (modern Anki format)
    try:
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
    except sqlite3.Error:
        return

    if "decks" in tables:
        deck_row = conn.execute("SELECT 1 FROM decks WHERE name = ?", (deck_name,)).fetchone()
        if deck_row is None:
            return  # deck missing; expected for misconfigured deck name — no warning

    params = _read_fsrs_params_from_deck_config_table(conn, deck_name)
    if params is None:
        if "decks" in tables:
            _log.warning(
                "refresh_fsrs_params: deck %r has a deck_config blob but no readable FSRS params "
                "(likely FSRS-6 21-weight or unexpected field numbers); TunaTale will use FSRS defaults",
                deck_name,
            )
        return

    db.set_anki_state_cache(
        "fsrs_params",
        json.dumps(
            {
                "weights": list(params.weights),
                "desired_retention": params.desired_retention,
                "version": params.version,
            }
        ),
    )


def resolve_fsrs_params(db: SRSDatabase) -> tuple[FSRSParams, str]:
    """Return (params, source) where source is 'cache' or 'default'.

    ``db`` is REQUIRED — see :func:`resolve_learning_steps` for why.
    """
    row = db.get_anki_state_cache("fsrs_params")
    if row is not None:
        value_str, updated_at = row
        try:
            if _config_row_fresh(db, "fsrs_params", updated_at):
                cached = json.loads(value_str)
                # Backward compat: old cache rows lack "version"; infer from weight count
                return (
                    FSRSParams(
                        weights=tuple(cached["weights"]),
                        desired_retention=float(cached["desired_retention"]),
                    ),
                    "cache",
                )
        except ValueError, TypeError, KeyError:
            pass

    return (DEFAULT_FSRS5_PARAMS, "default")


def _read_learning_steps_from_deck_config_table(
    conn: sqlite3.Connection, deck_name: str
) -> tuple[list[float], list[float]] | None:
    """Return (learn_steps, relearn_steps) from Anki's deck_config protobuf, or None if absent."""
    try:
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
    except sqlite3.Error:
        return None

    if "deck_config" not in tables or "decks" not in tables:
        return None

    conf_id = _read_conf_id_for_deck(conn, deck_name)
    if conf_id is None:
        return None

    config_row = conn.execute("SELECT config FROM deck_config WHERE id = ?", (conf_id,)).fetchone()
    if config_row is None or not config_row[0]:
        return None

    config_blob = config_row[0]
    config_blob = bytes(config_blob) if isinstance(config_blob, memoryview) else config_blob

    learn_steps = _pb_find_packed_float_field(config_blob, _LEARN_STEPS_FIELD)
    relearn_steps = _pb_find_packed_float_field(config_blob, _RELEARN_STEPS_FIELD)

    if learn_steps is None and relearn_steps is None:
        return None

    return (learn_steps or [], relearn_steps or [])


def refresh_learning_steps(db: SRSDatabase, conn: sqlite3.Connection, deck_name: str) -> None:
    """Read learning steps from collection.anki2 and write them to the cache."""
    steps = _read_learning_steps_from_deck_config_table(conn, deck_name)
    if steps is not None:
        learn_steps, relearn_steps = steps
        db.set_anki_state_cache("learn_steps", json.dumps(learn_steps))
        db.set_anki_state_cache("relearn_steps", json.dumps(relearn_steps))


def resolve_learning_steps(db: SRSDatabase) -> tuple[list[float], str]:
    """Return (steps, source) where source is 'cache' or 'default'.

    Steps are in minutes (float). Default is [1.0, 10.0] (Anki's default).

    ``db`` is REQUIRED. These resolvers used to fall back to a database built
    from ``settings.database_url`` when given none — but that is the SINGULAR
    setting, which on a multi-language install names one language (Slovene
    here) regardless of the request. An unwired caller therefore scheduled a
    Norwegian card on Slovene steps, silently and with no error (Layer 82). The
    parameter is now mandatory so an unwired caller is a ``TypeError`` at the
    call site instead of a wrong answer; resolve the db through
    ``resolve_language_context(code, settings)`` and pass it in.
    """
    row = db.get_anki_state_cache("learn_steps")
    if row is not None:
        value_str, updated_at = row
        try:
            if _config_row_fresh(db, "learn_steps", updated_at):
                return (json.loads(value_str), "cache")
        except ValueError, TypeError, OverflowError:
            pass

    return (_DEFAULT_LEARN_STEPS, "default")


def resolve_relearning_steps(db: SRSDatabase) -> tuple[list[float], str]:
    """Return (steps, source) where source is 'cache' or 'default'.

    Steps are in minutes (float). Default is [10.0] (Anki's default).

    ``db`` is REQUIRED — see :func:`resolve_learning_steps` for why.
    """
    row = db.get_anki_state_cache("relearn_steps")
    if row is not None:
        value_str, updated_at = row
        try:
            if _config_row_fresh(db, "relearn_steps", updated_at):
                return (json.loads(value_str), "cache")
        except ValueError, TypeError, OverflowError:
            pass

    return (_DEFAULT_RELEARN_STEPS, "default")


def _read_easy_days_from_deck_config_table(conn: sqlite3.Connection, deck_name: str) -> list[float] | None:
    """Return the 7 easy_days_percentages from Anki's deck_config protobuf, or None.

    Field 4, ``repeated float`` (packed f32) — same encoding as learn/relearn steps.
    """
    try:
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
    except sqlite3.Error:
        return None

    if "deck_config" not in tables or "decks" not in tables:
        return None

    conf_id = _read_conf_id_for_deck(conn, deck_name)
    if conf_id is None:
        return None

    config_row = conn.execute("SELECT config FROM deck_config WHERE id = ?", (conf_id,)).fetchone()
    if config_row is None or not config_row[0]:
        return None

    config_blob = config_row[0]
    config_blob = bytes(config_blob) if isinstance(config_blob, memoryview) else config_blob
    return _pb_find_packed_float_field(config_blob, _EASY_DAYS_FIELD)


def refresh_easy_days(db: SRSDatabase, conn: sqlite3.Connection, deck_name: str) -> None:
    """Read easy_days_percentages from collection.anki2 and cache it (JSON list)."""
    days = _read_easy_days_from_deck_config_table(conn, deck_name)
    if days is not None:
        db.set_anki_state_cache("easy_days_percentages", json.dumps(days))


def resolve_easy_days(db: SRSDatabase) -> list[float] | None:
    """Return the cached easy_days_percentages list, or None (→ all-Normal).

    None means the deck has no EasyDay overrides; LoadBalancer(None, ...) then
    treats every weekday as Normal (load_balancer.rs:284-298).
    """
    row = db.get_anki_state_cache("easy_days_percentages")
    if row is None:
        return None
    try:
        return json.loads(row[0])
    except ValueError, TypeError:
        return None


def _read_load_balancer_enabled_from_config_table(conn: sqlite3.Connection) -> bool | None:
    """Read loadBalancerEnabled from Anki's config table.

    Global collection preference, stored as JSON bool bytes (b'true' / b'false').
    Returns None if the key or table is absent (Anki's default is false).
    """
    try:
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
    except sqlite3.Error:
        return None

    if "config" not in tables:
        return None

    row = conn.execute("SELECT val FROM config WHERE key = 'loadBalancerEnabled'").fetchone()
    if not row:
        return None
    return row[0] == b"true"


def refresh_load_balancer_enabled(db: SRSDatabase, conn: sqlite3.Connection) -> None:
    """Read loadBalancerEnabled from Anki's config table and cache it."""
    val = _read_load_balancer_enabled_from_config_table(conn)
    if val is not None:
        db.set_anki_state_cache("load_balancer_enabled", "true" if val else "false")


def resolve_load_balancer_enabled(db: SRSDatabase) -> bool:
    """Return the cached loadBalancerEnabled flag. Defaults to False (Anki's default)."""
    row = db.get_anki_state_cache("load_balancer_enabled")
    if row is not None:
        return row[0] == "true"
    return _DEFAULT_LOAD_BALANCER_ENABLED


def _read_new_cards_ignore_review_limit_from_config_table(conn: sqlite3.Connection) -> bool | None:
    """Read newCardsIgnoreReviewLimit from Anki's config table.

    Collection-level bool (the deck-options UI edits it, but Anki persists it at
    collection scope — `col.get_config_bool(BoolKey::NewCardsIgnoreReviewLimit)`,
    rslib/src/scheduler/queue/builder/mod.rs:132). Stored as JSON bool bytes
    (b'true' / b'false'). Storage key confirmed empirically against the binary
    (brief #4a). Returns None if the key or table is absent (Anki's default false).
    """
    try:
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
    except sqlite3.Error:
        return None

    if "config" not in tables:
        return None

    row = conn.execute("SELECT val FROM config WHERE key = 'newCardsIgnoreReviewLimit'").fetchone()
    if not row:
        return None
    return row[0] == b"true"


def refresh_new_cards_ignore_review_limit(db: SRSDatabase, conn: sqlite3.Connection) -> None:
    """Read newCardsIgnoreReviewLimit from Anki's config table and cache it."""
    val = _read_new_cards_ignore_review_limit_from_config_table(conn)
    if val is not None:
        db.set_anki_state_cache("new_cards_ignore_review_limit", "true" if val else "false")


def resolve_new_cards_ignore_review_limit(db: SRSDatabase) -> bool:
    """Return the cached newCardsIgnoreReviewLimit flag. Defaults to False (Anki's default)."""
    row = db.get_anki_state_cache("new_cards_ignore_review_limit")
    if row is not None:
        return row[0] == "true"
    return _DEFAULT_NEW_CARDS_IGNORE_REVIEW_LIMIT


def warn_if_multi_deck_preset(conn: sqlite3.Connection, deck_name: str, *, own_deck_ids: Collection[int]) -> None:
    """Log a WARNING if a deck TT does not read shares *deck_name*'s preset (Layer 55).

    The load-balancer histogram is bit-exact only because every card on the
    preset is one TT holds, so TT's own ``collocation_directions`` IS the whole
    same-preset due histogram. *own_deck_ids* are the decks TT reads for this
    language (the deck and its subdecks, ``sqlite_reader.find_deck_tree_ids``):
    those hide nothing. If any other deck joins the preset, Anki's histogram
    gains cards TT can't see and the live-balanced pick silently drifts. This is
    a cheap sync-time tripwire, not a correctness gate.
    """
    try:
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
    except sqlite3.Error:
        return
    if "decks" not in tables:
        return

    target_conf = _read_conf_id_for_deck(conn, deck_name)
    if target_conf is None:
        return
    others = [
        name
        for deck_id, name in conn.execute("SELECT id, name FROM decks").fetchall()
        if deck_id not in own_deck_ids and _read_conf_id_for_deck(conn, name) == target_conf
    ]
    if others:
        _log.warning(
            "Load-balancer single-preset invariant broken: %d deck(s) TunaTale does not read share %r's preset (%s). "
            "The live-grade due histogram will diverge from Anki until they're split.",
            len(others),
            deck_name,
            # The decks table separates subdecks with \x1f; print the name Anki shows.
            ", ".join(sorted(name.replace("\x1f", "::") for name in others)),
        )


def build_live_load_balancer(
    db: SRSDatabase,
    *,
    now: datetime | None = None,
    col_crt: int | None = None,
) -> object | None:
    """Construct the per-request FSRS load balancer from TT state (Layer 55).

    Returns ``None`` (→ pure-fuzz, unchanged behaviour) when the deck's
    ``loadBalancerEnabled`` is off or ``col.crt`` hasn't been synced yet.

    Faithful to Anki's model (build once at queue-build, ``add_card`` each answer,
    never remove): the histogram is the sync-frozen ``anki_due`` snapshot — which IS
    Anki's queue-build input, since TT grades never touch ``anki_due`` — plus this
    session's TT-native grades replayed via ``add_card`` (rule: a TT grade moves
    ``due_at`` but not ``anki_due``, so the new position must be added explicitly).
    The caller threads the returned object into ``schedule()`` and ``add_card``s each
    card it grades, so later grades in a multi-card request see earlier ones.
    """
    if not resolve_load_balancer_enabled(db):
        return None
    if now is None:
        now = datetime.now(UTC)
    if col_crt is None:
        col_crt = resolve_col_crt(db)
    if col_crt is None:
        return None

    from app.srs.anki_mirror.load_balancer import LOAD_BALANCE_DAYS, LoadBalancer

    # `today` is compared against `anki_due`, which holds Anki's own col-day
    # numbers, so it has to be the day Anki is on.
    #
    # `next_day_at` is Anki's real next rollover instant rather than
    # `col_crt + (today + 1) * 86400`. That arithmetic was only ever right
    # because a real `col.crt` sits at 4 AM local, so whole days from it land
    # back on 4 AM local — it silently encodes the same assumption
    # `compute_anki_day_index` did, and drifts an hour across a DST change.
    # `local_next_rollover` is verified equal to Anki's `col.sched.day_cutoff`
    # in tests/test_parity_grade_elapsed.py. It matters here because the
    # easy-days map turns this instant into WEEKDAYS.
    today = anki_today_col_day(col_crt, now)
    next_day_at = int(local_next_rollover(now).timestamp())
    bury_reviews, _ = resolve_bury_review(db)
    easy_days = resolve_easy_days(db)

    lb = LoadBalancer(easy_days, next_day_at, bury_reviews=bury_reviews)
    for akid, nid, due in db.get_load_balancer_histogram(today, LOAD_BALANCE_DAYS):
        lb.add_card(akid or 0, nid or 0, due - today)
    for akid, nid, interval in db.get_load_balancer_session_replay():
        lb.add_card(akid or 0, nid or 0, interval)
    return lb


def _read_fsrs_short_term_from_config_table(conn: sqlite3.Connection) -> bool | None:
    """Read fsrsShortTermWithStepsEnabled from Anki's config table.

    Global user preference, stored as JSON bool bytes (b'true' / b'false').
    Returns None if the key or table is absent (Anki's default is false).
    """
    try:
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
    except sqlite3.Error:
        return None

    if "config" not in tables:
        return None

    row = conn.execute("SELECT val FROM config WHERE key = 'fsrsShortTermWithStepsEnabled'").fetchone()
    if not row:
        return None
    return row[0] == b"true"


def refresh_fsrs_short_term_flag(db: SRSDatabase, conn: sqlite3.Connection) -> None:
    """Read fsrsShortTermWithStepsEnabled from Anki's config table and cache it."""
    val = _read_fsrs_short_term_from_config_table(conn)
    if val is not None:
        db.set_anki_state_cache("fsrs_short_term_with_steps_enabled", "true" if val else "false")


def _read_maximum_review_interval_from_anki(conn: sqlite3.Connection, deck_name: str) -> int | None:
    """Return maximum_review_interval from Anki's deck config, or None if unavailable."""
    return _read_config_value_from_deck_config_table(
        conn, deck_name, proto_field=_MAX_REVIEW_INTERVAL_FIELD, wire_type=_WIRE_TYPE_VARINT
    )


def refresh_maximum_review_interval(db: SRSDatabase, conn: sqlite3.Connection, deck_name: str) -> None:
    """Read maximum_review_interval from collection.anki2 and write it to the cache."""
    val = _read_maximum_review_interval_from_anki(conn, deck_name)
    if val is not None:
        db.set_anki_state_cache("maximum_review_interval", str(val))


_DEFAULT_MAXIMUM_REVIEW_INTERVAL = 36500


def resolve_maximum_review_interval(db: SRSDatabase) -> tuple[int, str]:
    """Return (max_ivl, source) where source is 'cache' or 'default'.

    Priority:
    1. anki_state_cache (written during sync) — 'cache'
    2. Hard default 36500 — 'default'
    """
    row = db.get_anki_state_cache("maximum_review_interval")
    if row is not None:
        value_str, updated_at = row
        try:
            if _config_row_fresh(db, "maximum_review_interval", updated_at):
                return (int(value_str), "cache")
        except ValueError, TypeError, OverflowError:
            pass

    return (_DEFAULT_MAXIMUM_REVIEW_INTERVAL, "default")
