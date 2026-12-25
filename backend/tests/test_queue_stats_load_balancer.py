"""Config readers for the FSRS load balancer (Layer 55).

`loadBalancerEnabled` is a global collection-config bool (config table, like
`fsrsShortTermWithStepsEnabled`). `easy_days_percentages` is a per-preset
repeated float (deck_config protobuf field 4, same packed-float encoding as
learn/relearn steps). Both are read at sync time and cached so the live grade
path never opens collection.anki2.
"""

from __future__ import annotations

import logging
import sqlite3
import struct
from datetime import UTC, datetime

import pytest

from app.plugins.anki_sync.sqlite_reader import find_deck_tree_ids
from app.srs.anki_mirror.load_balancer import LOAD_BALANCE_DAYS
from app.srs.anki_mirror.protobuf_wire import anki_today_col_day
from app.srs.anki_mirror.queue_stats import (
    _EASY_DAYS_FIELD,
    _read_easy_days_from_deck_config_table,
    _read_load_balancer_enabled_from_config_table,
    build_live_load_balancer,
    refresh_easy_days,
    refresh_load_balancer_enabled,
    resolve_easy_days,
    resolve_load_balancer_enabled,
    warn_if_multi_deck_preset,
)
from app.srs.database import SRSDatabase
from tests._helpers.localtz import local_timezone
from tests._helpers.protobuf import encode_varint, pb_len_field, pb_varint_field

# A fixed crt + now, and a pinned zone, so "today" is deterministic across the
# run. The zone is not decoration: Anki's study day is a LOCAL calendar day, so
# `anki_today_col_day` — which is what `build_live_load_balancer` calls — gives
# different answers in different zones for the same instant. The autouse fixture
# below puts the code under test in the same zone this constant was computed in;
# without it the histogram offsets below are off by one wherever the two
# disagree.
#
# `_TODAY` used to be `compute_anki_day_index(...)`, i.e. the implementation
# restated. It agreed with production only while production shared that bug.
_COL_CRT = 1_700_000_000
_NOW = datetime(2026, 5, 24, 18, 0, tzinfo=UTC)
_ZONE = "UTC"
with local_timezone(_ZONE):
    _TODAY = anki_today_col_day(_COL_CRT, _NOW)


@pytest.fixture(autouse=True)
def _pinned_zone():
    """Run every test in this module in the zone `_TODAY` was computed for."""
    with local_timezone(_ZONE):
        yield


def _insert_direction(
    db: SRSDatabase,
    *,
    coll_id: int,
    note_id: int,
    card_id: int,
    anki_due: int | None,
    direction: str = "recognition",
    dirty_fsrs: int = 0,
    state: str = "review",
) -> None:
    with db._get_conn() as conn:
        conn.execute(
            "INSERT OR IGNORE INTO collocations (id, text, anki_note_id) VALUES (?, ?, ?)",
            (coll_id, f"c{coll_id}", note_id),
        )
        conn.execute(
            "INSERT INTO collocation_directions "
            "(collocation_id, direction, due_at, anki_card_id, anki_due, dirty_fsrs, state) "
            "VALUES (?, ?, '2026-01-01T00:00:00+00:00', ?, ?, ?, ?)",
            (coll_id, direction, card_id, anki_due, dirty_fsrs, state),
        )
        conn.commit()


def _insert_revlog(db: SRSDatabase, *, rid: int, coll_id: int, direction: str, interval: int, card_id: int) -> None:
    with db._get_conn() as conn:
        conn.execute(
            "INSERT INTO tt_revlog "
            "(id, collocation_id, direction, button_chosen, interval, last_interval, factor, "
            "taken_millis, review_kind, anki_card_id) VALUES (?, ?, ?, 3, ?, 1, 0, 0, 1, ?)",
            (rid, coll_id, direction, interval, card_id),
        )
        conn.commit()


def _make_config_conn(value: bytes | None):
    """Anki connection with a `config` table; optionally set loadBalancerEnabled."""
    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE config (key TEXT PRIMARY KEY, val BLOB, mtime_secs INT, usn INT)")
    if value is not None:
        conn.execute("INSERT INTO config (key, val) VALUES ('loadBalancerEnabled', ?)", (value,))
    conn.commit()
    return conn


