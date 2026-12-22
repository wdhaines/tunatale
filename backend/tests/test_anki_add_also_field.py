"""Tests for app.plugins.anki_sync.add_also_field (tunatale-fau0.1).

One field, ``Also``, holds the line under the word in all three vocab notetypes:
Cebuano's ``Short form`` is renamed to it, and both Norwegian notetypes gain it
LAST. One schema change, so the owner pays one full upload. Oracles O1-O3 of
.beads-tasks/briefs/design-same-answer-words-2026-12.md; Anki's own reading of
the result is in test_parity_also_field.py.
"""

from __future__ import annotations

import dataclasses
import sqlite3
from pathlib import Path

import pytest

from app.cards.vocab_notetype import (
    ALSO_BLOCK,
    ALSO_CSS,
    CEBUANO_VOCAB,
    LEGACY_SHORT_FORM_BLOCK,
    LEGACY_SHORT_FORM_CSS,
    LEGACY_SHORT_FORM_FIELD,
    NORWEGIAN_VOCAB,
    build_notetype_config,
    build_template_config,
    create_vocab_notetype,
)
from app.plugins.anki_sync.add_also_field import add_also_field, also_targets, run
from app.plugins.anki_sync.move_also_line import move_also_line
from app.srs.anki_mirror.protobuf_wire import find_len_field

CEB_MID = 1790361065576
NO_MID = 1782678240500
FREQ_MID = 1694414741634
OTHER_MID = 1790000000001
NOW_MS = 1_800_000_000_000
NOW = NOW_MS // 1000

FREQ_NAME = "6000 Most Frequent Norwegian Words"
FREQ_FIELDS = (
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
    "Image",
)
# The live templates' word anchors, copied from the deck (tt_collection, 2026-12-02).
FREQ_Q0 = "<div class='mainword'>\n<b>{{Norwegian word}}</b>\n</div>\n<div class='wordclass'>\n({{Word class}})\n</div>"
FREQ_A0 = (
    "<div class='mainword'><b>{{#Article}}\n\t\t\t{{Article}}\n{{/Article}}{{Norwegian word}}</b></div>\n\n"
    "{{IPA}} {{Audio, word (Forvo)}}\n<hr id=answer>\n<div class='mainword'>\n<b>{{English translation}}</b>\n</div>"
)
FREQ_Q1 = "{{Image}}"
FREQ_A1 = (
    '{{FrontSide}}<hr id="answer"><div><b>{{#Article}}{{Article}} {{/Article}}{{Norwegian word}}</b></div>'
    "<div>{{English translation}}</div><div>{{IPA}}</div><div>{{General meaning}}</div>"
)
FREQ_CSS = ".card { font-family: arial; }\n.mainword { font-size: 30px; }\n"

_SCHEMA = """
    CREATE TABLE col (id INTEGER, crt INTEGER, mod INTEGER, scm INTEGER, ver INTEGER, dty INTEGER,
        usn INTEGER, ls INTEGER, conf TEXT, models TEXT, decks TEXT, dconf TEXT, tags TEXT);
    CREATE TABLE notes (id INTEGER PRIMARY KEY, guid TEXT, mid INTEGER, mod INTEGER, usn INTEGER,
        tags TEXT, flds TEXT, sfld TEXT, csum INTEGER, flags INTEGER, data TEXT);
    CREATE TABLE cards (id INTEGER PRIMARY KEY, nid INTEGER, did INTEGER, ord INTEGER, mod INTEGER,
        usn INTEGER, type INTEGER, queue INTEGER, due INTEGER, ivl INTEGER, factor INTEGER, reps INTEGER,
        lapses INTEGER, left INTEGER, odue INTEGER, odid INTEGER, flags INTEGER, data TEXT);
    CREATE TABLE notetypes (id INTEGER PRIMARY KEY, name TEXT, mtime_secs INTEGER, usn INTEGER, config BLOB);
    CREATE TABLE fields (ntid INTEGER, ord INTEGER, name TEXT, config BLOB, PRIMARY KEY (ntid, ord));
    CREATE TABLE templates (ntid INTEGER, ord INTEGER, name TEXT, mtime_secs INTEGER, usn INTEGER, config BLOB,
        PRIMARY KEY (ntid, ord));
"""

