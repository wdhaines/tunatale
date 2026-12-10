"""Cebuano chunk planner: breakdown chunk → IPA, read off the spelling.

The Cebuano drill is voiced by a Gemini 2.5 flash TTS voice, and a lone drill
fragment rendered badly by ear: extra words, clipped endings, English readings
(tunatale-u8nz, the user's listening test). Cloud TTS rejects SSML
``<phoneme>`` for Gemini voices, so the fragment's IPA reaches the model the
only way it can — as an instruction, in ``input.prompt`` (see
``app.audio.gemini_tts``). This module is where that IPA comes from.

Cebuano has no pronunciation lexicon and, so far, no syllabifier of its own, so
the reading is the spelling's. Two entries in the table below are not plain
Latin letters, and both are about marks that are letters here rather than
punctuation on a word:

* ``"-"`` → ``ʔ``. The hyphen marks the glottal stop of a final vowel —
  kanus-a, pag-anhi, mag-ampo — and Tagalog's planner strips ``\\W+`` off both
  ends of a word, which would reduce ``-a`` to ``a`` and lose the stop. The
  shared planner strips only the sentence-punctuation set instead.
* ``"'"`` → silent. A contraction mark, not a sound: napulo'g is three
  syllables and the mark contributes nothing between them.

The rest is the same Latin table Tagalog uses. It is duplicated rather than
imported because a plugin may not import another plugin
(``tests/test_plugin_isolation.py``), and the shared *logic* — the glottal stop,
digraph-before-letter, the lone syllable's stress mark — is a core class
(``app.audio.spelled_ipa``) for the same reason.
"""

from __future__ import annotations

import re
import unicodedata

from app.audio.spelled_ipa import SpelledPhonemePlanner
from app.generation.syllabify import syllabify_word

# r is the trill, matching Tagalog's table: nothing in Cebuano marks the tap,
# and a trill is the sound the table already claims to write.
_LETTER_IPA = {
    "a": "a",
    "b": "b",
    "c": "k",
    "d": "d",
    "e": "ɛ",
    "f": "f",
    "g": "ɡ",
    "h": "h",
    "i": "i",
    "j": "dʒ",
    "k": "k",
    "l": "l",
    "m": "m",
    "n": "n",
    "o": "o",
    "p": "p",
    "q": "k",
    "r": "r",
    "s": "s",
    "t": "t",
    "u": "u",
    "v": "v",
    "w": "w",
    "x": "ks",
    "y": "j",
    "z": "z",
    "ñ": "ɲ",
    # The two Cebuano marks, and the only difference from Tagalog's table.
    "-": "ʔ",
    "'": "",
}
# A vowel under one of Wolff's marks is said as its vowel (tunatale-5555): the
# mark is stress or a glottal stop, which the planner's stress and final_stop
# read off the word (word_marks), and never a sound of its own. Without these
# rows lamésa read /ˈlam.sa/ and kapé /ˈkap/.
_LETTER_IPA |= {
    unicodedata.normalize("NFC", vowel + mark): _LETTER_IPA[vowel] for vowel in "aeiou" for mark in "\u0300\u0301\u0302"
}
# The letters a syllable opens on a glottal stop with: every vowel, marked or not.
_ONSET_VOWELS = "".join(c for c in _LETTER_IPA if unicodedata.normalize("NFD", c)[0] in "aeiou")
_DIGRAPH_IPA = {"ng": "ŋ", "ts": "tʃ"}


# Whole words the spelling cannot produce. "mga", the plural marker, is said
# "manga": neither the vowel nor the velar nasal is written. Found auditing this
# planner on 2026-09-25, when the letter rules gave "ˈmɡa" for one of the most
# frequent words in any lesson. Add a word here only with the same evidence:
# a reading the letters cannot yield, not a preferred variant.
#
# "sais", six, is Wolff's sayís (2026-10-19, the owner: "go with what Wolff
# says"): the letters give /sa.ʔis/, a glottal stop no speaker says.
_WHOLE_WORD_IPA = {"mga": "maˈŋa", "sais": "sa.ˈjis"}

