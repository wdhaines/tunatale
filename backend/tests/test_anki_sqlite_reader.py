"""Tests for read-only Anki DB helpers."""

import json
import sqlite3
from datetime import UTC, date, datetime, time, timedelta

import pytest

from app.models.srs_item import Direction, SRSState
from app.plugins.anki_sync.sqlite_reader import (
    compute_due_at,
    extract_l2,
    extract_l2_from_fields,
    fetch_cards_for_notes,
    fetch_notes_for_deck,
    find_deck_id,
    fsrs_memory_state_present,
    list_media_refs,
    parse_fsrs_data,
)

#: The scorer is language-specific and must be passed explicitly — a note
#: scored with another language's letters is tunatale-yaan.
from app.plugins.languages.no.l2_scoring import score_norwegian_l2 as _NO_SCORER  # noqa: E402
from app.plugins.languages.sl.l2_scoring import score_slovene_l2 as _SL_SCORER  # noqa: E402
from app.srs.anki_mirror.protobuf_wire import review_due_at_for_col_day
from app.srs.anki_mirror.rollover import anki_today
from tests._helpers.localtz import local_timezone


class TestComputeDueAt:
    """Tests for compute_due_at overflow handling.

    Zone-pinned: the live crt (2014-01-04 12:00 UTC) is Jan 4 locally from UTC-12
    to UTC+11 and Jan 5 from UTC+12 east, and the col-day anchor reads crt's local
    date (Layer 109), so the date constants below declare a western zone (PR #570
    review F1).
    """

    @pytest.fixture(autouse=True)
    def _pin_zone(self):
        from tests._helpers.localtz import local_timezone

        with local_timezone("America/New_York"):
            yield

    def test_queue_2_normal_days(self):
        """queue 2: due_raw is days since col_crt → midnight + 4h UTC."""
        col_crt = 1388836800  # 2014-01-04
        result = compute_due_at(queue=2, due_raw=10, col_crt=col_crt)
        expected = datetime(2014, 1, 14, 4, 0, tzinfo=UTC)
        assert result == expected

    def test_queue_3_normal_days(self):
        """queue 3: due_raw is days since col_crt."""
        col_crt = 1388836800
        result = compute_due_at(queue=3, due_raw=5, col_crt=col_crt)
        expected = datetime(2014, 1, 9, 4, 0, tzinfo=UTC)
        assert result == expected

    def test_overflow_large_due_raw(self):
        """Large due_raw values (Unix timestamps) are detected by heuristic."""
        col_crt = 1388836800
        result = compute_due_at(queue=2, due_raw=1777999998, col_crt=col_crt)
        expected = datetime.fromtimestamp(1777999998, tz=UTC)
        assert result == expected

    def test_queue_2_due_raw_as_days(self):
        """Normal queue=2: due_raw is days since col_crt."""
        col_crt = 1388836800  # 2014-01-04
        result = compute_due_at(queue=2, due_raw=4503, col_crt=col_crt)
        expected = datetime(2026, 5, 4, 4, 0, tzinfo=UTC)
        assert result == expected

    def test_queue_1_unix_timestamp(self):
        """queue 1: due_raw is absolute Unix timestamp."""
        result = compute_due_at(queue=1, due_raw=1777999998, col_crt=0)
        expected = datetime.fromtimestamp(1777999998, tz=UTC)
        assert result == expected

    def test_queue_0_fallback_to_today(self):
        """queue 0: fall back to today at 04:00 UTC."""
        result = compute_due_at(queue=0, due_raw=999, col_crt=0)
        expected = datetime.combine(anki_today(), time(4, 0), tzinfo=UTC)
        assert result == expected

    def test_queue_minus_1_suspended(self):
        """queue -1 with no card_type (defaults to 0/new): today at 04:00 UTC."""
        result = compute_due_at(queue=-1, due_raw=0, col_crt=0)
        expected = datetime.combine(anki_today(), time(4, 0), tzinfo=UTC)
        assert result == expected

    def test_queue_minus_2_buried_review_preserves_due(self):
        """Layer 44: sibling-buried review card (queue=-2, card_type=2).

        Anki preserves cards.due (days-since-crt) when a card is buried; only
        cards.queue flips. Without dispatching on card_type, compute_due_at
        discards due_raw and returns "today at 04:00", which silently leaks
        into TT after the daily unbury sweep flips state back to review.
        """
        col_crt = 1388836800  # 2014-01-04 UTC
        result = compute_due_at(queue=-2, due_raw=4522, col_crt=col_crt, card_type=2)
        expected = datetime(2026, 5, 23, 4, 0, tzinfo=UTC)
        assert result == expected

    def test_queue_minus_3_buried_review_preserves_due(self):
        """Sched-buried review card (queue=-3, card_type=2) preserves due."""
        col_crt = 1388836800
        result = compute_due_at(queue=-3, due_raw=4522, col_crt=col_crt, card_type=2)
        expected = datetime(2026, 5, 23, 4, 0, tzinfo=UTC)
        assert result == expected

    def test_queue_minus_1_suspended_review_preserves_due(self):
        """Suspended review card (queue=-1, card_type=2) preserves due."""
        col_crt = 1388836800
        result = compute_due_at(queue=-1, due_raw=4522, col_crt=col_crt, card_type=2)
        expected = datetime(2026, 5, 23, 4, 0, tzinfo=UTC)
        assert result == expected

    def test_queue_minus_2_buried_learning_preserves_due(self):
        """Buried learning card (queue=-2, card_type=1): due_raw is a unix timestamp."""
        due_raw = 1777999998
        result = compute_due_at(queue=-2, due_raw=due_raw, col_crt=0, card_type=1)
        expected = datetime.fromtimestamp(due_raw, tz=UTC)
        assert result == expected

    def test_queue_minus_2_buried_relearning_preserves_due(self):
        """Buried day-relearning card (queue=-2, card_type=3): days-since-crt."""
        col_crt = 1388836800
        result = compute_due_at(queue=-2, due_raw=4522, col_crt=col_crt, card_type=3)
        expected = datetime(2026, 5, 23, 4, 0, tzinfo=UTC)
        assert result == expected

    @pytest.mark.parametrize("queue", [-1, -2, -3])
    @pytest.mark.parametrize("card_type", [1, 3])
    def test_suspended_or_buried_day_learning_reads_a_col_day(self, queue, card_type):
        """PR #570 review F4: a type-1 card held at -1/-2/-3 with a col-day ``due`` is DayLearn.

        Anki decides by magnitude, not type (``Card::restore_queue_from_type``,
        rslib/src/scheduler/filtered/card.rs: ``Learn`` when ``is_unix_epoch_timestamp(due)``,
        else ``DayLearn``). Reading type 1 as an epoch second decoded day 4726 to 1970.
        """
        col_crt = 1388836800
        result = compute_due_at(queue=queue, due_raw=4726, col_crt=col_crt, card_type=card_type)
        assert result == review_due_at_for_col_day(col_crt, 4726)
        assert result.year == 2026

    @pytest.mark.parametrize("card_type", [1, 3])
    def test_suspended_intraday_learning_reads_a_timestamp(self, card_type):
        """Control for F4: the same queues with an epoch-second ``due`` stay instants."""
        result = compute_due_at(queue=-1, due_raw=1777999998, col_crt=1388836800, card_type=card_type)
        assert result == datetime.fromtimestamp(1777999998, tz=UTC)

    def test_queue_minus_2_buried_new_falls_back(self):
        """Buried new card (queue=-2, card_type=0): due_raw is a position, fall back."""
        result = compute_due_at(queue=-2, due_raw=999, col_crt=0, card_type=0)
        expected = datetime.combine(anki_today(), time(4, 0), tzinfo=UTC)
        assert result == expected


