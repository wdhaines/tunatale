"""Words a 3.8 take can say as a DIFFERENT word, and whether a take did (tunatale-tegj.17).

*Kiri* is "this (near speaker but not near hearer)" and *kini* "this (near both)" (Wolff's dictionary), so a
kiri said as kini changes the meaning. The owner, 2026-12-17: a contraction said in full is acceptable, a
change of meaning never is. That is why this list is not ``contractions.RIVALS``: a failure here is a check of
its own ("word", ``app.audio.take_check.BLOCKING_CHECKS``), and import, which reads the contractions as short
forms of one expression (tunatale-14b9), never reads this one.

The arithmetic is the contraction detector's: the text's log-likelihood minus that of the text with the other
word in its place, on the take check's own model (MMS-1b-all, Cebuano adapter). The consonant check cannot ask
this (it tests no r), nor can the added-letters one (the two words are the same length).

Measured 2026-12-17, read only (``.beads-tasks/briefs/design-tegj17-kiri-2026-12.md`` § 2):

====================================================================  ==  ============  ================
takes                                                                  n  below zero    range
====================================================================  ==  ============  ================
kiri/kiring texts the owner heard as kini/kining (3.8)                 6  6             -12.77 .. -6.65
a kiring line the owner heard right (3.8)                              1  0             +7.35
kiri/kiring lines studied on 2.5 and never flagged (a weak label)      7  0             +5.95 .. +8.81
control: kini/kining takes scored as if the text said kiri/kiring     68  68            -16.56 .. -1.71
====================================================================  ==  ============  ================

It is asked of every 3.8 take that holds a listed word: lines, build-up pieces and words said on their own. The
evidence for a lone word that is right is thin: two of the weak 2.5 labels ("kiri", +6.19 and +6.30). Add a word
only with the same measurement. Wolff also lists a short form *ri*, which no take has been heard for.

No respelling or style note fixes 3.8's kiri, and a re-draw can. Takes this check passed, of 6 (Charon and Kore,
three each, 2026-12-17; ``~/TunaTaleLive/research/gemini38-kiri-2026-12/scores.json``, scored, not heard):

=====================  ============  ========  =============  =========  ====
request                Kiri siyay …  Kiri bay  Imo ba kiring  kiri siya  kiri
=====================  ============  ========  =============  =========  ====
as sent today          2             4         1              3          6
Wolff's accent (kirí)  1             2         0              the same   the same
split (ki-ri)          2             2         0              3          3
a style note           1             2         1              5          6
=====================  ============  ========  =============  =========  ====

So the request stays as it is, and a give-up, logged as blocking, is worth another round of draws: 'kiri siya' in
the live day 32 gave up once (four of four said kini) and came right on the third take of the next round.

When more rounds fail on a line of several sentences, draw its sentences apart in the same voice and join them.
"Kini, aa, maayo. Kiring dia, maay pod. Aa, asgad ri." (Aoede, 2026-12-28, tunatale-h0q3.144) said kiring in 0 of
12 whole-line takes, and "Kiring dia, maay pod." on its own in 8 of 12: one line and one voice, scored, not heard.
The kini that opens the line may be what pulls it (not tested). Read what the model heard before keeping a take:
one that passed this check said diha for dia. Scripts: ``.beads-tasks/briefs/h0q3.144-tools/``.
"""

from __future__ import annotations

from collections.abc import Mapping

import numpy as np

from app.plugins.languages.ceb.contractions import best_rival

WORD_RIVALS: dict[str, tuple[str, ...]] = {
    "kiri": ("kini",),
    "kiring": ("kining",),
}


def said_as_another_word(
    log_probs: np.ndarray, vocab: Mapping[str, int], blank: int, text: str
) -> tuple[float, str, str] | None:
    """``(margin, the listed word, its closest rival)``; a negative margin means the take said the rival.

    ``None`` when *text* holds no listed word, or when it cannot be spelled for the model.
    """
    return best_rival(log_probs, vocab, blank, text, WORD_RIVALS)
