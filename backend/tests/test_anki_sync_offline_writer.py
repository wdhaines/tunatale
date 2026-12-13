"""Tests for OfflineWriter bump_deck_new_today and helpers."""

from __future__ import annotations

import sqlite3

from app.plugins.anki_sync.sync import OfflineWriter
from app.srs.anki_mirror.protobuf_wire import find_varint_field

_REAL_BLOB = bytes.fromhex("18A12338ABA702")
_DECK_ID = 1


def _make_decks_db(common_blob: bytes | None = None) -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute("CREATE TABLE col (id INTEGER, crt INTEGER, mod INTEGER, usn INTEGER, ls INTEGER)")
    conn.execute("INSERT INTO col (id, crt, mod, usn, ls) VALUES (1, 1704067200, 0, 0, 0)")
    conn.execute("CREATE TABLE decks (id INTEGER, name TEXT, mtime_secs INTEGER, usn INTEGER, common BLOB)")
    blob = common_blob if common_blob is not None else _REAL_BLOB
    conn.execute("INSERT INTO decks VALUES (?, '0. Slovene', 0, 0, ?)", (_DECK_ID, blob))
    conn.commit()
    return conn


def _make_decks_db_with_review_new_reset() -> sqlite3.Connection:
    """Decks row with fields 3=4512 (yesterday), 4=10, 5=20, 7=100."""
    blob = b""
    from app.srs.anki_mirror.protobuf_wire import encode_varint_field

    blob += encode_varint_field(3, 4512)
    blob += encode_varint_field(4, 10)
    blob += encode_varint_field(5, 20)
    blob += encode_varint_field(7, 100)
    return _make_decks_db(blob)


class TestBumpDeckNewToday:
    def test_inserts_field_when_absent(self):
        conn = _make_decks_db()
        conn.execute("UPDATE col SET usn = 7")
        conn.commit()
        writer = OfflineWriter(conn)
        writer.bump_deck_new_today(_DECK_ID, 4513)

        row = conn.execute("SELECT common, usn, mtime_secs FROM decks WHERE id = ?", (_DECK_ID,)).fetchone()
        blob = bytes(row[0]) if row[0] else b""
        assert find_varint_field(blob, 4) == 1
        assert find_varint_field(blob, 3) == 4513
        assert find_varint_field(blob, 7) == 37803
        assert row["usn"] == -1
        assert row["mtime_secs"] > 0

        # col.usn anchor preserved (Layer 61); the deck row pushes via its own usn=-1
        col = conn.execute("SELECT usn FROM col").fetchone()
        assert col["usn"] == 7

    def test_increments_existing_field(self):
        blob = b""
        from app.srs.anki_mirror.protobuf_wire import encode_varint_field

        blob += encode_varint_field(3, 4513)
        blob += encode_varint_field(4, 5)
        blob += encode_varint_field(7, 37803)
        conn = _make_decks_db(blob)
        writer = OfflineWriter(conn)
        writer.bump_deck_new_today(_DECK_ID, 4513)

        row = conn.execute("SELECT common FROM decks WHERE id = ?", (_DECK_ID,)).fetchone()
        assert find_varint_field(bytes(row[0]), 4) == 6

    def test_resets_on_rollover(self):
        conn = _make_decks_db_with_review_new_reset()
        writer = OfflineWriter(conn)
        writer.bump_deck_new_today(_DECK_ID, 4513)

        row = conn.execute("SELECT common FROM decks WHERE id = ?", (_DECK_ID,)).fetchone()
        blob = bytes(row[0]) if row[0] else b""
        assert find_varint_field(blob, 3) == 4513
        assert find_varint_field(blob, 4) == 1
        assert find_varint_field(blob, 5) is None
        assert find_varint_field(blob, 7) is None

    def test_missing_deck_is_noop(self):
        conn = _make_decks_db()
        writer = OfflineWriter(conn)
        # No exception, no row inserted
        writer.bump_deck_new_today(999, 4513)
        row = conn.execute("SELECT COUNT(*) FROM decks WHERE id = 999").fetchone()
        assert row[0] == 0