class TestFindDeckId:
    def test_finds_deck_via_col_json(self, fake_anki_db):
        conn = sqlite3.connect(str(fake_anki_db))
        did = find_deck_id(conn, "0. Slovene")
        conn.close()
        assert did == 12345

    def test_finds_deck_via_decks_table(self, fake_anki_db_modern):
        conn = sqlite3.connect(str(fake_anki_db_modern))
        did = find_deck_id(conn, "0. Slovene")
        conn.close()
        assert did == 12345

    def test_returns_none_for_missing_deck(self, fake_anki_db):
        conn = sqlite3.connect(str(fake_anki_db))
        did = find_deck_id(conn, "Nonexistent Deck")
        conn.close()
        assert did is None

    def test_returns_none_when_col_has_malformed_json(self, tmp_path):
        """Malformed col.decks JSON falls through to decks table lookup (no table → None)."""
        db_path = tmp_path / "bad_json.anki2"
        conn = sqlite3.connect(str(db_path))
        conn.execute("CREATE TABLE col (id INTEGER, decks TEXT)")
        conn.execute("INSERT INTO col VALUES (1, 'not valid json')")
        conn.commit()
        conn.close()
        conn = sqlite3.connect(str(db_path))
        did = find_deck_id(conn, "0. Slovene")
        conn.close()
        assert did is None  # no decks table and JSON failed

    def test_returns_none_when_col_row_missing(self, tmp_path):
        """If col table is empty, row is None; falls through to decks table (also absent)."""
        db_path = tmp_path / "empty_col.anki2"
        conn = sqlite3.connect(str(db_path))
        conn.execute("CREATE TABLE col (id INTEGER, decks TEXT)")
        conn.commit()
        conn.close()
        conn = sqlite3.connect(str(db_path))
        did = find_deck_id(conn, "0. Slovene")
        conn.close()
        assert did is None

    def test_returns_none_when_modern_deck_not_in_list(self, fake_anki_db_modern):
        """No match in decks table → returns None."""
        conn = sqlite3.connect(str(fake_anki_db_modern))
        did = find_deck_id(conn, "Deck That Does Not Exist")
        conn.close()
        assert did is None


class TestFetchNotesForDeck:
    def test_returns_all_five_notes(self, fake_anki_db):
        conn = sqlite3.connect(str(fake_anki_db))
        conn.row_factory = sqlite3.Row
        notes = fetch_notes_for_deck(conn, 12345)
        conn.close()
        assert len(notes) == 5

    def test_fields_split_on_unit_separator(self, fake_anki_db):
        conn = sqlite3.connect(str(fake_anki_db))
        conn.row_factory = sqlite3.Row
        notes = fetch_notes_for_deck(conn, 12345)
        conn.close()
        # First note: "banka\x1fbank"
        banka = next(n for n in notes if n.id == 1001)
        assert banka.fields[0] == "banka"
        assert banka.fields[1] == "bank"

    def test_note_ids_match_expected(self, fake_anki_db):
        conn = sqlite3.connect(str(fake_anki_db))
        conn.row_factory = sqlite3.Row
        notes = fetch_notes_for_deck(conn, 12345)
        conn.close()
        ids = {n.id for n in notes}
        assert ids == {1001, 1002, 1003, 1004, 1005}


class TestFetchCardsForNotes:
    def test_returns_ten_cards(self, fake_anki_db):
        conn = sqlite3.connect(str(fake_anki_db))
        conn.row_factory = sqlite3.Row
        cards = fetch_cards_for_notes(conn, [1001, 1002, 1003, 1004, 1005], language_code="sl")
        conn.close()
        assert len(cards) == 10

    def test_ord_zero_is_recognition(self, fake_anki_db):
        conn = sqlite3.connect(str(fake_anki_db))
        conn.row_factory = sqlite3.Row
        cards = fetch_cards_for_notes(conn, [1001], language_code="sl")
        conn.close()
        rec = next(c for c in cards if c.ord == 0)
        assert rec.direction == Direction.RECOGNITION

    def test_ord_one_is_production(self, fake_anki_db):
        conn = sqlite3.connect(str(fake_anki_db))
        conn.row_factory = sqlite3.Row
        cards = fetch_cards_for_notes(conn, [1001], language_code="sl")
        conn.close()
        prod = next(c for c in cards if c.ord == 1)
        assert prod.direction == Direction.PRODUCTION

    def test_suspended_card_has_suspended_state(self, fake_anki_db):
        conn = sqlite3.connect(str(fake_anki_db))
        conn.row_factory = sqlite3.Row
        # note 1003 production card is suspended (queue=-1)
        cards = fetch_cards_for_notes(conn, [1003], language_code="sl")
        conn.close()
        prod = next(c for c in cards if c.ord == 1)
        assert prod.fsrs_state.state == SRSState.SUSPENDED

    def test_fsrs_data_parsed_from_cards_data(self, fake_anki_db):
        conn = sqlite3.connect(str(fake_anki_db))
        conn.row_factory = sqlite3.Row
        cards = fetch_cards_for_notes(conn, [1001], language_code="sl")
        conn.close()
        rec = next(c for c in cards if c.ord == 0)
        assert rec.fsrs_state.stability == pytest.approx(10.5)
        assert rec.fsrs_state.difficulty == pytest.approx(4.8)

    def test_empty_data_falls_back_to_new(self, fake_anki_db, tmp_path):
        conn = sqlite3.connect(str(fake_anki_db))
        conn.row_factory = sqlite3.Row
        fallback_log = tmp_path / "fallback.log"
        cards = fetch_cards_for_notes(conn, [1005], fallback_log_path=fallback_log, language_code="sl")
        conn.close()
        assert all(c.fsrs_state.stability == pytest.approx(1.0) for c in cards)
        assert all(c.fsrs_state.difficulty == pytest.approx(5.0) for c in cards)
        assert fallback_log.exists()

    def test_empty_note_ids_returns_empty_list(self, fake_anki_db):
        conn = sqlite3.connect(str(fake_anki_db))
        conn.row_factory = sqlite3.Row
        cards = fetch_cards_for_notes(conn, [], language_code="sl")
        conn.close()
        assert cards == []


class TestParseFsrsData:
    def test_valid_json_parsed(self):
        state = parse_fsrs_data(
            card_id=99,
            direction=Direction.RECOGNITION,
            data_str=json.dumps({"s": 15.0, "d": 3.5}),
            queue=2,
            reps=4,
            lapses=1,
        )
        assert state.stability == pytest.approx(15.0)
        assert state.difficulty == pytest.approx(3.5)
        assert state.reps == 4
        assert state.direction == Direction.RECOGNITION

    def test_empty_data_falls_back(self):
        state = parse_fsrs_data(card_id=99, direction=Direction.RECOGNITION, data_str="", queue=0, reps=0, lapses=0)
        assert state.stability == pytest.approx(1.0)
        assert state.difficulty == pytest.approx(5.0)

    def test_malformed_json_falls_back(self):
        state = parse_fsrs_data(
            card_id=99, direction=Direction.RECOGNITION, data_str="{bad json}", queue=0, reps=0, lapses=0
        )
        assert state.stability == pytest.approx(1.0)

    def test_missing_keys_fall_back(self):
        state = parse_fsrs_data(
            card_id=99, direction=Direction.RECOGNITION, data_str=json.dumps({"x": 1}), queue=0, reps=0, lapses=0
        )
        assert state.stability == pytest.approx(1.0)