def _make_deck_config_blob_with_easy_days(easy_days):
    blob = b""
    if easy_days is not None:
        payload = struct.pack(f"<{len(easy_days)}f", *easy_days)
        tag = encode_varint((_EASY_DAYS_FIELD << 3) | 2)
        blob += tag + encode_varint(len(payload)) + payload
    return blob


def _make_modern_anki_conn_with_easy_days(deck_name="0. Slovene", easy_days=None):
    """Modern Anki connection with easy_days_percentages in deck_config."""
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    config_id = 1774580286260
    deck_id = 12345

    conn.execute(
        "CREATE TABLE deck_config (id INTEGER PRIMARY KEY, name TEXT, mtime_secs INTEGER, usn INTEGER, config BLOB)"
    )
    conn.execute(
        "INSERT INTO deck_config VALUES (?, ?, 0, -1, ?)",
        (config_id, "Slovene", _make_deck_config_blob_with_easy_days(easy_days)),
    )
    conn.execute(
        "CREATE TABLE decks (id INTEGER PRIMARY KEY, name TEXT, mtime_secs INTEGER, "
        "usn INTEGER, common BLOB, kind BLOB)"
    )
    inner = pb_varint_field(1, config_id)
    conn.execute(
        "INSERT INTO decks VALUES (?, ?, 0, -1, NULL, ?)",
        (deck_id, deck_name, pb_len_field(1, inner)),
    )
    conn.commit()
    return conn


class TestEasyDaysField:
    def test_field_is_4(self):
        # repeated float easy_days_percentages = 4; (deck_config.proto:190)
        assert _EASY_DAYS_FIELD == 4


class TestLoadBalancerEnabledReader:
    def test_reads_true(self):
        conn = _make_config_conn(b"true")
        assert _read_load_balancer_enabled_from_config_table(conn) is True
        conn.close()

    def test_reads_false(self):
        conn = _make_config_conn(b"false")
        assert _read_load_balancer_enabled_from_config_table(conn) is False
        conn.close()

    def test_missing_key_returns_none(self):
        conn = _make_config_conn(None)
        assert _read_load_balancer_enabled_from_config_table(conn) is None
        conn.close()

    def test_no_config_table_returns_none(self):
        conn = sqlite3.connect(":memory:")
        assert _read_load_balancer_enabled_from_config_table(conn) is None
        conn.close()

    def test_returns_none_on_closed_connection(self):
        """Closed connection raises sqlite3.ProgrammingError on the sqlite_master probe."""
        conn = sqlite3.connect(":memory:")
        conn.close()
        assert _read_load_balancer_enabled_from_config_table(conn) is None

    def test_refresh_then_resolve(self):
        conn = _make_config_conn(b"true")
        db = SRSDatabase(":memory:")
        refresh_load_balancer_enabled(db, conn)
        assert resolve_load_balancer_enabled(db) is True
        conn.close()

    def test_refresh_false_then_resolve(self):
        conn = _make_config_conn(b"false")
        db = SRSDatabase(":memory:")
        refresh_load_balancer_enabled(db, conn)
        assert resolve_load_balancer_enabled(db) is False
        conn.close()

    def test_refresh_noop_when_key_absent(self):
        conn = _make_config_conn(None)
        db = SRSDatabase(":memory:")
        refresh_load_balancer_enabled(db, conn)
        # Nothing cached → resolve falls back to default (False).
        assert resolve_load_balancer_enabled(db) is False
        conn.close()

    def test_resolve_defaults_false(self):
        assert resolve_load_balancer_enabled(SRSDatabase(":memory:")) is False

    def test_resolve_with_new_db_returns_default(self):
        assert resolve_load_balancer_enabled(SRSDatabase(":memory:")) is False