class TestListDecksWithRevlogToday:
    def test_returns_distinct_deck_ids(self):
        conn = _make_decks_db()
        conn.execute("CREATE TABLE revlog (id INTEGER, cid INTEGER)")
        conn.execute("CREATE TABLE cards (id INTEGER, did INTEGER)")
        # Two cards in deck 1, one in deck 2; revlog has entries today (>= 1000) and yesterday (< 1000).
        conn.execute("INSERT INTO cards VALUES (10, 1), (11, 1), (20, 2)")
        conn.execute("INSERT INTO revlog VALUES (500, 10), (1500, 10), (2500, 11), (3500, 20)")
        conn.commit()
        writer = OfflineWriter(conn)
        result = sorted(writer.list_decks_with_revlog_today(1000))
        assert result == [1, 2]

    def test_excludes_pre_today_only_decks(self):
        conn = _make_decks_db()
        conn.execute("CREATE TABLE revlog (id INTEGER, cid INTEGER)")
        conn.execute("CREATE TABLE cards (id INTEGER, did INTEGER)")
        conn.execute("INSERT INTO cards VALUES (10, 1), (20, 2)")
        # Deck 1 has only pre-today revlog; Deck 2 has today's.
        conn.execute("INSERT INTO revlog VALUES (500, 10), (1500, 20)")
        conn.commit()
        writer = OfflineWriter(conn)
        result = writer.list_decks_with_revlog_today(1000)
        assert result == [2]

    def test_no_revlog_table_returns_empty(self):
        conn = _make_decks_db()
        # No revlog or cards table — must not raise.
        writer = OfflineWriter(conn)
        assert writer.list_decks_with_revlog_today(1000) == []


class TestCountFirstGradesTodayForDeck:
    def test_counts_only_first_revlog_today(self):
        conn = _make_decks_db()
        conn.execute("CREATE TABLE revlog (id INTEGER, cid INTEGER, type INTEGER DEFAULT 0)")
        conn.execute("CREATE TABLE cards (id INTEGER, did INTEGER)")
        conn.execute("INSERT INTO cards VALUES (10, 1), (11, 1), (12, 1), (20, 2)")
        # cid=10: first-grade today (>= 1000) → counts.
        # cid=11: first-grade YESTERDAY (< 1000), graded again today → does NOT count.
        # cid=12: first-grade today → counts.
        # cid=20: in deck 2 → not in deck 1's count.
        conn.execute("""
            INSERT INTO revlog (id, cid) VALUES
              (1500, 10),
              (500, 11), (1600, 11),
              (1700, 12),
              (1800, 20)
        """)
        conn.commit()
        writer = OfflineWriter(conn)
        assert writer.count_first_grades_today_for_deck(1, 1000) == 2

    def test_a_manual_row_is_not_a_first_grade(self):
        """A card whose first revlog row is manual (type 4) was not introduced today.

        Anki bumps newToday when a new card is ANSWERED. A reset or a hand
        reschedule logged today (Layers 88, 90) on a card with no earlier row
        would otherwise charge the deck's new-card limit for a card nobody studied.
        """
        conn = _make_decks_db()
        conn.execute("CREATE TABLE revlog (id INTEGER, cid INTEGER, type INTEGER)")
        conn.execute("CREATE TABLE cards (id INTEGER, did INTEGER)")
        conn.execute("INSERT INTO cards VALUES (10, 1), (11, 1), (12, 1)")
        # cid=10: first row today is a review → counts.
        # cid=11: only row today is manual → does NOT count.
        # cid=12: manual row today, then answered today → first row is still the manual one.
        conn.execute("INSERT INTO revlog VALUES (1500, 10, 0), (1600, 11, 4), (1700, 12, 4), (1800, 12, 1)")
        conn.commit()
        writer = OfflineWriter(conn)
        assert writer.count_first_grades_today_for_deck(1, 1000) == 1

    def test_zero_when_no_cards(self):
        conn = _make_decks_db()
        conn.execute("CREATE TABLE revlog (id INTEGER, cid INTEGER)")
        conn.execute("CREATE TABLE cards (id INTEGER, did INTEGER)")
        conn.commit()
        writer = OfflineWriter(conn)
        assert writer.count_first_grades_today_for_deck(1, 1000) == 0

    def test_catches_operational_error_when_revlog_table_missing(self):
        conn = _make_decks_db()
        writer = OfflineWriter(conn)
        assert writer.count_first_grades_today_for_deck(1, 1000) == 0


