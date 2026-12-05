"""The Wolff lexicon builder (tunatale-h0q3.2): its filters, its coverage report,
and the record of the committed tables it was built from (tunatale-o0km).

The real build reads the dictionary from ~/Books; the committed lexicon is the
oracle exercised by ``test_ceb_wolff_cards.py::test_the_committed_lexicon``.
"""

from __future__ import annotations

import gzip
import json

from app.plugins.languages.ceb.handbook_spelling import COURSE_SPELLINGS
from app.plugins.languages.ceb.wolff_cards import LEXICON_PATH, WolffLexicon
from scripts.build_cebuano_wolff_lexicon import (
    INPUTS_PATH,
    deck_words,
    input_digests,
    inputs_path,
    is_entry,
    report,
    stale_inputs,
    stale_message,
    write_lexicon,
)
from scripts.wolff_handbook_oracle import FREQUENCY, WORD_FREQUENCY


def test_appendix_headings_are_not_entries():
    assert is_entry("tulu numeral three.") is True
    assert is_entry("BIRDS") is False


def test_the_deck_lists_are_the_625_words_and_the_reviewed_next_words():
    words = deck_words()
    assert ("kini", "this (near me)") in words
    assert len(words) > 600
    assert all(ceb and en for ceb, en in words)


def test_report_counts_matches_and_lists_misses():
    rec = {
        "id": "bir",
        "heads": ["bir"],
        "text": "bir n beer.",
        "forms": [
            {
                "label": "bir",
                "wolff": "bir",
                "hb": "bir",
                "short": [],
                "xref": None,
                "senses": [{"pos": "n", "n": None, "cls": None, "gloss": "beer", "phrase": None, "ex": None}],
            }
        ],
    }
    out = report(WolffLexicon([rec]), [("bir", "beer"), ("kompyuter", "computer")])
    assert out.splitlines()[0] == "deck words: 2; matched 1 (50.0%)"
    assert "not-in-dictionary: 1" in out
    assert "  kompyuter 'computer'" in out


# ── what the lexicon was built from (tunatale-o0km) ──────────────────────────
#
# The build reads three committed tables (measured with an audit hook on open(),
# 2026-12-05): the lemma-keyed and whole-word corpus counts, and the course
# spellings. The Handbook spelling (hb) picks e or i from those counts, so a
# lemma-table change that moves them can make the committed lexicon stale; #495
# did (10 entries, caught only at deploy). The lexicon cannot be rebuilt in CI
# (Wolff's dictionary lives in ~/Books), but what it read from these tables can
# be compared: wolff_lexicon.inputs.json records a digest of each.

_HEADER = ("#source=s", "#total_tokens=9", "#lemma_defaults_sha256=d1")
_FREQ = [("sa", 5), ("tinir", 3)]
_WORDS = [("sa", 5, 1), ("tinir", 3, 0)]
_COURSE = [("sígi", "sigé", "the course spells it so")]


def _inputs(folder, freq=_FREQ, words=_WORDS, course=_COURSE, header=_HEADER, comment="# hand-kept"):
    """The three tables written under *folder* with their committed names; their digests."""
    folder.mkdir(parents=True, exist_ok=True)
    paths = (folder / FREQUENCY.name, folder / WORD_FREQUENCY.name, folder / COURSE_SPELLINGS.name)
    for path, rows in zip(paths[:2], (freq, words), strict=True):
        with gzip.open(path, "wt", encoding="utf-8") as fh:
            fh.write("".join(h + "\n" for h in header))
            fh.write("".join("\t".join(map(str, r)) + "\n" for r in rows))
    paths[2].write_text(comment + "\n" + "".join("\t".join(r) + "\n" for r in course), encoding="utf-8")
    return input_digests(frequency=paths[0], words=paths[1], course=paths[2])


def test_the_build_reads_exactly_the_three_measured_tables():
    assert set(input_digests()) == {
        "cebuano_frequency.tsv.gz",
        "cebuano_surface_frequency.tsv.gz",
        "handbook_course_spellings.tsv",
    }


def test_a_moved_count_moves_only_its_tables_digest(tmp_path):
    before = _inputs(tmp_path / "a")
    after = _inputs(tmp_path / "b", freq=[("sa", 5), ("tinir", 4)])
    assert stale_inputs(before, after) == ["cebuano_frequency.tsv.gz"]


