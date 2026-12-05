"""The check that rule 6b has nothing left to root in the committed table (tunatale-ysn9)."""

from __future__ import annotations

import pytest

from app.plugins.languages.ceb.affixes import lexicon
from scripts.build_cebuano_lemma_table import CLOSED_CLASS, CORPUS_WORDS, OUTPUT
from scripts.check_cebuano_lemma_roots import check, input_files, unrooted

MISSING = {("nakadawat", "VERB", "dawat", 1)}


@pytest.fixture
def inputs(tmp_path):
    path = tmp_path / "input.tsv"
    path.write_text("a", encoding="utf-8")
    return path


def test_a_row_the_table_lacks_is_found():
    senses = [{"pos": "v", "n": None, "cls": "A; a", "gloss": "receive", "phrase": None, "ex": None}]
    form = {"label": "dáwat", "wolff": "dáwat", "hb": "dáwat", "short": [], "xref": None, "senses": senses}
    lex = lexicon([{"id": "dáwat", "heads": ["dáwat"], "forms": [form]}])
    rows = {("dawat", "VERB", "dawat", 1)}
    assert unrooted(rows, ["nakadawat"], lex, ()) == MISSING
    assert unrooted(rows | MISSING, ["nakadawat"], lex, ()) == set()


def test_the_check_reads_the_corpus_counts_as_the_build_does():
    """The substring path's name gate needs the corpus's capitalised uses (tunatale-y7kf):
    without them the check found kawasaki-like names the build had rightly left alone."""
    senses = [{"pos": "v", "n": None, "cls": "A; a", "gloss": "join", "phrase": None, "ex": None}]
    form = {"label": "apil", "wolff": "apil", "hb": "apil", "short": [], "xref": None, "senses": senses}
    lex = lexicon([{"id": "apil", "heads": ["apil"], "forms": [form]}])
    assert unrooted(set(), ["moapil"], lex, (), counts={"moapil": 6}, capitalised={"moapil": 6}) == set()
    assert unrooted(set(), ["moapil"], lex, (), counts={"moapil": 6}, capitalised={}) == {("moapil", "VERB", "apil", 1)}


def test_a_missing_row_fails_by_name_and_writes_no_stamp(inputs, tmp_path, capsys):
    stamp = tmp_path / "stamp"
    assert check(stamp, find=lambda: MISSING, files=lambda: [inputs]) == 1
    assert "nakadawat\tVERB\tdawat" in capsys.readouterr().out
    assert not stamp.exists()


def test_a_pass_is_remembered_until_an_input_changes(inputs, tmp_path):
    stamp = tmp_path / "stamp"
    runs = []

    def find():
        runs.append(1)
        return set()

    for expected in (1, 1):
        assert check(stamp, find=find, files=lambda: [inputs]) == 0
        assert len(runs) == expected
    inputs.write_text("b", encoding="utf-8")
    assert check(stamp, find=find, files=lambda: [inputs]) == 0
    assert len(runs) == 2


def test_without_a_stamp_it_always_runs(inputs):
    runs = []
    for _ in range(2):
        assert check(None, find=lambda: runs.append(1) or set(), files=lambda: [inputs]) == 0
    assert len(runs) == 2


def test_the_stamp_covers_every_input_of_the_verdict():
    names = {path.name for path in input_files()}
    assert {OUTPUT.name, CORPUS_WORDS.name, CLOSED_CLASS.name} <= names
    assert {"affixes.py", "wolff_cards.py", "build_cebuano_lemma_table.py", "wolff_lexicon.json.gz"} <= names
