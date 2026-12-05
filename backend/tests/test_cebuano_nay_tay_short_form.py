"""Cebuano ``nay`` / ``tay``: na'y / ta'y, or the short forms of ``nanay`` / ``tatay`` (tunatale-2mzl).

Measured on the news corpus (2026-12-04): lowercase nay (3,692 uses) and tay (553)
are na + the y particle ('wala nay kinabuhi') and ta + y ('naa tay plano') in every
sample, even before a capitalised word ('wa nay Covid'). ALL-CAPS headlines
('WA NAY kinabuhi') are too. Only a TITLE-CASE Nay / Tay is mother / father, as a
title or in address ('Tay Milio ug Nay Miyang', 'di lagi ko Nay'). na'y and ta'y
are enclitics, so neither can start a sentence: a capital marks the noun.

The rule is data: ``capitalised_short_forms`` in the language's ``function_words.json``.
"""

from __future__ import annotations

import pytest

from app.languages import get_lemma_table_path
from app.models.syntactic_unit import SyntacticUnit
from app.srs.database import SRSDatabase
from app.srs.function_words import capitalised_short_forms
from app.srs.lemma_table import TableLemmatizer
from app.srs.transcript import extract_transcript
from tests.test_transcript import _make_lesson


@pytest.fixture(scope="module")
def ceb():
    lemmatizer = TableLemmatizer("ceb", get_lemma_table_path("ceb"))
    yield lemmatizer
    lemmatizer.close()


def _word(lemmatizer: TableLemmatizer, sentence: str, surface: str) -> tuple[str, str]:
    (token,) = [t for t in lemmatizer.analyze_sentence(sentence, "ceb") if t.surface == surface]
    return token.lemma, token.upos


@pytest.mark.parametrize(
    ("sentence", "surface", "lemma"),
    [
        ("Sila si Tay Milio ug Nay Miyang.", "Nay", "nanay"),
        ("Sila si Tay Milio ug Nay Miyang.", "Tay", "tatay"),
        ("Diri nalang ko, Nay.", "Nay", "nanay"),
        ("Makaya kaha kini nimo, Tay?", "Tay", "tatay"),
        ("Nay, asa ka?", "Nay", "nanay"),
    ],
)
def test_a_title_case_nay_or_tay_is_mother_or_father(ceb, sentence, surface, lemma):
    assert _word(ceb, sentence, surface) == (lemma, "NOUN")


@pytest.mark.parametrize(
    ("sentence", "surface", "lemma"),
    [
        ("Wala nay kinabuhi ang biktima.", "nay", "na"),
        ("Duna nay plano ang dakbayan.", "nay", "na"),
        ("Wa nay Covid sa Abril.", "nay", "na"),  # before a capital, still na'y
        ("WA NAY kinabuhi nga naabtan.", "NAY", "na"),  # a headline
        ("Naa tay plano.", "tay", "ta"),
        ("Wala tay CCTV.", "tay", "ta"),
        ("WA TAY question.", "TAY", "ta"),
    ],
)
def test_any_other_nay_or_tay_is_the_particle_contraction(ceb, sentence, surface, lemma):
    assert _word(ceb, sentence, surface)[0] == lemma


def test_a_caller_tag_does_not_override_the_rule(ceb):
    tokens = ceb.analyze_sentence_with_tags("Nay, asa ka?", "ceb", {0: "ADV"})
    assert (tokens[0].lemma, tokens[0].upos) == ("nanay", "NOUN")


def test_the_bare_words_without_context_are_the_contractions(ceb):
    """A lone word has no case context worth reading; the table's default stands."""
    assert ceb.lemmatize("nay", "ceb") == "na"
    assert ceb.lemmatize("tay", "ceb") == "ta"


def test_the_rule_is_in_the_cache_key(ceb):
    """Sentences cached before the rule read Nay as nay; a new key recomputes them."""
    assert "nay=nanay" in ceb._cache_version
    assert "tay=tatay" in ceb._cache_version


def test_the_rule_is_read_from_the_language_data():
    assert capitalised_short_forms("ceb") == {"nang": "manang", "nay": "nanay", "tay": "tatay"}
    assert capitalised_short_forms("no") == {}


# ── the screen's data: the reader links Nay to the nanay card, nay to na ──────


def test_the_reader_links_nay_mother_to_nanay_and_nay_particle_to_na(ceb):
    db = SRSDatabase(":memory:")
    for text, translation in (("nanay", "mother"), ("na", "already")):
        db.add_collocation(
            SyntacticUnit(text=text, translation=translation, word_count=1, difficulty=1, source="llm", lemma=text),
            language_code="ceb",
        )
    nanay_id = db.get_collocation_by_lemma_with_id("nanay")[0]
    na_id = db.get_collocation_by_lemma_with_id("na")[0]

    mother = extract_transcript(_make_lesson([("female-1", "Nay, asa ka?")], lang="ceb"), db, ceb)
    particle = extract_transcript(_make_lesson([("female-1", "Wala nay tubig.")], lang="ceb"), db, ceb)

    (nay_mother,) = [w for w in mother.dialogue_lines[0].words if w.surface == "Nay"]
    (nay_particle,) = [w for w in particle.dialogue_lines[0].words if w.surface == "nay"]
    assert (nay_mother.lemma, nay_mother.srs_item_id) == ("nanay", nanay_id)
    assert (nay_particle.lemma, nay_particle.srs_item_id) == ("na", na_id)
