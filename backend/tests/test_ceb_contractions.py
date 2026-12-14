"""The contraction detector's rivals and margin (tunatale-tegj.5 / tegj.14 § 2b).

A Cebuano contraction (``naa``, ``wa``, ``bay`` …) can be redrawn as its full
form, and a take that says the full form scores higher against the rival line
than against the line as written. Measured on the owner's labels: KC1 115/116,
recall 29/29, false alarms 1/100. Every text ends with the word break the
adapters put at a take's end (tegj.13), and a word type not in ``RIVALS`` is not
gated at all — the detector only asks questions the testplan fixed before any
take was heard.

The margin is the written line's CTC log-likelihood minus the best rival's, so a
NEGATIVE margin means the take said the contraction in full and the line should
be redrawn. The score comes from ``app.audio.take_check.ctc_log_likelihood`` and
``app.plugins.languages.ceb.take_check.spell_for_model``; only the sign is
pinned here, computed by construction rather than compared to a float literal.
"""

from __future__ import annotations

import numpy as np

from app.plugins.languages.ceb.contractions import (
    RIVALS,
    contraction_margin,
    contraction_types,
    rival_lines,
)


def _log_probs(spelled: str, vocab: dict[str, int], blank: int, extra: int = 0) -> np.ndarray:
    """Per-frame log-probabilities whose argmax spells ``spelled``, then blanks.

    A doubled letter gets the blank between the two, which is how CTC says one
    letter twice. ``extra`` trailing frames are blank, so a text the written line
    cannot cover fits in the matrix but scores poorly.
    """
    ids: list[int] = []
    prev: int | None = None
    for ch in spelled:
        token = vocab[ch]
        if token == prev:
            ids.append(blank)
        ids.append(token)
        prev = token
    ids += [blank] * extra
    out = np.full((len(ids), len(vocab) + 1), -30.0)
    for frame, token in enumerate(ids):
        out[frame, token] = 0.0
    return out


def test_the_rivals_are_the_testplan_s_list_in_order() -> None:
    assert RIVALS["naa"] == ("anaa", "na")
    assert RIVALS["bay"] == ("ba ang",)
    assert RIVALS["way"] == ("walay",)


def test_types_are_reported_in_text_order_one_per_occurrence() -> None:
    assert contraction_types("Wa, wa pa ko kahibalo.") == ["wa", "wa"]
    assert contraction_types("Naa ba niy ilang baay?") == ["naa"]
    assert contraction_types("Asa ka paduong?") == []
    assert contraction_types("Nianhi") == []


def test_a_rival_line_replaces_one_occurrence_at_a_time() -> None:
    assert rival_lines("Naa ba?") == ["Anaa ba?", "Na ba?"]
    assert rival_lines("Pila bay plete?") == ["Pila ba ang plete?"]
    assert rival_lines("Wa, wa pa.") == ["Wala, wa pa.", "Wa, wala pa."]
    assert rival_lines("Asa ka?") == []


def test_a_take_that_says_the_full_form_has_a_negative_margin() -> None:
    """The frames spell the rival, so the written line must score lower."""
    vocab = {"|": 0, "a": 1, "b": 2, "n": 3}
    log_probs = _log_probs("anaa|ba|", vocab, blank=4)

    margin = contraction_margin(log_probs, vocab, blank=4, text="Naa ba?")

    assert margin is not None
    assert margin < 0


def test_a_take_that_says_the_written_line_has_a_positive_margin() -> None:
    """The frames spell the line as written; the rivals' extra letters have nowhere to live."""
    vocab = {"|": 0, "a": 1, "b": 2, "n": 3}
    log_probs = _log_probs("naa|ba|", vocab, blank=4, extra=5)

    margin = contraction_margin(log_probs, vocab, blank=4, text="Naa ba?")

    assert margin is not None
    assert margin > 0


def test_a_text_with_no_gated_type_has_no_margin() -> None:
    vocab = {"|": 0, "a": 1, "s": 2, "k": 3}

    assert contraction_margin(_log_probs("asa|ka|", vocab, blank=4), vocab, blank=4, text="Asa ka?") is None


def test_a_letter_the_vocabulary_lacks_means_no_margin() -> None:
    """The written line needs ``b``, which this model does not have: nothing to score."""
    vocab = {"|": 0, "a": 1, "n": 2}

    assert contraction_margin(np.zeros((7, 4)), vocab, blank=3, text="Naa ba?") is None


def test_a_rival_that_needs_a_letter_the_vocabulary_lacks_means_no_margin() -> None:
    """Here the written line is scoreable; only the rival's ``l`` is missing."""
    vocab = {"|": 0, "a": 1, "p": 2, "w": 3}

    assert contraction_margin(np.zeros((6, 5)), vocab, blank=4, text="Wa pa.") is None
