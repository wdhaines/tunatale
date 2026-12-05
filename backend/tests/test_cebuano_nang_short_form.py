"""Cebuano ``nang``: na + the linker, or the short form of ``manang`` (tunatale-owsq).

The owner, 2026-12-05: "Fix manang." The spelling row ``nang manang short`` read
every nang as manang. Measured on the news corpus (native hosts) that day: 5,480
lowercase nang, led by ``una nang`` 885, ``dugay nang`` 337, ``hingpit nang`` 205,
``patay nang`` 160, ``mahimo nang`` 131: na 'already' + the linker. A hand-read 30
gave ~18 'already' and ~6 kana 'that' (``mao nang``, Wolff's "mao gyud nang
balaya"). The owner chose na for every lowercase or ALL-CAPS nang. Only a
TITLE-CASE Nang is manang, the address (43 uses: "ni Nang Bebing"), the Nay/Tay
rule of tunatale-2mzl.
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
        ("Una nang gipahibalo sa mayor ang iyang laraw.", "nang"),
        ("Daghan nang benepisyo sa pagkatiguwang.", "nang"),
        ("Mahimo nang madawat sunod semana.", "nang"),
        ("Siguro, mao gyud nang balaya.", "nang"),  # kana 'that': the owner took na for every lowercase nang
        ("Ibilin ko nang akong amigo dinhi.", "nang"),
        ("UNA NANG GIPAHIBALO", "NANG"),  # a headline
    ],
)
def test_any_other_nang_is_na(ceb, sentence, surface):
    assert _word(ceb, sentence, surface)[0] == "na"


def test_the_bare_word_without_context_is_na(ceb):
    assert ceb.lemmatize("nang", "ceb") == "na"


def test_the_rule_is_in_the_cache_key(ceb):
    assert "nang=manang" in ceb._cache_version


def test_the_rule_is_read_from_the_language_data():
    assert capitalised_short_forms("ceb")["nang"] == "manang"


def test_the_reader_links_nang_address_to_manang_and_nang_linker_to_na(ceb):
    db = SRSDatabase(":memory:")
    for text, translation in (("manang", "elder sister"), ("na", "already")):
        db.add_collocation(
            SyntacticUnit(text=text, translation=translation, word_count=1, difficulty=1, source="llm", lemma=text),
            language_code="ceb",
        )
    manang_id = db.get_collocation_by_lemma_with_id("manang")[0]
    na_id = db.get_collocation_by_lemma_with_id("na")[0]

    address = extract_transcript(_make_lesson([("female-1", "Kumusta, Nang?")], lang="ceb"), db, ceb)
    linker = extract_transcript(_make_lesson([("female-1", "Daghan nang tawo.")], lang="ceb"), db, ceb)

    (nang_address,) = [w for w in address.dialogue_lines[0].words if w.surface == "Nang"]
    (nang_linker,) = [w for w in linker.dialogue_lines[0].words if w.surface == "nang"]
    assert (nang_address.lemma, nang_address.srs_item_id) == ("manang", manang_id)
    assert (nang_linker.lemma, nang_linker.srs_item_id) == ("na", na_id)
