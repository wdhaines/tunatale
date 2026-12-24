"""Time-word drills for mag-/nag-, ma-/na- and -on/gi- (tunatale-frl5.7).

Oracle rows G1-G4 of ``.beads-tasks/briefs/design-frl57-time-word-sentences-2026-12-23.md``.
The sentences are the design's own list (``fixtures/ceb_time_word_sentences.tsv``), each frame
sourced in Wolff or Bunye & Yap, and a sentence is read back from its words here, apart from
the code that builds it. mo-/mi- and maka-/naka- are ``test_ceb_time_word_chain.py``.
"""

from __future__ import annotations

import re
from collections import Counter
from functools import cache
from itertools import pairwise
from pathlib import Path

import pytest

from app.exercises.asks import asks
from app.plugins.languages.ceb import affix_patterns, focus_time_words
from app.plugins.languages.ceb.affix_patterns import (
    PATTERNS,
    TIME_WORD_ROOTS_PATH,
    load_time_word_roots,
    pattern_forms,
    pattern_roots,
    time_word_chain,
    time_word_root,
)
from app.plugins.languages.ceb.focus_sentences import focus_row

_BY_KEY = {p.key: p for p in PATTERNS}
_WORDS = ("mag-nag", "ma-na")
_NEW = (*_WORDS, "on-gi")
_TITLES = [f"Lesson {n}" for n in range(300)]
_SENTENCES: dict[str, dict[str, str]] = {}
for _row in (Path(__file__).parent / "fixtures" / "ceb_time_word_sentences.tsv").read_text("utf-8").splitlines():
    if not _row.startswith("#"):
        _key, _text, _english = _row.split("\t")
        _SENTENCES.setdefault(_key, {})[_text] = _english

_WORD_SENTENCE = re.compile(r"(?:(Wala) ko ([\w-]+)|([\w-]+) ko) (.+)\.")
_FOCUS_SENTENCE = re.compile(r"([\w-]+) ko (og|ang) (\w+) (\w+)\.")


def _roots(key: str) -> tuple[str, ...]:
    return tuple(load_time_word_roots(TIME_WORD_ROOTS_PATH)[key]) if key in _WORDS else ("inom", "kaon", "dala")


def _forms(key: str, root: str) -> tuple[str, ...]:
    return pattern_forms(root, _BY_KEY[key]) if key in _WORDS else focus_row(root).forms


def _read(key: str, sentence: str) -> dict[str, str]:
    """*sentence* taken apart: its root, which form it is, and everything a cue may change."""
    if key in _WORDS:
        negator, negated, plain, time = _WORD_SENTENCE.fullmatch(sentence).groups()
        verb, rest = negated or plain, {"negator": negator or "", "time": time}
    else:
        verb, marker, noun, time = _FOCUS_SENTENCE.fullmatch(sentence).groups()
        rest = {"marker": marker, "noun": noun, "time": time}
    [(root, cell)] = [
        (root, forms.index(verb.casefold())) for root in _roots(key) if verb.casefold() in (forms := _forms(key, root))
    ]
    return {"root": root, "cell": cell, **rest}


