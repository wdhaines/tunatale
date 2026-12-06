"""``SpelledPhonemePlanner`` — IPA read off a word's SPELLING.

The core half of ``app/audio/spelled_ipa.py``, exercised with SYNTHETIC letter
tables and a synthetic syllabifier rather than a real language: the table is
the plugin's business, and the thing worth pinning here is the shape every
plugin's table is dropped into (glottal stop, digraph-before-letter, the
one-syllable stress mark, and the three refusals).

The one rule that is not obviously safe is the stripping set. Tagalog's own
planner strips ``\\W+`` off both ends of a word, which would take the hyphen off
``-a`` and silently lose the glottal stop; this class strips only the sentence
punctuation set, so ``-`` and ``'`` survive as letters.
"""

from __future__ import annotations

import pytest

from app.audio.spelled_ipa import SpelledPhonemePlanner

# A deliberately small alphabet: everything the assertions below need, and
# nothing that would make a test pass for the wrong reason.
_LETTER = {
    "a": "a",
    "b": "b",
    "e": "e",
    "g": "ɡ",
    "k": "k",
    "l": "l",
    "m": "m",
    "n": "n",
    "o": "o",
    "s": "s",
    "t": "t",
    "u": "u",
    "y": "j",
    "'": "",
    "-": "ʔ",
}
_DIGRAPH = {"ng": "ŋ", "ts": "tʃ"}


def _planner(
    *pieces: str, letter_ipa=None, digraph_ipa=None, onset_vowels: str = "aeiou", syllable_break: str = ""
) -> SpelledPhonemePlanner:
    """A planner whose syllabifier always cuts *word* into exactly *pieces*."""
    return SpelledPhonemePlanner(
        letter_ipa=_LETTER if letter_ipa is None else letter_ipa,
        digraph_ipa=_DIGRAPH if digraph_ipa is None else digraph_ipa,
        syllabify=lambda word: list(pieces),
        onset_vowels=onset_vowels,
        syllable_break=syllable_break,
    )


# ---------------------------------------------------------------------------
# The transcription rules
# ---------------------------------------------------------------------------


def test_a_vowel_initial_syllable_opens_on_a_glottal_stop():
    assert _planner("a", "ko").plan_chunk("ako", (0, 1)) == "ˈʔa"
    assert _planner("a", "ko").plan_chunk("ako", (1, 2)) == "ˈko"


def test_a_consonant_initial_syllable_has_no_glottal_stop():
    assert _planner("ny", "ko").plan_chunk("nyko", (0, 1)) == "ˈnj"
    assert _planner("ny", "ko").plan_chunk("nyko", (0, 2)) == "njko"


def test_a_digraph_is_one_sound_and_beats_two_letters():
    """``ng`` is one sound: read as two letters it would be ``nɡ``."""
    assert _planner("yong").plan_chunk("yong", (0, 1)) == "ˈjoŋ"
    assert _planner("tsa").plan_chunk("tsa", (0, 1)) == "ˈtʃa"


def test_an_unmapped_letter_contributes_nothing_and_is_not_skipped():
    # ``q`` is absent from the table: the scan moves on ONE character, so the
    # ``a`` after it is still read. A digraph straddle survives it too.
    letters = {"a": "a", "n": "n"}
    assert _planner("qa", letter_ipa=letters, digraph_ipa={}).plan_chunk("qan", (0, 1)) == "ˈa"
    assert _planner("nq", letter_ipa=letters, digraph_ipa={}).plan_chunk("nqa", (0, 1)) == "ˈn"
    assert _planner("ang", letter_ipa=letters, digraph_ipa={"ng": "ŋ"}).plan_chunk("ang", (0, 1)) == "ˈʔaŋ"


def test_exactly_one_syllable_is_stressed_and_more_than_one_is_not():
    planner = _planner("a", "ko")
    assert planner.plan_chunk("ako", (0, 1)) == "ˈʔa"
    assert planner.plan_chunk("ako", (1, 2)) == "ˈko"
    assert planner.plan_chunk("ako", (0, 2)) == "ʔako"


def test_a_syllable_break_is_written_between_syllables_when_the_plugin_asks():
    """A reading of two syllables or more shows where they part, for a plugin that asks.

    The mark goes BETWEEN syllables and nowhere else: a lone syllable has none
    to part and keeps its stress mark as it was, and a planner that does not
    ask writes the reading run together, as every reading was before.
    """
    dotted = _planner("mo", "a", "ko", syllable_break=".")
    assert dotted.plan_chunk("moako", (0, 3)) == "mo.ʔa.ko"
    assert dotted.plan_chunk("moako", (1, 3)) == "ʔa.ko"
    assert dotted.plan_chunk("moako", (1, 2)) == "ˈʔa"
    assert dotted.plan_word("moako") == "mo.ʔa.ko"
    assert dotted.plan_line_word("moako") == "mo.ʔa.ko"

    assert _planner("mo", "a", "ko").plan_word("moako") == "moʔako"


