"""Round 2 § 1's marks converter: an IPA plan turned into marked spelling, mechanically, per word.

The rules, in the order they apply to one word:

- **Stress** is an acute on the vowel of the syllable after ``ˈ``, and only if
  the word has two or more syllables (``nilakáw``, ``kapitól``).
- **A final glottal stop** (``ʔ`` closing the last syllable) marks the last
  vowel: a circumflex when that syllable is stressed, else a grave (``dínhà``,
  ``ngità``). ``glottal=False`` drops this mark and keeps the stress acute; the
  design uses that, because the mark is not audible in the voice it plans for.
- **A glottal stop between two vowels** (``du.ʔuŋ``) is a hyphen between them
  (``du-ong``); word-initial, nothing.
- Every other letter is unchanged.

The nth IPA syllable's nucleus is the nth vowel letter (``a e i o u``) of the
spelling. That join is the whole bet: a word whose vowel-letter count differs
from its syllable count is returned as ``ConvertError``, never guessed.

Why the stress arrives as an acute. The model this plan is for (Gemini 3.8, the
round 1 canary) cannot read IPA, so the plan's ``ˈ`` never reaches it: the
marked spelling is what the text is drawn from, and the acute is the stress it
can see.

Source: ``~/TunaTaleLive/research/gemini38-round4-2026-12/marks.py`` (the
``EXAMPLES`` block lives on in ``tests/test_ceb_marks.py``).
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Mapping

VOWELS = "aeiouAEIOU"
ACUTE, GRAVE, CIRC = "́", "̀", "̂"


class ConvertError(ValueError):
    pass


def mark_word(word: str, ipa: str, glottal: bool = False) -> str:
    """One bare word (no punctuation) and its IPA, marked. *glottal* adds the final-glottal mark."""
    syls = ipa.split(".")
    stressed = next((i for i, s in enumerate(syls) if "ˈ" in s), None)
    syls = [s.replace("ˈ", "").replace("ˌ", "") for s in syls]
    vpos = [i for i, c in enumerate(word) if c in VOWELS]
    if len(vpos) != len(syls):
        raise ConvertError(f"{word!r} has {len(vpos)} vowel letters, {ipa!r} has {len(syls)} syllables")
    n = len(syls)
    marks: dict[int, str] = {}  # letter index -> combining marks
    hyphens: set[int] = set()  # insert '-' before this letter index
    final_glottal = syls[-1].endswith("ʔ") and glottal
    for i, s in enumerate(syls):
        if i > 0 and s.startswith("ʔ") and word[vpos[i] - 1] in VOWELS:
            hyphens.add(vpos[i])
    if stressed is not None and n >= 2 and not (final_glottal and stressed == n - 1):
        marks[vpos[stressed]] = ACUTE
    if final_glottal:
        marks[vpos[-1]] = marks.get(vpos[-1], "") + (CIRC if stressed == n - 1 else GRAVE)
    out = []
    for i, c in enumerate(word):
        if i in hyphens:
            out.append("-")
        out.append(c + marks.get(i, ""))
    return unicodedata.normalize("NFC", "".join(out))


def mark_text(text: str, phonemes: Mapping[str, str], glottal: bool = False) -> str:
    """A piece's text through the converter: each token's IPA taken BY POSITION, punctuation kept."""
    toks = text.split()
    vals = list(phonemes.values())
    if len(toks) != len(vals):
        raise ConvertError(f"{text!r}: {len(toks)} tokens, {len(vals)} readings")
    out = []
    for tok, ipa in zip(toks, vals, strict=True):
        m = re.fullmatch(r"([^\w]*)([\w-]+?)([^\w]*)", tok)
        if not m:
            raise ConvertError(f"token {tok!r}")
        pre, w, post = m.groups()
        out.append(pre + mark_word(w, ipa, glottal) + post)
    return " ".join(out)