def _make_revlog_cards_db(common_blob: bytes | None = None) -> sqlite3.Connection:
    """Decks DB plus revlog + cards tables (full revlog columns)."""
    conn = _make_decks_db(common_blob)
    conn.execute(
        "CREATE TABLE revlog (id INTEGER, cid INTEGER, usn INTEGER, ease INTEGER, "
        "ivl INTEGER, lastIvl INTEGER, factor INTEGER, time INTEGER, type INTEGER)"
    )
    conn.execute("CREATE TABLE cards (id INTEGER, did INTEGER)")
    return conn


def _ins_revlog(
    conn: sqlite3.Connection, rid: int, cid: int, type_: int, last_ivl: int, ivl: int = 1, factor: int = 2000
) -> None:
    conn.execute(
        "INSERT INTO revlog (id, cid, usn, ease, ivl, lastIvl, factor, time, type) "
        "VALUES (?, ?, -1, 3, ?, ?, ?, 1500, ?)",
        (rid, cid, ivl, last_ivl, factor, type_),
    )


class TestCountReviewsTodayForDeck:
    """Mirror Anki 25.09 ``review_today``: count answers from the Review or
    DayLearn (interday) queue, over revlog types ``0,1,2`` (excludes filtered=3 /
    manual=4). A row with no earlier row for its card keys on its own
    ``lastIvl >= 1``; a (re)learning row with one keys on that row's ``ivl``
    sign (Layer 108). See sync_writer docstring.
    """

    def test_counts_review_daylearn_and_interday_learn(self):
        conn = _make_revlog_cards_db()
        conn.execute("INSERT INTO cards VALUES (10, 1), (11, 1), (12, 1), (13, 1)")
        # All today (id >= 1000), all deck 1.
        _ins_revlog(conn, 1100, 10, 1, 30)  # review, interday → counts
        _ins_revlog(conn, 1200, 11, 2, 10)  # interday relearn → counts
        _ins_revlog(conn, 1300, 12, 0, 4)  # interday learn (step ≥1d) → counts
        _ins_revlog(conn, 1400, 13, 1, 8)  # another review → counts
        conn.commit()
        writer = OfflineWriter(conn)
        assert writer.count_reviews_today_for_deck(1, 1000) == 4

    def test_excludes_intraday_filtered_manual_and_zero_ivl(self):
        conn = _make_revlog_cards_db()
        conn.execute("INSERT INTO cards VALUES (10, 1), (11, 1), (12, 1), (13, 1), (14, 1)")
        _ins_revlog(conn, 1100, 10, 2, -600)  # intraday relearn (lastIvl<1) → excluded
        _ins_revlog(conn, 1200, 11, 0, 0)  # new-card first answer (lastIvl=0) → excluded
        _ins_revlog(conn, 1300, 12, 3, 30)  # filtered/cram → excluded
        _ins_revlog(conn, 1400, 13, 4, 30)  # manual → excluded
        _ins_revlog(conn, 1500, 14, 1, 30)  # one genuine review → counts
        conn.commit()
        writer = OfflineWriter(conn)
        assert writer.count_reviews_today_for_deck(1, 1000) == 1

    def test_excludes_pre_today_and_other_decks(self):
        conn = _make_revlog_cards_db()
        conn.execute("INSERT INTO cards VALUES (10, 1), (20, 2)")
        _ins_revlog(conn, 500, 10, 1, 30)  # pre-today → excluded
        _ins_revlog(conn, 1500, 10, 1, 30)  # today, deck 1 → counts
        _ins_revlog(conn, 1600, 20, 1, 30)  # today, deck 2 → excluded
        conn.commit()
        writer = OfflineWriter(conn)
        assert writer.count_reviews_today_for_deck(1, 1000) == 1

    def test_counts_rows_not_distinct_cards(self):
        conn = _make_revlog_cards_db()
        conn.execute("INSERT INTO cards VALUES (10, 1)")
        # Same card, two interday-review answers today → counts both (per-answer).
        _ins_revlog(conn, 1100, 10, 1, 30)
        _ins_revlog(conn, 1200, 10, 1, 12)
        conn.commit()
        writer = OfflineWriter(conn)
        assert writer.count_reviews_today_for_deck(1, 1000) == 2

    def test_a_learning_answer_keys_on_the_previous_answers_queue(self):
        """tunatale-01y8: a (re)learning answer is charged by the queue its card's
        previous answer put it in (``ivl > 0`` = DayLearn), not by its own lastIvl,
        which is measured against the cutoff at the current answer's time."""
        conn = _make_revlog_cards_db()
        conn.execute("INSERT INTO cards VALUES (10, 1), (11, 1), (12, 1), (13, 1), (14, 1)")
        # Over-count: intraday step (ivl -600) answered once it reached the cutoff
        # (lastIvl 1). Anki answers it from Learn -> not charged.
        _ins_revlog(conn, 1100, 10, 0, -60, ivl=-600)
        _ins_revlog(conn, 1110, 10, 0, 1, ivl=1)
        # Under-count: yesterday's answer put the card in DayLearn (ivl 1); today's
        # answer reads the 12h step as seconds (lastIvl -43200) -> charged.
        _ins_revlog(conn, 900, 11, 0, -60, ivl=1)
        _ins_revlog(conn, 1200, 11, 0, -43200, ivl=-600)
        # A lapse into an interday relearn step decides the relearn answer too.
        _ins_revlog(conn, 800, 12, 1, 20, ivl=1)
        _ins_revlog(conn, 1300, 12, 2, -43200, ivl=3)
        # No previous row of its own (another card's row does not count): lastIvl.
        _ins_revlog(conn, 1400, 13, 0, -60, ivl=1)
        _ins_revlog(conn, 1410, 14, 0, -60, ivl=-600)
        conn.commit()
        writer = OfflineWriter(conn)
        # 11 and 12's answers today; 10's two (first and intraday), 13, 14 are not.
        assert writer.count_reviews_today_for_deck(1, 1000) == 2

    def test_a_new_card_answer_after_a_positive_predecessor_is_not_charged(self):
        """PR #567 review F1: after TT's Cards-page reset no Forget row reaches Anki,
        so the first answer (type 0, lastIvl 0: answered from New) follows the
        pre-reset review row. Anki charges it to new_today only. Control: with
        Anki's own Forget row (type 4, ivl 0) between, it is not charged either."""
        conn = _make_revlog_cards_db()
        conn.execute("INSERT INTO cards VALUES (10, 1), (11, 1)")
        _ins_revlog(conn, 500, 10, 1, 3, ivl=9)  # yesterday's review
        _ins_revlog(conn, 1100, 10, 0, 0, ivl=-600)  # first answer after the TT reset
        _ins_revlog(conn, 500, 11, 1, 3, ivl=9)
        _ins_revlog(conn, 900, 11, 4, 9, ivl=0)  # Anki's Forget
        _ins_revlog(conn, 1200, 11, 0, 0, ivl=-600)
        conn.commit()
        assert OfflineWriter(conn).count_reviews_today_for_deck(1, 1000) == 0

    def test_a_review_row_with_a_zero_last_interval_is_charged(self):
        """PR #567 review F2 (binary): a type-1 answer after Set Due Date "0" on a new
        card logs lastIvl 0; Anki answers it from the Review queue and charges it."""
        conn = _make_revlog_cards_db()
        conn.execute("INSERT INTO cards VALUES (10, 1)")
        _ins_revlog(conn, 900, 10, 4, 0, ivl=0)  # Set Due Date "0"
        _ins_revlog(conn, 1100, 10, 1, 0, ivl=4)
        conn.commit()
        assert OfflineWriter(conn).count_reviews_today_for_deck(1, 1000) == 1

    def test_a_preview_row_is_not_the_previous_answer(self):
        """PR #567 review F3 (binary): a no-reschedule preview (type 3, factor 0) leaves
        the card in DayLearn; the answer after it is charged. An early review (type 3,
        real factor) that lapsed into an intraday relearn step is a real predecessor."""
        conn = _make_revlog_cards_db()
        conn.execute("INSERT INTO cards VALUES (10, 1), (11, 1)")
        _ins_revlog(conn, 1100, 10, 0, 0, ivl=1, factor=579)
        _ins_revlog(conn, 1200, 10, 3, -60, ivl=0, factor=0)  # preview
        _ins_revlog(conn, 1300, 10, 0, 1, ivl=3, factor=566)
        _ins_revlog(conn, 1100, 11, 3, 5, ivl=-600, factor=650)  # early-review lapse
        _ins_revlog(conn, 1300, 11, 2, 1, ivl=3, factor=640)
        conn.commit()
        assert OfflineWriter(conn).count_reviews_today_for_deck(1, 1000) == 1

    def test_zero_when_no_rows(self):
        conn = _make_revlog_cards_db()
        conn.execute("INSERT INTO cards VALUES (10, 1)")
        conn.commit()
        writer = OfflineWriter(conn)
        assert writer.count_reviews_today_for_deck(1, 1000) == 0

    def test_catches_operational_error_when_revlog_table_missing(self):
        conn = _make_decks_db()
        writer = OfflineWriter(conn)
        assert writer.count_reviews_today_for_deck(1, 1000) == 0