#: Cebuano as it is live: the dictionary layers and the field under its old name.
CEB_BEFORE = dataclasses.replace(CEBUANO_VOCAB, also=False)
NO_BEFORE = dataclasses.replace(NORWEGIAN_VOCAB, also=False)


def _live_cebuano(conn: sqlite3.Connection, mid: int, name: str = CEBUANO_VOCAB.name) -> None:
    """The live Cebuano notetype: ``Short form`` last, its block under the spelling, its CSS last."""
    create_vocab_notetype(conn, dataclasses.replace(CEB_BEFORE, name=name), mid, 50)
    conn.execute(
        "INSERT INTO fields (ntid, ord, name, config) VALUES (?, ?, ?, x'')",
        (mid, len(CEB_BEFORE.field_names), LEGACY_SHORT_FORM_FIELD),
    )
    under = CEBUANO_VOCAB.word_div + '{{#Spelling}}<div class="spelling">{{Spelling}}</div>{{/Spelling}}'
    for ord_, cfg in conn.execute("SELECT ord, config FROM templates WHERE ntid=?", (mid,)).fetchall():
        q, a = (find_len_field(bytes(cfg), t).decode() for t in (1, 2))
        q, a = (side.replace(under, under + LEGACY_SHORT_FORM_BLOCK) for side in (q, a))
        conn.execute("UPDATE templates SET config=? WHERE ntid=? AND ord=?", (build_template_config(q, a), mid, ord_))
    css = find_len_field(bytes(conn.execute("SELECT config FROM notetypes WHERE id=?", (mid,)).fetchone()[0]), 3)
    conn.execute(
        "UPDATE notetypes SET config=? WHERE id=?",
        (build_notetype_config(css.decode() + LEGACY_SHORT_FORM_CSS), mid),
    )


def _freq(conn: sqlite3.Connection) -> None:
    conn.execute(
        "INSERT INTO notetypes VALUES (?, ?, 40, 0, ?)", (FREQ_MID, FREQ_NAME, build_notetype_config(FREQ_CSS))
    )
    for ord_, name in enumerate(FREQ_FIELDS):
        conn.execute("INSERT INTO fields VALUES (?, ?, ?, x'')", (FREQ_MID, ord_, name))
    for ord_, (q, a) in enumerate(((FREQ_Q0, FREQ_A0), (FREQ_Q1, FREQ_A1))):
        conn.execute(
            "INSERT INTO templates VALUES (?, ?, ?, 40, 0, ?)",
            (FREQ_MID, ord_, f"Card {ord_ + 1}", build_template_config(q, a)),
        )


def _note(conn: sqlite3.Connection, nid: int, mid: int, flds: list[str]) -> None:
    conn.execute(
        "INSERT INTO notes VALUES (?, ?, ?, 100, 7, '', ?, ?, 0, 0, '')",
        (nid, f"g{nid}", mid, "\x1f".join(flds), flds[0]),
    )


def _populate(conn: sqlite3.Connection) -> None:
    conn.execute("INSERT INTO col VALUES (1, 0, 100, 1000, 18, 0, 5, 0, '{}', '{}', '{}', '{}', '{}')")
    _live_cebuano(conn, CEB_MID)
    create_vocab_notetype(conn, NO_BEFORE, NO_MID, 50)
    _freq(conn)
    # Control: a notetype this migration has no business with.
    create_vocab_notetype(conn, dataclasses.replace(NO_BEFORE, name="Other Vocabulary"), OTHER_MID, 50)
    conn.execute("UPDATE notetypes SET usn = 0")
    conn.execute("UPDATE templates SET usn = 0")
    ceb = ["dì", "not", *[""] * 10, "short form: dilì"]
    _note(conn, 1000, CEB_MID, ceb)
    _note(conn, 2000, NO_MID, ["sen", "late", *[""] * 5])
    _note(conn, 3000, FREQ_MID, ["2650", "sen", "adjective", *[""] * 15])
    _note(conn, 9000, OTHER_MID, ["a", *[""] * 6])
    conn.execute("INSERT INTO cards VALUES (1, 1000, 1, 0, 100, 7, 2, 2, 5, 3, 2500, 4, 0, 0, 0, 0, 0, '')")
    conn.commit()