class TestFsrsMemoryStatePresent:
    """`fsrs_memory_state_present` distinguishes real Anki FSRS state from the
    `parse_fsrs_data` fallback — drives CardRecord.fsrs_known so sync_pull won't
    overwrite TT's stability with the placeholder default (the 'stuck at 1.0' bug)."""

    def test_true_when_s_and_d_present(self):
        assert fsrs_memory_state_present(json.dumps({"s": 5.0, "d": 5.0, "lrt": 1})) is True

    def test_false_when_only_lrt(self):
        # This is the exact shape that clobbered upogniti's recognition card.
        assert fsrs_memory_state_present(json.dumps({"lrt": 1779293316})) is False

    def test_false_when_only_s(self):
        assert fsrs_memory_state_present(json.dumps({"s": 5.0})) is False

    def test_false_when_empty_string(self):
        assert fsrs_memory_state_present("") is False

    def test_false_when_braces_only(self):
        assert fsrs_memory_state_present("{}") is False

    def test_false_when_malformed(self):
        assert fsrs_memory_state_present("{bad json}") is False

    def test_suspended_queue_sets_state(self):
        state = parse_fsrs_data(
            card_id=99,
            direction=Direction.RECOGNITION,
            data_str=json.dumps({"s": 5.0, "d": 5.0}),
            queue=-1,
            reps=3,
            lapses=0,
        )
        assert state.state == SRSState.SUSPENDED

    def test_fallback_appends_to_log(self, tmp_path):
        log = tmp_path / "fallback.log"
        parse_fsrs_data(
            card_id=42, direction=Direction.RECOGNITION, data_str="", queue=0, reps=0, lapses=0, fallback_log_path=log
        )
        assert "42" in log.read_text()

    def test_production_ord_sets_direction(self):
        state = parse_fsrs_data(
            card_id=99,
            direction=Direction.PRODUCTION,
            data_str=json.dumps({"s": 5.0, "d": 5.0}),
            queue=2,
            reps=2,
            lapses=0,
        )
        assert state.direction == Direction.PRODUCTION

    def test_data_lrt_drives_last_review(self):
        """cards.data.lrt is Anki's authoritative FSRS-scheduler-effective
        last-review timestamp. It's used by Anki's `extract_fsrs_retrievability`
        SQL function (rslib/src/storage/sqlite.rs:334) to compute R. TT must
        mirror this rather than using MAX(revlog.id) per card — for cards graded
        multiple times in a session (lapse + relearning step + graduate), `lrt`
        sticks to the last FSRS-touched grade while MAX(revlog.id) advances on
        every learning step. Using MAX(revlog.id) produces a shorter elapsed
        time → higher R → wrong R-asc position.
        """
        from datetime import UTC, datetime

        # lrt is stored in seconds in cards.data
        lrt_seconds = 1778446601  # 2026-05-10 20:56:41 UTC
        state = parse_fsrs_data(
            card_id=99,
            direction=Direction.RECOGNITION,
            data_str=json.dumps({"s": 0.04, "d": 5.0, "lrt": lrt_seconds}),
            queue=2,
            reps=5,
            lapses=0,
            col_crt=1388836800,
            due_raw=4510,
            ivl=1,
        )
        assert state.last_review == datetime.fromtimestamp(lrt_seconds, tz=UTC), (
            f"cards.data.lrt must drive last_review; got {state.last_review}"
        )

    def test_missing_lrt_falls_back_to_day_level_last_review(self):
        """When cards.data has no `lrt` field (older Anki versions or pre-FSRS
        cards), preserve the existing day-level `_compute_last_review` value
        derived from due-raw / ivl.
        """
        state = parse_fsrs_data(
            card_id=99,
            direction=Direction.RECOGNITION,
            data_str=json.dumps({"s": 5.0, "d": 5.0}),  # no lrt
            queue=2,
            reps=5,
            lapses=0,
            col_crt=1704067200,
            due_raw=10,
            ivl=2,
        )
        # day-level: midnight UTC of (col_crt + due - ivl) days
        from datetime import UTC, datetime, time

        expected = datetime.combine(
            datetime.fromtimestamp(1704067200, tz=UTC).date() + timedelta(days=8),
            time.min,
            tzinfo=UTC,
        )
        assert state.last_review == expected

    def test_queue_2_card_due_at_uses_col_crt(self):
        """queue=2 (review): due_at = col_crt's LOCAL date + due_raw days, at 04:00 UTC (Layer 109).

        Pinned to UTC, where this crt's local date is its UTC date; the zone-dependent
        cases are ``test_day_level_dues.py::TestAnchorOnCrtLocalDate``."""
        col_crt = 1704067200  # 2024-01-01 00:00:00 UTC
        due_raw = 10
        with local_timezone("UTC"):
            state = parse_fsrs_data(
                card_id=1,
                direction=Direction.RECOGNITION,
                data_str=json.dumps({"s": 5.0, "d": 5.0}),
                queue=2,
                reps=3,
                lapses=0,
                col_crt=col_crt,
                due_raw=due_raw,
            )
        expected = datetime(2024, 1, 11, 4, 0, tzinfo=UTC)
        assert state.due_at == expected

    def test_queue_1_card_due_at_uses_epoch_seconds(self):
        """queue=1 (learning): due_at = datetime.fromtimestamp(due_raw, tz=UTC)."""
        due_raw = 1704067200 + 86400 * 5  # 5 days after col_crt epoch
        state = parse_fsrs_data(
            card_id=2,
            direction=Direction.RECOGNITION,
            data_str=json.dumps({"s": 5.0, "d": 5.0}),
            queue=1,
            reps=1,
            lapses=0,
            col_crt=1704067200,
            due_raw=due_raw,
        )
        expected = datetime.fromtimestamp(due_raw, tz=UTC)
        assert state.due_at == expected

    def test_new_card_falls_back_to_today(self):
        """queue=0 (new card): due_raw is a position, not a date — fall back to today at 04:00 UTC."""
        state = parse_fsrs_data(
            card_id=3,
            direction=Direction.RECOGNITION,
            data_str="",
            queue=0,
            reps=0,
            lapses=0,
            col_crt=1704067200,
            due_raw=5,
        )
        assert state.due_at == datetime.combine(anki_today(), time(4, 0), tzinfo=UTC)
        assert state.anki_due == 5

    def test_review_card_captures_anki_due(self):
        """queue=2 (review): anki_due captures due_raw (days since col.crt)."""
        col_crt = 1704067200  # 2024-01-01
        state = parse_fsrs_data(
            card_id=10,
            direction=Direction.RECOGNITION,
            data_str=json.dumps({"s": 5.0, "d": 5.0}),
            queue=2,
            reps=3,
            lapses=0,
            col_crt=col_crt,
            due_raw=10,
        )
        assert state.anki_due == 10

    def test_queue_minus_2_sets_state_buried(self):
        """queue=-2 (user-buried) → SRSState.BURIED."""
        state = parse_fsrs_data(
            card_id=4,
            direction=Direction.RECOGNITION,
            data_str=json.dumps({"s": 5.0, "d": 5.0}),
            queue=-2,
            reps=4,
            lapses=0,
        )
        assert state.state == SRSState.BURIED

    def test_queue_minus_3_sets_state_buried(self):
        """queue=-3 (sibling-buried) → SRSState.BURIED."""
        state = parse_fsrs_data(
            card_id=5,
            direction=Direction.RECOGNITION,
            data_str=json.dumps({"s": 5.0, "d": 5.0}),
            queue=-3,
            reps=4,
            lapses=0,
        )
        assert state.state == SRSState.BURIED

    def test_queue_1_sets_state_learning(self):
        """queue=1 (learning) → SRSState.LEARNING (not REVIEW)."""
        state = parse_fsrs_data(
            card_id=6,
            direction=Direction.RECOGNITION,
            data_str=json.dumps({"s": 5.0, "d": 5.0}),
            queue=1,
            reps=2,
            lapses=0,
            col_crt=1704067200,
            due_raw=1704067200 + 86400,
        )
        assert state.state == SRSState.LEARNING

    def test_queue_3_sets_state_relearning(self):
        """queue=3 (day-learn / relearning) → SRSState.RELEARNING."""
        state = parse_fsrs_data(
            card_id=7,
            direction=Direction.RECOGNITION,
            data_str=json.dumps({"s": 5.0, "d": 5.0}),
            queue=3,
            reps=5,
            lapses=1,
            col_crt=1704067200,
            due_raw=5,
            card_type=3,
        )
        assert state.state == SRSState.RELEARNING

    def test_queue_3_new_card_in_day_learning_sets_state_learning(self):
        """tunatale-da8b: a learning step across 04:00 leaves a NEW card at queue 3, type 1."""
        state = parse_fsrs_data(
            card_id=7,
            direction=Direction.RECOGNITION,
            data_str=json.dumps({"s": 5.0, "d": 5.0}),
            queue=3,
            reps=1,
            lapses=0,
            col_crt=1704067200,
            due_raw=5,
            card_type=1,
        )
        assert state.state == SRSState.LEARNING

    def test_parse_fsrs_data_sets_last_review_for_review_card(self):
        """queue=2 (review): last_review = date from (due - ivl) via col_crt
        (Layer 45: preserves col_crt time-of-day, fixing off-by-one)."""
        col_crt = 1388836800  # 2014-01-04 12:00:00 UTC
        # review_col_day=4498 → 1st midnight in col_day 4498 = 2026-04-30
        state = parse_fsrs_data(
            card_id=1,
            direction=Direction.RECOGNITION,
            data_str=json.dumps({"s": 0.001, "d": 5.0}),
            queue=2,
            reps=4,
            lapses=0,
            col_crt=col_crt,
            due_raw=4501,
            ivl=3,
        )
        assert state.last_review == datetime.combine(date(2026, 4, 30), time.min, tzinfo=UTC)

    def test_parse_fsrs_data_sets_last_review_for_relearning_card(self):
        """queue=3 (day-relearning): last_review computed same as queue=2."""
        col_crt = 1388836800
        # review_col_day=490 → 1st midnight in col_day 490 = 2015-05-10
        state = parse_fsrs_data(
            card_id=2,
            direction=Direction.PRODUCTION,
            data_str=json.dumps({"s": 0.5, "d": 6.0}),
            queue=3,
            reps=5,
            lapses=1,
            col_crt=col_crt,
            due_raw=500,
            ivl=10,
            card_type=3,
        )
        assert state.state == SRSState.RELEARNING
        assert state.last_review == datetime.combine(date(2015, 5, 10), time.min, tzinfo=UTC)

    def test_parse_fsrs_data_last_review_none_for_new_card(self):
        """queue=0 (new): last_review is None."""
        state = parse_fsrs_data(
            card_id=3,
            direction=Direction.RECOGNITION,
            data_str="",
            queue=0,
            reps=0,
            lapses=0,
            col_crt=1704067200,
            due_raw=5,
            ivl=0,
        )
        assert state.last_review is None

    def test_parse_fsrs_data_last_review_none_for_learning_card(self):
        """queue=1 (sub-day learning): last_review is None (no due/ivl formula)."""
        state = parse_fsrs_data(
            card_id=4,
            direction=Direction.RECOGNITION,
            data_str=json.dumps({"s": 5.0, "d": 5.0}),
            queue=1,
            reps=1,
            lapses=0,
            col_crt=1704067200,
            due_raw=1704067200 + 86400,
            ivl=0,
        )
        assert state.last_review is None

    def test_parse_fsrs_data_last_review_fallback_branch(self):
        """Fallback branch (no JSON data) also computes last_review for queue 2."""
        col_crt = 1388836800
        state = parse_fsrs_data(
            card_id=5,
            direction=Direction.RECOGNITION,
            data_str="",  # no JSON → fallback
            queue=2,
            reps=3,
            lapses=0,
            col_crt=col_crt,
            due_raw=4501,
            ivl=3,
        )
        assert state.last_review == datetime.combine(date(2026, 4, 30), time.min, tzinfo=UTC)

    def test_parse_fsrs_data_queue_2_reps_0_is_review_with_no_last_review(self):
        """Layer 30 mirror: (queue=2, reps=0) is REVIEW, not NEW.

        Anki's "Forget Card" or manual reschedule puts cards on the review
        queue with cleared FSRS data (reps=0). queue_to_state
        already handles this; parse_fsrs_data must mirror it.
        """
        col_crt = 1388836800
        state = parse_fsrs_data(
            card_id=6,
            direction=Direction.RECOGNITION,
            data_str="",
            queue=2,
            reps=0,
            lapses=0,
            col_crt=col_crt,
            due_raw=4501,
            ivl=3,
        )
        assert state.state == SRSState.REVIEW
        assert state.last_review is None

    def test_parse_fsrs_data_queue_2_reps_0_no_data_maps_to_review(self):
        """Layer 30 mirror: (queue=2, reps=0, data='{}') is REVIEW, not NEW.

        Signature of Anki's "Forget Card" or manual reschedule — card graduated
        to review queue but FSRS data cleared. queue_to_state already
        handles this; parse_fsrs_data must mirror it or import_seed clobbers
        sync_pull's correct state.
        """
        ds = parse_fsrs_data(
            card_id=1,
            direction=Direction.RECOGNITION,
            data_str="{}",
            queue=2,
            reps=0,
            lapses=0,
            col_crt=0,
            due_raw=4514,
            ivl=1,
            left=0,
            card_type=2,
        )
        assert ds.state == SRSState.REVIEW
        assert ds.last_review is None
        assert ds.stability == 1.0
        assert ds.difficulty == 5.0

    def test_parse_fsrs_data_queue_0_with_reps_is_new(self):
        """queue 0 is NEW whatever reps says: Anki's reset keeps the count (tunatale-1tbf)."""
        state = parse_fsrs_data(
            card_id=8, direction=Direction.RECOGNITION, data_str="", queue=0, reps=5, lapses=1, due_raw=7
        )
        assert state.state == SRSState.NEW

    def test_parse_fsrs_data_fallback_review_for_unknown_queue(self):
        """Unknown queue values with reps>0 fall back to REVIEW."""
        state = parse_fsrs_data(
            card_id=7,
            direction=Direction.RECOGNITION,
            data_str="",
            queue=99,
            reps=5,
            lapses=0,
        )
        assert state.state == SRSState.REVIEW

    def test_parse_fsrs_data_last_review_col_day_matches_anki(self):
        """Layer 45 end-to-end: parse_fsrs_data→_elapsed_days_for_fsrs matches
        Anki's today_col_day - (due - ivl) for the user's real col_crt.

        Regression: _compute_last_review was stripping col_crt's time-of-day,
        producing midnight in the *previous* col_day.  This test pins the full
        pipeline so the off-by-one cannot return.
        """
        from app.srs.anki_mirror.protobuf_wire import anki_today_col_day, compute_anki_day_index
        from app.srs.fsrs import _elapsed_days_for_fsrs

        col_crt = 1388836800  # user's real col_crt
        due_raw = 4518
        ivl = 38
        review_col_day = due_raw - ivl  # = 4480

        state = parse_fsrs_data(
            card_id=100,
            direction=Direction.RECOGNITION,
            data_str=json.dumps({"s": 10.0, "d": 4.0}),
            queue=2,
            reps=5,
            lapses=0,
            col_crt=col_crt,
            due_raw=due_raw,
            ivl=ivl,
        )

        # Verify: parse_fsrs_data maps to the correct col_day
        lr_col_day = compute_anki_day_index(col_crt, 4, state.last_review)
        assert lr_col_day == review_col_day, (
            f"parse_fsrs_data last_review col_day={lr_col_day}, expected {review_col_day}; "
            f"off-by-one means _compute_last_review still strips col_crt time-of-day"
        )

        # Verify: _elapsed_days_for_fsrs produces correct elapsed against live now
        ref_now = datetime.now(tz=UTC)
        tt_elapsed = _elapsed_days_for_fsrs(state.last_review, ref_now, col_crt=col_crt)

        # `today` is Anki's study-day index (local calendar rule); `review_col_day`
        # is the stored integer Anki itself recorded. Using `compute_anki_day_index`
        # for the `today` term here made this assertion restate the implementation
        # instead of Anki's rule, and it agreed with Anki only outside the daily
        # `[local midnight, 04:00)` window.
        today_col_day = anki_today_col_day(col_crt, ref_now)
        expected_elapsed = today_col_day - review_col_day

        assert tt_elapsed == expected_elapsed, (
            f"_elapsed_days_for_fsrs={tt_elapsed} != {expected_elapsed} "
            f"(today_col_day - review_col_day); pipeline broken"
        )


