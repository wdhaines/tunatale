"""Wolff's dictionary on a Cebuano card (tunatale-h0q3.2).

Layout A with layers, as the owner chose it from the mockup (2026-10-17):
the Handbook spelling under the plain word; Meaning and the verb's affixes
always shown; Details holds the numbered senses with an example each, who the
subject is per affix, related words and homographs; the entry verbatim sits
innermost. A card picks its entry by its English; when the English cannot
settle it, the card gets nothing and the word is listed for the owner.

The entries are real paragraphs (``tests/data/wolff_entries.json``, PG #40074).
"""

from __future__ import annotations

import json
import re
import unicodedata
import zlib
from pathlib import Path
from typing import NamedTuple

import pytest

from app.plugins.languages.ceb import affixes
from app.plugins.languages.ceb.handbook_spelling import build_lexicon
from app.plugins.languages.ceb.wolff_cards import (
    _PRINTED_SLOT,
    _TOKEN,
    LIGHT_WORDS,
    CardFields,
    Decoded,
    EnglishRelations,
    Miss,
    WolffLexicon,
    add_attested,
    english_tokens,
    entry_record,
    letters_key,
    load_decoded,
    load_entry_choice,
    load_lexicon,
    load_sense_lead,
    onto_card,
    sense_before_idiom,
)
from app.plugins.languages.ceb.wolff_dictionary import parse_entry, strip_marks