class TestEasyDaysReader:
    def test_reads_seven_floats(self):
        days = [1.0, 0.0, 0.5, 1.0, 1.0, 1.0, 1.0]
        conn = _make_modern_anki_conn_with_easy_days(easy_days=days)
        out = _read_easy_days_from_deck_config_table(conn, "0. Slovene")
        assert out == days
        conn.close()

    def test_absent_returns_none(self):
        conn = _make_modern_anki_conn_with_easy_days(easy_days=None)
        assert _read_easy_days_from_deck_config_table(conn, "0. Slovene") is None
        conn.close()

    def test_no_tables_returns_none(self):
        conn = sqlite3.connect(":memory:")
        assert _read_easy_days_from_deck_config_table(conn, "0. Slovene") is None
        conn.close()

    def test_returns_none_on_closed_connection(self):
        """Closed connection raises sqlite3.ProgrammingError on the sqlite_master probe."""
        conn = sqlite3.connect(":memory:")
        conn.close()
        assert _read_easy_days_from_deck_config_table(conn, "0. Slovene") is None

    def test_resolve_corrupt_cache_value_falls_back_to_none(self):
        """Non-JSON cached value: json.loads(row[0]) raises → None."""
        db = SRSDatabase(":memory:")
        db.set_anki_state_cache("easy_days_percentages", "not-json")
        assert resolve_easy_days(db) is None

    def test_unknown_deck_returns_none(self):
        conn = _make_modern_anki_conn_with_easy_days(easy_days=[1.0] * 7)
        assert _read_easy_days_from_deck_config_table(conn, "Nonexistent") is None
        conn.close()

    def test_refresh_then_resolve(self):
        days = [1.0, 1.0, 0.0, 1.0, 1.0, 0.5, 1.0]
        conn = _make_modern_anki_conn_with_easy_days(easy_days=days)
        db = SRSDatabase(":memory:")
        refresh_easy_days(db, conn, "0. Slovene")
        assert resolve_easy_days(db) == days
        conn.close()

    def test_refresh_noop_when_absent(self):
        conn = _make_modern_anki_conn_with_easy_days(easy_days=None)
        db = SRSDatabase(":memory:")
        refresh_easy_days(db, conn, "0. Slovene")
        assert resolve_easy_days(db) is None
        conn.close()

    def test_resolve_defaults_none(self):
        assert resolve_easy_days(SRSDatabase(":memory:")) is None

    def test_resolve_with_new_db_returns_default(self):
        assert resolve_easy_days(SRSDatabase(":memory:")) is None


class TestLoadBalancerDBHelpers:
    def test_histogram_buckets_in_range_only(self):
        db = SRSDatabase(":memory:")
        # In range: today+0, today+5, today+98. Out: today-1, today+99, NULL.
        _insert_direction(db, coll_id=1, note_id=10, card_id=100, anki_due=_TODAY)
        _insert_direction(db, coll_id=2, note_id=20, card_id=200, anki_due=_TODAY + 5)
        _insert_direction(db, coll_id=3, note_id=30, card_id=300, anki_due=_TODAY + 98)
        _insert_direction(db, coll_id=4, note_id=40, card_id=400, anki_due=_TODAY - 1)
        _insert_direction(db, coll_id=5, note_id=50, card_id=500, anki_due=_TODAY + 99)
        _insert_direction(db, coll_id=6, note_id=60, card_id=600, anki_due=None)
        rows = db.get_load_balancer_histogram(_TODAY, LOAD_BALANCE_DAYS)
        dues = sorted(due for _, _, due in rows)
        assert dues == [_TODAY, _TODAY + 5, _TODAY + 98]

    def test_histogram_skips_unsynced(self):
        db = SRSDatabase(":memory:")
        with db._get_conn() as conn:
            conn.execute("INSERT INTO collocations (id, text, anki_note_id) VALUES (1, 'x', NULL)")
            conn.execute(
                "INSERT INTO collocation_directions "
                "(collocation_id, direction, due_at, anki_card_id, anki_due, state) "
                "VALUES (1, 'recognition', '2026-01-01T00:00:00+00:00', NULL, ?, 'review')",
                (_TODAY + 1,),
            )
            conn.commit()
        assert db.get_load_balancer_histogram(_TODAY, LOAD_BALANCE_DAYS) == []

    def test_session_replay_uses_latest_dirty_interval(self):
        db = SRSDatabase(":memory:")
        _insert_direction(db, coll_id=1, note_id=10, card_id=100, anki_due=_TODAY, dirty_fsrs=1)
        # two grades; the latest (higher id) interval=7 wins over the earlier interval=3
        _insert_revlog(db, rid=1000, coll_id=1, direction="recognition", interval=3, card_id=100)
        _insert_revlog(db, rid=2000, coll_id=1, direction="recognition", interval=7, card_id=100)
        # a clean direction must NOT be replayed
        _insert_direction(db, coll_id=2, note_id=20, card_id=200, anki_due=_TODAY, dirty_fsrs=0)
        _insert_revlog(db, rid=3000, coll_id=2, direction="recognition", interval=9, card_id=200)
        rows = db.get_load_balancer_session_replay()
        assert rows == [(100, 10, 7)]

    def test_session_replay_leaves_out_a_direction_in_learning(self):
        """An interday learning step is written in days (Anki's maybe_as_days), so a
        dirty direction still in (re)learning must not replay as a review day."""
        db = SRSDatabase(":memory:")
        _insert_direction(db, coll_id=1, note_id=10, card_id=100, anki_due=_TODAY, dirty_fsrs=1, state="learning")
        _insert_revlog(db, rid=1000, coll_id=1, direction="recognition", interval=1, card_id=100)
        _insert_direction(db, coll_id=2, note_id=20, card_id=200, anki_due=_TODAY, dirty_fsrs=1, state="relearning")
        _insert_revlog(db, rid=2000, coll_id=2, direction="recognition", interval=2, card_id=200)
        assert db.get_load_balancer_session_replay() == []