class TestExtractL2:
    def test_extracts_from_class_slovene(self):
        html = '<span class="slovene">hiša</span>'
        assert extract_l2(html, "slovene") == "hiša"

    def test_falls_back_to_stripped_text(self):
        html = "<b>banka</b>"
        assert extract_l2(html, "slovene") == "banka"

    def test_plain_text_returned_as_is(self):
        assert extract_l2("banka", "slovene") == "banka"


class TestL2MarkupIsPerLanguage:
    """The L2-markup fast path must key on the ACTIVE language's l2_css_class.

    Regression: both regexes hardcoded ``class="slovene"``, so a Norwegian note
    never matched its own ``class="norwegian"`` markup and fell through to the
    Slovene-character scorer — whose charset has no æ/ø/å. On an inverse-layout
    note where both fields score 0, the strict-``>`` tiebreak then returns the
    EARLIER field, i.e. the English gloss, and the collocation is imported with
    the English word as its L2. The markup pass exists precisely to stop this
    (see extract_l2_from_fields' "banka"/"bank" note).
    """

    _NO_INVERSE = ['<span class="english">bank</span>', '<span class="norwegian">banken</span>']

    def test_norwegian_markup_wins_over_the_scorer_tiebreak(self):
        from app.cards.vocab_notetype import NORWEGIAN_VOCAB

        assert extract_l2_from_fields(self._NO_INVERSE, NORWEGIAN_VOCAB.l2_css_class) == "banken"

    def test_slovene_class_does_not_match_a_norwegian_note(self):
        """The bug, pinned: resolving the Slovene class against a Norwegian note
        skips the markup pass and the scorer hands back the English field."""
        from app.cards.vocab_notetype import SLOVENE_VOCAB

        assert extract_l2_from_fields(self._NO_INVERSE, SLOVENE_VOCAB.l2_css_class, _SL_SCORER) == "bank"

    def test_extract_l2_honours_the_norwegian_class(self):
        from app.cards.vocab_notetype import NORWEGIAN_VOCAB

        # The gloss shares the field, so the markup pass and the HTML-strip
        # fallback give DIFFERENT answers — otherwise this test would pass even
        # with the class hardcoded back to "slovene" (drilled).
        html = '<span class="norwegian">være</span> <i>to be</i>'
        assert extract_l2(html, NORWEGIAN_VOCAB.l2_css_class) == "være"
        # With the Slovene class the markup pass misses and the HTML-strip runs,
        # dragging the English gloss in with it.
        assert extract_l2(html, "slovene") == "være to be"

    def test_registry_resolves_a_distinct_class_per_wired_language(self):
        """Guards the drain itself: if some language ever shares another's L2
        class, the fast path would cross-match and this whole scheme breaks."""
        from app.languages import get_vocab_notetype, known_language_codes

        # Every registered language, not a literal pair (tunatale-w4m7.2): a
        # third language that reuses a class must fail here.
        classes = [v.l2_css_class for code in known_language_codes() if (v := get_vocab_notetype(code)) is not None]
        assert len(classes) >= 2
        assert len(set(classes)) == len(classes)


