"""The time-word drill's chain: 18 steps cued by a Cebuano time word, a root or a negator (tunatale-frl5.3).

A pattern's second lesson and later ones ask in Cebuano: ``+ gahapon`` has the
learner choose the form the time takes. Every sentence is one of the frames the
affix drill card already uses, checked against Wolff's dictionary and Bunye &
Yap. Oracle rows C1-C4 of
``.beads-tasks/briefs/design-exercise-library-2026-12-22.md`` § S3.

How a sentence is read here is spelled out from the frames, on purpose apart
from the code that builds them.
"""

from __future__ import annotations

import re
from collections import Counter
from itertools import pairwise, product

import pytest

from app.exercises.asks import asks
from app.languages import get_a1_morphology
from app.plugins.languages.ceb import affix_patterns
from app.plugins.languages.ceb.affix_patterns import PATTERNS, chain_roots, pattern_forms, time_word_chain

_BY_KEY = {p.key: p for p in PATTERNS}
_SENTENCE = re.compile(r"(?:(Wala|Dili) ko (\w+)|(\w+) ko) (.+)\.")
# (negator, form 0 unreal / 1 real, time word), as the checked frames allow.
_FRAMES = {
    "mo-mi": {
        ("", 0, "ugma"), ("", 1, "gahapon"), ("", 0, "kada adlaw"), ("", 0, "unya"), ("", 1, "ganiha"),
        ("Wala", 0, "ganiha"),
    },
    "maka-naka": {
        ("", 0, "ugma"), ("", 1, "gahapon"), ("", 1, "ganiha"), ("", 0, "unya"),
        ("Dili", 0, "unya"), ("Wala", 0, "gahapon"),
    },
}  # fmt: skip
_TITLES = [f"Lesson {n}" for n in range(25)]
# Every way a story can use the chain's roots, two at a time, and none of them.
_CASES = [
    (key, used, title)
    for key in _FRAMES
    for used, title in product([(), *pairwise(chain_roots(_BY_KEY[key])), ("adto", "inom")], _TITLES)
]


def _read(key: str, sentence: str) -> tuple[str, str, int, str]:
    """``(root, negator, cell, time word)`` of *sentence*."""
    negator, negated, plain, time = _SENTENCE.fullmatch(sentence).groups()
    word = (negated or plain).casefold()
    [(root, cell)] = [
        (root, forms.index(word))
        for root in chain_roots(_BY_KEY[key])
        if word in (forms := pattern_forms(root, _BY_KEY[key]))
    ]
    return root, negator or "", cell, time


def _chains():
    for key, used, title in _CASES:
        chain = time_word_chain(_BY_KEY[key], used, title)
        yield key, used, title, chain, [_read(key, s) for s in (chain.model, *(step.answer for step in chain.steps))]


def test_c1_eighteen_steps_each_a_checked_frame_and_no_sentence_twice():
    for key, used, title, chain, said in _chains():
        assert len(chain.steps) == 18, (key, used, title)
        assert {(negator, cell, time) for _, negator, cell, time in said} <= _FRAMES[key]
        assert len(set(said)) == 19, (key, used, title)


def test_c1_the_learner_is_asked_for_a_form_ten_times_and_for_each_form_four():
    """Counted over the steps the learner says, not the two that are shown."""
    for key, used, title, _, said in _chains():
        asked = Counter(
            after[2] for before, after in list(pairwise(said))[2:] if (before[0], before[2]) != (after[0], after[2])
        )
        assert asked.total() >= 10, (key, used, title)
        assert min(asked[0], asked[1]) >= 4, (key, used, title)


def test_c1_wolffs_own_measure_of_an_ask_agrees():
    """``exercises.asks``, which says whether a course's drill counts as a drill day (tunatale-frl5.2)."""
    for key, _, _, chain, _ in _chains():
        cells = {
            word: feature
            for root in chain_roots(_BY_KEY[key])
            for word, feature in zip(pattern_forms(root, _BY_KEY[key]), _BY_KEY[key].features, strict=True)
        }

        def forms(text: str, cells=cells) -> dict[str, str]:
            return {word: cells[word] for word in re.findall(r"\w+", text.casefold()) if word in cells}

        steps = [{"cue": step.cue, "answer": step.answer} for step in chain.steps]
        asked = asks({"kind": "substitution", "model": chain.model, "steps": steps}, forms)
        assert asked.total() >= 10
        assert min(asked[feature] for feature in _BY_KEY[key].features) >= 4


