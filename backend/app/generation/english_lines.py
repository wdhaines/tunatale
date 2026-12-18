"""Words of the learner's language in an English line (tunatale-h0q3.109).

The narrator says a drill's instruction, its note and its model's English in
English, in an English voice. Such a voice reads a Cebuano word as English: the
owner heard "ako" spelled out as A-K-O (2026-12-17). So an English line names a
word of the lesson's language only when the line is about that word, and marks
it, ``{may}``, to have it said in the key-phrase voice; an unmarked one is
refused at import, naming the word.

A word is the lesson's language's when it is at least :data:`L2_OVER_ENGLISH`
zipf (100 times) more frequent in that language's written text than in
English's: 'ako' (5.7 against 2.7) is Cebuano, 'to', 'pay' and 'jeep' are
English. Measured on the Cebuano surface counts and wordfreq's English,
2026-12-17: each of the 14 old live hints has a word 2.4 or more over (ba at
1.8 and mi at 1.2 are not, and their hints are caught by ka and lang), and no
word of the new lines is, the nearest 'ng' at 1.7 ("an ng sound").
A word both languages use often (Cebuano 'may') is refused by the language's
own list (``english_line_refused``). Names are not words of either language:
a capitalized word after the first of the line, and any word the lesson
itself writes as a name, are passed over.
"""

from __future__ import annotations

import re

from app.languages import english_line_refused, surface_zipf_for
from app.models.lesson import MARKED_WORD

#: How much more frequent (zipf, log10) a word is in the lesson's language than in English to count as its.
L2_OVER_ENGLISH = 2.0

_WORD = re.compile(r"[^\W\d_]+(?:['’][^\W\d_]+)*")


def l2_words_in_english(text: str, code: str, *, names: frozenset[str]) -> list[str]:
    """The words of *code* that English line *text* says unmarked, casefolded, in order, each once.

    *names*: the words the lesson writes as names ('Perla'), passed over where a
    line starts with one. A language with neither a surface frequency nor a list
    of refused words checks nothing.
    """
    l2_zipf = surface_zipf_for(code)
    refused = english_line_refused(code)
    if l2_zipf is None and not refused:
        return []
    import wordfreq

    found: list[str] = []
    for k, match in enumerate(_WORD.finditer(MARKED_WORD.sub(" ", text))):
        word = match.group(0)
        if word in names or (k > 0 and word[0].isupper()):
            continue
        folded = word.casefold()
        if folded in found:
            continue
        if folded in refused or (
            l2_zipf is not None and l2_zipf(folded) - wordfreq.zipf_frequency(folded, "en") >= L2_OVER_ENGLISH
        ):
            found.append(folded)
    return found


def lesson_names(texts: list[str]) -> frozenset[str]:
    """The words *texts* (a lesson's own lines in its language) write as names: capitalized after a line's first word."""
    return frozenset(
        word
        for text in texts
        for k, match in enumerate(_WORD.finditer(text))
        if k > 0 and (word := match.group(0))[0].isupper()
    )
