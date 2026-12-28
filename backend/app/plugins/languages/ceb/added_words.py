"""The added-word rule: flag a take iff the MMS-1b-all Cebuano-adapter greedy transcript has MORE LETTERS
than the text, both folded (accents off, o→u, e→i, c/qu→k, hyphens and spaces dropped).

Held-out measurement (tunatale-tegj.15, 2026-12, labels read before any score): recall 22/24; false alarms 4%
(whole lines 8%); recall on whole lines untested. The rule was fixed in the bead before the run and was not
changed after seeing the results. Since tunatale-tegj.34 the 3.8 adapter spares a whole line one letter
(``gemini38_tts.LINE_SPARE_LETTERS``); single steps, pieces and lone words keep the rule as measured.

No model is loaded in this module. ``greedy_transcript`` takes the per-frame log-probabilities a CTC model
would have produced and performs the decode ``validate.py::transcribe`` performs, so the rule is testable
without one. ``fold``, ``letters`` and the decode loop are copied from
``~/TunaTaleLive/research/gemini38-addedwords-2026-12/validate.py``, themselves copied from round 5's
``explore_added_words.py`` where the rule was picked.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Mapping

import numpy as np

# The model's word break, written as "|" in its vocabulary and said as a space.
_WORD_BREAK = "|"


def fold(text: str) -> str:
    """*text* as the rule compares it: no marks, no hyphens, o→u, e→i, c/qu→k, one space between words."""
    s = unicodedata.normalize("NFD", text.lower())
    s = "".join(c for c in s if not unicodedata.combining(c))
    s = re.sub(r"[^a-zñ ]", "", s.replace("-", ""))
    return re.sub(r"\s+", " ", s.replace("qu", "k").replace("c", "k").replace("o", "u").replace("e", "i")).strip()


def letter_count(text: str) -> int:
    """How many letters *text* holds once folded: its length with the spaces taken out."""
    return len(fold(text).replace(" ", ""))


def greedy_transcript(log_probs: np.ndarray, vocab: Mapping[str, int], blank: int) -> str:
    """The greedy CTC decode of *log_probs*, folded: argmax per frame, repeats collapse, blanks drop.

    *vocab* maps the model's symbols to column ids; the word break becomes a space before folding.
    """
    inverse = {index: symbol for symbol, index in vocab.items()}
    ids = log_probs.argmax(-1)
    out: list[str] = []
    prev = None
    for i in ids:
        if i != prev and i != blank:
            out.append(inverse[int(i)])
        prev = i
    return fold("".join(out).replace(_WORD_BREAK, " "))


def added_letters(heard: str, text: str) -> int:
    """How many more letters the folded transcript *heard* holds than *text*: the rule's own difference."""
    return len(heard.replace(" ", "")) - letter_count(text)


def adds_words(heard: str, text: str) -> bool:
    """Did the take say a word the text does not have? True iff *heard* has more letters than *text*."""
    return added_letters(heard, text) > 0
