"""The contraction detector: the lines a Cebuano contraction could have been drawn as in full, and the margin
between the line as written and its best rival (tunatale-tegj.14 § 2b).

A Cebuano contraction — ``naa``, ``wa``, ``bay``, ``nia``, the gliding ``dihas``/``ngaris``/``nganhis`` — can
be redrawn as its full form: ``anaa``/``na``, ``wala``, ``ba ang``, ``ania``, ``diha sa``/``ngari sa``/
``nganhi sa``. A take that says the full form scores HIGHER against the rival line than against the line as
written, so the detector scores both with the take checker's CTC machinery and compares. A negative margin
means the take said the contraction in full and the line should be redrawn.

Measured on the owner's labels (15 LC lines over rounds 1, 2, 4 and 5, every model, both adapters):
KC1 115/116, recall 29/29, false alarms 1/100. Every text ends with the word break the adapters put at a
take's end (tegj.13's fix). A word type that is not in ``RIVALS`` is not gated: the list was fixed in the
testplan before any take was heard, and adding to it needs the same measurement.

Source: ``~/TunaTaleLive/research/gemini38-round5-2026-12/detector.py`` (``RIVALS``, ``strip``, ``replaced``).
"""

from __future__ import annotations

from collections.abc import Mapping

import numpy as np

from app.audio.take_check import ctc_log_likelihood
from app.plugins.languages.ceb.take_check import spell_for_model

# Testplan § 2b's rivals, fixed before any take was heard. Same order as the testplan.
# Import reads them too (contraction_rivals_fn, tunatale-14b9): a change here also changes which key phrases
# leave Key Phrases as a short form of an earlier one.
RIVALS: dict[str, tuple[str, ...]] = {
    "dihas": ("diha sa",),
    "ngaris": ("ngari sa",),
    "nganhis": ("nganhi sa",),
    "wa": ("wala",),
    "way": ("walay",),
    "bay": ("ba ang",),
    "nia": ("ania",),
    "naa": ("anaa", "na"),
    "nang": ("kanang",),
    "kiring": ("kining",),
}

# The model's word break, said at the end of every take.
_WORD_BREAK = "|"
# Marks a word may carry and still be the word: sentence punctuation only.
_WORD_PUNCTUATION = "?.,!"


def _strip(word: str) -> str:
    return word.strip(_WORD_PUNCTUATION)


def contraction_types(text: str) -> list[str]:
    """The gated word types in *text*, lower-cased, in text order, one entry per occurrence."""
    return [_strip(word).lower() for word in text.split() if _strip(word).lower() in RIVALS]


def rival_lines(text: str) -> list[str]:
    """*text* with one gated occurrence at a time replaced by one of its rivals, in ``RIVALS`` order.

    The rival takes the capitalisation of the token it replaces and the token's punctuation is kept.
    """
    words = text.split()
    lines: list[str] = []
    for j, word in enumerate(words):
        token = _strip(word)
        rivals = RIVALS.get(token.lower())
        if rivals is None:
            continue
        for rival in rivals:
            replacement = rival[0].upper() + rival[1:] if token[0].isupper() else rival
            lines.append(" ".join([*words[:j], word.replace(token, replacement, 1), *words[j + 1 :]]))
    return lines


def _likelihood(log_probs: np.ndarray, vocab: Mapping[str, int], blank: int, text: str) -> float | None:
    """``ctc_log_likelihood`` of *text* spelled for the model, or ``None`` if it cannot be spelled.

    ``None`` when the text has nothing to say or asks for a character the model's vocabulary lacks.
    """
    spelled = spell_for_model(text)
    if not spelled or any(ch not in vocab for ch in spelled + _WORD_BREAK):
        return None
    return ctc_log_likelihood(log_probs, [vocab[ch] for ch in spelled + _WORD_BREAK], blank)


def contraction_margin(log_probs: np.ndarray, vocab: Mapping[str, int], blank: int, text: str) -> float | None:
    """*text*'s log-likelihood minus its best rival's. Negative: the take said the full form.

    ``None`` when *text* holds no gated type, or when the line or any rival cannot be spelled for the model.
    """
    rivals = rival_lines(text)
    if not rivals:
        return None
    base = _likelihood(log_probs, vocab, blank, text)
    if base is None:
        return None
    best = float("-inf")
    for rival in rivals:
        value = _likelihood(log_probs, vocab, blank, rival)
        if value is None:
            return None
        best = max(best, value)
    return base - best
