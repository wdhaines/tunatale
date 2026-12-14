"""The added-word rule (tunatale-tegj.5 / tegj.15, port of the research ``validate.py``).

The rule is one comparison: fold both sides (accents off, o→u, e→i, c/qu→k,
hyphens and spaces dropped) and flag the take iff the MMS greedy transcript has
MORE LETTERS than the text. The research run measured it on held-out labels:
recall 22/24, false alarms 4% (whole lines 8%), and recall on whole lines
untested.

No model lives here. ``greedy_transcript`` takes the per-frame log-probabilities
the model would have produced, so the decode loop is testable on a hand-built
array with a hand-built vocabulary.
"""

from __future__ import annotations

import numpy as np
import pytest

from app.plugins.languages.ceb.added_words import (
    added_letters,
    adds_words,
    fold,
    greedy_transcript,
    letter_count,
)


def test_fold_takes_the_marks_off_and_writes_the_sound_the_same_way() -> None:
    assert fold("Ása ka padú-ong?") == "asa ka paduung"
    assert fold("Qué ceño") == "ki kinu"
    assert fold("  Oo,  sige!! ") == "uu sigi"


def test_letter_count_drops_what_is_not_a_letter() -> None:
    assert letter_count("bu-ók na") == 6


def _log_probs(ids: list[int], vocab_size: int) -> np.ndarray:
    """Per-frame log-probabilities whose argmax is ``ids`` and nothing else."""
    out = np.full((len(ids), vocab_size), -30.0)
    for frame, token in enumerate(ids):
        out[frame, token] = 0.0
    return out


def test_the_greedy_decode_collapses_repeats_and_drops_the_blank() -> None:
    vocab = {"<pad>": 0, "|": 1, "a": 2, "b": 3, "o": 4}
    ids = [3, 3, 0, 2, 1, 1, 3, 0, 3, 4]

    heard = greedy_transcript(_log_probs(ids, len(vocab)), vocab, 0)

    # 3,3 collapse to one b; the blank splits the next two b's; "|" is a space; o folds to u.
    assert heard == "ba bbu"


def test_one_extra_letter_is_an_added_word() -> None:
    assert adds_words("asa ka paduungna", "Asa ka paduong?") is True


def test_the_same_letters_are_not_an_added_word() -> None:
    assert adds_words("asa ka paduung", "Asa ka paduong?") is False


def test_fewer_letters_are_not_this_check_s_fault() -> None:
    assert adds_words("asa ka", "Asa ka paduong?") is False


def test_added_letters_is_the_letter_difference() -> None:
    assert added_letters("asa ka paduungna", "Asa ka paduong?") == 2
    assert added_letters("asa ka paduung", "Asa ka paduong?") == 0


@pytest.mark.parametrize("text", ["Asa ka paduong?", "Nia si Huwan dinhi.", "Pila bay plete?", "bu-ók"])
def test_dropping_any_word_from_the_text_flags_a_take_that_says_the_full_line(text: str) -> None:
    """The KA control, enumerated: the audio holds a word the text lacks, every time."""
    words = text.split()
    heard = fold(text)

    for j in range(len(words)):
        dropped = " ".join([*words[:j], *words[j + 1 :]])
        assert adds_words(heard, dropped) is True, dropped
