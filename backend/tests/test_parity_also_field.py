"""The Also field as Anki itself reads it (tunatale-fau0.1).

``add_also_field`` changes three notetypes with raw SQL: Cebuano's ``Short form``
renamed, both Norwegian notetypes given a trailing field. Whether Anki accepts
that, and where the line lands on each card, is Anki's call, so this asks Anki:

- Check Database passes over all three, and finds nothing to fix. A note left
  one field short would be "fixed" here, which is the reason the migration pads
  every appended note.
- The frequency deck's line renders under the word on its recognition front,
  its recognition back (which writes the word again instead of {{FrontSide}})
  and its production back; never on the production front, which is the picture.
- TT's own Norwegian notetype: under the word on the recognition front and the
  production back.
- Cebuano's ``short form: dilì`` renders exactly where it did, now from ``Also``.

What this does NOT cover: AnkiDroid and the full upload (the owner's phone, at
the live sequence); TT's reader and the Review card (test_also_field_reaches_the_card.py).
"""

from __future__ import annotations

import dataclasses
import sqlite3

import pytest

from app.cards.vocab_notetype import (
    CEBUANO_VOCAB,
    LEGACY_SHORT_FORM_BLOCK,
    LEGACY_SHORT_FORM_CSS,
    LEGACY_SHORT_FORM_FIELD,
    NORWEGIAN_VOCAB,
    SPELLING_BLOCK,
    build_notetype_config,
    create_vocab_notetype,
    mark_same_front,
)
from app.plugins.anki_sync.add_also_field import add_also_field
from app.srs.anki_mirror.protobuf_wire import find_len_field
from tests.anki_oracle.harness_fixtures import run_oracle
from tests.anki_oracle.synthetic_collection import SyntheticCollection
from tests.test_anki_add_also_field import FREQ_A0, FREQ_A1, FREQ_FIELDS, FREQ_NAME, FREQ_Q0, FREQ_Q1

CEB_MID, NO_MID, FREQ_MID = 1790000000101, 1790000000102, 1790000000103
NOW_MS = 1790000000000
LINE = '<div class="also">{}</div>'


def _templates_of(vocab) -> list[tuple[str, str, str]]:
    """The (name, qfmt, afmt) create_vocab_notetype writes for *vocab*."""
    conn = sqlite3.connect(":memory:")
    conn.executescript(
        "CREATE TABLE notetypes (id INTEGER, name TEXT, mtime_secs INTEGER, usn INTEGER, config BLOB);"
        "CREATE TABLE fields (ntid INTEGER, ord INTEGER, name TEXT, config BLOB);"
        "CREATE TABLE templates (ntid INTEGER, ord INTEGER, name TEXT, mtime_secs INTEGER, usn INTEGER, config BLOB);"
    )
    create_vocab_notetype(conn, vocab, 1, 1)
    return [
        (name, find_len_field(bytes(cfg), 1).decode(), find_len_field(bytes(cfg), 2).decode())
        for name, cfg in conn.execute("SELECT name, config FROM templates ORDER BY ord")
    ]


def _live_cebuano_templates() -> list[tuple[str, str, str]]:
    under = CEBUANO_VOCAB.word_div + SPELLING_BLOCK
    return [
        (name, q.replace(under, under + LEGACY_SHORT_FORM_BLOCK), a.replace(under, under + LEGACY_SHORT_FORM_BLOCK))
        for name, q, a in _templates_of(dataclasses.replace(CEBUANO_VOCAB, also=False))
    ]


