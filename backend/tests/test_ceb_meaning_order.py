"""A Cebuano card's Meaning says what the card teaches, first, and never a bare cross-reference (tunatale-iiwm.18).

The owner's cards, 2026-12-19: *kahulogan* 'meaning' led with "day of festivities", and *tita* 'aunt'
read "titatíta = kitakíta, 2, v2. see kita".
"""

from __future__ import annotations

import re

import pytest

from app.plugins.languages.ceb.wolff_cards import _Hit, load_lexicon


@pytest.fixture(scope="module")
def meaning():
    lexicon = load_lexicon()
    return lambda word, english: lexicon.card_fields(word, english).meaning


@pytest.mark.parametrize(
    ("word", "english", "wanted"),
    [
        ("kahulogan", "meaning", "meaning; day of festivities, celebration"),
        ("usab", "again", "again; "),
        ("papel", "role", "role; paper; "),
        ("human", "after", "after; finished, done; "),
        ("subli", "repeat", "repeat, say s.t. again; do s.t. twice"),
        ("usab", "again", "again; also, in addition"),  # and not "and sad", his second short form
        ("higayon", "chance, opportunity", "chance, opportunity; time, chance"),  # the sense that says both
        ("hulagway", "image; picture", "image, mental picture of s.t.; picture, portrait"),
        # the hand table, where no sense says it whole or the wrong one does
        ("istorya", "talk", "converse, talk to s.o.; "),
        ("metro", "meter", "meter (not used"),
        ("segundo", "second", "second, one-sixtieth"),
        ("una", "first", "first, not second; "),
    ],
)
def test_the_sense_the_english_names_whole_leads(meaning, word, english, wanted):
    assert meaning(word, english).startswith(wanted)


@pytest.mark.parametrize(
    ("word", "english", "wanted"),
    [
        ("tambal", "medicine", "medicine"),
        ("anak", "child", "son, daughter"),
        ("dayon", "come in, go ahead", "go into a house"),  # the hand table still wins
        ("bay", "form of address for a man about your own age", "man’s male friend"),
        ("ubos", "beneath; below", "beneath; "),
        ("oras", "time", "hour; time of day"),  # not the verb 'time, mark the time'
        ("hulog", "fall", "drop, fall freely"),  # it says fall already; 'fall, come under a group' stays behind
        ("imo", "your, yours (one person); by you", "preposed gen.: your"),  # a pronoun's cases keep Wolff's order
    ],
)
def test_what_already_led_still_leads(meaning, word, english, wanted):
    assert meaning(word, english).startswith(wanted)


@pytest.mark.parametrize(
    ("word", "english", "wanted"),
    [
        ("tita", "aunt", "aunt"),  # títa = títu (female), and títu is 'address of respect for an uncle'
        ("litrato", "photograph", "photograph"),  # litrátu = ritrátu
        ("kainit", "heat", "heat; enthusiasm"),  # {2} = ínit, n, 1
        ("kagahapon", "yesterday", "yesterday; one’s past"),  # {2} = gahápun
        ("karsones", "pants", "trousers"),  # {2} = nag-, 1a
        ("sinina", "clothes; shirt", "dress; shirt"),  # {3} = gínit
        ("kawhaan", "twenty", "twenty"),  # see duha: 'two' is the root's meaning, not this word's
        ("lalawigan", "province", "province"),  # see lawig: 'pasture livestock'
        ("umaabot", "upcoming", "upcoming"),  # = abtanan
        ("Lunes", "Monday", "Monday"),
        ("Hunyo", "June", "June"),
        ("upat", "four", "four"),
        ("miyerkoles", "Wednesday", "Wednesday"),
        ("diyes", "ten", "number ten"),
    ],
)
def test_a_cross_reference_is_followed_or_dropped(meaning, word, english, wanted):
    assert meaning(word, english) == wanted


def test_peace_is_not_a_pool(meaning):
    """kalínaw '= línaw, n' names línaw_1's noun; the other línaw is a lake."""
    assert "pool" not in meaning("kalinaw", "peace")
    assert "=" not in meaning("kalinaw", "peace")


def test_a_sub_entry_run_on_after_a_sense_is_not_the_words_meaning(meaning):
    text = meaning("babaye", "woman; female")
    assert text.startswith("woman; ")
    assert "bayhána" not in text and "paba-" not in text


def test_see_the_english_verb_stays(meaning):
    """The control for the pointer rule: 'see' is also what these verbs mean."""
    assert meaning("kita", "see").startswith("see; find; see s.t. good in s.t.")
    assert "see in s.o." in meaning("tan-aw", "watch; look")


def test_no_base_list_meaning_is_a_cross_reference():
    """Every word of the shipped card lists: no Meaning opens on '=' or holds a 'see <word>' pointer."""
    from app.plugins.languages.ceb import _DATA

    lexicon = load_lexicon()
    bad, read = [], 0
    for name, text, english in (("base625.tsv", "cebuano", "english"), ("ui_cards.tsv", "text", "english")):
        lines = [x.split("\t") for x in (_DATA / name).read_text(encoding="utf-8").splitlines() if x and x[0] != "#"]
        head = lines[0]
        for row in lines[1:]:
            # the Meaning alone: card_fields also decodes each word's affixes, seconds over 900 words
            hit = lexicon.match(row[head.index(text)], row[head.index(english)])
            shown = lexicon._meaning(hit, row[head.index(english)]) if isinstance(hit, _Hit) else ""
            read += bool(shown)
            if re.search(r"(?:^|; )=|; see [^\W\d_]+(?:;|$)", shown):
                bad.append((row[head.index(text)], shown))
    assert bad == []
    assert read > 500  # it looked