class TestSetDeckStudiedToday:
    def test_writes_both_new_and_review(self):
        conn = _make_decks_db()
        writer = OfflineWriter(conn)
        writer.set_deck_studied_today(_DECK_ID, 4513, 17, 42)

        row = conn.execute("SELECT common, usn FROM decks WHERE id = ?", (_DECK_ID,)).fetchone()
        blob = bytes(row[0]) if row[0] else b""
        assert find_varint_field(blob, 4) == 17
        assert find_varint_field(blob, 5) == 42
        assert find_varint_field(blob, 3) == 4513
        assert row["usn"] == -1

    def test_overwrites_existing_values(self):
        blob = b""
        from app.srs.anki_mirror.protobuf_wire import encode_varint_field

        blob += encode_varint_field(3, 4513)
        blob += encode_varint_field(4, 30)  # the overcounted new value
        blob += encode_varint_field(5, 99)  # the overcounted review value
        conn = _make_decks_db(blob)
        writer = OfflineWriter(conn)
        # Recompute to truth.
        writer.set_deck_studied_today(_DECK_ID, 4513, 24, 8)
        row = conn.execute("SELECT common FROM decks WHERE id = ?", (_DECK_ID,)).fetchone()
        assert find_varint_field(bytes(row[0]), 4) == 24
        assert find_varint_field(bytes(row[0]), 5) == 8

    def test_rollover_recomputes_review_instead_of_zeroing(self):
        """The Layer 73 bug: rollover used to drop review_today (field 5) entirely,
        pushing review_today=0 to AnkiWeb and resetting other devices' reviews-done
        counter. Now it writes the recomputed value, not None.
        """
        conn = _make_decks_db_with_review_new_reset()  # field 3 = yesterday, 5 = 20
        writer = OfflineWriter(conn)
        writer.set_deck_studied_today(_DECK_ID, 4513, 5, 8)
        row = conn.execute("SELECT common FROM decks WHERE id = ?", (_DECK_ID,)).fetchone()
        blob = bytes(row[0]) if row[0] else b""
        assert find_varint_field(blob, 3) == 4513
        assert find_varint_field(blob, 4) == 5
        assert find_varint_field(blob, 5) == 8  # NOT None — recomputed, not dropped
        assert find_varint_field(blob, 7) is None  # seconds_today still dropped on rollover

    def test_missing_deck_is_noop(self):
        conn = _make_decks_db()
        writer = OfflineWriter(conn)
        writer.set_deck_studied_today(999, 4513, 5, 3)
        row = conn.execute("SELECT COUNT(*) FROM decks WHERE id = 999").fetchone()
        assert row[0] == 0