# Names the letter rules misread, as said inside a LINE (the Enunciated
# sections give the voice the whole line's reading; tunatale-tyfk). A borrowed
# name keeps its own spelling: Spanish j and z (Jimenez), an English vowel
# (Paul), a z that Cebuano says as s (Liza). The rules gave dʒimɛnɛz, paʔul and
# liza, and these three are the corrections the user heard in every round of
# the listening test on 2026-10-06.
#
# It is a list and not a rule on purpose: no rule reads "Paul", and one that
# turned every j into h would be wrong for the next English name. It applies to
# lines only, so the key-phrase drill is untouched. A name missing from it is
# read as spelled, which is audible; add it here with the reading you heard.
_LINE_WORD_IPA = {"jimenez": "himɛnɛs", "paul": "pol", "liza": "lisa"}


# Every reading shows where its syllables part. Run together, a glottal stop
# between two like vowels was lost on the voice these readings go to: miinom
# sent as /miʔinom/ ran its two i's into one in 9 takes of 9, and as plain text
# kept them apart in 7 of 7; sent as /mi.ʔi.nom/ the stop was there in 6 of 8
# (2026-10-13, tunatale-ve4p.24; the owner's ear on seven of those clips agreed
# with the measure on every one). The owner's call, the same day: "I'd do it
# everywhere", so it is the planner's, and a drill piece, a drilled form and a
# line at natural speed all get it. An Enunciated line is the one caller that
# asks for its words run together: see ``synth_plan``.
_SYLLABLE_BREAK = "."


# Wolff marks a stressed vowel with an acute, or a circumflex where a glottal
# stop follows it; the grave alone is a glottal stop and no stress.
_STRESS_MARKS = frozenset("\u0301\u0302")


