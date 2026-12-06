"""One source for a Cebuano word's Handbook marks (tunatale-h0q3.10, slice B1).

``word_marks`` returns the marked forms of a word from the first of four sources
that has any: the lesson's own marked sentence, the card's English (the entry its
Spelling field shows), the dictionary's listings, and the suffix rule for a word
the dictionary does not list. Two readers sit on it: ``word_stress`` (which
syllable) and ``ends_in_glottal`` (a stop after the last vowel). Everything that
voices a word reads its marks through these, so the reading, the naming prompt
and the stress take check cannot disagree.

The sentences here are invented: the course text is all rights reserved and
lives in lesson data on the instance, never in this repo.
"""

from __future__ import annotations

import pytest

from app.plugins.languages.ceb.phoneme_plan import ends_in_glottal, wolff_stress, word_marks, word_stress

# --- source 1: the lesson's marked sentence ---------------------------------


def test_the_lessons_marked_sentence_wins_over_the_dictionary():
    """unya: the dictionary has unyâ (final); the course prints únyà (first)."""
    assert word_stress("unya") == 1
    assert word_stress("unya", marked="Únyà na ta mokáon.") == 0
    assert ends_in_glottal("unya", marked="Únyà na ta mokáon.")


def test_the_sentence_is_matched_on_letters_whatever_the_case_and_punctuation():
    assert word_marks("Unya?", marked="«Únyà!»") == ["únyà"]


def test_a_sentence_word_with_other_letters_is_passed_over():
    """únyang is not unya: an index into its letters would be off the word, so the
    sentence says nothing and the dictionary speaks."""
    assert word_stress("unya", marked="Únyang hápon.") == 1


def test_a_sentence_that_spells_the_word_two_ways_says_nothing():
    """síge and sigé in one text: no telling which is meant here."""
    assert word_marks("sige", marked="Síge, sigé.") == word_marks("sige")


def test_a_sentence_without_the_word_falls_through():
    assert word_stress("simbahan", marked="Màáyong búntag.") == 2


def test_a_sentence_form_with_no_mark_says_nothing():
    """A plain spelling is passed over, as an unmarked listing is (dyos beside
    diyós): it may be text that was never marked, not a word with no stop."""
    assert word_marks("unya", marked="Unya na.") == word_marks("unya")


# --- source 2: the card's English -------------------------------------------


@pytest.mark.parametrize(
    ("english", "stress", "glottal"),
    [
        ("thick", 1, True),  # bagâ
        ("lung", 0, True),  # bágà
    ],
)
def test_the_cards_english_picks_the_homograph(english, stress, glottal):
    assert word_stress("baga", english=english) == stress
    assert ends_in_glottal("baga", english=english) is glottal


def test_the_english_settles_the_final_stop_where_the_stress_agrees():
    """bátà 'child' and báta 'to endure' share a stress and differ in the stop."""
    assert ends_in_glottal("bata", english="child")
    assert not ends_in_glottal("bata", english="to endure")
    assert word_stress("bata", english="child") == word_stress("bata", english="to endure") == 0


def test_a_marked_sentence_beats_the_cards_english():
    assert word_stress("baga", marked="Bágà kaáyo.", english="thick") == 0


# --- source 3: the dictionary, when its listings agree ----------------------


def test_listings_that_agree_give_the_stress():
    assert word_stress("simbahan") == 2  # simbahán
    assert word_stress("kini") == 1  # kiní, kiní


def test_listings_that_disagree_give_no_stress():
    assert word_stress("bata") is None  # báta, bátà, batâ
    assert word_stress("balay") is None  # baláy, bálay


def test_the_stop_and_the_stress_are_settled_separately():
    """dílì and dilî disagree on the stress and agree on the stop."""
    assert word_stress("dili") is None
    assert ends_in_glottal("dili")


def test_a_stop_in_some_listings_only_is_not_a_stop():
    assert not ends_in_glottal("bata")  # báta, bátà, batâ
    assert not ends_in_glottal("kini")


def test_wolff_stress_is_the_dictionary_reader():
    """The planner's stress, which has no sentence or English to give."""
    for word in ("simbahan", "lubong", "balay", "dili", "unya", "diyos", "anyo"):
        assert wolff_stress(word) == word_stress(word)


# --- source 4: the suffix rule, for a word the dictionary lacks --------------


def test_a_suffixed_word_wolff_does_not_list_takes_the_rule():
    assert word_marks("balaya") == ["baláya"]
    assert word_stress("balaya") == 1


def test_the_rule_is_not_asked_when_the_dictionary_lists_the_word():
    """bata is listed (under disagreeing stresses): that is an answer, not a miss."""
    assert word_marks("bata") == ["báta", "bátà", "batâ"]


def test_a_word_no_source_knows_has_no_marks():
    assert word_marks("maayong") == []
    assert word_stress("maayong") is None
    assert not ends_in_glottal("maayong")