def test_a_word_a_table_gains_moves_its_digest(tmp_path):
    """A word the converter looks up and the table lacked counted 0; now it counts."""
    before = _inputs(tmp_path / "a")
    after = _inputs(tmp_path / "b", words=[*_WORDS, ("tener", 1, 0)])
    assert stale_inputs(before, after) == ["cebuano_surface_frequency.tsv.gz"]


def test_a_course_spelling_moves_its_digest(tmp_path):
    before = _inputs(tmp_path / "a")
    after = _inputs(tmp_path / "b", course=[("sígi", "sigí", "the course spells it so")])
    assert stale_inputs(before, after) == ["handbook_course_spellings.tsv"]


def test_what_the_build_does_not_read_moves_no_digest(tmp_path):
    """Header lines (5c49224c moved only #lemma_defaults_sha256), the surface table's
    third column, row order, the course table's note column and its comments."""
    before = _inputs(tmp_path / "a")
    after = _inputs(
        tmp_path / "b",
        header=("#source=t", "#total_tokens=10", "#lemma_defaults_sha256=d2"),
        freq=list(reversed(_FREQ)),
        words=[("tinir", 3, 2), ("sa", 5, 9)],
        course=[("sígi", "sigé", "another note")],
        comment="# another comment",
    )
    assert stale_inputs(before, after) == []


def test_stale_inputs_names_a_table_missing_from_either_side_in_order():
    current = {"b": "1", "a": "1", "c": "1"}
    assert stale_inputs({"c": "1"}, current) == ["a", "b"]
    assert stale_inputs({**current, "d": "1"}, current) == ["d"]
    assert stale_inputs({**current, "a": "2"}, current) == ["a"]


def test_the_stale_message_names_the_tables_and_the_rebuild():
    msg = stale_message(["cebuano_frequency.tsv.gz", "handbook_course_spellings.tsv"])
    assert "cebuano_frequency.tsv.gz" in msg
    assert "handbook_course_spellings.tsv" in msg
    assert "cd backend && uv run python scripts/build_cebuano_wolff_lexicon.py" in msg
    assert "~/Books" in msg
    assert "wolff_lexicon.inputs.json" in msg


def test_the_record_sits_beside_the_lexicon(tmp_path):
    assert LEXICON_PATH.with_name("wolff_lexicon.inputs.json") == INPUTS_PATH
    assert inputs_path(LEXICON_PATH) == INPUTS_PATH
    assert inputs_path(tmp_path / "x.json.gz") == tmp_path / "x.inputs.json"


_RECORD = {"id": "bir", "heads": ["bir"], "text": "bir n beer.", "forms": []}


def test_write_lexicon_writes_the_lexicon_and_its_record(tmp_path):
    out = tmp_path / "wolff_lexicon.json.gz"
    write_lexicon([_RECORD], b"dictionary bytes", out)
    with gzip.open(out, "rt", encoding="utf-8") as fh:
        written = json.load(fh)
    assert written["entries"] == [_RECORD]
    assert set(written["meta"]) == {"source", "source_sha256", "entries"}
    assert written["meta"]["entries"] == 1
    record = json.loads(inputs_path(out).read_text(encoding="utf-8"))
    assert set(record) == {"about", "inputs"}
    assert record["inputs"] == input_digests()


def test_a_rebuild_with_the_same_entries_leaves_the_lexicon_byte_identical(tmp_path):
    """So a rebuild that only refreshes the record changes the small JSON file, not 4 MB of gzip."""
    a, b = tmp_path / "a" / "wolff_lexicon.json.gz", tmp_path / "b" / "wolff_lexicon.json.gz"
    for out in (a, b):
        out.parent.mkdir()
        write_lexicon([_RECORD], b"dictionary bytes", out)
    assert a.read_bytes() == b.read_bytes()


def test_the_committed_lexicon_was_built_from_the_committed_tables():
    recorded = json.loads(INPUTS_PATH.read_text(encoding="utf-8"))["inputs"]
    moved = stale_inputs(recorded, input_digests())
    assert moved == [], stale_message(moved)