def test_most_asks_are_a_time_word_or_a_negator_changing_the_form():
    """A root swap names the verb and keeps the form's affix: practice, but not the choice the drill is for."""
    for key, used, title, _, said in _chains():
        chosen = [1 for before, after in list(pairwise(said))[2:] if before[2] != after[2]]
        assert len(chosen) >= 6, (key, used, title)


def test_c2_each_step_changes_one_thing_and_its_cue_names_it():
    for key, used, title, chain, said in _chains():
        for step, (before, after) in zip(chain.steps, pairwise(said), strict=True):
            changed = [i for i in (0, 1, 3) if before[i] != after[i]]  # root, negator, time word
            if changed == [1, 3]:
                # The card chain's own exception: "+ gahapon" takes dili to wala.
                assert (before[1], after[1], step.cue) == ("Dili", "Wala", "gahapon")
                continue
            assert len(changed) == 1, (key, used, title, step)
            assert step.cue == after[changed[0]].casefold()


def test_the_two_shown_steps_say_both_forms_then_another_root():
    for _, _, _, _, said in _chains():
        assert [cell for _, _, cell, _ in said[:3]] == [0, 1, 1]
        assert said[0][0] == said[1][0] != said[2][0]


def test_every_step_carries_its_english_and_its_cues():
    for _, _, _, chain, _ in _chains():
        assert chain.english.endswith("tomorrow.")
        assert all(step.english and step.cue_english for step in chain.steps)


def test_the_steps_word_for_word_for_one_sentence_of_each_frame():
    said = {step.answer: (step.cue_english, step.english) for *_, chain, _ in _chains() for step in chain.steps}
    assert said["Milakaw ko gahapon."][1] == "I walked yesterday."
    assert said["Wala ko molakaw ganiha."][1] == "I didn't walk earlier today."
    assert said["Dili ko makagawas unya."][1] == "I can't get out later."


def test_the_storys_roots_come_first_and_the_chains_own_fill_it_up():
    chain = time_word_chain(_BY_KEY["mo-mi"], ("adto", "inom", "anhi"), "A Wake")
    assert chain.roots == ("inom", "anhi", "lakaw", "balik")  # adto stands in no frame
    assert chain.model == "Moinom ko ugma."


def test_c3_one_title_always_gives_one_drill_and_another_title_another():
    for key in _FRAMES:
        first, again, other = (time_word_chain(_BY_KEY[key], ("inom",), t) for t in ("A Wake", "A Wake", "Supper"))
        assert first == again
        assert first != other


def test_c4_a_pattern_with_no_checked_frames_has_no_time_word_drill(monkeypatch):
    """Every pattern has frames since tunatale-frl5.7; the next one added will not, at first."""
    monkeypatch.delitem(affix_patterns._TIME_FRAMES, "mag-nag")
    assert time_word_chain(_BY_KEY["mag-nag"], ("ampo",), "A Wake") is None


def test_the_hook_is_registered_for_cebuano():
    assert get_a1_morphology("ceb").time_word_chain is time_word_chain


@pytest.mark.parametrize("frame", ["{real} si Ana gahapon.", "{real} ko ang pan gahapon."])
def test_a_frame_it_cannot_take_apart_is_refused_not_left_out(frame, monkeypatch):
    """An object reads as part of the time word ("ang pan gahapon"): it has no gloss, so no silent wrong cue."""
    frames = (*affix_patterns._CHAINS["mo-mi"], (frame, "I {real_english} it yesterday.", "gahapon"))
    monkeypatch.setitem(affix_patterns._CHAINS, "mo-mi", frames)
    with pytest.raises(ValueError, match="mo-mi: no time-word drill .*gahapon"):
        time_word_chain(_BY_KEY["mo-mi"], ("inom",), "A Wake")