def _make_conn() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript(_SCHEMA)
    _populate(conn)
    return conn


def _names(conn: sqlite3.Connection, mid: int) -> tuple[str, ...]:
    return tuple(r[0] for r in conn.execute("SELECT name FROM fields WHERE ntid=? ORDER BY ord", (mid,)))


def _templates(conn: sqlite3.Connection, mid: int) -> list[tuple[str, str]]:
    rows = conn.execute("SELECT config FROM templates WHERE ntid=? ORDER BY ord", (mid,)).fetchall()
    return [(find_len_field(bytes(r[0]), 1).decode(), find_len_field(bytes(r[0]), 2).decode()) for r in rows]


def _css(conn: sqlite3.Connection, mid: int) -> str:
    return find_len_field(
        bytes(conn.execute("SELECT config FROM notetypes WHERE id=?", (mid,)).fetchone()[0]), 3
    ).decode()


def _fresh(vocab) -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.executescript(_SCHEMA)
    create_vocab_notetype(conn, vocab, 1, 50)
    return conn


def _flds(conn: sqlite3.Connection, nid: int) -> list[str]:
    return conn.execute("SELECT flds FROM notes WHERE id=?", (nid,)).fetchone()[0].split("\x1f")


class TestTargets:
    def test_the_three_vocab_notetypes_and_no_others(self):
        assert {t.name for t in also_targets()} == {CEBUANO_VOCAB.name, NORWEGIAN_VOCAB.name, FREQ_NAME}

    def test_the_imported_deck_is_anchored_on_its_own_word_field(self):
        (freq,) = [t for t in also_targets() if t.name == FREQ_NAME]
        assert freq.l2_field == "Norwegian word" and freq.vocab is None


