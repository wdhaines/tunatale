"""The card's Meaning leads with the sense its English names, judged by part of speech (tunatale-iiwm.17).

Design: ``.beads-tasks/briefs/design-gloss-pos-2026-12-12.md`` § 2-3 and its oracle table. The
signal is WordNet's tagged-use counts (SemCor), committed as ``ceb/data/english_pos.json.gz`` by
``scripts/build_english_pos.py``, separate from ``english_relations.json.gz`` so the card matcher's
table stays byte-identical. ``english_pos`` reads the English's first ``;``-part: a leading
to/be/become/will is a verb, a/an/the a noun, one bare word its dominant part of speech at >= 10x
the runner-up and >= 3 tagged uses, numerals never.

The controls are the same lexicon with an EMPTY table (``no_pos``): where the rule must not act,
the two agree; where it must, they differ.
"""

from __future__ import annotations

import gzip
import json

import pytest

from app.plugins.languages.ceb.wolff_cards import POS_PATH, EnglishPos, load_lexicon


def _table(**counts: tuple[int, int, int]) -> EnglishPos:
    return EnglishPos({w: c for w, c in counts.items()})


# ── the rule, on a table of known counts ──────────────────────────────────────────────────────


@pytest.mark.parametrize("english", ["to eat", "be hungry", "become tired", "will go", "To eat"])
def test_a_leading_verb_marker_is_a_verb(english):
    assert _table().pos(english) == "v"


@pytest.mark.parametrize("english", ["a spoon", "an egg", "the Acts of the Apostles"])
def test_a_leading_article_is_a_noun(english):
    assert _table().pos(english) == "n"


def test_one_bare_word_takes_its_dominant_part_of_speech():
    pos = _table(medicine=(11, 0, 0), explode=(0, 7, 0), hungry=(0, 0, 9))
    assert (pos.pos("medicine"), pos.pos("explode"), pos.pos("hungry")) == ("n", "v", "a")


def test_the_dominant_part_must_have_ten_times_the_runner_up():
    assert _table(ring=(30, 3, 0)).pos("ring") == "n"  # exactly 10x
    assert _table(ring=(29, 3, 0)).pos("ring") is None  # under it


def test_the_dominant_part_needs_three_tagged_uses():
    assert _table(spoon=(3, 0, 0)).pos("spoon") is None
    assert _table(spoon=(30, 3, 0)).pos("spoon") == "n"


def test_with_no_runner_up_the_ratio_reads_it_as_half_a_use():
    # as the design's simulator measured the 17: 10x of 0.5, so five uses alone decide, four do not
    assert _table(spoon=(5, 0, 0)).pos("spoon") == "n"
    assert _table(spoon=(4, 0, 0)).pos("spoon") is None


@pytest.mark.parametrize("english", ["seven", "million", "one", "12"])
def test_numerals_never_get_a_part_of_speech(english):
    assert _table(seven=(0, 0, 40), million=(0, 0, 40), one=(0, 0, 900)).pos(english) is None


def test_only_the_first_part_decides():
    pos = _table(letter=(50, 0, 0), write=(0, 80, 0), below=(0, 0, 0))
    assert pos.pos("letter; write") == "n"
    assert pos.pos("below; down; low") is None  # a later part does not decide


def test_a_parenthetical_is_not_read():
    assert _table(medicine=(11, 0, 0)).pos("medicine (for a cough)") == "n"
    assert _table(medicine=(11, 0, 0)).pos("(for a cough) medicine") == "n"


@pytest.mark.parametrize("english", ["", "  ", "(only this)", "go home", "unknownword"])
def test_anything_else_has_no_part_of_speech(english):
    assert _table(go=(0, 90, 0), home=(90, 0, 0)).pos(english) is None


def test_the_empty_table_knows_only_the_markers():
    assert EnglishPos.empty().pos("medicine") is None
    assert EnglishPos.empty().pos("to treat") == "v"


def test_the_committed_table_is_its_own_file_and_loads():
    with gzip.open(POS_PATH, "rt", encoding="utf-8") as fh:
        raw = json.load(fh)
    assert len(raw) > 10_000
    loaded = EnglishPos.load()
    # surface form first: 'meeting' is a noun before it is 'meet'
    assert (loaded.pos("medicine"), loaded.pos("meeting"), loaded.pos("explode")) == ("n", "n", "v")


# ── the design's oracle table, on the committed data ──────────────────────────────────────────


@pytest.fixture(scope="module")
def committed():
    return load_lexicon()


@pytest.fixture(scope="module")
def no_pos(committed):
    return committed.variant(pos=EnglishPos.empty())


