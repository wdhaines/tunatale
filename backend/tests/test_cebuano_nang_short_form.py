"""Cebuano ``nang``: kana + the linker, or the short form of ``manang`` (tunatale-owsq).

The owner, 2026-12-05: "Fix manang." The spelling row ``nang manang short`` read
every nang as manang. Only a TITLE-CASE Nang is manang, the address ("Kumusta,
Nang?", "ni Nang Bebing"), the Nay/Tay rule of tunatale-2mzl.

Any other nang is kana 'that' + -ng (Wolff: na "short for kanà"). The owner asked
"most nang are kanang, right?" and the xhigh window measured it by register: in
Wolff's Beginning Cebuano 60 of 62 lowercase nang are kana + ng (2 unclear, none
clearly 'already'); the news corpus is ~85% na 'already' + the linker ("una nang
gipahibalo"). Lessons are where the reading reaches the learner, and they are
Wolff's register, so the table reads kana (closed_class.tsv).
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
    "sentence",
    ["Kumusta, Nang?", "Nang Rosa, asa ka?", "Naluya ko, matod ni Nang Bebing.", "Salamat, Nang."],
)
def test_a_title_case_nang_is_manang(ceb, sentence):
    assert _word(ceb, sentence, "Nang") == ("manang", "NOUN")


@pytest.mark.parametrize(
    ("sentence", "surface"),
    [
        ("Siguro, mao gyud nang balaya.", "nang"),  # Wolff 2 b 2: 'That house is the one for sure.'
        ("Ibilin ko nang akong amigo dinhi.", "nang"),
        ("Pangutana nang dyip.", "nang"),  # Wolff 3 a 32: 'Ask that jeep.'
        ("Maayo nang bir imnon?", "nang"),
        ("MAO GYUD NANG BALAYA", "NANG"),  # a headline
    ],
)
def test_any_other_nang_is_kana(ceb, sentence, surface):
    assert _word(ceb, sentence, surface) == ("kana", "PRON")


def test_the_bare_word_without_context_is_kana(ceb):
    assert ceb.lemmatize("nang", "ceb") == "kana"


def test_the_rule_is_in_the_cache_key(ceb):
    assert "nang=manang" in ceb._cache_version


def test_the_rule_is_read_from_the_language_data():
    assert capitalised_short_forms("ceb")["nang"] == "manang"


def test_the_reader_links_nang_address_to_manang_and_nang_that_to_kana(ceb):
    db = SRSDatabase(":memory:")
    for text, translation in (("manang", "elder sister"), ("kana", "that")):
        db.add_collocation(
            SyntacticUnit(text=text, translation=translation, word_count=1, difficulty=1, source="llm", lemma=text),
            language_code="ceb",
        )
    manang_id = db.get_collocation_by_lemma_with_id("manang")[0]
    kana_id = db.get_collocation_by_lemma_with_id("kana")[0]

    address = extract_transcript(_make_lesson([("female-1", "Kumusta, Nang?")], lang="ceb"), db, ceb)
    linker = extract_transcript(_make_lesson([("female-1", "Mao gyud nang balaya.")], lang="ceb"), db, ceb)

    (nang_address,) = [w for w in address.dialogue_lines[0].words if w.surface == "Nang"]
    (nang_that,) = [w for w in linker.dialogue_lines[0].words if w.surface == "nang"]
    assert (nang_address.lemma, nang_address.srs_item_id) == ("manang", manang_id)
    assert (nang_that.lemma, nang_that.srs_item_id) == ("kana", kana_id)