class TestAddAlsoField:
    def test_reports_what_it_did_to_each_notetype(self):
        conn = _make_conn()
        assert add_also_field(conn, now_ms=NOW_MS) == {
            CEBUANO_VOCAB.name: "renamed",
            NORWEGIAN_VOCAB.name: "appended",
            FREQ_NAME: "appended",
        }

    def test_both_tt_notetypes_end_up_exactly_as_new_ones_have_them(self):
        """The oracle is create_vocab_notetype: a migrated notetype renders as a new one would."""
        conn = _make_conn()
        add_also_field(conn, now_ms=NOW_MS)
        move_also_line(conn, now_ms=NOW_MS)  # the line's later move to the back (tunatale-dqsl)
        for mid, vocab in ((CEB_MID, CEBUANO_VOCAB), (NO_MID, NORWEGIAN_VOCAB)):
            fresh = _fresh(vocab)
            assert _names(conn, mid) == _names(fresh, 1)
            assert _templates(conn, mid) == _templates(fresh, 1)
            assert _css(conn, mid) == _css(fresh, 1)

    def test_cebuano_renames_the_field_in_place_and_leaves_every_note_alone(self):
        conn = _make_conn()
        before = [tuple(r) for r in conn.execute("SELECT * FROM notes WHERE mid=?", (CEB_MID,))]
        add_also_field(conn, now_ms=NOW_MS)
        assert _names(conn, CEB_MID)[-1] == "Also"
        assert len(_names(conn, CEB_MID)) == len(CEBUANO_VOCAB.field_names)
        # Values byte-identical, and the notes untouched: usn and mod as they were.
        assert [tuple(r) for r in conn.execute("SELECT * FROM notes WHERE mid=?", (CEB_MID,))] == before
        assert not any("Short form" in q + a for q, a in _templates(conn, CEB_MID))
        assert ".short-form" not in _css(conn, CEB_MID)

    def test_the_frequency_deck_gains_the_field_last_with_every_ord_unchanged(self):
        conn = _make_conn()
        add_also_field(conn, now_ms=NOW_MS)
        assert _names(conn, FREQ_MID) == (*FREQ_FIELDS, "Also")
        assert _flds(conn, 3000) == ["2650", "sen", "adjective", *[""] * 15, ""]
        assert _flds(conn, 2000) == ["sen", "late", *[""] * 5, ""]

    def test_the_frequency_deck_writes_the_line_once_after_the_word_wherever_the_word_is(self):
        """Its recognition back writes the word again (no {{FrontSide}}), so it gets the line too."""
        conn = _make_conn()
        add_also_field(conn, now_ms=NOW_MS)
        (q0, a0), (q1, a1) = _templates(conn, FREQ_MID)
        assert q0 == FREQ_Q0.replace("{{Norwegian word}}</b>\n</div>", "{{Norwegian word}}</b>\n</div>" + ALSO_BLOCK)
        assert a0 == FREQ_A0.replace("{{Norwegian word}}</b></div>", "{{Norwegian word}}</b></div>" + ALSO_BLOCK)
        assert a1 == FREQ_A1.replace("{{Norwegian word}}</b></div>", "{{Norwegian word}}</b></div>" + ALSO_BLOCK)
        assert q1 == FREQ_Q1  # the production front is the picture: it must not give the word away
        assert _css(conn, FREQ_MID) == FREQ_CSS + ALSO_CSS

    def test_schema_bookkeeping_without_touching_the_sync_anchor(self):
        conn = _make_conn()
        add_also_field(conn, now_ms=NOW_MS)
        for mid in (CEB_MID, NO_MID, FREQ_MID):
            assert tuple(conn.execute("SELECT mtime_secs, usn FROM notetypes WHERE id=?", (mid,)).fetchone()) == (
                NOW,
                -1,
            )
            assert [
                tuple(r) for r in conn.execute("SELECT DISTINCT mtime_secs, usn FROM templates WHERE ntid=?", (mid,))
            ] == [(NOW, -1)]
        # The appended notes carry one more separator, so they are content changes: dirty.
        assert [
            tuple(r)
            for r in conn.execute("SELECT DISTINCT usn, mod FROM notes WHERE mid IN (?, ?)", (NO_MID, FREQ_MID))
        ] == [(-1, NOW)]
        # col.usn is the sync anchor and must survive (Layer 61). One scm bump for all three.
        assert tuple(conn.execute("SELECT scm, mod, usn FROM col").fetchone()) == (NOW_MS, NOW_MS, 5)

    def test_other_notetypes_and_all_cards_do_not_move(self):
        conn = _make_conn()
        before = (_names(conn, OTHER_MID), _templates(conn, OTHER_MID), _css(conn, OTHER_MID))
        cards = [tuple(r) for r in conn.execute("SELECT * FROM cards")]
        add_also_field(conn, now_ms=NOW_MS)
        assert (_names(conn, OTHER_MID), _templates(conn, OTHER_MID), _css(conn, OTHER_MID)) == before
        assert tuple(conn.execute("SELECT usn, mod FROM notes WHERE id=9000").fetchone()) == (7, 100)
        assert tuple(conn.execute("SELECT mtime_secs, usn FROM notetypes WHERE id=?", (OTHER_MID,)).fetchone()) == (
            50,
            0,
        )
        assert [tuple(r) for r in conn.execute("SELECT * FROM cards")] == cards

    def test_a_second_run_changes_nothing(self):
        conn = _make_conn()
        add_also_field(conn, now_ms=NOW_MS)
        snapshot = [
            conn.execute(f"SELECT * FROM {t}").fetchall() for t in ("col", "notes", "fields", "templates", "notetypes")
        ]
        assert set(add_also_field(conn, now_ms=NOW_MS + 5000).values()) == {"exists"}
        after = [
            conn.execute(f"SELECT * FROM {t}").fetchall() for t in ("col", "notes", "fields", "templates", "notetypes")
        ]
        assert [[tuple(r) for r in t] for t in after] == [[tuple(r) for r in t] for t in snapshot]

    def test_a_cebuano_notetype_from_before_the_short_form_gets_the_field_appended(self):
        conn = sqlite3.connect(":memory:")
        conn.executescript(_SCHEMA)
        conn.execute("INSERT INTO col VALUES (1, 0, 100, 1000, 18, 0, 5, 0, '{}', '{}', '{}', '{}', '{}')")
        create_vocab_notetype(conn, CEB_BEFORE, CEB_MID, 50)
        assert add_also_field(conn, now_ms=NOW_MS) == {
            CEBUANO_VOCAB.name: "appended",
            NORWEGIAN_VOCAB.name: "absent",
            FREQ_NAME: "absent",
        }
        move_also_line(conn, now_ms=NOW_MS)
        fresh = _fresh(CEBUANO_VOCAB)
        assert (_names(conn, CEB_MID), _templates(conn, CEB_MID)) == (_names(fresh, 1), _templates(fresh, 1))

    def test_nothing_there_changes_nothing(self):
        conn = sqlite3.connect(":memory:")
        conn.executescript(_SCHEMA)
        conn.execute("INSERT INTO col VALUES (1, 0, 100, 1000, 18, 0, 5, 0, '{}', '{}', '{}', '{}', '{}')")
        assert set(add_also_field(conn, now_ms=NOW_MS).values()) == {"absent"}
        assert conn.execute("SELECT scm FROM col").fetchone()[0] == 1000

    def test_defaults_now_ms_to_wall_clock(self):
        conn = _make_conn()
        add_also_field(conn)
        assert conn.execute("SELECT scm FROM col").fetchone()[0] > 1_700_000_000_000