def test_a_word_of_a_line_can_be_read_run_together():
    """The caller of a line says whether its words show their syllable breaks.

    The break is the planner's by default; a line that wants its words whole
    asks for them run together and gets the reading as it was before breaks
    were written. Nothing else about a line word changes: the lone syllable
    still loses its stress mark, and a reading written by hand is as written.
    """
    dotted = _planner("mo", "a", "ko", syllable_break=".")
    assert dotted.plan_line_word("moako") == "mo.ʔa.ko"
    assert dotted.plan_line_word("moako", run_together=True) == "moʔako"
    assert dotted.plan_word("moako") == "mo.ʔa.ko"

    assert _planner("ko", syllable_break=".").plan_line_word("ko", run_together=True) == "ko"
    assert _planner("mo", "a", "ko").plan_line_word("moako", run_together=True) == "moʔako"


def test_a_whole_word_override_is_not_broken_into_syllables():
    """An override is a reading somebody wrote by hand; it is returned as written."""
    planner = SpelledPhonemePlanner(
        letter_ipa=_LETTER,
        digraph_ipa=_DIGRAPH,
        syllabify=lambda word: ["mo", "a"],
        whole_word_ipa={"moa": "mowa"},
        line_word_ipa={"moa": "muwa"},
        syllable_break=".",
    )
    assert planner.plan_word("moa") == "mowa"
    assert planner.plan_line_word("moa") == "muwa"
    assert planner.plan_line_word("moa", run_together=True) == "muwa"


def test_the_onset_vowels_are_the_plugins_to_choose():
    """A language whose only vowel is ``e`` glottal-stops on ``e`` alone."""
    planner = _planner("e", "o", onset_vowels="e")
    assert planner.plan_chunk("eo", (0, 1)) == "ˈʔe"
    assert planner.plan_chunk("eo", (1, 2)) == "ˈo"


# ---------------------------------------------------------------------------
# The stripping rule: sentence punctuation only
# ---------------------------------------------------------------------------


def test_a_hyphen_and_an_apostrophe_are_letters_not_punctuation():
    # The Tagalog planner strips ``\\W+``, which would reduce "-a" to "a" and
    # lose the glottal stop the hyphen is there to mark.
    assert _planner("-a").plan_chunk("-a", (0, 1)) == "ˈʔa"
    assert _planner("lo'").plan_chunk("lo'", (0, 1)) == "ˈlo"


def test_a_contraction_mark_is_silent_but_still_stops_the_scan():
    planner = _planner("lo'", "g", letter_ipa={**_LETTER, "'": ""})
    assert planner.plan_chunk("lo'g", (0, 2)) == "loɡ"


def test_leading_and_trailing_sentence_punctuation_is_stripped_from_the_source_word():
    # The pieces come back unchanged whatever the caller wrapped the word in.
    assert _planner("a", "ko").plan_chunk('"ako?"', (0, 1)) == "ˈʔa"
    assert _planner("a", "ko").plan_chunk("(ako)", (0, 2)) == "ʔako"


# ---------------------------------------------------------------------------
# The three refusals
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "span",
    [(0, 3), (2, 3), (1, 1), (1, 0), (-1, 1)],
    ids=["past_the_end", "starts_past_the_end", "empty_span", "reversed", "negative"],
)
def test_a_span_that_does_not_fit_the_word_gets_no_ipa(span):
    assert _planner("a", "ko").plan_chunk("ako", span) is None


def test_an_empty_piece_gets_no_ipa():
    # Nothing to read off: an empty piece would otherwise open on the glottal
    # stop, since ``"" in "aeiou"``.
    assert _planner("a", "").plan_chunk("ako", (0, 2)) is None
    assert _planner("").plan_chunk("a", (0, 1)) is None


def test_a_word_with_no_syllables_gets_no_ipa():
    assert _planner().plan_chunk("ako", (0, 1)) is None


def test_a_caption_naming_other_letters_gets_no_ipa():
    # A lesson stored before the boundaries moved: IPA for the new split would
    # play a syllable the caption does not name.
    assert _planner("a", "ko").plan_chunk("ako", (1, 2), chunk_text="a") is None


def test_a_caption_naming_the_right_letters_is_accepted_whatever_its_case_or_punctuation():
    assert _planner("a", "ko").plan_chunk("ako", (0, 2), chunk_text="AKO") == "ʔako"
    assert _planner("a", "ko").plan_chunk("ako", (0, 1), chunk_text="a?") == "ˈʔa"
    # A multi-piece span is matched by its CONCATENATION, not by one piece.
    assert _planner("a", "ko").plan_chunk("ako", (0, 2), chunk_text="ako") == "ʔako"


