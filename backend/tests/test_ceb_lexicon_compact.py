"""The compact Wolff lexicon, built in a child process (tunatale-ote1 step 4).

Design: .beads-tasks/briefs/design-lexicon-off-heap-2026-12.md. The API kept ~300 MiB of small
dicts for a dictionary it reads a few hundred entries of; parsing the JSON in this process and
then shrinking it leaves the parse's memory behind, so a child builds it and pickles a compact
form down its stdout.
"""

from __future__ import annotations

import pickle
import subprocess
import sys
import threading
from functools import cache

import pytest

import app
from app.plugins.languages.ceb import wolff_cards
from app.plugins.languages.ceb.lexicon_compact import LazyEntries, shared, unpickled_from_child
from app.plugins.languages.ceb.wolff_cards import LEXICON_PATH, WolffLexicon, build_lexicon, emit, load_lexicon
from tests._helpers.ceb_lexicon_corpus import corpus, outputs

_BUILDS = pytest.mark.slow(reason="builds the whole Wolff lexicon in this process, the form the child builds")


@pytest.fixture(scope="module")
def plain() -> WolffLexicon:
    """The lexicon as the child builds it: every entry a parsed dict."""
    return build_lexicon(LEXICON_PATH)


# ── the entries ──────────────────────────────────────────────────────────────


def test_an_entry_is_parsed_on_its_first_read_and_is_the_same_object_after():
    entries = LazyEntries.of([{"id": "a", "heads": ["báta"]}, {"id": "b", "heads": ["ñ"]}])
    assert len(entries) == 2
    assert entries.parsed == 0
    first = entries[1]
    assert first == {"id": "b", "heads": ["ñ"]}
    assert entries[1] is first
    assert entries.parsed == 1
    assert [e["id"] for e in entries] == ["a", "b"]
    assert next(iter(reversed(entries))) is first
    with pytest.raises(IndexError):
        entries[2]


def test_a_negative_index_is_refused_rather_than_memoized_as_a_second_copy():
    with pytest.raises(IndexError):
        LazyEntries.of([{"id": "a"}])[-1]


def test_shared_gives_equal_values_one_object_and_keeps_every_type():
    def text(s: str) -> str:
        return "".join(list(s))  # a new object each call

    row = wolff_cards.Decoded(text("kabalo"), "kabaló", "balu", "ka-", "ka-", "")
    out = shared(
        {
            "a": [text("bata"), 1],
            "b": (text("bata"), 1),
            "c": frozenset([text("bata")]),
            "d": frozenset([text("bata")]),
            "row": row,
            "none": None,
        }
    )
    assert out["a"] is out["b"]
    assert out["a"] == ("bata", 1)
    assert out["c"] is out["d"]
    assert out["row"] == row and type(out["row"]) is wolff_cards.Decoded
    assert out["none"] is None


# ── the child and the parent give the same lexicon ───────────────────────────


@_BUILDS
def test_every_public_method_answers_alike_on_the_plain_and_the_child_built_lexicon(plain):
    compact = wolff_cards.lexicon_from_child()
    assert isinstance(compact.entries, LazyEntries)
    rows = corpus(plain, every=400, roots=2, ui_every=40)
    assert len(rows) > 100
    assert [outputs(compact, r) for r in rows] == [outputs(plain, r) for r in rows]


@_BUILDS
def test_the_child_built_lexicon_holds_every_entry_unchanged(plain):
    sample = range(0, len(plain.entries), 97)
    compact = WolffLexicon.from_compact(plain.to_compact())
    assert len(compact.entries) == len(plain.entries)
    assert [compact.entries[i] for i in sample] == [plain.entries[i] for i in sample]


@_BUILDS
def test_emit_writes_one_readable_lexicon_to_stdout(capsysbinary):
    emit(str(LEXICON_PATH))
    lex = WolffLexicon.from_compact(pickle.loads(capsysbinary.readouterr().out))
    assert lex.parts_line("nagluto", "cooked") == load_lexicon().parts_line("nagluto", "cooked") is not None


@_BUILDS
def test_looking_words_up_parses_few_entries(plain):
    """A full scan creeping back into a lookup would parse all 21,740."""
    lex = WolffLexicon.from_compact(plain.to_compact())
    for word, english, _ in corpus(plain, every=400, roots=2, ui_every=40):
        lex.parts_line(word, english)
        lex.chart_place(word, english)
    assert 0 < lex.entries.parsed <= len(lex.entries) * 0.05


_GC_PROBE = """
import gc
from app.plugins.languages.ceb.wolff_cards import lexicon_from_child
gc.collect(); before = len(gc.get_objects())
lexicon = lexicon_from_child()
gc.collect(); gc.collect()
print(len(gc.get_objects()) - before)
"""


def test_the_loaded_lexicon_gives_the_garbage_collector_little_to_walk():
    """Each full collection walks every tracked object, which pages them back in from swap on the
    box: 516k objects as plain dicts."""
    out = subprocess.run([sys.executable, "-c", _GC_PROBE], capture_output=True, text=True, check=True)
    assert int(out.stdout) <= 100_000


# ── the child: loud, and only one ────────────────────────────────────────────


def test_a_child_that_fails_raises_with_the_childs_own_error(tmp_path):
    bad = tmp_path / "wolff_lexicon.json.gz"
    bad.write_bytes(b"not a gzip file")
    with pytest.raises(RuntimeError, match="Not a gzipped file"):
        wolff_cards.lexicon_from_child(bad)


def test_the_child_imports_this_processes_code_not_the_current_folders(tmp_path, monkeypatch):
    """``python -c`` puts the current folder first on the import path, so a process started in
    another checkout's backend folder built from that checkout's tables (review of #615, F3)."""
    other = tmp_path / "app"
    other.mkdir()
    (other / "__init__.py").write_text("raise RuntimeError('another checkout')")
    monkeypatch.chdir(tmp_path)
    assert unpickled_from_child("import app, pickle, sys; pickle.dump(app.__file__, sys.stdout.buffer)") == app.__file__


def test_two_threads_asking_at_once_start_one_child(monkeypatch, tmp_path):
    # no payload, whatever this machine has built: the child is what is counted
    monkeypatch.setattr(wolff_cards, "_committed", cache(lambda: wolff_cards.committed_lexicon(tmp_path / "absent")))
    real, started = subprocess.Popen, []

    def counting(*args, **kwargs):
        started.append(args)
        return real(*args, **kwargs)

    monkeypatch.setattr(subprocess, "Popen", counting)
    kept = load_lexicon()
    wolff_cards._committed.cache_clear()
    started.clear()
    got: list[WolffLexicon] = []
    threads = [threading.Thread(target=lambda: got.append(load_lexicon())) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(started) == 1
    assert got[0] is got[1] is not kept