@cache
def _chains(key: str) -> list[tuple]:
    """300 titles, on no story root and on each of the pattern's own in turn: ``(title, used, chain, its sentences read)``.

    Built once for every test here, inside a third of the tries the walk may take: a title
    must never decide whether a lesson has a drill (``next`` raises when the tries run out).
    """
    roots, built = _roots(key), []
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(focus_time_words, "_TRIES", 3_333)
        patch.setattr(affix_patterns, "_TRIES", 3_333)
        for n, title in enumerate(_TITLES):
            used = () if n % 2 else (roots[n // 2 % len(roots)],)
            chain = time_word_chain(_BY_KEY[key], used, title)
            said = [_read(key, s) for s in (chain.model, *(step.answer for step in chain.steps))]
            built.append((title, used, chain, said))
    return built


@pytest.mark.parametrize("key", _NEW)
def test_g1_the_drills_say_the_checked_sentences_and_no_other(key):
    said = {}
    for _, _, chain, _ in _chains(key):
        said[chain.model] = chain.english
        said |= {step.answer: step.english for step in chain.steps}
    assert said == _SENTENCES[key]
    assert len(said) == {"mag-nag": 25, "ma-na": 24, "on-gi": 72}[key]


@pytest.mark.parametrize("key", _NEW)
def test_g2_eighteen_steps_no_sentence_twice_and_each_form_asked_for(key):
    own = (0, 1) if key in _WORDS else (2, 3)
    for title, used, chain, said in _chains(key):
        assert len({chain.model, *(step.answer for step in chain.steps)}) == 19, (title, used)
        steps = list(pairwise(said))[2:]
        asked = Counter(b["cell"] for a, b in steps if (a["root"], a["cell"]) != (b["root"], b["cell"]))
        assert asked.total() >= 10, (title, used)
        assert min(asked[cell] for cell in own) >= 4, (title, used)


def test_g2_a_focus_drill_changes_the_affix_eight_times_and_four_of_them_by_og_or_ang():
    for title, used, _, said in _chains("on-gi"):
        steps = list(pairwise(said))[2:]
        assert sum(a["cell"] != b["cell"] for a, b in steps) >= 8, (title, used)
        assert sum(a["marker"] != b["marker"] for a, b in steps) >= 4, (title, used)
        assert {s["root"] for s in said} == {"inom", "kaon", "dala"}, (title, used)


def test_the_two_shown_steps_of_a_focus_drill_show_both_kinds_of_cue():
    """Said for the learner: ang to og changes the verb, then the time does."""
    for title, used, _, said in _chains("on-gi"):
        assert [s["cell"] for s in said[:3]] == [2, 0, 1], (title, used)
        assert [s["marker"] for s in said[:3]] == ["ang", "og", "og"], (title, used)


def test_wolffs_own_measure_of_an_ask_agrees_for_the_focus_drill():
    """What makes a course's drill count as a drill day (tunatale-frl5.2) counts this one too."""
    cells = {_forms("on-gi", root)[i]: name for root in _roots("on-gi") for i, name in ((2, "on"), (3, "gi"))}

    def forms(text: str) -> dict[str, str]:
        return {word: cells[word] for word in re.findall(r"[\w-]+", text.casefold()) if word in cells}

    for _, _, chain, _ in _chains("on-gi")[:50]:
        steps = [{"cue": step.cue, "answer": step.answer} for step in chain.steps]
        asked = asks({"kind": "substitution", "model": chain.model, "steps": steps}, forms)
        assert min(asked["on"], asked["gi"]) >= 4


def test_g3_no_time_word_with_two_right_answers():
    """nag- and gi- go with kada adlaw as well, and wala takes -on/gi-'s verb to a form nobody taught."""
    said = {
        key: " ".join(s for _, _, c, _ in _chains(key) for s in (c.model, *(x.answer for x in c.steps))) for key in _NEW
    }
    assert "kada adlaw" not in said["mag-nag"] + said["on-gi"]
    assert "Wala" not in said["on-gi"]
    # Controls: the patterns they are right for do say them.
    assert "kada adlaw" in said["ma-na"]
    assert "Wala" in said["mag-nag"]


@pytest.mark.parametrize("key", _NEW)
def test_g4_each_step_changes_one_thing_and_its_cue_says_it(key):
    for title, used, chain, said in _chains(key):
        for step, (before, after) in zip(chain.steps, pairwise(said), strict=True):
            changed = [name for name in after if name != "cell" and before[name] != after[name]]
            assert len(changed) == 1, (title, used, step)
            [name] = changed
            want = f"{after['marker']} {after['noun']}" if name in ("marker", "noun") else after[name].casefold()
            assert step.cue == want, (title, used, step)


def test_a_cue_says_in_english_what_it_says_in_cebuano():
    glosses = {step.cue: step.cue_english for key in _NEW for _, _, chain, _ in _chains(key) for step in chain.steps}
    assert {cue: glosses[cue] for cue in ("ang kape", "og kape", "dala", "ganiha", "wala", "trabaho", "ligo")} == {
        "ang kape": "the coffee",
        "og kape": "coffee",
        "dala": "bring",
        "ganiha": "earlier today",
        "wala": "did not",
        "trabaho": "work",
        "ligo": "take a bath",
    }


@pytest.mark.parametrize("key", _NEW)
def test_it_opens_on_the_storys_root_and_one_title_is_one_drill(key):
    pattern, root = _BY_KEY[key], _roots(key)[-1]
    chain = time_word_chain(pattern, ("lakaw", root), "A Wake")
    assert chain.roots[0] == root == _read(key, chain.model)["root"]
    assert chain == time_word_chain(pattern, ("lakaw", root), "A Wake")
    assert chain != time_word_chain(pattern, ("lakaw", root), "Supper")


# --- the roots ---------------------------------------------------------------------


def test_every_root_is_one_native_news_uses_in_both_forms_and_the_english_drill_is_not_given_it():
    for key in _WORDS:
        for root in _roots(key):
            assert pattern_forms(root, _BY_KEY[key]) is not None, root
    assert not {"trabaho", "tuon"} & set(pattern_roots(_BY_KEY["mag-nag"]))
    assert not {"ligo", "suko", "pildi"} & set(pattern_roots(_BY_KEY["ma-na"]))


def test_the_tables_words_for_a_root():
    assert time_word_root("tuon", _BY_KEY["mag-nag"]) == (
        "study",
        (("magtuon", "will be studying"), ("nagtuon", "was studying")),
    )
    assert time_word_root("suko", _BY_KEY["ma-na"]) == (
        "get angry",
        (("masuko", "will get angry"), ("nasuko", "got angry")),
    )
    assert time_word_root("inom", _BY_KEY["on-gi"]) is None
    assert time_word_root("lakaw", _BY_KEY["mo-mi"]) is None


@pytest.mark.parametrize(
    "row", ["mag-nag\ttuon\tstudy\tstudying", "mag-nag\ttuon\tstudy\t\tstudied", "mo-mi\ta\tb\tc\td"]
)
def test_a_half_written_root_is_refused(row, tmp_path):
    path = tmp_path / "roots.tsv"
    path.write_text(f"# a comment\n{row}\n", encoding="utf-8")
    with pytest.raises(ValueError, match=r"roots\.tsv:2"):
        load_time_word_roots(path)
