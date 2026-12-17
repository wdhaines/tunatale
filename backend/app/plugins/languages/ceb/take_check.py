"""How a Cebuano Gemini take is checked for a consonant said as a neighbour (tunatale-ve4p.29, tunatale-f9bp).

The model is MMS-1b-all heard through its CEBUANO adapter. Until 2026-12-04 this
check ran on the Norwegian slicer's model, which the owner ruled "a priori bad":
a speech model hears the learner's language, or a nearest relative measured
better on the owner's labels (``tests/test_speech_model_languages.py``).

Cebuano's own adapter is measured, not assumed. On the Day 3 drill (2026-12-04)
it put all 7 consonant faults the owner heard under zero and 1 of the 42 takes
the owner passed. Tagalog's adapter, which hears the one-word takes better
(``LISTENER_ADAPTER``), flagged 18 of those 42 passed takes, all an h heard as l:
17 in "dinhi" (Tagalog does not write "nh") and 1 in "si Huwan". The Norwegian
model flagged 10 of 42. The one Cebuano flags, "Nia kami dinhi." (-4.7, n heard
as m in "dinhi"), all three models flag: a fault the ear may have passed. All three
flagged 94 to 100% of the swapped-text controls (a passed take scored against a
text with one consonant it does not say). tunatale-f9bp has the table.

The swaps are the ones the owner has heard. ``t`` said as ``p`` or ``b``: "Kaon
na ta!" said "pa" (day 5) and "adto" said "adpo" (ve4p.21). ``t`` said as ``k``:
"Unsa may ato?" said "ako" (2026-12-09, Wolff day 1), the only one of the 562
cached Cebuano takes with a t to score under zero for it (-10.97; the next
lowest +0.73), so the rival added no false flag on the live cache
(``briefs/findings-h0q393-lesson-take-sweep-tools/sweep_t_to_k.py``). ``n`` said as ``m``
and ``h`` said as ``z``, ``y`` or ``l``: the Day 3 drill (kini -> kimi, ni -> mi,
kani -> kami; dinhi -> dinzi, dinyi, dinli). Add a rival only with the same
measurement.
"""

from __future__ import annotations

import re

from app.languages import TakeCheckConfig

SWAPS = {"t": "pbk", "n": "m", "h": "zyl"}

# The model's word break.
_WORD_BREAK = "|"
# Marks that are written but not said as a letter: sentence punctuation, the
# hyphen (a glottal stop, kanus-a), the apostrophe (a contraction, napulo'g).
_NOT_LETTERS = re.compile(r"[?!.,;:…\"“”'’\-]")


def spell_for_model(text: str) -> str | None:
    """*text* in the model's letters, words joined by its word break; ``None`` if nothing is left."""
    words = _NOT_LETTERS.sub(" ", text.lower()).split()
    return _WORD_BREAK.join(words) or None


# Two like vowels side by side: in Cebuano spelling that is a glottal stop
# between them (miinom = mi.ʔi.nom, kaayo = ka.ʔa.yo), and the one the drill
# voice loses when it runs them together (tunatale-ve4p.24). Unlike vowels
# (moinom, mianhi) pass by ear without a closure, so they are not screened.
_LIKE_VOWELS = re.compile(r"([aeiou])\1")


def needs_closure_screen(text: str) -> bool:
    """One word with like vowels side by side. A line is not screened: the
    pauses between its words would read as closures."""
    words = _NOT_LETTERS.sub(" ", text.lower()).split()
    return len(words) == 1 and _LIKE_VOWELS.search(words[0]) is not None