PARAGRAPHS = json.loads((Path(__file__).parent / "data" / "wolff_entries.json").read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def lexicon():
    entries = [parse_entry(p) for p in PARAGRAPHS.values()]
    spelling = build_lexicon(
        freq={"libro": 210, "doktor": 300},
        entries={strip_marks(h).lower(): "" for e in entries for h in e.heads},
        es_words=["libro", "doctor"],
        en_sounds=[],
        english_common=set(),
    )
    records = [entry_record(e, spelling) for e in entries]
    add_attested(entries, records, spelling)
    return WolffLexicon(records)


def test_a_record_carries_the_handbook_spelling_and_the_paragraph(lexicon):
    rec = next(r for r in lexicon.entries if r["id"] == "tan-aw")
    root = rec["forms"][0]
    assert (root["wolff"], root["hb"]) == ("tan-aw", "tán-aw")
    assert root["senses"][0]["gloss"] == "see, look at"
    assert root["senses"][0]["ex"] == ["Motán-aw kog siní karóng gabîi", "I’ll go see a movie tonight."]
    assert rec["text"] == PARAGRAPHS["tan-aw"]
    pan = next(f for f in rec["forms"] if f["label"] == "paN-")
    assert pan["hb"] == "panán-aw"


def test_the_verb_card(lexicon):
    f = lexicon.card_fields("tan-aw", "watch; look")
    assert isinstance(f, CardFields)
    assert f.spelling == "tán-aw"
    assert f.meaning.startswith("see, look at; size up, form an opinion on s.t.; see in s.o.; look after")
    labels = [r.label for r in _rows(f.verb)]
    assert "Agent · perfective · mo-/mi-" in labels and "Circumstance · potential · ma-an/na-an" in labels
    assert "Who is the subject" not in f.details
    assert "<b>panán-aw</b> sense of sight" in f.details
    assert "<i>Motán-aw kog siní karóng gabîi</i> I’ll go see a movie tonight." in f.details
    assert "Wolff, <i>A Dictionary of Cebuano Visayan</i> (1972)" in f.dictionary_entry
    assert "Mutan-aw kug sini karung gabíi, I’ll go see a movie tonight." in f.dictionary_entry


def test_a_stress_homograph_is_picked_by_its_english(lexicon):
    three = lexicon.card_fields("tulo", "three")
    assert three.spelling == "tuló"
    assert "Not to be confused with" in three.details
    assert "<b>túlò</b> drop" in three.details
    drip = lexicon.card_fields("tulo", "to drip; leak")
    assert drip.spelling == "túlò"


def test_a_root_beats_its_own_derived_form_on_a_tie(lexicon):
    # bátà's (→) form batà shares the English 'child'; the root is the card's word
    assert lexicon.match("bata", "child").form == 0


def test_a_glottal_stop_homograph(lexicon):
    child = lexicon.card_fields("bata", "child")
    assert child.spelling == "bátà"
    assert child.meaning.startswith("child; son or daughter")
    assert child.verb == ""  # the entry's verb senses don't give the card a verb line: it is a noun card
    assert "<b>báta</b>" in child.details


def test_a_short_form_points_at_its_full_form(lexicon):
    f = lexicon.card_fields("naa", "there is; is at (a place)")
    assert f.spelling == "nâa"
    assert "Short form of <b>anâa</b>" in f.details
    assert f.meaning.startswith("be there (near you)")
    # both paragraphs, the pointer and the entry it points at
    assert "náa = anáa." in f.dictionary_entry
    assert "anáa short form: náa." in f.dictionary_entry


def test_a_sub_entry_word_shows_its_root(lexicon):
    f = lexicon.card_fields("maayo", "good")
    assert f.spelling == "màáyo"
    assert f.meaning.startswith("nice, good, well")
    assert "From the root <b>áyo</b>" in f.details
    # 'maáyu see áyu' points at a sub-entry, not at a fuller spelling: the card
    # must not call màáyo a short form of itself.
    assert "Also" not in f.details


def test_the_card_front_may_carry_its_short_form(lexicon):
    f = lexicon.card_fields("dili, di", "no; not")
    assert f.spelling == "dílì, dì"


def test_one_candidate_needs_no_english(lexicon):
    # the English only chooses between homographs; one word with these letters is the word
    f = lexicon.card_fields("kutsara", "eating utensil")
    assert f.spelling == "kutsára"
    assert lexicon.match("kutsara", "eating utensil").english_matched is False
    assert lexicon.match("tulo", "three").english_matched is True


def test_wolffs_cy_is_the_cards_ciy():
    # §3.24: one consonant before y or w is written Cy, Cw (syudad); cards write siyudad
    assert letters_key("siyudad") == letters_key("syudad")
    assert letters_key("Biyernes") == letters_key("Byirnis")
    assert letters_key("kuwarta") == letters_key("kwarta")
    assert letters_key("maayo") == "maayu"  # a vowel before y is untouched


def test_misses_are_named(lexicon):
    assert lexicon.card_fields("tulo", "banana") == Miss("english-unmatched", ("tuló", "túlò", "tulô"))
    assert lexicon.card_fields("kompyuter", "computer") == Miss("not-in-dictionary", ())
    assert lexicon.card_fields("maayong buntag", "good morning") == Miss("not-in-dictionary", ())


def test_html_in_the_dictionary_text_is_escaped(lexicon):
    rec = dict(next(r for r in lexicon.entries if r["id"] == "tan-aw"))
    rec["text"] = "tan-aw <script>x</script>"
    lex = WolffLexicon([rec])
    assert "&lt;script&gt;" in lex.card_fields("tan-aw", "see").dictionary_entry


def test_fields_by_anki_field_name(lexicon):
    f = lexicon.card_fields("tulo", "three")
    assert f.as_note_fields() == {
        "Spelling": "tuló",
        "Meaning": f.meaning,
        "Verb": f.verb,
        "Details": f.details,
        "Dictionary entry": f.dictionary_entry,
    }


def test_two_homographs_the_english_fits_equally_are_ambiguous(lexicon):
    # One sense naming both. Split by ';' the first sense would lead instead (see
    # test_the_first_sense_of_a_two_sense_gloss_leads).
    assert lexicon.card_fields("tulo", "three, drop") == Miss("ambiguous", ("tuló", "túlò"))
    assert lexicon.card_fields("tulo", "three; drop").spelling == "tuló"


def test_a_pointer_found_after_its_target_still_shows_both_paragraphs(lexicon):
    reversed_lex = WolffLexicon(list(reversed(lexicon.entries)))
    f = reversed_lex.card_fields("naa", "there is")
    assert "náa = anáa." in f.dictionary_entry and "anáa short form: náa." in f.dictionary_entry


def test_a_pointer_to_a_missing_entry_is_taken_as_it_stands(lexicon):
    rec = {
        "id": "zz",
        "heads": ["zz"],
        "text": "zz = qq.",
        "forms": [{"label": "zz", "wolff": "zz", "hb": "zz", "short": [], "xref": ["=", "qq"], "senses": []}],
    }
    f = WolffLexicon([rec]).card_fields("zz", "anything")
    assert f.spelling == "" and "Related words" not in f.details  # "zz" is the card word itself


def test_the_committed_lexicon():
    # the real build: Wolff's whole dictionary
    lex = load_lexicon()
    assert len(lex.entries) > 20000
    f = lex.card_fields("tan-aw", "watch; look")
    assert f.spelling == "tán-aw"
    assert lex.card_fields("maayo", "good").spelling == "màáyo"
    assert lex.card_fields("tulo", "three").spelling == "tuló"


@pytest.mark.parametrize(("word", "english"), [("to", "that one (short for kadto)"), ("bus", "bus"), ("Day", "Miss")])
def test_a_spelling_that_only_repeats_the_word_is_left_blank(committed, word, english):
    # The owner's 'to' card (2026-11-16) read "to / to": the Spelling line under the
    # word says something only when Wolff marks it differently. 23 live cards repeated it.
    f = committed.card_fields(word, english)
    assert not isinstance(f, Miss) and f.spelling == "" and f.meaning


def test_a_marked_spelling_still_shows(committed):
    # the control: anha's line adds Wolff's marks, so it stays
    assert committed.card_fields("anha", "there (near you)").spelling == "ánhà"


# ── close meanings (the owner, 2026-10-18: "You need to allow synonyms or close meanings") ──
#
# The card's English and Wolff's gloss are matched in tiers: the same words
# first, then WordNet relations (a synonym, or a kind of it either way), then
# the card word's own definition. A whole-gloss match breaks a tie the root
# rule leaves. The relations are committed data (english_relations.json.gz);
# the control is the same lexicon with no relations, where these stay blank.


@pytest.fixture(scope="module")
def committed():
    return load_lexicon()


@pytest.fixture(scope="module")
def no_relations(committed):
    return committed.variant(relations=EnglishRelations.empty())


@pytest.mark.parametrize(
    ("word", "english", "spelling", "meaning"),
    [
        ("bagyo", "storm", "bágyo", "typhoon"),  # a typhoon is a kind of storm
        ("pusil", "gun", "pusíl", "firearm"),  # synonyms
        ("igsoon", "sibling", "igsôon", "sa inahan"),  # a brother is a kind of sibling; the card writes oo
        ("pako", "wing", "pakô", "wings"),  # plural
        ("ngipon", "tooth", "ngípon", "teeth"),  # irregular plural
        ("ligid", "tire", "ligíd", "wheel"),  # tire: "hoop that covers a wheel"
        ("uyab", "boyfriend, girlfriend", "uyáb", "girl or boy friend"),
        ("okay", "okay", "ókay", "O.K."),  # Wolff writes O.K. (and úkay; the card writes o)
    ],
)
def test_a_close_meaning_settles_the_entry(committed, no_relations, word, english, spelling, meaning):
    assert isinstance(no_relations.match(word, english), Miss)
    f = committed.card_fields(word, english)
    assert (f.spelling, f.meaning[: len(meaning)]) == (spelling, meaning)


def test_a_light_word_never_relates(committed):
    # WordNet lists "kind" with "like"; Wolff's búut is "want, would like to".
    assert committed.match("buotan", "kind; nice") == Miss("english-unmatched", ("bùútan",))


def test_a_light_word_never_relates_even_if_the_table_says_so(committed):
    # The builder keeps light words out of the table; the matcher does not
    # rely on that.
    rel = EnglishRelations(base={}, related={"like": frozenset({"kind"})}, defined_by={"nice": frozenset({"like"})})
    assert isinstance(committed.variant(relations=rel).match("buotan", "kind; nice"), Miss)


def test_the_same_words_outrank_a_relation(committed):
    # Relate 'three' to túlò's 'drip': the exact gloss still wins.
    rel = EnglishRelations(base={}, related={"drip": frozenset({"three"})}, defined_by={})
    assert committed.variant(relations=rel).card_fields("tulo", "three").spelling == "tuló"


@pytest.mark.parametrize(
    ("word", "english", "spelling"),
    [("kabayo", "horse", "kabáyò"), ("numero", "number", "numeró"), ("ihap", "count", "iháp")],
)
def test_a_whole_gloss_breaks_a_tie(committed, word, english, spelling):
    assert committed.card_fields(word, english).spelling == spelling


def test_a_tie_no_whole_gloss_settles_stays_ambiguous():
    # Two spellings whose glosses both hold 'child', neither as the whole gloss.
    def rec(head, hb, gloss):
        sense = {"pos": "n", "n": None, "cls": None, "gloss": gloss, "phrase": None, "ex": None}
        form = {"label": head, "wolff": head, "hb": hb, "short": [], "xref": None, "senses": [sense]}
        return {"id": head, "heads": [head], "text": f"{head} n {gloss}.", "forms": [form]}

    lex = WolffLexicon([rec("báta", "báta", "small child here"), rec("batá", "batá", "child over there")])
    assert lex.match("bata", "child") == Miss("ambiguous", ("báta", "batá"))


# tunatale-g1jh: Wolff entries spelled alike (kurti_2, kurti_3: both kórte) tied on the card's English
# and every tie-break above needs two spellings, so the first entry won silently. The owner's korte
# card (location: court) read 'court a girl'. wolff_entry_choice.tsv names the entry for each such word.
@pytest.mark.parametrize(
    ("word", "english", "entry", "meaning"),
    [
        ("korte", "court", "kurti_3", "court for ball games"),  # was kurti_2 'court a girl'
        ("bar", "bar", "bár_3", "cocktail lounge"),  # was bár_1 'bar examination'
        # right before only because the right entry came first; the table now says so
        ("bus", "bus", "bus_1", "bus"),
        ("banda", "band", "banda_2", "band of musicians"),
        ("tren", "train", "trín_1", "railway train"),
        ("to", "that (far from both of us)", "kadtu", "that (far from speaker and hearer)"),
    ],
)
def test_a_tie_between_entries_spelled_alike_takes_the_tables_entry(committed, word, english, entry, meaning):
    hit = committed.match(word, english)
    assert committed.entries[hit.entry]["id"] == entry
    assert committed.card_fields(word, english).meaning.startswith(meaning)


@pytest.mark.parametrize(("word", "english"), [("asawa", "wife"), ("gabii", "evening; night"), ("bag-o", "new")])
def test_an_entry_tied_with_its_own_addendum_is_no_tie(committed, word, english):
    """Wolff's addenda repeat an entry's id (asáwa at 1247 and 21068): the same word, not a homograph."""
    hit = committed.match(word, english)
    assert not isinstance(hit, Miss)
    assert (
        committed.entries[hit.entry]["id"]
        == committed.entries[
            min(
                h.entry
                for h in committed._hits(word)
                if committed.entries[h.entry]["id"] == committed.entries[hit.entry]["id"]
            )
        ]["id"]
    )


def _court(eid, gloss):
    sense = {"pos": "n", "n": None, "cls": None, "gloss": gloss, "phrase": None, "ex": None}
    form = {"label": "kurti", "wolff": "kurti", "hb": "kórte", "short": [], "xref": None, "senses": [sense]}
    return {"id": eid, "heads": ["kurti"], "text": f"{eid} n {gloss}.", "forms": [form]}


def test_a_tie_between_entries_spelled_alike_that_no_row_settles_is_ambiguous():
    """Loud, not dictionary order: the card gets nothing and the word is listed for the owner."""
    lex = WolffLexicon([_court("kurti_2", "court a girl"), _court("kurti_3", "law court")])
    assert lex.match("korte", "court") == Miss("ambiguous", ("kórte",))


def test_an_entry_choice_row_settles_a_tie_between_entries_spelled_alike():
    lex = WolffLexicon(
        [_court("kurti_2", "court a girl"), _court("kurti_3", "law court")], entry_choice={"korte": "kurti_3"}
    )
    assert lex.entries[lex.match("korte", "court").entry]["id"] == "kurti_3"


def test_an_entry_choice_row_naming_an_entry_the_word_does_not_reach_raises():
    with pytest.raises(ValueError, match="wolff_entry_choice: korte names kurti_9"):
        WolffLexicon([_court("kurti_2", "court a girl")], entry_choice={"korte": "kurti_9"})


def test_the_committed_entry_choice_table_loads():
    assert load_entry_choice()["korte"] == "kurti_3"


@pytest.mark.parametrize(("word", "english", "spelling"), [("tubig", "water", "túbig"), ("duol", "near", "dûol")])
def test_the_tie_break_comes_after_the_root_rule(committed, word, english, spelling):
    # Breaking ties by whole gloss before the root rule flipped these three to a
    # derived form's spelling, measured on the deck.
    assert committed.card_fields(word, english).spelling == spelling


def test_a_modern_sense_wolff_lacks_stays_blank(committed):
    # limón is 'hard candies' in Wolff; the card's lemon is not there.
    assert isinstance(committed.match("limon", "lemon"), Miss)


def test_english_tokens():
    assert english_tokens("O.K., I give agreement") == ["ok", "i", "give", "agreement"]
    assert english_tokens("the Teeth of saws") == ["teeth", "saws"]


def test_the_committed_relations():
    rel = EnglishRelations.load()
    assert "storm" in rel.related["typhoon"]
    assert {"brother", "sister"} <= set(rel.defined_by["sibling"])
    # One step down only: "person" -> "relative" -> "sibling" is too far.
    assert "sibling" not in rel.related["person"]
    assert rel.base["children"] == "child"
    # WordNet keeps 'teeth' as a word of its own, so it relates instead.
    assert "tooth" in rel.related["teeth"]
    assert "wheel" in rel.defined_by["tire"]
    assert not LIGHT_WORDS & set(rel.related)


# ── the course's letters, Wolff's marks (tunatale-h0q3.21) ──────────────────
#
# The card word is the course spelling, and 75 of the 662 live spelling lines
# had other letters: Wolff writes Spanish loans with i/u (Martes -> Mártis).
# The line keeps the card's letters and carries Wolff's stress, glottal and
# hyphen (a glottal stop after a consonant) onto them.


@pytest.mark.parametrize(
    ("card", "surface", "expected"),
    [
        ("lamesa", "lamísa", "lamésa"),
        ("Martes", "Mártis", "Mártes"),
        ("oras", "úras", "óras"),
        ("kauban", "kàóban", "kàúban"),  # the glottal and the stress both land
        ("siyudad", "syudád", "siyudád"),  # the card's glide spelling
        ("uyog", "úy-og", "úy-og"),  # Wolff's hyphen is a glottal stop: kept
        ("ting-init", "tinginít", "ting-inít"),  # the card's own hyphen: kept
        ("maayo", "màáyo", "màáyo"),
        ("Kumusta", "kumústa", "Kumústa"),
    ],
)
def test_the_line_keeps_the_cards_letters_and_wolffs_marks(card, surface, expected):
    assert onto_card(card, surface) == expected


def test_a_word_too_different_keeps_wolffs_spelling():
    assert onto_card("xyzzy", "bátà") == "bátà"


def test_a_stress_that_cannot_be_placed_keeps_wolffs_spelling():
    # 'bta' has no vowel for bátà's stress to sit on
    assert onto_card("bta", "bátà") == "bátà"


@pytest.mark.parametrize(
    ("word", "english", "spelling"),
    [
        ("lamesa", "table", "lamésa"),
        ("Martes", "Tuesday", "Mártes"),
        ("tulo", "three", "tuló"),
        ("bata", "child", "bátà"),
    ],
)
def test_a_cards_spelling_uses_its_own_letters(committed, word, english, spelling):
    assert committed.card_fields(word, english).spelling == spelling


# ── words Wolff prints but does not list (tunatale-h0q3.21) ────────────────
#
# 32 of the 79 cards with no entry are words Wolff prints in full, accented,
# in his examples (mainit -> maínit under ínit). The card takes that printed
# spelling; Meaning stays empty, because the example is under the ROOT's sense.


def test_a_word_printed_in_an_example_takes_that_spelling(lexicon):
    f = lexicon.card_fields("madawat", "be accepted")
    assert f.spelling == "madáwat"
    assert (f.meaning, f.verb) == ("", "")
    assert "<b>tán-aw</b>" in f.details  # the entry it is printed in
    assert "acceptable" in f.details  # and the example itself
    assert f.dictionary_entry.startswith('<div class="wolff-cite">') and "Mutan-aw kug sini" in f.dictionary_entry


def test_a_listed_word_is_never_also_attested(lexicon):
    listed = {letters_key(f["wolff"]) for r in lexicon.entries for f in r["forms"] if f["wolff"]}
    listed |= {letters_key(h) for r in lexicon.entries for h in r["heads"]}
    attested = {letters_key(strip_marks(a[0])) for r in lexicon.entries for a in r.get("attested", [])}
    assert attested and not attested & listed


def _attested_only(*spellings: tuple[str, int]) -> WolffLexicon:
    rec = {
        "id": "x",
        "heads": ["x"],
        "text": "x n thing.",
        "forms": [{"label": "x", "wolff": "x", "hb": "x", "short": [], "xref": None, "senses": []}],
        "attested": [[hb, n, "Ex.", "Example."] for hb, n in spellings],
    }
    return WolffLexicon([rec])


def test_the_printed_spelling_needs_nine_in_ten_attestations():
    assert _attested_only(("kinabúhì", 9), ("kinabúhi", 1)).card_fields("kinabuhi", "life").spelling == "kinabúhì"
    assert _attested_only(("kinabúhì", 5), ("kinabúhi", 5)).match("kinabuhi", "life") == Miss(
        "ambiguous", ("kinabúhì", "kinabúhi")
    )


@pytest.mark.parametrize(
    ("word", "english", "spelling"),
    [
        ("mainit", "warm", "màínit"),
        ("tindahan", "store", "tindáhan"),
        ("kinabuhi", "life", "kinabúhì"),
        ("serado", "closed", "serádo"),  # Wolff's sirádu, in the card's letters
    ],
)
def test_the_committed_lexicon_has_the_printed_words(committed, word, english, spelling):
    assert committed.card_fields(word, english).spelling == spelling


# ── 'ka' (the owner, 2026-10-18: "Ka being missing from the dictionary is sus") ──
#
# Two faults left the everyday 'you' blank. The prefix ka- matched the card
# word ka, because letters_key drops hyphens. And Wolff's "ka short for ikaw"
# was not followed to ikáw, because the sub-entry carries usage notes of its
# own, so 'you (singular)' was never compared with the card's English.


def test_ka_is_ikaw_s_short_form(committed):
    f = committed.card_fields("ka", "you (one person)")
    assert f.spelling == ""  # 'ka' repeats the word
    assert f.meaning.startswith("you (singular)")
    assert "Short form of <b>ikáw</b>" in f.details


def test_an_affix_matches_only_a_card_word_with_the_hyphen(committed):
    assert all(not h.surface.endswith("-") for h in committed._hits("ka"))
    assert any(h.surface == "ka-" for h in committed._hits("ka-"))


def test_a_short_form_keeps_its_notes_when_the_full_form_has_none(committed):
    # 'duy short for uduy': uduy gives no senses, so following it would throw
    # away duy's own note ('or unduy') and leave a hit with nothing to match on
    assert all(committed._senses(h) for h in committed._hits("duy"))


def test_a_homograph_with_no_gloss_is_not_listed(committed):
    # 'mu see ámù' lands on an entry with no senses: an empty line told nothing apart
    for english in ("you (plural)", "your; by you (one person)"):
        assert not re.search(r"<b>[^<]*</b> </li>", committed.card_fields("mo", english).details)


# The possessives are run-in heads inside their pronoun's paragraph ('átù {1}
# gen.' inside kita). Heads with an accent were not split off, so 'átù see kita'
# landed on kita's whole root and ato's card read "we, us (nominative)" (the
# owner, 2026-10-18).


@pytest.mark.parametrize(
    ("word", "english", "spelling", "meaning"),
    [
        ("ato", "our, ours (including you); by us", "átò", "gen.: our, by us"),
        ("imo", "your, yours (one person); by you", "ímo", "preposed gen.: your, by you"),
        ("ila", "their, theirs; by them", "íla", "preposed gen.: their, by them"),
        ("ako", "my, mine; by me", "ákò", "preposed gen.: me, my"),
    ],
)
def test_a_preposed_possessive_reads_its_own_sub_entry(committed, word, english, spelling, meaning):
    f = committed.card_fields(word, english)
    assert (f.spelling, f.meaning.split("; ")[0]) == (spelling, meaning)
    assert "nominative" not in f.meaning and not f.meaning.startswith(("we, us", "you (singular)", "they", "I, me"))


def test_the_pronoun_itself_keeps_its_own_meaning(committed):
    assert committed.card_fields("kita", "we (including you)").meaning.startswith("we, us (including person addressed")
    assert committed.card_fields("ako", "I").meaning.startswith("I, me")


# Wolff glosses a possessive with its case label alone ('átù {1} gen.') and
# leaves the English to the examples. His genitive is "my, by me" (nákù), so a
# bare label on a personal pronoun's entry reads as that pronoun's possessive
# and agent, for matching and on the card.


@pytest.mark.parametrize(
    ("word", "english", "meaning"),
    [
        ("nato", "our (including you); by us", "gen. form: our, by us"),
        # 'mu short for nímu' lands on 'nímu see ikaw', a pointer; the senses are ikaw's nímu
        ("mo", "your; by you (one person)", "gen. form: your, by you"),
        ("ko", "my; by me", "gen.: my, by me (= nákù)"),
    ],
)
def test_a_bare_case_label_reads_as_the_pronouns_possessive(committed, word, english, meaning):
    assert meaning in committed.card_fields(word, english).meaning.split("; ")


# Wolff has no form for a dative pronoun: 'kanákù see aku' lands on akó's
# root, so kanako's card read "I, me" (tunatale-h0q3.78). His own dative glosses
# ('kaníya dat.: him, her', 'kaníla dat.: them') are the pronoun's object form,
# so a kan- pointer onto a personal pronoun's root reads as that.


@pytest.mark.parametrize(
    ("word", "english", "meaning"),
    [
        ("kanako", "to me, for me; me", "dat.: me"),
        ("kanimo", "to you, for you (one person); you", "dat.: you"),
        ("kaniya", "to him / her, for him / her; him, her", "dat.: him, her"),
        ("kanato", "to us, for us (including you); us", "dat.: us"),
        ("kanamo", "to us, for us (not including you); us", "dat.: us"),
        ("kaninyo", "to you, for you (plural); you", "dat.: you"),
        ("kanila", "to them, for them; them", "dat.: them"),
    ],
)
def test_a_dative_pronoun_reads_as_its_object_form(committed, word, english, meaning):
    assert committed.card_fields(word, english).meaning == meaning


def test_a_pointer_onto_a_pronoun_that_is_not_a_dative_keeps_the_roots_senses(committed):
    # 'nákù see aku' has a form of its own under aku; 'ako' is the root itself
    assert committed.card_fields("ako", "I").meaning.startswith("I, me")


def test_a_preposed_genitive_named_from_its_pronoun_reads_as_that_possessive(committed):
    # íya is its own entry, 'preposed gen. form from siya': no 'his / her' until siya's is read
    meaning = committed.card_fields("iya", "his, her, hers; by him / her").meaning
    assert meaning.split("; ")[0] == "preposed gen. form: his, her, by him or her"


def test_a_genitive_named_from_a_word_that_is_not_a_pronoun_is_left_alone():
    lex = WolffLexicon(
        [
            {
                "id": "balay",
                "heads": ["balay"],
                "forms": [_form("balay", "baláy", glosses=("house",))],
                "text": "balay house.",
            },
            {
                "id": "ila",
                "heads": ["íla"],
                "forms": [_form("íla", "íla", glosses=("preposed gen. form from balay",))],
                "text": "íla preposed gen. form from balay.",
            },
            {
                "id": "ula",
                "heads": ["úla"],
                "forms": [_form("úla", "úla", glosses=("preposed gen. form from zzz",))],
                "text": "úla preposed gen. form from zzz.",
            },
        ]
    )
    assert lex.card_fields("ila", "of the house").meaning == "preposed gen. form from balay"
    assert lex.card_fields("ula", "of zzz").meaning == "preposed gen. form from zzz"


def test_a_kan_pointer_onto_a_word_that_is_not_a_pronoun_keeps_its_senses():
    lex = WolffLexicon(
        [
            {
                "id": "balay",
                "heads": ["balay"],
                "forms": [_form("balay", "baláy", glosses=("house",))],
                "text": "balay house.",
            },
            {
                "id": "kanubalay",
                "heads": ["kanubalay"],
                "forms": [_form("kanubalay", "kanubaláy", xref=["see", "balay"])],
                "text": "kanubalay see balay.",
            },
            {
                "id": "bbalay",
                "heads": ["bbalay"],
                "forms": [_form("bbalay", "bbaláy", xref=["see", "balay"])],
                "text": "bbalay see balay.",
            },
        ]
    )
    # kan- onto a root that is no pronoun, and a pointer that is no kan- at all
    assert lex.card_fields("kanubalay", "house").meaning == "house"
    assert lex.card_fields("bbalay", "house").meaning == "house"


def test_a_case_label_on_a_word_that_is_not_a_pronoun_is_left_alone():
    entries = [
        {
            "id": "balay",
            "heads": ["balay"],
            "forms": [
                {
                    "label": "balay",
                    "wolff": "balay",
                    "hb": "baláy",
                    "short": [],
                    "xref": None,
                    "senses": [
                        {"pos": "n", "n": None, "cls": None, "gloss": "house", "phrase": None, "ex": None},
                        {"pos": None, "n": None, "cls": None, "gloss": "gen.", "phrase": None, "ex": None},
                    ],
                },
            ],
            "text": "balay n house. gen.",
        }
    ]
    lex = WolffLexicon(entries)
    assert lex.card_fields("balay", "house").meaning == "house; gen."


def test_the_third_person_reads_both_genders():
    lex = WolffLexicon(
        [
            {
                "id": "siya",
                "heads": ["siya"],
                "forms": [
                    {
                        "label": "siya",
                        "wolff": "siya",
                        "hb": "siyá",
                        "short": [],
                        "xref": None,
                        "senses": [
                            {"pos": None, "n": None, "cls": None, "gloss": "he, she", "phrase": None, "ex": None}
                        ],
                    },
                    {
                        "label": "íya",
                        "wolff": "íya",
                        "hb": "íya",
                        "short": [],
                        "xref": None,
                        "senses": [
                            {"pos": None, "n": "1", "cls": None, "gloss": "preposed gen.", "phrase": None, "ex": None}
                        ],
                    },
                ],
                "text": "siya he, she. íya {1} preposed gen.",
            }
        ]
    )
    assert lex.card_fields("iya", "his").meaning == "preposed gen.: his, her, by him or her"


def _form(label, hb, xref=None, glosses=()):
    senses = [{"pos": None, "n": None, "cls": None, "gloss": g, "phrase": None, "ex": None} for g in glosses]
    return {"label": label, "wolff": label, "hb": hb, "short": [], "xref": xref, "senses": senses}


def test_a_short_form_keeps_its_notes_when_the_pointer_chain_ends_empty():
    # 'duy short for uduy', and uduy is a head that gives no senses and points
    # nowhere further: duy's own note is all there is to show.
    lex = WolffLexicon(
        [
            {
                "id": "duy",
                "heads": ["duy"],
                "forms": [_form("duy", "duy", ["short for", "uduy"], ["or unduy"])],
                "text": "",
            },
            {"id": "uduy", "heads": ["uduy"], "forms": [_form("uduy", "údoy")], "text": ""},
        ]
    )
    assert lex.card_fields("duy", "or unduy").meaning == "or unduy"


def test_a_pointer_chain_stops_after_two_hops():
    # a see b, b see c, c see d: following past _POINTER_HOPS would loop on a cycle.
    lex = WolffLexicon(
        [
            {"id": w, "heads": [w], "forms": [_form(w, w, ["see", nxt])], "text": ""}
            for w, nxt in (("aa", "bb"), ("bb", "cc"), ("cc", "aa"))
        ]
    )
    fields = lex.card_fields("aa", "anything")  # returns rather than recursing forever
    assert fields.meaning == ""


# A card gloss naming two senses ('I; my, mine') leads with the card's own: the
# subject card of a pronoun with a second-sense note names both because its
# recognition side shows the bare word (R2). Matched whole, the second sense can
# outscore the first, and on 2026-10-19 the refresh would have spelled ako 'I'
# as ákò with "preposed gen." The first sense is tried alone first.


@pytest.mark.parametrize(
    ("word", "english", "spelling", "meaning"),
    [
        ("ako", "I; my, mine", "akó", "I, me"),
        ("mo", "you (plural); your (one person)", "", "you (plural)"),  # "mo" repeats the word
        ("kita", "see; we (including you)", "kítà", "see"),  # the verb card is the verb
    ],
)
def test_the_first_sense_of_a_two_sense_gloss_leads(committed, word, english, spelling, meaning):
    f = committed.card_fields(word, english)
    assert (f.spelling, f.meaning.split("; ")[0]) == (spelling, meaning)


def test_a_first_sense_that_settles_nothing_falls_back_to_the_whole_gloss(committed):
    # 'gen.: my, by me' answers the second sense; 'xyzzy' alone settles nothing
    assert committed.card_fields("ko", "xyzzy; my, by me").meaning == committed.card_fields("ko", "my, by me").meaning


# ── palihug (the owner, 2026-10-19: "palihug isn't getting a good definition") ──
#
# Wolff's entry is "palíhug see *líhug". The star marks a root that is never
# said bare, and the pointer kept it, so it looked for a head '*lihug' and the
# card got no Meaning. Under the root, his senses open on the affix they belong
# to ('pa-') and point at another affix's form ('= -in-'): neither is a meaning.


def test_a_pointer_to_a_starred_root_is_followed(committed):
    f = committed.card_fields("palihug", "please")
    assert f.meaning.startswith("please; work bee")
    assert "pa-" not in f.meaning.split("; ") and "= -in-" not in f.meaning


def test_a_see_pointer_to_a_root_names_the_root_not_a_short_form(committed):
    details = committed.card_fields("palihug", "please").details
    assert "Also" not in details
    assert "From the root <b>lihóg</b> please" in details
    assert "<li>pa-</li>" not in details and "= -in-" not in details


def test_a_starred_pointer_to_a_sub_entry_reads_as_before(committed):
    """amahan see *ama: the sub-entry amahán was found directly all along."""
    f = committed.card_fields("amahan", "father")
    assert f.meaning.startswith("father")
    assert "Also" not in f.details
    assert "From the root <b>amá</b>" in f.details


def test_a_see_pointer_to_a_full_word_is_still_a_short_form(committed):
    """'ta' points at kita with 'see' too, but kita is a word said bare: ta is
    short for it, and only a starred root is where a word comes from."""
    details = committed.card_fields("ta", "we (including you)").details
    assert "Short form of <b>kitá</b>" in details
    assert "From the root <b>kitá</b>" not in details


# ── decoded forms (the owner, 2026-10-23: option A of the kabalo page) ──
#
# kabalo 'can' is ka- + baló 'know', a form Wolff never writes out. His only
# kabálo is bálu's 'feeling of shame', and the lookup took it on its letters
# alone (card 841). A hand row in wolff_decoded.tsv points the card at the
# sub-entry that carries the sense: hibaló 'know s.t., how to do s.t.'.


def test_a_decoded_form_reads_the_sub_entry_its_hand_row_names(committed):
    f = committed.card_fields("kabalo", "can")
    assert f.spelling == "kabaló"
    assert f.meaning.endswith("Wolff, under hibaló: know s.t., how to do s.t.; take care of a problem</div>")
    assert "Stative · maka-/naka-" in [r.label for r in _rows(f.verb)]
    assert f.details.startswith(
        "<div>Not written out in Wolff: <b>ka-</b> + <b>baló</b>. He gives the meaning under <b>hibaló</b>."
        " His example writes the full form kahibaló.</div>"
        "<div>From the root <b>baló</b> I don’t know</div>"
    )
    assert "<i>Kahibaló ka bang molangóy?</i> Do you know how to swim?" in f.details
    # the homograph it was mistaken for is still named, as the one not to confuse it with
    assert "<li><b>kabálo</b> feeling of shame and hurt for not being given s.t</li>" in f.details
    assert "<p>balu I don’t know." in f.dictionary_entry and "bálu_2" not in f.dictionary_entry


def test_without_its_hand_row_kabalo_reads_the_shame_entry(committed):
    # the control: the same lexicon with no hand rows is what card 841 showed
    bare = committed.variant(decoded=())
    f = bare.card_fields("kabalo", "can")
    assert (f.spelling, f.meaning) == ("kabálo", "feeling of shame and hurt for not being given s.t")


def test_every_hand_row_names_a_sub_entry_that_exists(committed):
    rows = load_decoded()
    assert rows and all(letters_key(r.word) == letters_key(r.spelling) for r in rows)
    for r in rows:
        assert committed.match(r.word, "").decoded == r  # a Miss has no .decoded


def test_a_hand_row_naming_a_missing_sub_entry_is_refused(committed):
    row = Decoded("kabalo", "kabaló", "balu", "no-such-label", "ka-", "")
    with pytest.raises(ValueError, match="no-such-label"):
        committed.variant(decoded=[row])


# ── variant: the same entries with other relations or hand rows ───────────────────────
#
# Tests rebuilt the committed lexicon to change one input, and each rebuild redid
# the affix decoder and the entry index (~0.8 s CPU under coverage), which put
# them at the per-test CPU budget. A variant shares what the entries alone decide.


def test_a_variant_with_other_relations_answers_as_a_fresh_build(lexicon):
    rel = EnglishRelations(base={}, related={"see": frozenset({"watch"})}, defined_by={})
    fresh = WolffLexicon(lexicon.entries, relations=rel)
    variant = lexicon.variant(relations=rel)
    assert variant.relations is rel and variant.entries == lexicon.entries
    for word, english in [("tan-aw", "watch"), ("tan-aw", "watch; look"), ("libro", "book")]:
        assert variant.match(word, english) == fresh.match(word, english)
        assert variant.card_fields(word, english) == fresh.card_fields(word, english)


def test_a_variant_keeps_what_it_is_not_given(committed):
    same = committed.variant()
    assert same.relations is committed.relations
    row = load_decoded()[0]
    assert same.match(row.word, "").decoded == row


def test_a_variant_does_not_change_its_source(committed):
    committed.variant(decoded=())
    row = load_decoded()[0]
    assert committed.match(row.word, "").decoded == row


# ── a two-form card's Spelling line (the owner, 2026-10-23: "It just says manong in the
# pronunciation line. No nong.") ──────────────────────────────────────────────
#
# A card front may carry the short form ('dili, di', tunatale-0iri). Its Spelling
# line marks every form that is the same dictionary word, each with its own
# marks: Wolff's short forms carry theirs (unyà, short form nyà).


@pytest.mark.parametrize(
    ("front", "english", "spelling"),
    [
        ("manong, nong", "title for an elder brother; older man", "manóng, nong"),
        ("dili, di", "no; not", "dílì, dì"),
        ("unya, nya", "later; then", "unyâ, nyà"),
        ("inday, day", "Inday", "índay, day"),
    ],
)
def test_a_two_form_card_spells_both_forms(committed, front, english, spelling):
    assert committed.card_fields(front, english).spelling == spelling


def test_a_phrase_front_does_not_take_a_second_words_spelling(committed):
    """'Oo, salamat' is two words, not two spellings of one: only forms of the card's
    own dictionary word join its Spelling line."""
    one = committed.card_fields("oo", "yes").spelling
    assert committed.card_fields("oo, salamat", "yes").spelling == one


# ── a tie of spellings that differ only by a hyphen (the owner, 2026-10-23:
# "ig-igaw really doesn't have a Wolff definition?") ─────────────────────────


def test_the_cards_hyphen_breaks_a_tie_inside_one_entry(committed):
    """Wolff writes 'cousin' ig-ágaw, and igágaw inside its 'first cousin' sub-entries:
    one entry, two spellings. The card word's own hyphen picks ig-ágaw."""
    f = committed.card_fields("ig-agaw", "cousin")
    assert f.spelling == "ig-ágaw"
    assert "cousin" in f.meaning


def test_a_one_entry_tie_the_hyphen_cannot_settle_stays_ambiguous():
    """The control: two sub-forms of one entry, neither hyphenated, still ask."""

    def form(label, hb, gloss):
        sense = {"pos": "n", "n": None, "cls": None, "gloss": gloss, "phrase": None, "ex": None}
        return {"label": label, "wolff": label, "hb": hb, "short": [], "xref": None, "senses": [sense]}

    rec = {
        "id": "zz",
        "heads": ["zz"],
        "text": "zz n thing.",
        "forms": [
            form("zz", "zz", "thing"),
            form("báta", "báta", "small child here"),
            form("batá", "batá", "child over there"),
        ],
    }
    assert WolffLexicon([rec]).match("bata", "child") == Miss("ambiguous", ("báta", "batá"))


# ── stress by rule for a suffixed word Wolff lacks (the owner, 2026-10-23: "Can words
# like kapehan get pronunciation marks via rules?") ─────────────────────────────
#
# A word no entry lists and no example prints got no Spelling line. When the
# affix decoder's best analysis of it (ranked by the card's English) carries a
# suffix, the stress goes on the next-to-last syllable: Wolff's §5.11 placement,
# which matched his printed suffixed forms 4,839/4,896 (tunatale-h0q3.28). A
# prefix-only word stays blank: its stress follows the root, and picking the
# wrong homograph root (tulu 'three' vs túlù 'drip') moves it.


@pytest.mark.parametrize(
    ("word", "english", "spelling"),
    [
        ("kapehan", "coffee shop", "kapéhan"),  # kape 'coffee' + -an; the root's own stress is kápe
        ("orasan", "clock", "orásan"),
        ("amihanan", "north", "amihánan"),
        ("habagatan", "south", "habagátan"),
        ("sakyanan", "vehicle", "sakyánan"),  # -anan, and the root's vowel drops (sakay)
        ("barangay", "village district", "barángay"),
        ("kasiyaman", "ninety", "kasiyáman"),  # ka-an
        ("kapolisan", "police", "kapolísan"),
        ("kalim-an", "fifty", "kalím-an"),  # the card's hyphen (a glottal stop) stays
        ("tinun-an", "student", "tinún-an"),  # -in- + -an
    ],
)
def test_a_suffixed_word_wolff_lacks_is_stressed_by_rule(committed, word, english, spelling):
    assert committed.match(word, english) == Miss("not-in-dictionary", ())
    f = committed.card_fields(word, english)
    assert isinstance(f, CardFields)
    assert f.spelling == spelling


def test_a_rule_made_spelling_says_so(committed):
    f = committed.card_fields("kapehan", "coffee shop")
    assert f.details.startswith("<div>Not listed in Wolff: stressed by rule")
    # nothing is claimed from an entry: no meaning, no verb line, no dictionary text
    assert (f.meaning, f.verb, f.dictionary_entry) == ("", "", "")


@pytest.mark.parametrize(
    ("word", "english"),
    [
        ("pagpatay", "murder"),  # pag- alone: the root decides the stress
        ("himutang", "be located"),  # hiN- alone
        ("kompyuter", "computer"),  # no analysis at all
        ("Huwebes", "Thursday"),
    ],
)
def test_a_word_with_no_suffix_stays_blank(committed, word, english):
    assert committed.card_fields(word, english) == Miss("not-in-dictionary", ())
    assert committed.by_rule(word, english) is None


def test_a_printed_spelling_outranks_the_rule(committed):
    # Wolff prints kinabúhì (ka- + -in- + búhì + -i); the rule would not see the glottal stop
    assert committed.card_fields("kinabuhi", "life").spelling == "kinabúhì"


@pytest.mark.slow(reason="decodes every suffixed form Wolff prints, across the whole lexicon")
def test_the_rule_agrees_with_wolffs_printed_suffixed_words(committed):
    """The rule against one in 25 of the words Wolff prints in an example (letters only in,
    his marks out). Measured on all 15,444 when the rule was made: 96% exact,
    marks included, where it gives a spelling at all.

    Each word's own hash picks it. Every 25th of the sorted list moved the whole sample when
    one word left it: on one lexicon the six starts measured ran 94.3% to 98.1% (2026-12-22,
    tunatale-qqls), so 95% of some 190 words was the sample's luck. The bar is 96% less two
    standard errors."""
    every = {hb for rec in committed.entries for hb, *_ in rec.get("attested", ())}
    printed = sorted(hb for hb in every if zlib.crc32(hb.encode()) % 25 == 0)
    pairs = [(hb, committed.by_rule(strip_marks(hb))) for hb in printed]
    ruled = [(hb, got) for hb, got in pairs if got is not None]
    right = sum(unicodedata.normalize("NFC", hb) == unicodedata.normalize("NFC", got) for hb, got in ruled)
    assert len(ruled) > 150
    assert right / len(ruled) >= 0.93, [p for p in ruled if p[0] != p[1]][:20]


def test_a_root_with_no_consonant_gives_no_rule(committed):
    """aa 'hey' (card 802): the decoder's best reading was the suffix entry -a + -a, then
    á + -a, and the rule wrote âa. No word Wolff prints has a top root with no consonant,
    so refusing one costs no right answer (measured 2026-10-24, tunatale-h0q3.29)."""
    assert committed.by_rule("aa", "hey") is None
    assert committed.card_fields("aa", "hey") == Miss("not-in-dictionary", ())


@pytest.mark.parametrize(
    ("word", "spelling"),
    [
        ("duwaan", "duwâan"),  # Wolff's combining form duwa-, spelled like a prefix
        ("kwaa", "kwâa"),  # kwa-
        ("niyay", "níyay"),  # a one-letter root that has a consonant
    ],
)
def test_a_root_spelled_as_an_affix_still_takes_the_rule(committed, word, spelling):
    # the control: refusing every root written with a hyphen would lose these, which
    # Wolff prints exactly as the rule spells them
    assert committed.by_rule(word) == spelling


@pytest.mark.parametrize(
    ("word", "english", "subject"),
    [
        ("delikado", "dangerous", "what causes it"),  # [B12; b5]
        ("kalma", "calm", "what causes it"),  # [B; a12]: makakalma 'soothe'
        ("hibalo", "know", "the one it happens to"),  # [B1236; b]: B3 'come to know'
    ],
)
def test_a_verb_of_state_says_who_its_maka_belongs_to(committed, word, english, subject):
    # Wolff §7.12 (class B maka- 'cause s.t. to become') against §7.121 (B3 'become')
    rows = _rows(committed.card_fields(word, english).verb)
    (maka,) = [r for r in rows if r.label == "Stative · maka-/naka-"]
    assert maka.subject == subject


# ── the verb, one row per affix (tunatale-h0q3.31; the owner approved the mockup
# https://claude.ai/artifact/HiSVj2PmJoiiGYgkaezEgG on 2026-10-27) ─────────────────────
#
# The kind of verb in words; one row per affix, named by its row in the owner's affix
# chart (trigger · aspect), with the forms on this word marked "not begun" / "begun",
# what the affix means here and who the subject is; short forms; the general i- dimmed
# at the bottom; a noun or adjective's verb use labelled "Also a verb"; rows grouped by
# sense when Wolff gives senses different affixes; an inflected card word leads with its
# own reading and its row is marked. Prefix forms are the prefix plus the word's own
# spelling; a suffix form appears only as Wolff prints it (the generator's first guess
# for hibalu + -an is hibad-an, and a wrong spelling is worse than none).

_TR = re.compile(r'<tr class="([^"]*)">(.*?)</tr>')
_TRIGGER = re.compile(r'<td colspan="3"><b>(.*?)</b> · subject: (.*?)</td>')
_CELLS = re.compile(r'<td><b>(.*?)</b>(?:<div class="wolff-role">(.*?)</div>)?</td><td>(.*?)</td><td>(.*?)</td>')
_EXAMPLE = re.compile(
    r'<td colspan="3"><details><summary>Example</summary>'
    r'<div class="wolff-ceb">(.*?)</div><div class="wolff-en">(.*?)</div></details></td>'
)


class _VRow(NamedTuple):
    cls: str  # "", "wolff-here" or "wolff-dim"
    label: str  # the row's name in the owner's chart: its trigger, then its own head
    role: str  # what the affix means here
    not_begun: str  # the cell as rendered, short form included
    begun: str
    subject: str  # from the trigger row above it
    example: tuple[str, str] | None  # (Cebuano, English) folded under it


def _rows(verb: str) -> list[_VRow]:
    """Each affix row of the Verb field's tables, in order, with the trigger it sits under."""
    rows: list[_VRow] = []
    trigger = subject = ""
    for m in _TR.finditer(verb):
        cls, body = m.group(1), m.group(2)
        if cls == "wolff-trigger":
            trigger, subject = _TRIGGER.fullmatch(body).groups()
        elif cls == "wolff-ex":
            rows[-1] = rows[-1]._replace(example=_EXAMPLE.fullmatch(body).groups())
        else:
            head, role, not_begun, begun = _CELLS.fullmatch(body).groups()
            label = " · ".join(filter(None, [trigger, head]))
            rows.append(
                _VRow(cls.removeprefix("wolff-row").strip(), label, role or "", not_begun, begun, subject, None)
            )
    return rows


def test_a_verb_of_state_says_so_and_its_maka_comes_to_be(committed):
    f = committed.card_fields("hibalo", "know")
    assert f.verb.startswith('<div class="wolff-kind">Verb of state: it happens to someone; nobody does it.</div>')
    rows = _rows(f.verb)
    assert [r.label for r in rows] == [
        "Stative · ma-/na-",
        "Stative · maka-/naka-",
        "Circumstance · -an/gi-an",
        "Instrument · i-/gi-",
    ]
    ma, maka, an, i = rows
    assert (ma.not_begun, ma.begun) == ("mahibaló", "nahibaló")
    assert ma.example == ("Akóy mahibaló sa tanán.", "I’ll take care of everything.")
    # hibalu is B3 (Wolff §7.121): maka- is 'become', its subject the one it happens to
    assert (maka.not_begun, maka.begun) == ('makahibaló<div class="wolff-short">short kahibaló</div>', "nakahibaló")
    assert (maka.role, maka.subject) == ("come to be so", "the one it happens to")
    # a question keeps its own mark: no full stop after it
    assert maka.example == ("Kahibaló ka bang molangóy?", "Do you know how to swim?")
    assert (an.not_begun, an.begun) == ("", "")  # Wolff prints no -an form of it in an example
    assert [r.cls for r in rows] == ["", "", "", "wolff-dim"]  # the general i-, dimmed, last
    assert "Who is the subject" not in f.details  # each row says it now


def test_an_adjectives_verb_use_is_labelled_and_its_maka_is_the_cause(committed):
    f = committed.card_fields("delikado", "dangerous")
    assert f.verb.startswith(
        '<div class="wolff-kind">Also a verb: be unsafe, in danger. '
        "Verb of state: it happens to someone; nobody does it.</div>"
    )
    rows = {r.label: r for r in _rows(f.verb)}
    assert (rows["Stative · ma-/na-"].not_begun, rows["Stative · ma-/na-"].begun) == ("madelikádo", "nadelikádo")
    # [B12; b5]: no 3, so maka- is 'cause to become' (Wolff §7.12), its subject the cause
    maka = rows["Stative · maka-/naka-"]
    assert (maka.role, maka.subject) == ("cause to become so", "what causes it")
    assert rows["Stative · magka-/nagka-"].role == "become more and more so"
    # the verb's gloss moved to its label, so the Meaning keeps the adjective's
    assert "be unsafe" not in f.meaning and f.meaning.startswith("perilous, in danger")


def test_senses_with_their_own_affixes_get_their_own_group(committed):
    f = committed.card_fields("tan-aw", "look, watch")
    assert f.verb.startswith('<div class="wolff-kind">Action verb: someone does it.</div>')
    heads = re.findall(r'<div class="wolff-h">(.*?)</div>', f.verb)
    # 'wait and see' [a12] adds no affix the first group lacks, so it gets no group
    assert heads == ["see, look at; size up, form an opinion on s.t.; look after", "see in s.o."]
    first, second = f.verb.split('<div class="wolff-h">see in s.o.</div>')
    labels = [r.label for r in _rows(first)]
    assert labels == [
        "Agent · perfective · mo-/mi-",
        "Agent · progressive · mag-/nag-",
        "Agent · potential · maka-/naka-",
        "Patient · -on/gi-",
        "Circumstance · -an/gi-an",
        "Circumstance · by accident · hi-an",
        "Instrument · i-/gi-",
    ]
    rows = {r.label: r for r in _rows(first)}
    mo = rows["Agent · perfective · mo-/mi-"]
    assert (mo.not_begun, mo.begun) == ("motán-aw", "mitán-aw")
    assert mo.example[0] == "Motán-aw kog siné karóng gabîi."
    assert (mo.role, mo.subject) == ("do it", "the one doing it")
    # a suffix form Wolff prints is used, and the begun gi- form is the prefix's
    assert (rows["Patient · -on/gi-"].not_begun, rows["Patient · -on/gi-"].begun) == ("tan-áwon", "gitán-aw")
    (see_in,) = _rows(second)
    assert see_in.label == "Circumstance · potential · ma-an/na-an"
    assert see_in.begun == "natan-awán"


def test_an_inflected_card_word_leads_with_its_own_reading(committed):
    f = committed.card_fields("kabalo", "can")
    assert f.meaning == (
        "<b>kabaló</b> = ka- (short for maka-/naka-) + baló: know (how to); “can” + a verb"
        '<div class="wolff-under">Wolff, under hibaló: know s.t., how to do s.t.; take care of a problem</div>'
    )
    (here,) = [r for r in _rows(f.verb) if r.cls == "wolff-here"]
    assert here.label == "Stative · maka-/naka-"
    assert here.not_begun == 'makahibaló<div class="wolff-short">short kahibaló, kabaló ← this card</div>'


def test_a_nouns_verb_use_is_labelled_and_its_i_is_its_own(committed):
    f = committed.card_fields("lungon", "coffin")
    assert f.meaning == "coffin"
    assert f.verb.startswith(
        '<div class="wolff-kind">Also a verb: bury in a coffin, as opposed to other modes of burial.</div>'
    )
    rows = _rows(f.verb)
    # [c1]: i- is this verb's own (what is moved: the body), not the general one
    assert [(r.cls, r.label) for r in rows] == [
        ("", "Instrument · i-/gi-"),
        ("", "Patient · -on/gi-"),
        ("", "Circumstance · -an/gi-an"),
    ]
    assert rows[0].subject == "what is moved or conveyed"


@pytest.mark.parametrize(
    ("codes", "kinds"),
    [
        (["A; ab2"], ["Action verb: someone does it."]),
        (["B1236; b"], ["Verb of state: it happens to someone; nobody does it."]),
        (["C; c6"], ["Mutual action: done together."]),
        (["APB; a2"], ["Action verb: someone does it.", "Verb of state: it happens to someone; nobody does it."]),
        (["c1"], []),
        (["A", "A; b"], ["Action verb: someone does it."]),
    ],
)
def test_the_kind_of_verb_comes_from_its_capital_classes(codes, kinds):
    from app.plugins.languages.ceb.wolff_cards import verb_kinds

    assert verb_kinds(codes) == kinds


def test_one_affix_in_two_senses_with_two_subjects_gets_a_row_in_each(committed):
    # The owner's stress test (card 45): oras takes mo- as a doer ('time s.t.', [A]) and as
    # the one it happens to ('get to be [time]', [B256]). Dropping a repeated affix lost the second.
    f = committed.card_fields("oras", "hour, time")
    first, second = f.verb.split('<div class="wolff-h">be an hour, take an hour</div>')
    assert "Agent · perfective · mo-/mi-" in [r.label for r in _rows(first)]
    assert [r.label for r in _rows(second)] == ["Stative · mo-/mi-", "Stative · ma-/na-"]
    assert _rows(second)[0].role == "come into the state, become so"


def test_a_printed_an_form_gives_its_begun_gi_an_form(committed):
    # Wolff prints agwadáhan, not giagwadáhan: gi- on the printed form is the begun one
    rows = {r.label: r for r in _rows(committed.card_fields("agwada", "fetch water").verb)}
    an = rows["Circumstance · -an/gi-an"]
    assert (an.not_begun, an.begun) == ("agwadáhan", "giagwadáhan")


# ── the printed forms, found without decoding every token (tunatale-h0q3.41) ─────────
# A new verb's card cost 0.4-0.65 s: _printed_forms ran the whole affix decoder on every
# token of the entry's examples (~40), and decode tries every root of similar length.
# A token can only land in a row if a printed-slot affix on this form's root spells it,
# so the method now asks that first and decodes only the tokens that pass.


def _printed_forms_by_full_analysis(lex: WolffLexicon, ei: int, fi: int) -> list:
    """The method before tunatale-h0q3.41: every token through affixes.analyse."""
    rec = lex.entries[ei]
    form = rec["forms"][fi]
    root = letters_key(form["wolff"] or "")
    texts = [s["ex"][0] for s in form["senses"] if s["ex"]] + [a[0] for a in rec.get("attested", ())]
    out = []
    for tok in dict.fromkeys(t.lower() for text in texts for t in _TOKEN.findall(text)):
        found = affixes.analyse(tok, lex._decoder, "")
        if found and letters_key(found[0].root) == root and found[0].affix in _PRINTED_SLOT:
            out.append((_PRINTED_SLOT[found[0].affix], tok))
    return out


@pytest.mark.slow(reason="decodes every token of ~30 verb entries the old, slow way, as the reference")
def test_the_printed_forms_are_the_full_decoders(committed):
    """Every 500th verb form of the committed lexicon. The whole lexicon (15,258 verb
    forms) was swept once when the filter was made: identical on every one."""
    verbs = [
        (ei, fi)
        for ei, rec in enumerate(committed.entries)
        for fi, form in enumerate(rec["forms"])
        if any(s["pos"] == "v" for s in form["senses"])
    ][::500]
    assert len(verbs) > 25
    got = {(ei, fi): committed._printed_forms(ei, fi) for ei, fi in verbs}
    assert sum(map(len, got.values())) > 5  # the sample has rows to agree on
    assert got == {(ei, fi): _printed_forms_by_full_analysis(committed, ei, fi) for ei, fi in verbs}


def test_a_new_verbs_printed_forms_decode_only_the_tokens_its_root_can_spell(committed):
    """kaon: 68 decodes before (one per token of its examples), for one printed form."""
    hit = committed.match("kaon", "eat")
    before = affixes._decoded.cache_info()
    out = committed._printed_forms(hit.entry, hit.form)
    after = affixes._decoded.cache_info()
    assert out == [(("hi-an", 0), "hikán-an")]
    assert (after.hits + after.misses) - (before.hits + before.misses) <= 3


# ── the verb as a table (tunatale-iiwm.7; the owner chose layout B3 on 2026-10-28,
# https://claude.ai/artifact/BNYg64G6TGe8xMaL4QB7qB) ─────────────────────────────────
# One table per sense, so the not-begun and begun columns line up across triggers; a
# trigger row says the subject once; each example folds under the row whose form it uses.


def test_a_sense_is_one_table_whose_columns_are_not_begun_and_begun(committed):
    f = committed.card_fields("pasaylo", "forgive")
    assert f.verb.count('<table class="wolff-verb">') == 1
    assert "<thead><tr><th></th><th>not begun</th><th>begun</th></tr></thead>" in f.verb
    # two senses with their own affixes, two tables
    assert committed.card_fields("hatod", "take someone somewhere").verb.count('<table class="wolff-verb">') == 2


_FORMS_OPEN = '<details class="dict wolff-forms"><summary>Verb forms</summary>'


@pytest.mark.parametrize(
    ("word", "english"), [("pasaylo", "forgive"), ("hatod", "take someone somewhere"), ("tan-aw", "look, watch")]
)
def test_the_verb_tables_fold_under_one_closed_verb_forms_disclosure(committed, word, english):
    """The owner found the open table too big (tunatale-lvqq): the kind line stays in view,
    and every sense heading and table sits inside one closed disclosure after it."""
    f = committed.card_fields(word, english)
    kind, sep, rest = f.verb.partition(_FORMS_OPEN)
    assert sep, f.verb[:200]
    assert kind.startswith('<div class="wolff-kind">') and kind.endswith("</div>")
    assert "<table" not in kind and "wolff-h" not in kind
    assert rest.endswith("</table></details>")
    assert f.verb.count(_FORMS_OPEN) == 1
    assert rest.count("<table") == f.verb.count("<table") >= 1
    # closed: the forms open on a tap, never on their own
    assert " open" not in f.verb.split("<summary>Verb forms")[0].rsplit("<details", 1)[1]


def test_a_verb_whose_senses_print_no_affixes_gets_no_empty_verb_forms(committed):
    # Wolff prints no affix class for pangatribír's verb sense: there are no forms to fold
    f = committed.card_fields("pangatribír", "touch something one has no business touching")
    assert "Verb forms" not in f.verb and "<details" not in f.verb


def test_a_trigger_row_says_the_subject_once_for_the_rows_under_it(committed):
    f = committed.card_fields("pasaylo", "forgive")
    assert re.findall(r'<tr class="wolff-trigger">(.*?)</tr>', f.verb) == [
        '<td colspan="3"><b>Agent</b> · subject: the one doing it</td>',
        '<td colspan="3"><b>Patient</b> · subject: what it is done to</td>',
    ]
    assert [(r.label, r.role, r.not_begun, r.begun) for r in _rows(f.verb)] == [
        ("Agent · perfective · mo-/mi-", "do it", "mopasáylo", "mipasáylo"),
        ("Agent · progressive · mag-/nag-", "be doing it", "magpasáylo", "nagpasáylo"),
        (
            "Agent · potential · maka-/naka-",
            "can, manage to, or happen to do it",
            'makapasáylo<div class="wolff-short">short kapasáylo</div>',
            "nakapasáylo",
        ),
        ("Patient · -on/gi-", "", "", "gipasáylo"),
    ]


def test_an_example_folds_under_the_row_whose_form_it_uses(committed):
    f = committed.card_fields("pasaylo", "forgive")
    rows = _rows(f.verb)
    # Wolff's comma between the Cebuano and the English is gone, so the Cebuano gets its own stop
    assert [r.example for r in rows] == [
        None,
        (
            "Ang presidénte nagpasáylo ug dóse ka binilánggò karóng Pasku.",
            "The president pardoned twelve prisoners this Christmas.",
        ),
        None,
        None,
    ]
    # the example row comes right after the progressive row, folded
    progressive = f.verb.index("<b>progressive · mag-/nag-</b>")
    assert f.verb.index('<tr class="wolff-ex"><td colspan="3"><details><summary>Example</summary>') > progressive
    assert f.verb.index('<tr class="wolff-ex">') < f.verb.index("<b>potential · maka-/naka-</b>")


def test_examples_fold_under_their_rows_in_each_sense(committed):
    f = committed.card_fields("hatod", "take someone somewhere")
    first, second = f.verb.split('<div class="wolff-h">send a telegram</div>')
    assert [(r.label, r.example and r.example[0]) for r in _rows(first) if r.example] == [
        ("Agent · potential · maka-/naka-", "Kanáng ímong pagkagastadóra makapahatód (makahatód) nátò sa kawád-on."),
        ("Instrument · i-/gi-", "Anús-a kahâ ihatód ngánhi sa gobyérno ang karsáda?"),
        ("Circumstance · -an/gi-an", "Hátdan ta kag pagkâon."),
    ]
    assert [(r.cls, r.label, r.subject) for r in _rows(second)] == [
        ("", "Circumstance · -an/gi-an", "who or what it is done to"),
        ("wolff-dim", "Instrument · i-/gi-", "what is used or moved"),
    ]


# ── a card's English from the dictionary (tunatale-iiwm.5) ─────────────────────────────
# When the model cannot gloss a new base card (offline, 2026-10-21: hibalo kept the
# lesson's 'knew'), Wolff's first sense stands in: its first alternative, without his
# s.t. / s.o. placeholders. A word the letters alone do not settle gets nothing.


@pytest.mark.parametrize(
    ("word", "gloss"),
    [
        ("hibalo", "know"),  # 'know s.t., how to do s.t.'
        ("pasaylo", "forgive"),  # 'forgive, pardon'
        ("kapoy", "tired"),  # 'tired, weary, exhausted through exertion'
        ("naa", "be there (near you)"),  # a parenthetical is not an alternative
        ("babaye", "woman"),
        ("tulo", ""),  # three homographs, nothing to choose by
        ("asdfgh", ""),
    ],
)
def test_a_words_short_gloss_is_its_first_senses_first_alternative(committed, word, gloss):
    assert committed.short_gloss(word) == gloss


# ── the owner's flagged cards (2026-11-16) ──
#
# bay is abáy's short form, and the entry is right: its senses n 3 'man's male friend'
# and n 3a 'title used by males of the same age to each other' are the form of address
# (example: "Ása man ning dyípa, bay?"). The card led with v 1 'move along together',
# Wolff's first sense, and n 3a fell off the end. 'way' is walà + -y, but its letters
# reach only the pointer 'way gid = waray gid'.


def test_way_is_wala_plus_the_linker(committed):
    f = committed.card_fields("way", "there is no (way sapayan: you're welcome)")
    assert not isinstance(f, Miss)
    assert f.meaning.startswith("<b>way</b> = walâ + -y: there is no")  # a suffix follows its root
    assert "no, not" in f.meaning
    assert "Not written out in Wolff: <b>walâ</b> + <b>-y</b>" in f.details
    assert "gid = waray gid" not in f.meaning  # the pointer entry it used to take...
    confused = f.details.split("Not to be confused with")[1]
    assert "gid = waray gid" in confused  # ...is now only the homograph it is told apart from


def test_a_prefix_still_comes_first(committed):
    # the control: kabalo's hand row is ka- + baló, as before
    assert committed.card_fields("kabalo", "know (how to); can + a verb").meaning.startswith(
        "<b>kabaló</b> = ka- (short"
    )


def test_bay_keeps_abay_and_leads_with_the_form_of_address(committed):
    english = "form of address for a man about your own age"
    hit = committed.match("bay", english)
    assert committed.entries[hit.entry]["id"] == "abay"
    f = committed.card_fields("bay", english)
    assert f.meaning.startswith("man’s male friend; title used by males of the same age to each other")
    assert "move along together" in f.meaning or "move along together" in f.details  # Wolff's other senses stay
    assert "Short form of <b>abáy</b>" in f.details
    assert f.verb == ""  # a noun leads now, so no verb table (as for bátà 'child')


def test_abay_itself_keeps_wolffs_order(committed):
    # the control: the lead table is keyed by the card word, so abay's own card is untouched
    assert committed.card_fields("abay", "move along together").meaning.startswith("move along together")


def test_a_sense_lead_naming_no_sense_raises(committed):
    with pytest.raises(ValueError, match="names no sense"):
        committed.variant(sense_lead={"bay": (("n", 99),)})


# ── the owner's two dayon cards (tunatale-tofg.6, approved 2026-11-25) ──
#
# Wolff has ONE entry, dáyun 'immediately, at once'; 'go into a house' is sense 3a of its
# stress form (→) dayún, inside that entry (Wolff prints no part of speech there, only
# class codes, so those senses carry pos None). #913 'come in, go ahead' is that form and
# led with (→) 1 'for s.t. bad to come into being'. #615 'immediately' is the root and
# carried 2a 'sa — [gen.] nga …' with Wolff's example run into its gloss.


def test_dayon_come_in_leads_with_its_own_senses(committed):
    f = committed.card_fields("dayon", "come in, go ahead")
    assert f.spelling == "dayón"
    assert f.meaning == (
        "go into a house; proceed to carry s.t. out; "
        "for s.t. bad to come into being, be pushed through to reality; stay at a house"
    )


def test_dayon_immediately_keeps_wolffs_order(committed):
    # the control: the lead row names the stress form dayón, so the root's card is untouched
    f = committed.card_fields("dayon", "immediately")
    assert f.spelling == "dáyon"
    assert f.meaning.startswith("immediately, at once; do as the next thing")


@pytest.mark.parametrize(("word", "english"), [("dayon", "immediately"), ("gilayon", "immediately")])
def test_a_phrase_with_its_example_run_in_is_not_a_meaning(committed, word, english):
    meaning = committed.card_fields(word, english).meaning
    assert meaning == "immediately, at once; do as the next thing; eternity"
    assert "As I was about to eat" not in meaning


def test_a_phrase_wolff_glosses_on_its_own_stays(committed):
    # the control: only the run-in example marks the misread phrase; una's 'sa — in former
    # times' is an idiom in its own sense and is left where Wolff put it
    assert "sa — in former times" in committed.card_fields("una", "first").meaning


def test_a_sense_lead_can_name_a_sense_with_no_part_of_speech(committed):
    lead = committed.variant(sense_lead={"dayón": ((None, "3b"),)})
    assert lead.card_fields("dayon", "come in, go ahead").meaning.startswith("stay at a house; ")


def test_a_marked_sense_lead_reaches_only_its_own_stress_form(committed):
    # dáyon's own 2 'do as the next thing' must not move for a row keyed on dayón
    lead = committed.variant(sense_lead={"dayón": ((None, "2"),)})
    assert lead.card_fields("dayon", "immediately").meaning.startswith("immediately, at once")
    assert lead.card_fields("dayon", "come in, go ahead").meaning.startswith("proceed to carry s.t. out")


def test_a_marked_sense_lead_naming_no_sense_of_its_form_raises(committed):
    # 'eternity' is dáyon's sense 3, not one of dayón's
    with pytest.raises(ValueError, match="names no sense"):
        committed.variant(sense_lead={"dayón": ((None, "3"),)})


def test_the_sense_lead_file_reads_a_dash_as_no_part_of_speech(tmp_path):
    path = tmp_path / "lead.tsv"
    path.write_text("# comment\ndayón\t-\t3a\nbay\tn\t3\n", encoding="utf-8")
    assert load_sense_lead(path) == {"dayón": ((None, "3a"),), "bay": (("n", "3"),)}


def test_the_owners_new_glosses_keep_their_entries(committed):
    # the approved wording (2026-11-16) must still settle the right entry
    assert committed.entries[committed.match("to", "that (far from both of us)").entry]["id"] == "kadtu"
    assert committed.entries[committed.match("anha", "there (near you)").entry]["id"] == "anhà"


# ── pronoun/linker hosts and personal names (tunatale-tofg.18) ───────────────────────


def test_D2_prefix_none_for_pronoun_linker_words(committed):
    assert committed.prefix("ilang") is None
    assert committed.prefix("kaming") is None


# Wolff's † addenda (tunatale-h0q3.76, owner 2026-11-25: drop them). A † paragraph adds senses
# to the SAME word ("† additions added to the entry on pp. 1140 ff."), so it is not another
# word to tell the card apart from. The control: anak still lists ának, a main-dictionary entry.


@pytest.mark.parametrize(
    ("word", "english", "addendum", "kept"),
    [
        ("anak", "child", "<b>anák</b> — sa salà", "<b>ának</b> in prayers: Son of God"),
        ("palit", "buy", "<b>palít</b> make a sale with a customer", "<b>pálit</b> sales"),
    ],
)
def test_a_dagger_addendum_is_not_another_word(committed, word, english, addendum, kept):
    f = committed.card_fields(word, english)
    confused = f.details.split("Not to be confused with")[1]
    assert addendum not in confused
    assert kept in confused


# Wolff's run-on idioms (tunatale-h0q3.77, owner 2026-11-25: cut them from Meaning). A sense
# reads "salt. walay — without substance"; Meaning keeps "salt", and the idiom stays in the
# Details sense list and the Dictionary entry.


@pytest.mark.parametrize(
    ("word", "english", "meaning", "idiom"),
    [
        ("salamat", "thanks", "thanks, thank you", "daghang — thanks a lot"),
        ("asin", "salt", "salt", "walay — without substance, unbelievable"),
        ("a", "letter A", "letter A", "walay — illiterate"),
    ],
)
def test_meaning_stops_before_a_run_on_idiom(committed, word, english, meaning, idiom):
    f = committed.card_fields(word, english)
    assert f.meaning == meaning
    assert idiom in f.details
    assert idiom in f.dictionary_entry


def test_meaning_keeps_the_senses_after_an_idiom(committed):
    # iro's later senses are its own, not the idiom's
    f = committed.card_fields("iro", "dog")
    assert f.meaning.startswith("dog; greedy to the point of eating food")
    assert "suul sa —" not in f.meaning


def test_a_sense_that_is_only_an_idiom_stays(committed):
    # the control: palit's '— ug áway, burúka ...' is a sense of its own (as una's, above)
    assert committed.card_fields("palit", "buy").meaning.startswith("buy; — ug áway, burúka get into trouble")


@pytest.mark.parametrize(
    ("gloss", "kept"),
    [
        ("salt. walay — without substance", "salt"),
        ("carry s.t. out. walay — x", "carry s.t. out"),
        ("buy s.t. — ug áway", "buy s.t."),  # the abbreviation keeps its stop
        ("k.o. love song in a minor key. míngaw pay (pa sa) — a lacking in noise", "k.o. love song in a minor key"),
        ("Land of Promise (Mindanao). -ng tabúnun the Philippines", "Land of Promise (Mindanao)"),
        # a gloss that is itself an idiom stays whole
        ("walay — without restraint", "walay — without restraint"),
        ("— ug áway get into trouble", "— ug áway get into trouble"),
        # controls: no idiom, an abbreviation's period, a dash inside a word
        ("go into a house; proceed to carry s.t. out", "go into a house; proceed to carry s.t. out"),
        (
            "saxophone (word play on supsup and saksupun—humorous)",
            "saxophone (word play on supsup and saksupun—humorous)",
        ),
    ],
)
def test_sense_before_idiom(gloss, kept):
    assert sense_before_idiom(gloss) == kept


# ── the exact-head index (tunatale-ote1 step 3) ───────────────────────────────────────────
# _readings, _first_pos and the hand-row table scanned all 21,740 entries per call with
# ``root in rec["heads"]``. _by_head answers the same test from an index.


def test_the_head_index_lists_each_entry_once_in_order_with_marks_kept():
    from app.plugins.languages.ceb.wolff_cards import _index_heads

    entries = [
        {"id": "a", "heads": ["bata", "báta", "bata"], "forms": [_form("bata", "báta")], "text": ""},
        {"id": "b", "heads": ["kaun"], "forms": [_form("kaun", "káon")], "text": ""},
        {"id": "c", "heads": ["bata"], "forms": [_form("bata", "batá")], "text": ""},
    ]
    assert _index_heads(entries) == {"bata": (0, 2), "báta": (0,), "kaun": (1,)}


def test_a_hand_row_is_found_through_the_head_index_and_survives_a_variant():
    entries = [
        {"id": "x", "heads": ["balu"], "forms": [_form("balu", "báló"), _form("ka-", "kabaló")], "text": ""},
        {"id": "y", "heads": ["bala"], "forms": [_form("ka-", "kabála")], "text": ""},
    ]
    row = Decoded("kabalo", "kabaló", "balu", "ka-", "ka-", "")
    lex = WolffLexicon(entries, decoded=[row])
    assert (lex._decoded[letters_key("kabalo")].entry, lex._decoded[letters_key("kabalo")].form) == (0, 1)
    other = lex.variant(decoded=[Decoded("kabala", "kabála", "bala", "ka-", "ka-", "")])
    assert (other._decoded["kabala"].entry, other._decoded["kabala"].form) == (1, 0)
    with pytest.raises(ValueError, match="names 0 sub-entries"):
        lex.variant(decoded=[Decoded("kabalo", "kabaló", "báló", "ka-", "ka-", "")])


class _ScanCountingList(list):
    """The entry list, counting every walk over all of it."""

    walks = 0

    def __iter__(self):
        type(self).walks += 1
        return super().__iter__()


def test_no_public_method_walks_every_entry(committed):
    """A lookup reads entries by index: 21,740 of them per call is what made a first open slow
    (tunatale-ote1), and with entries parsed on access a walk would parse them all."""
    from tests._helpers.ceb_lexicon_corpus import corpus, outputs

    # Every row asks every public method, so a few dozen show a walk. 218 rows cost ~13 ms each on
    # a cold decoder, which the CPU budget's warm re-run sometimes still is (tunatale-davu).
    rows = corpus(committed, every=1000, roots=1, ui_every=100)
    lex = committed.variant()
    lex.entries = _ScanCountingList(committed.entries)
    _ScanCountingList.walks = 0
    for row in rows:
        outputs(lex, row)
    assert len(rows) > 50
    assert _ScanCountingList.walks == 0


def test_a_short_form_of_a_phrase_names_the_whole_phrase(committed):
    # 'tana, tána short for tala na': the card said 'short for talá' (the owner, 2026-12-20)
    assert "Short form of <b>talá na</b>" in committed.card_fields("tana", "let’s go").details
    assert committed.full_form("tana", "let’s go") == "talá na"


def test_a_record_spells_the_rest_of_a_short_for_phrase():
    entries = [parse_entry("tana, tána short for tala na. see tala_1."), parse_entry("ka short for ikaw.")]
    spelling = build_lexicon(freq={}, entries={}, es_words=[], en_sounds=[], english_common=set())
    tana, ka = (entry_record(e, spelling)["forms"][0] for e in entries)
    assert (tana["xref"], tana["full_tail"]) == (["short for", "tala na"], "na")
    assert "full_tail" not in ka  # one word: nothing to add to the head's spelling
