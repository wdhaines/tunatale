"""Cebuano "of this / of that": the genitive and dative of kini, kiri, kana and kadto (tunatale-qqls).

The owner on the niini card, 2026-12-22: "Is niini correct?" Its English was; its dictionary
layers were kini's ("this"), because Wolff's run-in line for the case form ('niíni, niáni gen.,
dat.') had been read as part of the example before it. And its picture, a bag standing on a
ball, did not say "of": it is now a pot whose lid is lit, over the sentence that asks for the
lid (his own example for the form: "Where is the lid of that box?").
"""

from __future__ import annotations

import pytest

from app.cards.spatial_picture import load_spatial_senses, spatial_picture
from app.cards.spatial_scenes import render_spatial_svg
from app.languages import dictionary_note_fields
from app.plugins.languages.ceb.wolff_dictionary import parse_entry

OF_THIS = "gen.: of this; dat.: to, in this (near speaker and person spoken to)"
OF_THIS_MINE = "gen.: of this; dat.: to, in this (near speaker but not near hearer)"
FRAME = "Hain ang tabon ___?"


def _fields(word: str, english: str) -> dict[str, str]:
    return dictionary_note_fields("ceb", word, english)


# ── Wolff's line for the form ────────────────────────────────────────────────


def test_a_genitive_after_an_example_is_a_form_of_its_own():
    entry = parse_entry(
        "kini this. Pila man ni? How much is this? niíni, niáni gen., dat. Niíni, nakat-un aku, "
        "Because of this, I learned. íni, áni short for niíni, niáni."
    )
    assert [(f.form, f.alts) for f in entry.subs] == [("niíni", ["niáni"]), ("íni", ["áni"])]
    assert entry.subs[0].senses[0].gloss == "gen., dat."
    assert entry.subs[1].senses == []  # niáni is the word áni is short for, not what íni means
    assert entry.root.senses[-1].examples[-1].en == "How much is this?"


def test_a_list_that_equals_a_form_is_a_pointer():
    entry = parse_entry("kiri this. Kiri, This one. niíri gen. and dat. Niíri, Of this one. íri, ári = niíri.")
    assert [(f.form, f.alts, f.xref) for f in entry.subs][1] == ("íri", ["ári"], ("=", "niíri"))


def test_adtu_is_niadtu():
    entry = parse_entry(
        "niadtu {1} gen.: of that. Ang tag-íya, The owner. {3} formerly short for kaniadtu. adtu = niadtu."
    )
    assert [(f.form, f.xref) for f in entry.subs] == [("adtu", ("=", "niadtu"))]


def test_a_glossed_dative_is_a_form_of_its_own():
    entry = parse_entry("kamu you. ninyu gen.: your, by you. Ni nínyu, Yours. kaninyu dat.: you. Kaninyu, To you.")
    assert [(f.form, f.senses[0].gloss) for f in entry.subs] == [
        ("ninyu", "gen.: your, by you"),
        ("kaninyu", "dat.: you"),
    ]


def test_other_lists_and_equals_signs_read_as_before():
    """150 sub-entries are 'X = Y' and 230 are lists of derived words; neither changes."""
    entry = parse_entry("abut v arrive. Miabut siya, He arrived. alabtan, abtanan n place. bunabúna = buna, 2.")
    assert [(f.label, f.alts) for f in entry.subs] == [("alabtan, abtanan", [])]


@pytest.mark.parametrize(
    ("word", "english", "meaning", "spelling"),
    [
        ("niini", "of this, in this (near you and me)", OF_THIS, "nìíni"),
        ("niani", "of this (near you and me)", OF_THIS, "nìáni"),
        ("ini", "of this (near you and me)", OF_THIS, "íni"),
        ("ani", "of this (near you and me)", OF_THIS, "áni"),
        ("niiri", "of this (near me, not you)", OF_THIS_MINE, "nìíri"),
        ("iri", "of this (near me, not you)", OF_THIS_MINE, "íri"),
        ("ari", "of this (near me, not you)", OF_THIS_MINE, "ári"),
        # Wolff glosses niánà's genitive "of this" himself; his example is "that box".
        ("niana", "of that (near you)", "gen.: of this; dat.: to, at this", "nìánà"),
        ("ana", "of that (near you)", "gen.: of this; dat.: to, at this", "ánà"),
    ],
)
def test_the_card_shows_its_own_meaning(word, english, meaning, spelling):
    fields = _fields(word, english)
    assert fields["Meaning"] == meaning
    assert fields["Spelling"] == spelling


def test_far_ones_lead_with_the_genitive():
    for word in ("niadto", "adto"):
        assert _fields(word, "of that (far)")["Meaning"].startswith("gen.: of that; dat.: to, on that")


def test_niini_leads_its_details_with_its_own_example():
    details = _fields("niini", "of this, in this (near you and me)")["Details"]
    own = details.index("Because of this, I learned to be careful.")
    assert OF_THIS in details[:own]
    assert "How much is this?" not in details  # kini's example stays on kini's card and in the entry
    assert "From the root <b>kiní</b>" in details


def test_kini_lists_niini_with_its_meaning():
    assert f"<li><b>nìíni</b> {OF_THIS}</li>" in _fields("kini", "this (near you and me)")["Details"]


@pytest.mark.parametrize(
    ("word", "english", "start"),
    [
        ("kini", "this (near you and me)", "this (near speaker and person spoken to)"),
        (
            "kini",
            "to this",
            "this (near speaker and person spoken to)",
        ),  # its English names a case, Wolff's word has none
        ("ani", "harvest", "harvest"),
        ("ana", "do like that", "do like that"),
        ("ari", "here", "here (near speaker"),
        ("adto", "there (far, future); go there", "there (far away, future)"),
    ],
)
def test_the_other_words_spelled_alike_keep_theirs(word, english, start):
    assert _fields(word, english)["Meaning"].startswith(start)


# ── the picture ──────────────────────────────────────────────────────────────


@pytest.mark.parametrize("word", [w for w, c in load_spatial_senses("ceb").items() if c[-1].startswith("of_")])
def test_every_one_is_drawn_over_the_sentence(word):
    concept = load_spatial_senses("ceb")[word][-1]
    assert spatial_picture(word, "ceb", "of this").svg == render_spatial_svg(concept, FRAME)


def test_the_sentence_is_only_for_the_of_sense():
    """adto 'go there' is one of the same words with another picture."""
    assert spatial_picture("adto", "ceb", "there (far, future); go there").svg == render_spatial_svg(
        "will_be_there_far"
    )
    assert spatial_picture("niini", "ceb", "this") is None