class TestExtractL2FromFields:
    def test_returns_first_field_when_it_has_l2(self):
        assert extract_l2_from_fields(['<span class="slovene">hiša</span>', "house"], "slovene", _SL_SCORER) == "hiša"

    def test_falls_back_to_second_field_when_first_is_image_only(self):
        fields = ['<div class="img"><img src="dog.jpg"></div>', '<div class="slovene">pes</div>']
        assert extract_l2_from_fields(fields, "slovene", _SL_SCORER) == "pes"

    def test_falls_back_to_second_field_plain_text_when_first_empty(self):
        fields = ["<div></div>", "<b>banka</b>"]
        assert extract_l2_from_fields(fields, "slovene", _SL_SCORER) == "banka"

    def test_returns_empty_when_no_field_yields_text(self):
        assert extract_l2_from_fields(["<div></div>", "  "], "slovene") == ""

    def test_empty_list_returns_empty(self):
        assert extract_l2_from_fields([], "slovene") == ""

    def test_qa_front_with_interrogative_and_question_mark_wins(self):
        """When Field 0 is an English Q&A prompt (e.g. 'What sound is v word-initial...?'),
        return it as the L2 text rather than letting an IPA-laden answer outscore it.

        Reproduces the 11 reversed phonology Q&A notes (cid 790, 791, 792, 793, 794,
        795, 796, 798, 799, 800, 801) where the back had enough IPA chars (ˈ, ː, ɛ, etc.)
        to outweigh the front's English stopword penalty.
        """
        fields = [
            "What sound is <b>v</b> word-initial before a voiced consonant or sonorant?",
            "[sound:sl_vrata.mp3][w] — voiced bilabial, like English <i>w</i>"
            "<br><br><i>vrata</i> → [ˈwɾaːta] — door<br><i>vlak</i> → [wlak] — train",
        ]
        assert extract_l2_from_fields(fields, "slovene", _SL_SCORER).startswith("What sound is")

    def test_qa_how_question_with_diacritic_back_still_returns_question(self):
        fields = [
            "How is syllabic <b>r</b> pronounced in <i>trg</i> (town square)?",
            "[sound:sl_trg.mp3][tərg] — r acts as the syllable nucleus with a schwa-like quality",
        ]
        assert extract_l2_from_fields(fields, "slovene", _SL_SCORER).startswith("How is")

    def test_field0_ending_with_question_but_no_interrogative_falls_through_to_scoring(self):
        """A non-question first field that happens to end with '?' (no interrogative
        opener) should still go through the normal Slovene-char scoring path."""
        fields = ["banka?", "<div>bank</div>"]
        # No interrogative, falls through. Both clean strip to short text;
        # neither has Slovene chars, so the earlier field wins by tie-break.
        assert extract_l2_from_fields(fields, "slovene", _SL_SCORER) == "banka?"

    def test_phonics_qa_prompt_returns_question_not_answer(self):
        """Phonics Q&A notes use Field 0 for an English question and Field 1 for the
        Slovene/IPA answer. The question IS the L2-side prompt for the card; review
        UIs (TT + Anki) show it on the front. Earlier heuristic preferred the IPA
        back because of its higher Slovene/IPA character density; the new rule
        recognises English Q&A patterns (interrogative + '?') and keeps them on the
        front. The earlier behavior caused 11 phonology cards to display with the
        answer on the prompt side in TT — see cleanup_function_word_notes /
        link_tt_images history."""
        fields = [
            "What phoneme does unstressed <b>e before</b> the stressed syllable represent?",
            "[sound:sl_beseda.mp3]/ɛ/ = [ɛ] — open-mid front<br><br><i>besêda</i> [bɛˈseːda]",
        ]
        result = extract_l2_from_fields(fields, "slovene", _SL_SCORER)
        assert result.startswith("What phoneme"), f"Q&A front should win on the new heuristic; got: {result!r}"

    def test_ipa_chars_boost_score_when_no_qa_pattern(self):
        """Below the Q&A path: when Field 0 isn't a question, IPA chars in Field 1
        still bump its score so it wins over a stopword-heavy Field 0."""
        fields = [
            "Practice the phoneme with the audio",  # no '?', no interrogative
            "[ɛ] besêda [bɛˈseːda]",  # several IPA chars
        ]
        result = extract_l2_from_fields(fields, "slovene", _SL_SCORER)
        assert "besêda" in result

    def test_dictionary_stress_diacritic_counts_as_slovene(self):
        # Slovene dictionaries mark stress with diacritics (besêda, oblákov)
        # that aren't in the basic čšž set. They should still score positively
        # so the L2 field wins over an English gloss.
        fields = ["before the stressed syllable", "besêda"]
        assert extract_l2_from_fields(fields, "slovene", _SL_SCORER) == "besêda"

    def test_b_then_i_pattern_returns_b_content(self):
        """Pronunciation/Basic notetype Front field: `<b>SLOVENE</b><br><i>ENGLISH</i>`.
        The regex-strip fallback would concatenate ('ničnothing'); this test pins
        the new behavior that extracts the `<b>...</b>` group as L2.
        """
        fields = ["<b>nič</b><br><i>nothing</i>", "[sound:sl_nic.mp3][nətʃ]"]
        assert extract_l2_from_fields(fields, "slovene", _SL_SCORER) == "nič"

    def test_b_then_i_pattern_with_whitespace(self):
        """Tolerate whitespace and minor variation between the <b> and <i> tags."""
        fields = ["<b>ulica</b><br/>  <i>street</i>", "[sound:sl_ulica.mp3]"]
        assert extract_l2_from_fields(fields, "slovene", _SL_SCORER) == "ulica"