@pytest.mark.oracle
def test_anki_accepts_the_three_notetypes_and_renders_the_line_under_the_word(
    synthetic_collection: SyntheticCollection,
) -> None:
    ceb_before = dataclasses.replace(CEBUANO_VOCAB, also=False)
    synthetic_collection.add_notetype(
        CEB_MID,
        CEBUANO_VOCAB.name,
        (*ceb_before.field_names, LEGACY_SHORT_FORM_FIELD),
        templates=_live_cebuano_templates(),
    )
    no_before = dataclasses.replace(NORWEGIAN_VOCAB, also=False)
    synthetic_collection.add_notetype(
        NO_MID, NORWEGIAN_VOCAB.name, no_before.field_names, templates=_templates_of(no_before)
    )
    synthetic_collection.add_notetype(
        FREQ_MID, FREQ_NAME, FREQ_FIELDS, templates=[("Card 1", FREQ_Q0, FREQ_A0), ("Card 2", FREQ_Q1, FREQ_A1)]
    )
    synthetic_collection.add_note(
        500, "g-ceb", ["dì", "not", "", "<img src=x.png>", *[""] * 8, "short form: dilì"], CEB_MID
    )
    synthetic_collection.add_note(600, "g-no", ["trøtt", "tired", "", "<img src=x.png>", "", "", ""], NO_MID)
    freq = ["3022", "sen", "adjective", "", "", "", "", "", "", "late", *[""] * 7, "<img src=x.png>"]
    synthetic_collection.add_note(700, "g-freq", freq, FREQ_MID)
    for nid in (500, 600, 700):
        synthetic_collection.add_card(nid, nid, ord=0)
        synthetic_collection.add_card(nid + 1, nid, ord=1)
    synthetic_collection.save()

    with sqlite3.connect(synthetic_collection.path) as conn:
        # The live Cebuano notetype carries the Short form rule the migration rewrites.
        conn.execute(
            "UPDATE notetypes SET config = ? WHERE id = ?", (build_notetype_config(LEGACY_SHORT_FORM_CSS), CEB_MID)
        )
        assert set(add_also_field(conn, now_ms=NOW_MS).values()) == {"renamed", "appended"}
        # What fau0.3 will write into the new field, for the line to have something to show.
        for nid, line in ((600, "also: trett"), (700, "also: sein")):
            flds = conn.execute("SELECT flds FROM notes WHERE id = ?", (nid,)).fetchone()[0].split("\x1f")
            assert flds[-1] == ""  # the migration appended the empty field
            flds[-1] = line
            conn.execute("UPDATE notes SET flds = ? WHERE id = ?", ("\x1f".join(flds), nid))

    raw = run_oracle(synthetic_collection.path, [{"op": "check_database"}, {"op": "render_cards"}]).raw()
    check = raw["check_database_0"]
    assert check["ok"], check["report"]
    cards = raw["render_cards_1"]

    def shown(sfld: str, ord_: int, side: str, line: str) -> int:
        return cards[f"{sfld}/{ord_}"][side].count(LINE.format(line))

    # The frequency deck: under the word wherever the word is written; never on the picture front.
    assert [shown("3022", 0, "question", "also: sein"), shown("3022", 0, "answer", "also: sein")] == [1, 1]
    assert [shown("3022", 1, "question", "also: sein"), shown("3022", 1, "answer", "also: sein")] == [0, 1]
    assert cards["3022/0"]["question"].index("sen") < cards["3022/0"]["question"].index("also: sein")
    # TT's Norwegian notetype: the recognition back and production back carry it once each
    # (the recognition back through {{FrontSide}}).
    assert [shown("trøtt", 0, "question", "also: trett"), shown("trøtt", 1, "question", "also: trett")] == [1, 0]
    assert shown("trøtt", 1, "answer", "also: trett") == 1
    # Cebuano: the same line as before the rename, from the renamed field.
    assert [shown("dì", 0, "question", "short form: dilì"), shown("dì", 1, "question", "short form: dilì")] == [1, 0]
    assert shown("dì", 1, "answer", "short form: dilì") == 1


def test_anki_draws_the_moved_line_on_the_backs_and_a_marked_one_on_the_front(
    synthetic_collection: SyntheticCollection,
) -> None:
    """tunatale-dqsl, in real Anki: what each side holds, and in which block (the CSS sizes them)."""
    marked = mark_same_front("short for kitá")
    synthetic_collection.add_notetype(
        CEB_MID, CEBUANO_VOCAB.name, CEBUANO_VOCAB.field_names, templates=_templates_of(CEBUANO_VOCAB)
    )
    for nid, word, line in ((500, "dì", "short form: dilì"), (600, "ta", marked)):
        synthetic_collection.add_note(nid, f"g-{nid}", [word, "x", "", "<img src=x.png>", *[""] * 8, line], CEB_MID)
        synthetic_collection.add_card(nid, nid, ord=0)
        synthetic_collection.add_card(nid + 1, nid, ord=1)
    synthetic_collection.save()
    raw = run_oracle(synthetic_collection.path, [{"op": "check_database"}, {"op": "render_cards"}]).raw()
    assert raw["check_database_0"]["ok"], raw["check_database_0"]["report"]
    cards = raw["render_cards_1"]
    front, back, both = '<div class="also-front">', '<div class="also also-back">', '<div class="also">'
    for word, line in (("dì", "short form: dilì"), ("ta", marked)):
        assert front + line in cards[f"{word}/0"]["question"]
        assert back + line in cards[f"{word}/0"]["answer"]
        assert line not in cards[f"{word}/1"]["question"]
        assert both + line in cards[f"{word}/1"]["answer"]