def test_no_caption_at_all_is_accepted():
    assert _planner("a", "ko").plan_chunk("ako", (0, 1), chunk_text=None) == "ˈʔa"


def test_the_syllabifier_sees_the_stripped_word_and_the_pieces_are_lowercased():
    seen: list[str] = []

    def _spy(word: str) -> list[str]:
        seen.append(word)
        return ["A", "KO"]

    planner = SpelledPhonemePlanner(letter_ipa=_LETTER, digraph_ipa=_DIGRAPH, syllabify=_spy, onset_vowels="aeiou")

    assert planner.plan_chunk('"AKO?"', (0, 1)) == "ˈʔa"
    assert seen == ["AKO"]


def test_a_part_of_speech_changes_nothing():
    # The spelling has no readings to choose between, so ``upos`` is accepted
    # and ignored rather than a reason to refuse.
    assert _planner("a", "ko").plan_chunk("ako", (0, 1), upos="VERB") == "ˈʔa"


def test_a_whole_word_override_wins_only_for_the_whole_word():
    """An override names a WHOLE word's reading; a span inside a word is
    still spelled, since the override says nothing about its pieces."""
    from app.audio.spelled_ipa import SpelledPhonemePlanner

    p = SpelledPhonemePlanner(
        letter_ipa={c: c for c in "abcdefghijklmnopqrstuvwxyz"},
        digraph_ipa={},
        syllabify=lambda w: [w[:2], w[2:]] if len(w) > 2 else [w],
        whole_word_ipa={"abcd": "XYZ"},
    )
    assert p.plan_chunk("abcd", (0, 2)) == "XYZ"
    assert p.plan_chunk("abcd", (0, 1)) == "ˈʔab"
    assert p.plan_chunk("abce", (0, 2)) == "ʔabce"


# ---------------------------------------------------------------------------
# plan_word: the whole word, with no span for the caller to compute
# ---------------------------------------------------------------------------


def test_a_whole_word_is_a_span_over_every_syllable_of_it():
    """``plan_word`` is ``plan_chunk`` with the span filled in — the same span,
    off the same strip and split, so a whole word can never be planned through
    different letters than a caller spelling it out by hand would get."""
    planner = _planner("a", "ko")
    assert planner.plan_word("ako") == planner.plan_chunk("ako", (0, 2)) == "ʔako"
    # The pieces are counted off the STRIPPED word, so a caption's punctuation
    # does not change the span — or the reading.
    assert planner.plan_word('"ako?"') == "ʔako"
    assert planner.plan_word("(ako)") == "ʔako"
    # A consonant-initial word: no glottal onset to write, and still one span
    # over both pieces.
    consonant = _planner("ny", "ko")
    assert consonant.plan_word("nyko") == consonant.plan_chunk("nyko", (0, 2)) == "njko"


def test_a_whole_word_with_nothing_in_it_gets_no_ipa():
    # No syllables at all, and one empty piece: both refuse, as they must —
    # a word with nothing to spell is plain text, not a silence.
    assert _planner().plan_word("ako") is None
    assert _planner("").plan_word("ako") is None
    # An empty word and an all-punctuation one, against a syllabifier that
    # reflects its INPUT (the stub above returns its fixed pieces whatever it is
    # given, so it cannot show this): both strip to nothing, and a caller must
    # get the refusal rather than an empty reading to hand a voice.
    planner = SpelledPhonemePlanner(letter_ipa=_LETTER, digraph_ipa=_DIGRAPH, syllabify=list)
    assert planner.plan_word("") is None
    assert planner.plan_word("?") is None


def test_a_whole_word_override_is_reachable_through_plan_word():
    p = SpelledPhonemePlanner(
        letter_ipa={c: c for c in "abcdefghijklmnopqrstuvwxyz"},
        digraph_ipa={},
        syllabify=lambda w: [w[:2], w[2:]] if len(w) > 2 else [w],
        whole_word_ipa={"abcd": "XYZ"},
    )
    # The override is keyed on a span covering the whole word, so a caller with
    # no span to pass still reaches it.
    assert p.plan_word("abcd") == "XYZ"


# ---------------------------------------------------------------------------
# Stress the plugin names (Cebuano: Wolff's accent, the owner's A/B 2026-10-19)
# ---------------------------------------------------------------------------


def _stressed(*pieces: str, stress, syllable_break: str = ".", whole_word_ipa=None) -> SpelledPhonemePlanner:
    return SpelledPhonemePlanner(
        letter_ipa=_LETTER,
        digraph_ipa=_DIGRAPH,
        syllabify=lambda word: list(pieces),
        syllable_break=syllable_break,
        whole_word_ipa=whole_word_ipa,
        stress=stress,
    )