class TestBuildLiveLoadBalancer:
    def _enable(self, db: SRSDatabase, *, enabled: bool = True) -> None:
        db.set_anki_state_cache("load_balancer_enabled", "true" if enabled else "false")
        db.set_anki_state_cache("col_crt", str(_COL_CRT))

    def test_disabled_returns_none(self):
        db = SRSDatabase(":memory:")
        self._enable(db, enabled=False)
        assert build_live_load_balancer(db, now=_NOW) is None

    def test_no_col_crt_returns_none(self):
        db = SRSDatabase(":memory:")
        db.set_anki_state_cache("load_balancer_enabled", "true")
        # col_crt cache absent → cannot compute day index
        assert build_live_load_balancer(db, now=_NOW) is None

    def test_builds_histogram_from_anki_due(self):
        db = SRSDatabase(":memory:")
        self._enable(db)
        _insert_direction(db, coll_id=1, note_id=10, card_id=100, anki_due=_TODAY + 5)
        _insert_direction(db, coll_id=2, note_id=20, card_id=200, anki_due=_TODAY + 5)
        _insert_direction(db, coll_id=3, note_id=30, card_id=300, anki_due=_TODAY + 12)
        # Pass col_crt explicitly (the live grade path does this) — exercises the
        # branch that skips the resolve_col_crt fallback.
        lb = build_live_load_balancer(db, now=_NOW, col_crt=_COL_CRT)
        assert lb is not None
        assert len(lb.days[5].cards) == 2
        assert len(lb.days[12].cards) == 1

    def test_replays_dirty_session_grades(self):
        db = SRSDatabase(":memory:")
        self._enable(db)
        # one card due today (offset 0), graded in TT this session to interval 8.
        _insert_direction(db, coll_id=1, note_id=10, card_id=100, anki_due=_TODAY, dirty_fsrs=1)
        _insert_revlog(db, rid=1000, coll_id=1, direction="recognition", interval=8, card_id=100)
        lb = build_live_load_balancer(db, now=_NOW)
        assert lb is not None
        # stale day-0 entry (anki_due) is kept AND the new position is added (never remove)
        assert len(lb.days[0].cards) == 1
        assert len(lb.days[8].cards) == 1

    def test_passes_bury_reviews_and_easy_days(self):
        db = SRSDatabase(":memory:")
        self._enable(db)
        db.set_anki_state_cache("bury_review", "False")
        db.set_anki_state_cache("easy_days_percentages", "[1.0, 0.0, 1.0, 1.0, 1.0, 1.0, 1.0]")
        lb = build_live_load_balancer(db, now=_NOW)
        assert lb is not None
        assert lb.bury_reviews is False
        assert lb.easy_days[1] != lb.easy_days[0]  # Tuesday set to minimum

    def test_default_easy_days_none(self):
        db = SRSDatabase(":memory:")
        self._enable(db)
        lb = build_live_load_balancer(db, now=_NOW)
        assert lb is not None
        assert lb.easy_days == [1.0] * 7

    def test_now_omitted_defaults_to_current_utc_time(self):
        """now=None (the default) falls back to datetime.now(UTC).

        No time freeze — assert only structural properties (a working
        LoadBalancer instance), not time-dependent values, per the recipe.
        """
        db = SRSDatabase(":memory:")
        self._enable(db)
        lb = build_live_load_balancer(db)  # now omitted entirely
        assert lb is not None
        assert lb.easy_days == [1.0] * 7