class TestExtractGlossFromFields:
    """Layer 31: extract the English gloss from a `<b>L2</b><br><i>EN</i>` field."""

    def test_returns_gloss_for_b_then_i_pattern(self):
        from app.plugins.anki_sync.sqlite_reader import extract_gloss_from_fields

        fields = ["<b>nič</b><br><i>nothing</i>", "[sound:sl_nic.mp3]"]
        assert extract_gloss_from_fields(fields) == "nothing"

    def test_returns_gloss_with_whitespace_and_self_closing_br(self):
        from app.plugins.anki_sync.sqlite_reader import extract_gloss_from_fields

        fields = ["<b>ulica</b><br/> <i>street</i>", "[sound:sl_ulica.mp3]"]
        assert extract_gloss_from_fields(fields) == "street"

    def test_returns_none_when_no_pattern_match(self):
        from app.plugins.anki_sync.sqlite_reader import extract_gloss_from_fields

        fields = ["banka", "bank"]
        assert extract_gloss_from_fields(fields) is None

    def test_returns_none_for_phonics_question_field(self):
        from app.plugins.anki_sync.sqlite_reader import extract_gloss_from_fields

        fields = ["What sound is <b>v</b> word-initial?", "[wː]"]
        assert extract_gloss_from_fields(fields) is None


class TestListMediaRefs:
    def test_extracts_sound_ref(self):
        fields = ["[sound:sl_banka.mp3]"]
        assert list_media_refs(fields) == ["sl_banka.mp3"]

    def test_extracts_img_ref(self):
        fields = ['<img src="banka.jpg">']
        assert list_media_refs(fields) == ["banka.jpg"]

    def test_empty_fields_returns_empty(self):
        assert list_media_refs(["no media here"]) == []

    def test_multiple_refs_in_multiple_fields(self):
        fields = ["[sound:a.mp3]", "[sound:b.mp3]", '<img src="c.jpg">']
        refs = list_media_refs(fields)
        assert set(refs) == {"a.mp3", "b.mp3", "c.jpg"}

    def test_extracts_img_ref_when_alt_text_contains_gt(self):
        """Regression: when an <img> tag's alt text contains literal `>` characters
        (common when image alt is copied from a webpage breadcrumb), the regex
        `<img[^>]+src="..."` terminates at the first `>` inside the alt text and
        misses the actual src.

        Discovered when user replaced vojak's image in Anki with a paste-hash JPG
        whose alt text contained "Army Guard > National Guard >  State Partnership".
        TT's sync_pull → refresh_media never extracted the new filename, so the
        old img_soldier.png stayed in TT's media table indefinitely.
        """
        field = (
            "<img alt=\"New York Sergeant is Army Guard's Best Warrior Soldier > "
            'National Guard >  State Partnership Program News" '
            'src="paste-259d6e7de97422167ab9a82060efc15be3c5bd63.jpg">'
        )
        assert list_media_refs([field]) == ["paste-259d6e7de97422167ab9a82060efc15be3c5bd63.jpg"]

    def test_extracts_img_ref_when_src_appears_before_alt(self):
        """Defensive: src= can appear in any order relative to other attrs."""
        field = '<img src="first.jpg" alt="A > B">'
        assert list_media_refs([field]) == ["first.jpg"]

    def test_skips_data_uri_src(self):
        """Inline ``data:`` URIs are not file references — never pass them downstream.

        Discovered when sync_pull → refresh_media_for_deck crashed with
        ``OSError [Errno 63] File name too long`` because a note pasted a
        base64-encoded JPEG inline (``<img src="data:image/jpeg;base64,...">``)
        and the downstream ``(anki_media_path / filename).exists()`` call tried
        to stat a ~98KB path. Per RFC 2397, ``data:`` URIs embed the resource
        directly; there is no corresponding file in ``collection.media/``.
        """
        field = '<img src="data:image/jpeg;base64,/9j/4AAQSkZJRgABAQAAAQABAAD/2wCEAAk=">'
        assert list_media_refs([field]) == []

    def test_skips_data_uri_keeps_real_refs_in_same_field(self):
        """A field can mix data: URIs with real refs; only the data: URI is dropped."""
        field = '<img src="data:image/png;base64,iVBORw0KGgoAAA=="> <img src="real.jpg"> [sound:a.mp3]'
        assert set(list_media_refs([field])) == {"real.jpg", "a.mp3"}


class TestExtractInlineImages:
    """``extract_inline_images`` decodes base64 image data: URIs.

    The kratek incident (2026-05-21) needed the inverse of ``list_media_refs``'s
    data-URI skip — three notes in the user's deck stored their picture as an
    inline base64 payload instead of a saved file, and refresh-media had no way
    to materialize them otherwise.
    """

    def test_decodes_base64_jpeg_with_jpg_extension(self):
        from app.plugins.anki_sync.sqlite_reader import extract_inline_images

        # Smallest possible valid base64 ("AAAA" → 3 bytes), arbitrary content.
        field = '<img src="data:image/jpeg;base64,AAAA">'
        out = extract_inline_images([field])
        assert len(out) == 1
        assert out[0].ext == "jpg"
        assert out[0].data == b"\x00\x00\x00"

    def test_normalizes_svg_xml_to_svg(self):
        from app.plugins.anki_sync.sqlite_reader import extract_inline_images

        field = '<img src="data:image/svg+xml;base64,PHN2Zy8+">'
        out = extract_inline_images([field])
        assert len(out) == 1
        assert out[0].ext == "svg"
        assert out[0].data == b"<svg/>"

    def test_passes_through_unknown_subtype(self):
        """E.g., ``webp`` keeps its own extension; only jpeg/svg+xml need rewriting."""
        from app.plugins.anki_sync.sqlite_reader import extract_inline_images

        field = '<img src="data:image/webp;base64,AAAA">'
        out = extract_inline_images([field])
        assert out[0].ext == "webp"

    def test_skips_url_encoded_data_uri(self):
        """Non-base64 data URIs are not supported — skip rather than misdecode."""
        from app.plugins.anki_sync.sqlite_reader import extract_inline_images

        field = '<img src="data:image/svg+xml,%3Csvg%2F%3E">'
        assert extract_inline_images([field]) == []

    def test_skips_non_image_data_uri(self):
        from app.plugins.anki_sync.sqlite_reader import extract_inline_images

        field = '<img src="data:text/plain;base64,aGk=">'
        assert extract_inline_images([field]) == []

    def test_skips_file_based_src(self):
        from app.plugins.anki_sync.sqlite_reader import extract_inline_images

        assert extract_inline_images(['<img src="banka.jpg">']) == []

    def test_skips_invalid_base64(self):
        """Invalid base64 (e.g. illegal chars) is dropped, not crashed on."""
        from app.plugins.anki_sync.sqlite_reader import extract_inline_images

        field = '<img src="data:image/jpeg;base64,not!valid!base64!@#$">'
        assert extract_inline_images([field]) == []

    def test_extracts_multiple_inline_images(self):
        from app.plugins.anki_sync.sqlite_reader import extract_inline_images

        fields = [
            '<img src="data:image/png;base64,iVBORw0KGgo=">',
            '<img src="data:image/jpeg;base64,/9j/4AA=">',
        ]
        out = extract_inline_images(fields)
        assert {img.ext for img in out} == {"png", "jpg"}
        assert len(out) == 2

    def test_returns_empty_when_no_data_uris(self):
        from app.plugins.anki_sync.sqlite_reader import extract_inline_images

        assert extract_inline_images(["no media here", "[sound:a.mp3]"]) == []