def _make_cards_db(col_usn: int = 5) -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute("CREATE TABLE col (id INTEGER, crt INTEGER, mod INTEGER, usn INTEGER, ls INTEGER)")
    conn.execute("INSERT INTO col (id, crt, mod, usn, ls) VALUES (1, 1704067200, 0, ?, 0)", (col_usn,))
    conn.execute(
        "CREATE TABLE cards (id INTEGER PRIMARY KEY, nid INTEGER, did INTEGER, ord INTEGER, "
        "mod INTEGER, usn INTEGER, type INTEGER, queue INTEGER, due INTEGER, ivl INTEGER, "
        "factor INTEGER, reps INTEGER, lapses INTEGER, left INTEGER, odue INTEGER, odid INTEGER, "
        "flags INTEGER, data TEXT)"
    )
    conn.execute(
        "CREATE TABLE revlog (id INTEGER PRIMARY KEY, cid INTEGER, usn INTEGER, ease INTEGER, "
        "ivl INTEGER, lastIvl INTEGER, factor INTEGER, time INTEGER, type INTEGER)"
    )
    conn.commit()
    return conn


def _insert_review_card(conn: sqlite3.Connection, *, cid: int = 90011, due: int = 4533) -> None:
    conn.execute(
        "INSERT INTO cards (id, nid, did, ord, mod, usn, type, queue, due, ivl, factor, reps, "
        "lapses, left, odue, odid, flags, data) "
        'VALUES (?, 1, 1, 1, 100, 5, 2, 2, ?, 8, 2500, 3, 1, 0, 5, 9, 0, \'{"s":7.5,"d":5.2}\')',
        (cid, due),
    )
    conn.commit()