class TestMultiDeckPresetWarning:
    def _conn_with_decks(self, deck_confs: dict[str, int]):
        conn = sqlite3.connect(":memory:")
        conn.execute(
            "CREATE TABLE decks (id INTEGER PRIMARY KEY, name TEXT, mtime_secs INTEGER, "
            "usn INTEGER, common BLOB, kind BLOB)"
        )
        for i, (name, conf_id) in enumerate(deck_confs.items(), start=1):
            kind = pb_len_field(1, pb_varint_field(1, conf_id))
            conn.execute("INSERT INTO decks VALUES (?, ?, 0, -1, NULL, ?)", (i, name, kind))
        conn.commit()
        return conn

    def test_single_deck_no_warning(self, caplog):
        conn = self._conn_with_decks({"0. Slovene": 555, "Default": 1})
        with caplog.at_level(logging.WARNING):
            warn_if_multi_deck_preset(conn, "0. Slovene", own_deck_ids=[1])
        assert not any("preset" in r.message for r in caplog.records)
        conn.close()

    def test_two_decks_same_preset_warns(self, caplog):
        conn = self._conn_with_decks({"0. Slovene": 555, "Other": 555})
        with caplog.at_level(logging.WARNING):
            warn_if_multi_deck_preset(conn, "0. Slovene", own_deck_ids=[1])
        assert any("preset" in r.message for r in caplog.records)
        conn.close()

    def _warnings_for_tree(self, deck_confs: dict[str, int], deck_name: str, caplog) -> list[str]:
        """The warnings for *deck_name* with the ids sync passes: its real deck tree."""
        conn = self._conn_with_decks(deck_confs)
        conn.execute("CREATE TABLE col (decks TEXT)")
        conn.execute("INSERT INTO col VALUES ('')")
        with caplog.at_level(logging.WARNING):
            warn_if_multi_deck_preset(conn, deck_name, own_deck_ids=find_deck_tree_ids(conn, deck_name))
        conn.close()
        return [r.getMessage() for r in caplog.records]

    def test_own_subdeck_on_the_preset_is_quiet(self, caplog):
        """TT reads the whole deck tree, so a subdeck hides no due card (tunatale-cj08)."""
        decks = {"1. Binisayâ": 555, "1. Binisayâ\x1fTunaTale": 555, "Default": 1}
        assert self._warnings_for_tree(decks, "1. Binisayâ", caplog) == []

    def test_unrelated_deck_beside_own_subdeck_warns_and_is_the_only_one_named(self, caplog):
        decks = {"1. Binisayâ": 555, "1. Binisayâ\x1fTunaTale": 555, "Other\x1fSub": 555}
        [message] = self._warnings_for_tree(decks, "1. Binisayâ", caplog)
        assert "(Other::Sub)" in message

    def test_sibling_sharing_the_name_prefix_still_warns(self, caplog):
        decks = {"1. Binisayâ": 555, "1. Binisayâ Extra": 555}
        [message] = self._warnings_for_tree(decks, "1. Binisayâ", caplog)
        assert "(1. Binisayâ Extra)" in message

    def test_unknown_deck_no_warning(self, caplog):
        conn = self._conn_with_decks({"0. Slovene": 555})
        with caplog.at_level(logging.WARNING):
            warn_if_multi_deck_preset(conn, "Nonexistent", own_deck_ids=[])
        assert not caplog.records
        conn.close()

    def test_no_decks_table_no_warning(self, caplog):
        conn = sqlite3.connect(":memory:")
        with caplog.at_level(logging.WARNING):
            warn_if_multi_deck_preset(conn, "0. Slovene", own_deck_ids=[1])
        assert not caplog.records
        conn.close()

    def test_closed_connection_no_warning(self, caplog):
        """Closed connection raises sqlite3.ProgrammingError on the sqlite_master probe."""
        conn = sqlite3.connect(":memory:")
        conn.close()
        with caplog.at_level(logging.WARNING):
            warn_if_multi_deck_preset(conn, "0. Slovene", own_deck_ids=[1])  # must not raise
        assert not caplog.records