class TestLeftAndDueAtFromCards:
    """Tests that left column and due_at are correctly read from Anki cards table.

    Pinned to UTC: a day-level due is anchored on crt's LOCAL date (Layer 109), and
    these fixtures' crt is midnight UTC, the previous date west of UTC."""

    @pytest.fixture(autouse=True)
    def _utc(self):
        with local_timezone("UTC"):
            yield

    def _make_db(self, tmp_path, cards_rows):
        """Create a minimal Anki DB with given cards rows.

        cards_rows: list of (id, nid, did, ord, queue, reps, lapses, data, due, ivl, left, type)
        """
        path = tmp_path / "collection.anki2"
        conn = sqlite3.connect(str(path))
        conn.execute("CREATE TABLE col (id INTEGER PRIMARY KEY, crt INTEGER)")
        conn.execute("INSERT INTO col VALUES (1, 1704067200)")  # 2024-01-01 UTC
        # Every real collection has notes; the reader joins them for the notetype.
        conn.execute("CREATE TABLE notes (id INTEGER PRIMARY KEY, mid INTEGER)")
        conn.execute(
            """CREATE TABLE cards (
                id INTEGER PRIMARY KEY,
                nid INTEGER,
                did INTEGER,
                ord INTEGER,
                queue INTEGER,
                reps INTEGER,
                lapses INTEGER,
                data TEXT,
                due INTEGER,
                ivl INTEGER,
                left INTEGER,
                type INTEGER,
                mod INTEGER DEFAULT 0
            )"""
        )
        conn.executemany(
            "INSERT INTO cards (id, nid, did, ord, queue, reps, lapses, data, due, ivl, left, type) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            cards_rows,
        )
        conn.commit()
        conn.close()
        return str(path)

    def test_learning_card_populates_left_and_due_at(self, tmp_path):
        """queue=1 (learning): left column read, due_at set from cards.due (unix timestamp)."""
        import datetime

        due_ts = int(datetime.datetime(2024, 1, 1, 10, 0, 0, tzinfo=datetime.UTC).timestamp())
        db_path = self._make_db(
            tmp_path,
            [(1, 1001, 12345, 0, 1, 1, 0, '{"s": 5.0, "d": 5.0}', due_ts, 0, 2002, 0)],
        )
        conn = sqlite3.connect(db_path)
        cards = fetch_cards_for_notes(conn, [1001], language_code="sl")
        conn.close()
        assert len(cards) == 1
        state = cards[0].fsrs_state
        assert state.left == 2002
        assert state.due_at is not None
        # due_at should match the due_ts converted to UTC datetime
        expected_due_at = datetime.datetime.fromtimestamp(due_ts, tz=datetime.UTC)
        assert state.due_at == expected_due_at

    def test_relearning_card_populates_left_and_due_at(self, tmp_path):
        """queue=3 (relearning): left column read, due_at set from cards.due (days since epoch)."""
        import datetime

        # queue=3: due is days since col_crt (1704067200 = 2024-01-01)
        # due=5 means 2024-01-06
        db_path = self._make_db(
            tmp_path,
            [(2, 1002, 12345, 0, 3, 5, 1, '{"s": 3.0, "d": 6.0}', 5, 2, 1001, 3)],
        )
        conn = sqlite3.connect(db_path)
        cards = fetch_cards_for_notes(conn, [1002], language_code="sl")
        conn.close()
        assert len(cards) == 1
        state = cards[0].fsrs_state
        assert state.state == SRSState.RELEARNING
        assert state.left == 1001
        assert state.due_at is not None
        # due_at for queue=3: col_crt + due days → 4am UTC
        expected_due_at = datetime.datetime.fromtimestamp(1704067200 + 5 * 86400, tz=datetime.UTC).replace(
            hour=4, minute=0, second=0, microsecond=0
        )
        assert state.due_at == expected_due_at

    def test_new_card_has_no_left_and_today_due_at(self, tmp_path):
        """queue=0 (new): left is None, due_at falls back to today at 4am UTC."""
        db_path = self._make_db(
            tmp_path,
            [(3, 1003, 12345, 0, 0, 0, 0, "", 0, 0, 0, 0)],
        )
        conn = sqlite3.connect(db_path)
        cards = fetch_cards_for_notes(conn, [1003], language_code="sl")
        conn.close()
        assert len(cards) == 1
        state = cards[0].fsrs_state
        assert state.left is None
        assert state.due_at == datetime.combine(anki_today(), time(4, 0), tzinfo=UTC)

    def test_review_card_due_at_uses_col_crt(self, tmp_path):
        """queue=2 (review): left is None, due_at = col_crt + due days at 4am UTC."""
        db_path = self._make_db(
            tmp_path,
            [(4, 1004, 12345, 0, 2, 10, 1, '{"s": 100.0, "d": 3.0}', 50, 50, 0, 0)],
        )
        conn = sqlite3.connect(db_path)
        cards = fetch_cards_for_notes(conn, [1004], language_code="sl")
        conn.close()
        assert len(cards) == 1
        state = cards[0].fsrs_state
        assert state.left is None
        expected = datetime.fromtimestamp(1704067200 + 50 * 86400, tz=UTC).replace(
            hour=4, minute=0, second=0, microsecond=0
        )
        assert state.due_at == expected

    def test_buried_review_card_preserves_due_at_through_fetch(self, tmp_path):
        """Layer 44 end-to-end: queue=-2 with card_type=2 (sibling-buried review)
        must surface the underlying days-since-crt due, not today's date.

        Reproduces the May 2026 incident where 22 cards were sibling-buried in
        Anki, sync_pull mapped them to state='buried' with due_at = sync-day,
        then the daily unbury sweep released them as state='review' with the
        stale "today" due_at. They then inflated TT's review-due badge.
        """
        # type=2 means review-card type (the "underlying" state before bury).
        # queue=-2 (sibling-buried), due=50 days since col_crt=2024-01-01.
        db_path = self._make_db(
            tmp_path,
            [(5, 1005, 12345, 0, -2, 8, 1, '{"s": 50.0, "d": 4.0}', 50, 10, 0, 2)],
        )
        conn = sqlite3.connect(db_path)
        cards = fetch_cards_for_notes(conn, [1005], language_code="sl")
        conn.close()
        assert len(cards) == 1
        state = cards[0].fsrs_state
        assert state.state == SRSState.BURIED
        expected = datetime.fromtimestamp(1704067200 + 50 * 86400, tz=UTC).replace(
            hour=4, minute=0, second=0, microsecond=0
        )
        assert state.due_at == expected, (
            f"buried review card lost underlying due: got {state.due_at}, expected {expected}"
        )


class TestNotetypeProfileExtraction:
    """Field-role profile path (Norwegian 17-field notetype) vs the heuristics."""

    DECK = "0. 6000 Most Frequent Norwegian Words [Part 1]"

    def _note(self, tmp_path):
        from tests.conftest import build_norwegian_anki_db

        db_path = build_norwegian_anki_db(tmp_path)
        conn = sqlite3.connect(str(db_path))
        try:
            deck_id = find_deck_id(conn, self.DECK)
            return fetch_notes_for_deck(conn, deck_id)
        finally:
            conn.close()

    def test_fetch_notes_resolves_notetype_name_and_field_names(self, tmp_path):
        notes = self._note(tmp_path)
        assert len(notes) == 1
        assert notes[0].notetype_name == "6000 Most Frequent Norwegian Words"
        assert notes[0].field_names == (
            "Frequency index",
            "Norwegian word",
            "Word class",
            "Article",
            "English translation",
        )

    def test_extract_via_profile_reads_roles_by_name(self, tmp_path):
        from app.plugins.anki_sync.sqlite_reader import extract_via_profile

        note = self._note(tmp_path)[0]
        # disambig comes from 'Word class' ('verb'); article from 'Article' (blank — verb).
        # extras is () — the minimal fixture carries none of the rich back fields.
        assert extract_via_profile(note, "slovene", "no") == ("være", "to be", "verb", "", ())

    def test_extract_via_profile_reads_article_for_nouns(self, tmp_path):
        from app.plugins.anki_sync.sqlite_reader import extract_via_profile
        from tests.conftest import build_norwegian_anki_db

        db_path = build_norwegian_anki_db(tmp_path, with_homographs=True)
        conn = sqlite3.connect(str(db_path))
        try:
            notes = fetch_notes_for_deck(conn, find_deck_id(conn, self.DECK))
        finally:
            conn.close()
        noun = next(n for n in notes if "noun" in n.fields)
        # 'et løfte' (a promise) — article read from the 'Article' field by name
        assert extract_via_profile(noun, "slovene", "no") == ("løfte", "promise", "noun", "et", ())

    def test_extract_via_profile_returns_none_without_profile(self):
        from app.plugins.anki_sync.sqlite_reader import AnkiNote, extract_via_profile

        note = AnkiNote(id=1, anki_guid="g", mid=999, mod=0, tags=[], fields=["x"], notetype_name="Unprofiled")
        assert extract_via_profile(note, "slovene", "no") is None

    def test_offline_reader_uses_profile_for_norwegian_notes(self, tmp_path):
        from app.plugins.anki_sync.sync import OfflineReader
        from tests.conftest import build_norwegian_anki_db

        db_path = build_norwegian_anki_db(tmp_path)
        conn = sqlite3.connect(str(db_path))
        try:
            records = OfflineReader(conn, self.DECK, language_code="sl").get_note_records()
        finally:
            conn.close()
        assert len(records) == 1
        assert records[0].l2_text == "være"
        assert records[0].translation == "to be"
        assert records[0].disambig_key == "verb"  # from 'Word class'