def _letters(word: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFD", word.lower()) if c.isalpha()).translate(_EO)


_EO = str.maketrans("eo", "iu")


def _stressed_letter(marked: str) -> int | None:
    """Which letter of *marked* carries its one stress mark, or ``None``."""
    letters, stressed = 0, []
    for c in unicodedata.normalize("NFD", marked):
        if c in _STRESS_MARKS:
            stressed.append(letters - 1)
        elif c.isalpha():
            letters += 1
    return stressed[0] if len(stressed) == 1 else None


# Every Handbook mark: the acute, the circumflex and the grave.
_ALL_MARKS = frozenset("̀́̂")
# The marks that put a glottal stop after their vowel: the grave alone, or the circumflex.
# They sit on vowels only, so a form ends in a stop when its last character is one.
_GLOTTAL_MARKS = frozenset("̀̂")

_SENTENCE_WORD = re.compile(r"[^\W\d_]+(?:[-'][^\W\d_]+)*")


def _sentence_forms(word: str, marked: str) -> list[str]:
    """The marked spelling of *word* in the sentence *marked*, when it prints it one way.

    A token counts only when its letters are the word's (únyang is not unya) and
    it carries a mark: a plain spelling may be text nobody marked.
    """
    forms = {
        unicodedata.normalize("NFC", token.lower())
        for token in _SENTENCE_WORD.findall(marked)
        if _letters(token) == _letters(word) and any(c in _ALL_MARKS for c in unicodedata.normalize("NFD", token))
    }
    return list(forms) if len(forms) == 1 else []


def word_marks(word: str, *, marked: str | None = None, english: str = "") -> list[str]:
    """*word*'s Handbook-marked forms, from the first source that has any (tunatale-h0q3.10).

    0. *word* itself, when it carries a mark: a word spelled lamésa says which
       syllable it stresses, and no other source may overrule its own spelling
       (tunatale-5555).
    1. The lesson's own marked sentence *marked*, when it prints the word one way.
    2. The card's *english*, which picks the entry its Spelling field shows
       (``WolffLexicon.card_fields``), so audio and Spelling cannot disagree.
    3. Every Handbook spelling the dictionary lists the word under, laid onto its
       letters. Several when he lists it several ways: a reader decides whether
       they agree on what it asks.
    4. The suffix rule, for a word the dictionary does not list (``by_rule``).

    The one source for a word's marks: the reading (:func:`wolff_stress`), the
    card's naming prompt (:func:`card_word_stress`) and the final stop
    (:func:`ends_in_glottal`) read them here.
    """
    from app.plugins.languages.ceb.wolff_cards import Miss, load_lexicon

    bare = _SENTENCE_WORD.search(word)
    word = bare.group() if bare else word
    if any(c in _ALL_MARKS for c in unicodedata.normalize("NFD", word)):
        return [unicodedata.normalize("NFC", word.lower())]
    if marked and (forms := _sentence_forms(word, marked)):
        return forms
    lexicon = load_lexicon()
    if english:
        fields = lexicon.card_fields(word, english)
        if not isinstance(fields, Miss) and fields.spelling:
            return [fields.spelling]
    if surfaces := lexicon.surfaces(word):
        return list(dict.fromkeys(onto_card_form(word, s) for s in surfaces))
    ruled = lexicon.by_rule(word, english)
    return [ruled] if ruled else []


def onto_card_form(word: str, surface: str) -> str:
    """*surface*'s marks on *word*'s own letters (``wolff_cards.onto_card``), lower case."""
    from app.plugins.languages.ceb.wolff_cards import onto_card

    return unicodedata.normalize("NFC", onto_card(word.lower(), surface))


def word_stress(word: str, *, marked: str | None = None, english: str = "") -> int | None:
    """The syllable of *word* its marks stress (:func:`word_marks`), or ``None``.

    ``None`` when its forms stress two syllables (baláy, bálay: there is no
    telling which is meant) and when no source knows it. A form that says
    nothing is passed over rather than counted against the others: one with no
    stress mark (dyos beside diyós), and one whose letters are not the word's
    (aníyo beside ányo for anyo), where an index into its letters would land on
    the wrong syllable.
    """
    bare = _SENTENCE_WORD.search(word)
    word = bare.group() if bare else word
    stresses = (stressed_syllable(word, form) for form in word_marks(word, marked=marked, english=english))
    found = {s for s in stresses if s is not None}
    return found.pop() if len(found) == 1 else None


def ends_in_glottal(word: str, *, marked: str | None = None, english: str = "") -> bool:
    """Whether *word* ends in a glottal stop: every one of its forms marks one on the last vowel.

    Settled apart from the stress, because the two part ways: dílì and dilî
    disagree on the stress and agree on the stop. A form whose letters are not
    the word's is passed over, as for the stress.
    """
    bare = _SENTENCE_WORD.search(word)
    word = bare.group() if bare else word
    forms = [f for f in word_marks(word, marked=marked, english=english) if _letters(f) == _letters(word)]
    return bool(forms) and all(unicodedata.normalize("NFD", f)[-1] in _GLOTTAL_MARKS for f in forms)


def wolff_stress(word: str) -> int | None:
    """The stressed syllable of *word* as Wolff prints it, or ``None``: the planner's reader.

    The planner has no sentence and no English to give, so this is
    :func:`word_stress` on the dictionary and the suffix rule. Without a stress,
    the voice falls back on the penult, which is wrong for every final-stressed
    word: lubóng and simbahán, as the owner heard them read (2026-10-19); with
    this, the takes were "closer".
    """
    return word_stress(word)


def stressed_syllable(word: str, surface: str) -> int | None:
    """Which syllable of *word* Wolff's spelling *surface* stresses, or ``None``.

    ``None`` when *surface* marks no stress, or more than one, or its letters are
    not the word's (an index into his letters would land on the wrong syllable).
    """
    from app.plugins.languages.ceb.wolff_cards import onto_card

    marked = onto_card(word, surface)
    letter = _stressed_letter(marked) if _letters(marked) == _letters(word) else None
    if letter is None:
        return None
    owner = [i for i, piece in enumerate(syllabify_word(word, "ceb")) for c in piece if c.isalpha()]
    return owner[letter]


def card_word_stress(word: str, english: str) -> int | None:
    """The stressed syllable of a card's *word*, with its *english* to settle the entry.

    A word Wolff lists under two stresses has none in :func:`wolff_stress` (dáli,
    dalî); a card knows which it means, because its English picks the entry its
    Spelling field shows (tunatale-p5ua: quick is dalî, said da-LI).
    """
    return word_stress(word, english=english)


def card_word_final_stop(word: str, english: str) -> bool:
    """Whether a card's *word* ends in a glottal stop, with its *english* to settle the entry.

    The planner's reading has no English, so a word Wolff lists with and without
    the stop reads without it (bata: bátà 'child', báta 'to endure'); the card's
    English picks the entry its Spelling field shows (review of #510, F2).
    """
    return ends_in_glottal(word, english=english)


# Wolff's letters, read as he writes them: q is the glottal stop. Every other
# letter he uses reads as the modern table reads it. His i and u also cover the
# modern e and o; the voice says the vowel the lesson writes (_with_written_vowels).
_WOLFF_LETTER_IPA = {**{c: ipa for c, ipa in _LETTER_IPA.items() if len(c) == 1}, "q": "ʔ"}


# A vowel of Wolff's spelling and the lesson's letters it may stand for: his i
# also covers e, his u also covers o. A word left in modern letters keeps its e/o.
_SAID_VOWEL_LETTERS = {"a": "a", "i": "ie", "u": "uo", "e": "e", "o": "o"}


def _with_written_vowels(said: str, written: str) -> str:
    """*said* with its vowel letters taken from *written*, the lesson's spelling of the word.

    Owner, 2026-12-10: the voice reads the vowels the lesson shows (kapitol says
    o, Cebu says Sebú) and Wolff's consonants and marks. The two spellings line
    up vowel for vowel; where they do not (other counts, or a lesson vowel the
    said one cannot stand for), *said* is returned as it came.
    """
    letters = list(unicodedata.normalize("NFD", said))
    places = [i for i, c in enumerate(letters) if c.lower() in _SAID_VOWEL_LETTERS]
    vowels = [c for c in unicodedata.normalize("NFD", written.lower()) if c in _SAID_VOWEL_LETTERS]
    if len(places) != len(vowels):
        return said
    for i, vowel in zip(places, vowels, strict=True):
        if vowel not in _SAID_VOWEL_LETTERS[letters[i].lower()]:
            return said
        letters[i] = vowel.upper() if letters[i].isupper() else vowel
    return unicodedata.normalize("NFC", "".join(letters))


def wolff_reading(said: str, written: str | None = None) -> str | None:
    """The IPA of one word written in Wolff's own spelling, or ``None`` (tunatale-h0q3.99).

    *written* is the word as the lesson spells it; when given, the vowel letters
    are its own (:func:`_with_written_vowels`), so Wolff's i and u read e and o
    where the lesson writes them.

    His spelling is phonemic, so it is read with no lexicon: ``q`` is a glottal
    stop, an acute marks the stressed syllable, a grave a final glottal stop, and
    a circumflex both. A syllable that opens on a vowel opens on a glottal stop,
    as in the modern reading. A word the letters cannot produce (``mga``) reads
    from the same table the modern reading uses.

    Only what Wolff marks is marked: a word he prints with no accent reads with
    no stress. ``None`` for a word with no letters, as the modern reading.
    """
    if written is not None:
        said = _with_written_vowels(said, written)
    bare = _SENTENCE_WORD.search(unicodedata.normalize("NFC", said.lower()))
    if bare is None:
        return None
    word = bare.group()
    if (fixed := _WHOLE_WORD_IPA.get(word)) is not None:
        return fixed
    syllables = []
    for piece in syllabify_word(word, "ceb"):
        decomposed = unicodedata.normalize("NFD", piece)
        letters = "".join(c for c in decomposed if c not in _ALL_MARKS)
        ipa = "ʔ" if letters[:1] in "aeiou" else ""
        i = 0
        while i < len(letters):
            if letters[i : i + 2] in _DIGRAPH_IPA:
                ipa += _DIGRAPH_IPA[letters[i : i + 2]]
                i += 2
            else:
                ipa += _WOLFF_LETTER_IPA.get(letters[i], "")
                i += 1
        stressed = any(c in _STRESS_MARKS for c in decomposed)
        stop = "ʔ" if decomposed[-1:] in _GLOTTAL_MARKS else ""
        syllables.append("ˈ" * stressed + ipa + stop)
    return _SYLLABLE_BREAK.join(syllables)


def create_phoneme_planner() -> SpelledPhonemePlanner:
    """Zero-arg factory registered on the plugin's ``LanguageConfig``.

    The syllabifier is ``syllabify_word`` rather than Cebuano's own, because
    Cebuano registers none: that is the function ``section_builder`` cut the
    breakdown with, so a span indexes exactly the pieces this planner reads. A
    second splitter here would point every span at the wrong letters while every
    unit test still passed.
    """
    return SpelledPhonemePlanner(
        letter_ipa=_LETTER_IPA,
        digraph_ipa=_DIGRAPH_IPA,
        syllabify=lambda word: syllabify_word(word, "ceb"),
        onset_vowels=_ONSET_VOWELS,
        whole_word_ipa=_WHOLE_WORD_IPA,
        line_word_ipa=_LINE_WORD_IPA,
        syllable_break=_SYLLABLE_BREAK,
        stress=wolff_stress,
        final_stop=ends_in_glottal,
        said_reading=wolff_reading,
    )