# The listener for a take of one word (``TakeChecker.listen``: stress and
# sound). MMS-1b-all with its TAGALOG adapter, not Cebuano's own: measured
# 2026-12-01 on the owner's 22 takes heard with a wrong sound and 250 heard
# right (cut on other words only), Tagalog caught 13 with 7 false alarms,
# Cebuano's adapter 5 with 7 (it writes Spanish-era spelling, "victima",
# "cape", and marks down right takes for it; scoring both spellings did not
# help), the Norwegian model above 3 with 7. Its letter timings also gave the
# best stress check of the four tried (table in ``app.audio.take_check``).
# Weights: CC-BY-NC 4.0, about 3.9 GB, downloaded on the first one-word take.
LISTENER_ID = "facebook/mms-1b-all"
LISTENER_ADAPTER = "tgl"
# The voices its stress check was measured on: the card voice (Part A's bars, in
# ``app.audio.take_check``). Not the lesson voices: on the owner's 24 A3 labels it
# caught 1 of 9 wrong takes on Charon and Orus and failed 3 of 15 right ones (review
# of #510, F3); calibrating them is tunatale-h0q3.87.
STRESS_VOICES = frozenset({"Kore"})
CONSONANT_ADAPTER = "ceb"
# The words a voice says with sh, which Cebuano does not have (tunatale-h0q3.100).
# The owner's day-6 marks, 2026-12-09: 10 of 11 wrong lines were siya said
# "shiya" or "sha", the Tagalog sound. Wolff writes siyá, and Wiktionary gives
# standard Cebuano [ˈs̪ja] with no sh. A blind A/B of hints left 2 of 6 takes
# "sh" even on Wolff's stress, so the take is measured rather than trusted.
# Careful speech only (tunatale-82iq): the owner ruled sha fine at natural
# speed on 2026-12-10, so the adapter asks this of Enunciated lines, words said
# on their own and build-up steps, never of a natural-speed line.
HUSH_WORDS = frozenset({"siya"})


def take_check_config() -> TakeCheckConfig:
    # Here, not at the top: contractions reads this module's spell_for_model.
    from app.plugins.languages.ceb.contractions import contraction_margin
    from app.plugins.languages.ceb.take_check_model import create_consonant_model, create_listener
    from app.plugins.languages.ceb.word_rivals import said_as_another_word

    # One checkpoint, two adapters, one copy in memory (take_check_model._base).
    return TakeCheckConfig(
        model_id=LISTENER_ID,
        model_language=CONSONANT_ADAPTER,
        model_factory=create_consonant_model,
        swaps=SWAPS,
        normalize=spell_for_model,
        closure_screen=needs_closure_screen,
        listener_id=LISTENER_ID,
        listener_factory=create_listener,
        listener_language=LISTENER_ADAPTER,
        stress_voices=STRESS_VOICES,
        word_break=_WORD_BREAK,
        hush_words=HUSH_WORDS,
        added_letters_fn=_added_letters,
        contraction_fn=contraction_margin,
        doubled_vowel_fn=_opening_aa_said,
        other_word_fn=said_as_another_word,
    )


def _added_letters(log_probs, vocab, blank, text: str) -> int:
    """Letters the consonant model's greedy transcript has beyond *text*'s, both folded (tegj.15)."""
    from app.plugins.languages.ceb.added_words import added_letters, greedy_transcript

    return added_letters(greedy_transcript(log_probs, vocab, blank), text)


# The interjection Aa ("ah, I see"), sent to 3.8 as A-a. At natural speed a voice
# can run it into one a (owner, day 17, 2026-12-15: 4 of 9 lines). The consonant
# model's greedy decode agreed with the owner's ear on 13 of 13 labelled takes:
# all 6 heard as one a decoded "a ..." (one as "a aku" for "Aa, akoy", so the word
# break counts), all 7 heard as a-a decoded "aa..." ("aadi ey" for "Aa, diay.").
# Natural-speed lines only: on slow lines (lone-word takes) it read 6 of 8 (bead).
_AA = "aa"


def _opening_aa_said(log_probs, vocab, blank, text: str) -> bool | None:
    """Whether a line opening with Aa was heard opening with aa; ``None`` for a line that opens otherwise."""
    from app.plugins.languages.ceb.added_words import greedy_transcript

    spelled = spell_for_model(text)
    if spelled is None or spelled.split(_WORD_BREAK)[0] != _AA:
        return None
    return greedy_transcript(log_probs, vocab, blank).startswith(_AA)