class TestRefusals:
    """O2: a template the migration cannot read exactly raises, and NOTHING is written, in any notetype."""

    def _assert_untouched(self, conn: sqlite3.Connection) -> None:
        assert conn.execute("SELECT scm FROM col").fetchone()[0] == 1000
        assert _names(conn, CEB_MID)[-1] == LEGACY_SHORT_FORM_FIELD
        assert "Also" not in _names(conn, NO_MID) + _names(conn, FREQ_MID)
        assert {r[0] for r in conn.execute("SELECT DISTINCT usn FROM notes")} == {7}

    @pytest.mark.parametrize(
        ("q", "a"),
        [
            ("{{Norwegian word}}", FREQ_A0),  # no anchor
            (FREQ_Q0 + FREQ_Q0, FREQ_A0),  # two anchors
        ],
    )
    def test_the_frequency_deck_without_exactly_one_anchor_on_a_side(self, q, a):
        conn = _make_conn()
        conn.execute("UPDATE templates SET config=? WHERE ntid=? AND ord=0", (build_template_config(q, a), FREQ_MID))
        with pytest.raises(ValueError, match="exactly once"):
            add_also_field(conn, now_ms=NOW_MS)
        self._assert_untouched(conn)

    def test_a_tt_notetype_whose_word_is_not_written_as_tt_writes_it(self):
        conn = _make_conn()
        conn.execute(
            "UPDATE templates SET config=? WHERE ntid=? AND ord=0",
            (build_template_config("<b>{{Norwegian}}</b>", "{{FrontSide}}"), NO_MID),
        )
        with pytest.raises(ValueError, match="exactly once"):
            add_also_field(conn, now_ms=NOW_MS)
        self._assert_untouched(conn)

    def test_a_notetype_that_never_writes_the_word(self):
        conn = _make_conn()
        for ord_ in (0, 1):
            conn.execute(
                "UPDATE templates SET config=? WHERE ntid=? AND ord=?",
                (build_template_config("{{Image}}", "{{English translation}}"), FREQ_MID, ord_),
            )
        with pytest.raises(ValueError, match="never writes"):
            add_also_field(conn, now_ms=NOW_MS)
        self._assert_untouched(conn)

    @pytest.mark.parametrize("stray", ["{{Short form}}", "{{^Short form}}none{{/Short form}}", "{{text:Short form}}"])
    def test_cebuano_naming_short_form_outside_its_block(self, stray):
        conn = _make_conn()
        conn.execute(
            "UPDATE templates SET config=? WHERE ntid=? AND ord=0",
            (build_template_config("{{Cebuano}}" + LEGACY_SHORT_FORM_BLOCK + stray, "{{FrontSide}}"), CEB_MID),
        )
        with pytest.raises(ValueError, match="Short form"):
            add_also_field(conn, now_ms=NOW_MS)
        self._assert_untouched(conn)

    def test_cebuano_writing_the_short_form_block_twice_on_a_side(self):
        conn = _make_conn()
        twice = "{{Cebuano}}" + LEGACY_SHORT_FORM_BLOCK + LEGACY_SHORT_FORM_BLOCK
        conn.execute(
            "UPDATE templates SET config=? WHERE ntid=? AND ord=0",
            (build_template_config(twice, "{{FrontSide}}"), CEB_MID),
        )
        with pytest.raises(ValueError, match="more than once"):
            add_also_field(conn, now_ms=NOW_MS)
        self._assert_untouched(conn)

    def test_cebuano_whose_templates_never_write_the_short_form_block(self):
        conn = _make_conn()
        for ord_ in (0, 1):
            conn.execute(
                "UPDATE templates SET config=? WHERE ntid=? AND ord=?",
                (build_template_config("{{Cebuano}}", "{{FrontSide}}"), CEB_MID, ord_),
            )
        with pytest.raises(ValueError, match="nothing to rename"):
            add_also_field(conn, now_ms=NOW_MS)
        self._assert_untouched(conn)

    def test_cebuano_without_the_short_form_css_rule(self):
        conn = _make_conn()
        conn.execute("UPDATE notetypes SET config=? WHERE id=?", (build_notetype_config(".card {}\n"), CEB_MID))
        with pytest.raises(ValueError, match="CSS"):
            add_also_field(conn, now_ms=NOW_MS)
        self._assert_untouched(conn)

    def test_a_tt_notetype_with_a_roster_it_does_not_know(self):
        conn = _make_conn()
        conn.execute("UPDATE fields SET name='Gloss' WHERE ntid=? AND ord=1", (NO_MID,))
        with pytest.raises(ValueError, match="roster"):
            add_also_field(conn, now_ms=NOW_MS)
        self._assert_untouched(conn)

    def test_a_notetype_with_both_names(self):
        conn = _make_conn()
        conn.execute("INSERT INTO fields VALUES (?, 99, 'Also', x'')", (CEB_MID,))
        with pytest.raises(ValueError, match="both"):
            add_also_field(conn, now_ms=NOW_MS)

    def test_a_template_with_no_text(self):
        conn = _make_conn()
        conn.execute("UPDATE templates SET config = X'' WHERE ntid=? AND ord=1", (FREQ_MID,))
        with pytest.raises(ValueError, match="template text"):
            add_also_field(conn, now_ms=NOW_MS)
        self._assert_untouched(conn)