def _first(lex, word, english):
    return lex.card_fields(word, english).meaning.split("; ")[0]


@pytest.mark.parametrize(
    ("word", "english", "lead"),
    [
        ("tudlo", "finger", "index finger"),  # 2: a noun sense later than the verb
        ("buto", "explode", "explode"),  # 4: a noun-led verb card
        ("gutom", "hungry", "be intensely hungry"),  # 5: adjective
    ],
)
def test_the_meaning_leads_with_the_sense_its_english_names(committed, no_pos, word, english, lead):
    assert _first(committed, word, english) == lead
    assert _first(no_pos, word, english) != lead  # the control: the lead without a part of speech differs


@pytest.mark.parametrize(
    ("word", "english", "lead"),
    [
        ("tambal", "medicine", "medicine"),  # 1: a verb-led noun card
        ("sulat", "letter; write", "letter, mail"),  # 3: the first ;-part decides
    ],
)
def test_a_noun_the_english_names_whole_leads_with_or_without_the_part_of_speech(
    committed, no_pos, word, english, lead
):
    # tunatale-iiwm.18's rule reaches these two as well, so the part of speech is no longer their only reason
    assert _first(committed, word, english) == _first(no_pos, word, english) == lead


@pytest.mark.parametrize(
    ("word", "english", "lead"),
    [
        ("anak", "child", "son, daughter"),  # 6: word agreement alone would pick the verb
        ("ayroplano", "plane", "airplane"),  # 7
        ("kutsara", "spoon", "tablespoon"),  # 8: one tagged use, under the floor
        ("ubos", "below; down; low", "beneath"),  # 11: the first part is undetermined
        ("buot", "want; mean", "want, would like to"),  # 12: a lead with no part of speech stays
    ],
)
def test_controls_keep_their_lead(committed, no_pos, word, english, lead):
    assert _first(committed, word, english) == lead
    assert committed.card_fields(word, english) == no_pos.card_fields(word, english)


@pytest.mark.parametrize(
    ("word", "english"),
    [
        ("singsing", "ring"),  # 9: noun and verb uses within 10x
        ("pintura", "paint"),
        ("hinungdan", "cause"),
        ("usa", "one"),  # 13: numerals
        ("siyete", "seven"),
        ("milyon", "million"),
    ],
)
def test_undetermined_and_numeral_cards_are_unchanged(committed, no_pos, word, english):
    assert committed.pos.pos(english) is None
    assert committed.card_fields(word, english) == no_pos.card_fields(word, english)


def test_the_hand_table_wins(committed, no_pos):
    # 14: bay and dayón are led by wolff_sense_lead.tsv, and the part of speech never moves them
    bay = "form of address for a man about your own age"
    assert committed.card_fields("bay", bay) == no_pos.card_fields("bay", bay)
    assert committed.card_fields("dayon", "come in, go ahead") == no_pos.card_fields("dayon", "come in, go ahead")


def test_a_noun_led_card_keeps_its_verb_table(committed, no_pos):
    # 15: the Verb field loses nothing; its kind line now says the verb is the other use
    fields, before = committed.card_fields("tudlo", "finger"), no_pos.card_fields("tudlo", "finger")
    assert '<table class="wolff-verb">' in fields.verb
    assert fields.verb.split('<div class="wolff-kind">')[1].startswith("Also a verb: ")
    assert not before.verb.split('<div class="wolff-kind">')[1].startswith("Also a verb")
    assert fields.verb.split("</div>", 1)[1] == before.verb.split("</div>", 1)[1]  # the tables themselves
    assert "teach" not in fields.meaning  # the verb's glosses lead its own line


def test_agreeing_senses_lead_in_wolffs_order_and_the_rest_follow(committed, no_pos):
    after = committed.card_fields("tambal", "medicine").meaning.split("; ")
    before = no_pos.card_fields("tambal", "medicine").meaning.split("; ")
    assert after[0] == "medicine"
    # nothing is lost or invented among the noun senses: only the order moves
    assert set(after) <= set(before) | {"…"}


def test_the_surface_form_counts_before_its_base(committed):
    # 10: 'meeting' is a noun, so miting keeps 'meeting convened'; counted as 'meet' it would be a
    # verb, and the verb sense would lead
    assert committed.pos.pos("meeting") == "n"
    assert _first(committed, "miting", "meeting") == "meeting convened"
    as_meet = committed.variant(pos=EnglishPos({"meeting": committed.pos.counts["meet"]}))
    assert as_meet.pos.pos("meeting") == "v"
    assert _first(as_meet, "miting", "meeting") != "meeting convened"