# Field order matching the real "6000 Most Frequent Norwegian Words" notetype.
_NORWEGIAN_FIELD_NAMES = (
    "Frequency index",
    "Norwegian word",
    "Word class",
    "Article",
    "IPA",
    "Audio, word (Forvo)",
    "Audio, word (TTS)",
    "Inflections",
    "Gradbøying",
    "English translation",
    "General meaning",
    "Context/nuance",
    "Example sentences",
    "Note",
    "Dictionary entry",
    "Audio, example (TTS)",
    "[Audio, example (TTS), media container]",
)


def _full_norwegian_note(field_values: dict[str, str]):
    """Build an AnkiNote on the 17-field Norwegian notetype from a name→value map."""
    from app.plugins.anki_sync.sqlite_reader import AnkiNote

    fields = [field_values.get(name, "") for name in _NORWEGIAN_FIELD_NAMES]
    return AnkiNote(
        id=1,
        anki_guid="g",
        mid=1694414741634,
        mod=0,
        tags=[],
        fields=fields,
        notetype_name="6000 Most Frequent Norwegian Words",
        field_names=_NORWEGIAN_FIELD_NAMES,
    )


class TestSanitizeBackHtml:
    """`sanitize_back_html` strips unsafe/irrelevant markup, keeps the rest."""

    def test_strips_style_block(self):
        from app.plugins.anki_sync.sqlite_reader import sanitize_back_html

        html = '<style type="text/css">.tg{border:1px}</style><table class="tg"><tr><td>er</td></tr></table>'
        out = sanitize_back_html(html)
        assert "<style" not in out
        assert "<table" in out and "er" in out

    def test_strips_script_block(self):
        from app.plugins.anki_sync.sqlite_reader import sanitize_back_html

        assert sanitize_back_html("<script>alert(1)</script>hi") == "hi"

    def test_strips_sound_tags(self):
        from app.plugins.anki_sync.sqlite_reader import sanitize_back_html

        assert sanitize_back_html("Hun er lærer [sound:azure-abc.mp3]") == "Hun er lærer"

    def test_empty_when_only_noise(self):
        from app.plugins.anki_sync.sqlite_reader import sanitize_back_html

        assert sanitize_back_html("  [sound:x.mp3]  ") == ""


class TestExtractBackFields:
    """`extract_back_fields` returns the profile-declared rich fields present."""

    def test_returns_present_fields_in_profile_order_with_tiers(self):
        from app.plugins.anki_sync.sqlite_reader import extract_back_fields

        note = _full_norwegian_note(
            {
                "Norwegian word": "være",
                "IPA": "/ˈʋæːɾə/",
                "General meaning": "Describe existence.",
                "Inflections": '<table class="tg"><tr><td>er</td></tr></table>',
                "Dictionary entry": "<h2>være</h2>",
            }
        )
        extras = extract_back_fields(note, "no")
        # Order follows the profile declaration; only non-empty fields appear.
        assert [(e.label, e.tier) for e in extras] == [
            ("IPA", "summary"),
            ("Meaning", "summary"),
            ("Inflections", "details"),
            ("Dictionary entry", "deep"),
        ]
        assert extras[0].html == "/ˈʋæːɾə/"

    def test_sanitizes_field_html(self):
        from app.plugins.anki_sync.sqlite_reader import extract_back_fields

        note = _full_norwegian_note({"Example sentences": "Hun er lærer [sound:x.mp3]"})
        extras = extract_back_fields(note, "no")
        assert [e.label for e in extras] == ["Examples"]
        assert extras[0].html == "Hun er lærer"

    def test_empty_when_no_back_fields_present(self):
        from app.plugins.anki_sync.sqlite_reader import extract_back_fields

        assert extract_back_fields(_full_norwegian_note({"Norwegian word": "være"}), "no") == ()

    def test_empty_for_unprofiled_notetype(self):
        from app.plugins.anki_sync.sqlite_reader import AnkiNote, extract_back_fields

        note = AnkiNote(id=1, anki_guid="g", mid=999, mod=0, tags=[], fields=["x"], notetype_name="Unprofiled")
        assert extract_back_fields(note, "no") == ()

    def test_extract_via_profile_includes_extras(self):
        from app.plugins.anki_sync.sqlite_reader import extract_via_profile

        note = _full_norwegian_note(
            {"Norwegian word": "være", "Word class": "verb", "English translation": "to be", "IPA": "/ˈʋæːɾə/"}
        )
        l2, translation, disambig, article, extras = extract_via_profile(note, "slovene", "no")
        assert (l2, translation, disambig, article) == ("være", "to be", "verb", "")
        assert [(e.label, e.html) for e in extras] == [("IPA", "/ˈʋæːɾə/")]


class TestL2ScorerIsPerLanguage:
    """tunatale-yaan. The scorer lives in each language's plugin, and a language
    without one gets a loud refusal rather than another language's letters.

    The incident: TT row 3131 ('snøm') lost its link, the reverse-import scored
    its note with the only scorer that existed — Slovene — and wrote the example
    sentence into Anki as the headword. The user hit it as their top review.
    """

    #: The incident's exact note fields (ord 5 is the example sentence).
    _SNOM = [
        "snøm",
        "snowmen",
        "[sound:tts_snøm.mp3]",
        '<img src="img_snowmen.jpg">',
        "",
        "Det kan være tilfeldig. Folk lager snømenn om vinteren.",
        "",
    ]

    def test_norwegian_scorer_picks_the_headword_not_the_sentence(self):
        assert extract_l2_from_fields(self._SNOM, "norwegian", _NO_SCORER) == "snøm"

    def test_a_missing_scorer_refuses_loudly(self):
        """No scorer is a REFUSAL, never a fallback. A guessed headword is worse
        than a skipped note: the skip is visible, the guess is not."""
        with pytest.raises(ValueError, match="No L2 scorer"):
            extract_l2_from_fields(self._SNOM, "norwegian", None)

    def test_no_scorer_needed_when_there_is_nothing_to_score(self):
        """An empty note is not a missing-language problem — demanding a scorer
        here would turn 'this note is empty' into a crash."""
        assert extract_l2_from_fields(["", "  ", "<div></div>"], "norwegian", None) == ""

    def test_no_scorer_needed_when_only_one_field_has_text(self):
        """One candidate is not a choice, so a language without a scorer still
        reads it — and a scorer could only have picked the same field."""
        assert extract_l2_from_fields(["Kumain ka na ba?", "", "<br>"], "tagalog", None) == "Kumain ka na ba?"
        assert extract_l2_from_fields(["snøm", "", "<br>"], "norwegian", _NO_SCORER) == "snøm"

    def test_score_is_density_not_a_raw_count(self):
        """The deeper defect: a raw count is length-biased, so a sentence always
        beats a headword by simply containing more letters. With counting, the
        Norwegian scorer STILL picked the sentence (2 special chars vs 1)."""
        assert _NO_SCORER("snøm") > _NO_SCORER("Det kan være tilfeldig. Folk lager snømenn om vinteren.")

    def test_each_language_scores_its_own_letters(self):
        """Slovene letters do not mark Norwegian text and vice versa — which is
        the whole reason the scorer cannot be shared."""
        assert _NO_SCORER("bløt") > _SL_SCORER("bløt")
        assert _SL_SCORER("hiša") > _NO_SCORER("hiša")