def _collection_file(tmp_path: Path) -> Path:
    db_path = tmp_path / "collection.anki2"
    conn = sqlite3.connect(str(db_path))
    conn.executescript(_SCHEMA)
    _populate(conn)
    conn.close()
    return db_path


def _also_count(db_path: Path) -> int:
    conn = sqlite3.connect(str(db_path))
    try:
        return conn.execute("SELECT COUNT(*) FROM fields WHERE name='Also'").fetchone()[0]
    finally:
        conn.close()


class TestRun:
    def test_migrates_the_collection_file_and_names_the_next_steps(self, tmp_path, capsys):
        db_path = _collection_file(tmp_path)
        result = run(anki_collection_path=db_path, anki_backup_dir=tmp_path / "bak")
        assert result[FREQ_NAME] == "appended"
        assert _also_count(db_path) == 3
        out = capsys.readouterr().out
        assert "Upload to AnkiWeb" in out and "normalize_usns" in out and "--bootstrap" in out

    def test_second_run_says_so(self, tmp_path, capsys):
        db_path = _collection_file(tmp_path)
        run(anki_collection_path=db_path, anki_backup_dir=tmp_path / "1")
        assert set(run(anki_collection_path=db_path, anki_backup_dir=tmp_path / "2").values()) == {"exists"}
        assert "[SKIP]" in capsys.readouterr().out

    def test_uses_the_settings_paths_by_default(self, tmp_path, monkeypatch):
        from app.config import settings

        db_path = _collection_file(tmp_path)
        monkeypatch.setattr(settings, "anki_collection_path", db_path)
        monkeypatch.setattr(settings, "anki_backup_dir", tmp_path / "bak")
        assert run()[CEBUANO_VOCAB.name] == "renamed"

    def test_dry_run_reports_the_plan_and_changes_nothing(self, tmp_path, capsys):
        db_path = _collection_file(tmp_path)
        result = run(anki_collection_path=db_path, anki_backup_dir=tmp_path / "b", dry_run=True)
        assert result == {CEBUANO_VOCAB.name: "renamed", NORWEGIAN_VOCAB.name: "appended", FREQ_NAME: "appended"}
        out = capsys.readouterr().out
        assert "[DRY RUN]" in out and FREQ_NAME in out
        assert _also_count(db_path) == 0