class TestForgetCard:
    """forget_card resets an Anki card to NEW (Anki's "Forget") so a TT reset
    propagates instead of leaving Anki on the graduated review."""

    def test_resets_review_card_to_new(self):
        conn = _make_cards_db()
        _insert_review_card(conn, cid=90011)
        OfflineWriter(conn).forget_card(90011)
        row = conn.execute(
            "SELECT type, queue, reps, lapses, ivl, factor, odue, odid, data, usn FROM cards WHERE id = 90011"
        ).fetchone()
        assert row["type"] == 0
        assert row["queue"] == 0
        assert row["reps"] == 0
        assert row["lapses"] == 0
        assert row["ivl"] == 0
        assert row["factor"] == 0
        assert row["odue"] == 0
        assert row["odid"] == 0
        assert row["data"] == "{}"
        assert row["usn"] == -1

    def test_bumps_col_mod_preserves_usn_anchor(self):
        conn = _make_cards_db(col_usn=7)
        _insert_review_card(conn)
        OfflineWriter(conn).forget_card(90011)
        col = conn.execute("SELECT mod, usn FROM col").fetchone()
        assert col["mod"] > 0
        assert col["usn"] == 7  # anchor preserved (Layer 61)

    def test_places_card_at_tail_of_new_queue(self):
        conn = _make_cards_db()
        # Existing new card sitting at position 12 → forgotten card lands at 13.
        conn.execute(
            "INSERT INTO cards (id, nid, did, ord, mod, usn, type, queue, due, ivl, factor, reps, "
            "lapses, left, odue, odid, flags, data) "
            "VALUES (5, 2, 1, 0, 0, 0, 0, 0, 12, 0, 0, 0, 0, 0, 0, 0, 0, '{}')"
        )
        _insert_review_card(conn, cid=90011)
        OfflineWriter(conn).forget_card(90011)
        row = conn.execute("SELECT due FROM cards WHERE id = 90011").fetchone()
        assert row["due"] == 13

    def test_first_new_card_lands_at_position_one(self):
        conn = _make_cards_db()
        _insert_review_card(conn, cid=90011)
        OfflineWriter(conn).forget_card(90011)
        row = conn.execute("SELECT due FROM cards WHERE id = 90011").fetchone()
        assert row["due"] == 1

    def test_logs_the_reset_row(self):
        """One revlog row, in the shape of Anki's Forget: type 4, factor 0 (Layer 90).

        The same shape is compared with the binary in test_parity_forget.py; this
        copy keeps the row covered where the oracle does not run.
        """
        conn = _make_cards_db()
        _insert_review_card(conn, cid=90011)
        OfflineWriter(conn).forget_card(90011)
        (row,) = conn.execute("SELECT * FROM revlog").fetchall()
        assert {k: row[k] for k in ("cid", "usn", "ease", "ivl", "lastIvl", "factor", "time", "type")} == {
            "cid": 90011,
            "usn": -1,
            "ease": 0,
            "ivl": 0,
            "lastIvl": 8,
            "factor": 0,
            "time": 0,
            "type": 4,
        }
        assert conn.execute("SELECT reps, lapses FROM cards WHERE id = 90011").fetchone()[:] == (0, 0)

    def test_a_missing_card_logs_nothing(self):
        conn = _make_cards_db()
        OfflineWriter(conn).forget_card(404)
        assert conn.execute("SELECT COUNT(*) FROM revlog").fetchone()[0] == 0
        assert conn.execute("SELECT mod FROM col").fetchone()[0] == 0
