"""A word a take can say as a DIFFERENT word: kiri said as kini (tunatale-tegj.17).

The owner, 2026-12-17: a contraction said in full is acceptable, a change of
meaning never is. Wolff's dictionary: *kiri* "this (near speaker but not near
hearer)", *kini* "this (near both)". So the pair is its own list and its own
check, apart from the contractions; import never reads it. Only the sign of a
margin is pinned here, built by construction (``test_ceb_contractions.py``).
"""

from __future__ import annotations

import numpy as np
import pytest

from app.languages import contraction_rivals, get_take_check_for_tts_locale
from app.plugins.languages.ceb.contractions import RIVALS, contraction_margin
from app.plugins.languages.ceb.word_rivals import WORD_RIVALS, said_as_another_word

_VOCAB = {"<pad>": 0, "|": 1} | {ch: i + 2 for i, ch in enumerate("abgiklmnorsuy")}


def _saying(text: str) -> np.ndarray:
    """Per-frame log-probabilities of a take that says *text*: one frame a letter, a blank after each."""
    ids = []
    for ch in text.replace(" ", "|") + "|":
        ids += [_VOCAB[ch], 0]
    out = np.full((len(ids), len(_VOCAB)), -30.0)
    out[np.arange(len(ids)), ids] = 0.0
    return out


def _heard(said: str, text: str):
    return said_as_another_word(_saying(said), _VOCAB, 0, text)


def test_the_words_are_listed_apart_from_the_contractions():
    assert WORD_RIVALS == {"kiri": ("kini",), "kiring": ("kining",)}
    assert not set(WORD_RIVALS) & set(RIVALS)
    assert not set(WORD_RIVALS) & set(contraction_rivals("ceb")), "import reads these as short forms"


@pytest.mark.parametrize(
    ("said", "text", "word", "rival"),
    [
        ("kini siyay akong amigo", "Kiri siyay akong amigo.", "kiri", "kini"),
        ("kini siya", "kiri siya", "kiri", "kini"),
        ("kini", "kiri", "kiri", "kini"),
        ("imo ba kining libro", "Imo ba kiring libro?", "kiring", "kining"),
    ],
)
def test_a_take_that_says_the_other_word_scores_below_zero_and_names_both(said, text, word, rival):
    margin, heard_word, heard_rival = _heard(said, text)

    assert margin < 0
    assert (heard_word, heard_rival) == (word, rival)


@pytest.mark.parametrize("text", ["Kiri siyay akong amigo.", "kiri siya", "kiri", "Imo ba kiring libro?"])
def test_a_take_that_says_the_word_as_written_scores_above_zero(text):
    assert _heard(text.lower().strip(".?"), text)[0] > 0


def test_a_text_with_no_listed_word_is_not_asked():
    assert _heard("kini siya", "Kini siya.") is None


def test_a_letter_the_model_lacks_means_no_verdict():
    vocab = {ch: i for ch, i in _VOCAB.items() if ch != "r"}

    assert said_as_another_word(_saying("kini"), vocab, 0, "kiri") is None


def test_a_contraction_is_no_longer_asked_of_kiring():
    """It was listed as a contraction of kining, which it is not: they are two words."""
    assert contraction_margin(_saying("imo ba kining libro"), _VOCAB, 0, "Imo ba kiring libro?") is None


def test_cebuano_wires_the_check():
    said = get_take_check_for_tts_locale("ceb-PH").other_word_fn(_saying("kini siya"), _VOCAB, 0, "kiri siya")

    assert said[0] < 0
    assert said[1:] == ("kiri", "kini")