def test_a_whole_word_carries_the_stress_the_plugin_names():
    """The mark opens the stressed syllable, the dots stay where they were."""
    assert _stressed("mo", "a", "ko", stress=lambda w: 2).plan_word("moako") == "mo.ʔa.ˈko"
    assert _stressed("mo", "a", "ko", stress=lambda w: 2).plan_chunk("moako", (0, 3)) == "mo.ʔa.ˈko"
    assert _stressed("mo", "a", "ko", stress=lambda w: 0).plan_word("moako") == "ˈmo.ʔa.ko"


def test_a_part_of_a_word_is_not_stressed():
    """The stress belongs to the whole word; a chunk of it is read as before."""
    p = _stressed("mo", "a", "ko", stress=lambda w: 2)
    assert p.plan_chunk("moako", (1, 3)) == "ʔa.ko"
    assert p.plan_chunk("moako", (2, 3)) == "ˈko"


def test_no_stress_named_leaves_the_reading_unmarked():
    assert _stressed("mo", "a", "ko", stress=lambda w: None).plan_word("moako") == "mo.ʔa.ko"


def test_the_stress_is_asked_about_the_bare_lowercase_word():
    seen: list[str] = []
    _stressed("mo", "a", "ko", stress=lambda w: seen.append(w)).plan_word("Moako?")
    assert seen == ["moako"]


def test_a_line_word_carries_no_stress():
    """A line's reading is the request chosen by ear, word for word; stress was
    heard on lone words only, so a line keeps what was heard."""
    p = _stressed("mo", "a", "ko", stress=lambda w: 0)
    assert p.plan_line_word("moako") == "mo.ʔa.ko"
    assert p.plan_line_word("moako", run_together=True) == "moʔako"


def test_a_whole_word_override_wins_over_the_stress():
    p = _stressed("mo", "a", "ko", stress=lambda w: 0, whole_word_ipa={"moako": "hand.ˈwritten"})
    assert p.plan_word("moako") == "hand.ˈwritten"


# ---------------------------------------------------------------------------
# The final glottal stop the plugin names (tunatale-h0q3.10 B2: the owner's
# blind labels of 2026-12-06 heard it on 12 of 24 takes written into the
# reading, against 4 of 24 for today's request)
# ---------------------------------------------------------------------------


def _stopped(*pieces: str, final_stop, stress=None, whole_word_ipa=None) -> SpelledPhonemePlanner:
    return SpelledPhonemePlanner(
        letter_ipa=_LETTER,
        digraph_ipa=_DIGRAPH,
        syllabify=lambda word: list(pieces),
        syllable_break=".",
        whole_word_ipa=whole_word_ipa,
        stress=stress,
        final_stop=final_stop,
    )


def test_a_whole_word_that_ends_in_a_stop_reads_with_one():
    assert _stopped("mo", "a", "ko", final_stop=lambda w: True).plan_word("moako") == "mo.ʔa.koʔ"
    assert _stopped("mo", "a", "ko", final_stop=lambda w: True, stress=lambda w: 0).plan_word("moako") == "ˈmo.ʔa.koʔ"


def test_the_same_letters_without_the_stop_read_as_before():
    assert _stopped("mo", "a", "ko", final_stop=lambda w: False).plan_word("moako") == "mo.ʔa.ko"
    assert _stressed("mo", "a", "ko", stress=lambda w: None).plan_word("moako") == "mo.ʔa.ko"


def test_a_piece_holding_the_last_syllable_ends_in_the_stop():
    p = _stopped("mo", "a", "ko", final_stop=lambda w: True)
    assert p.plan_chunk("moako", (1, 3)) == "ʔa.koʔ"
    assert p.plan_chunk("moako", (2, 3)) == "ˈkoʔ"


def test_a_piece_that_stops_before_the_last_syllable_has_none():
    p = _stopped("mo", "a", "ko", final_stop=lambda w: True)
    assert p.plan_chunk("moako", (0, 2)) == "mo.ʔa"
    assert p.plan_chunk("moako", (1, 2)) == "ˈʔa"


def test_the_stop_is_asked_about_the_bare_lowercase_whole_word():
    seen: list[str] = []
    _stopped("mo", "a", "ko", final_stop=lambda w: seen.append(w) or False).plan_chunk("Moako?", (2, 3))
    assert seen == ["moako"]


def test_a_line_word_gets_no_stop():
    """Heard on lone words only (A2), so a line keeps the request chosen by ear, as for the stress."""
    p = _stopped("mo", "a", "ko", final_stop=lambda w: True)
    assert p.plan_line_word("moako") == "mo.ʔa.ko"
    assert p.plan_line_word("moako", run_together=True) == "moʔako"


def test_a_whole_word_override_is_returned_as_written():
    p = _stopped("mo", "a", "ko", final_stop=lambda w: True, whole_word_ipa={"moako": "hand.written"})
    assert p.plan_word("moako") == "hand.written"
