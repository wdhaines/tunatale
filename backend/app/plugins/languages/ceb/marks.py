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


# ── The spelling a gemini-3.8 request is sent in (tunatale-tegj.18) ────────────
#
# Owner's ear on Wolff 3's pilot (2026-12-14): a natural-speed line sent as
# written said "Aa" and "Oo" as one vowel (7 of 8 "Aa," lines marked), while
# the lone pieces the marks had already split (A-a, from the reading's ʔ) were
# not. Follow-up 1, 10 lines drawn both ways, order shuffled: the split one
# preferred 4, both fine 2, as written 1, neither 3. The one loss was baay:
# split, it was said "balay". Wolff writes baay with no glottal (balay with its
# l lost, a long vowel), so a word of that kind is kept as written.
#
# Tuas (tua + sa) was said "Tua sa" on 8 of 8 takes the added-letters check
# heard; "Tu-as" passed on its first and the owner preferred it.

# A doubled vowel that is a long vowel, not two split by a glottal stop.
_LONG_VOWEL_WORDS = frozenset({"baay"})
# Whole words sent in another spelling, each with its measurement above.
_SENT_AS = {"tuas": "tu-as"}
_TOKEN = re.compile(r"[^\W\d_](?:[^\W\d_]|-)*")


def _bare(word: str) -> str:
    """*word* lower-cased with its accents dropped: the key the two tables above are read by."""
    return "".join(c for c in unicodedata.normalize("NFD", word.lower()) if not unicodedata.combining(c))


def _split_doubles(word: str) -> str:
    """A hyphen between two adjacent vowels that are the same letter, accents aside (aá -> a-á)."""
    out: list[str] = []
    for ch in unicodedata.normalize("NFC", word):
        base = _bare(ch)
        if out and len(base) == 1 and base in "aeiou" and base == _bare(out[-1]):
            out.append("-")
        out.append(ch)
    return "".join(out)


def _spell_word(match: re.Match[str]) -> str:
    word = match.group(0)
    bare = _bare(word)
    if bare in _SENT_AS:
        sent = _SENT_AS[bare]
        return sent[0].upper() + sent[1:] if word[0].isupper() else sent
    if bare in _LONG_VOWEL_WORDS:
        return word
    return _split_doubles(word)


def spell_for_tts(text: str) -> str:
    """*text* as a gemini-3.8 request sends it: each doubled vowel split by a hyphen, Tuas as Tu-as.

    Lines, ladder phrases and (after their marks) pieces all pass through it,
    so it never undoes a hyphen and is its own fixed point. A text with nothing
    to split comes back unchanged, and so keeps the cache file of its take.
    """
    return _TOKEN.sub(_spell_word, unicodedata.normalize("NFC", text))
