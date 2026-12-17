"""A Norwegian imperative the lemma table clips to a non-word gets its infinitive (tunatale-8h3z).

An imperative is the infinitive less its final -e (``fortsett`` / ``fortsette``,
``administrer`` / ``administrere``). Stanza, and so the table built from it, often
peels one letter too many and returns a non-word: on 2026-08-15 a live card
``å fortsett`` was minted from ``fortse``. Swept 2026-12-16 over the shipped table
(``stanza_lemmas`` 1.14.0): 5,791 default VERB lemmas are no word of the NST
lexicon; 2,076 of them have the surface + ``e`` as an NST verb that the table
itself lemmatizes to itself (``spis`` -> ``spi``, ``administrer`` -> ``administre``,
``adlyd`` -> ``adly``). Those are repaired to that infinitive.

Deliberately narrow: a lemma that IS a word is kept, even when it is the wrong
word (``vent`` -> ``venne`` should be ``vente``; ``lytt`` -> ``ly``), because
"surface + e" is wrong for past tenses (``var`` would become ``vare``). Surfaces
in -et are past participles (``sveket``), never repaired.

Verified red first: with the repair unregistered, 7 fail (the 4 clipped imperatives,
the single-word path, the version and the registry) and 6 pass: the 5 controls, and
'Fortsett', which the 1.14 table already maps to fortsette (the live card came from
stanza 1.13.0's cached analysis).
"""

from __future__ import annotations

import pytest

from app.languages import get_lemma_repair, get_lemma_table_path
from app.plugins.languages.no.lexicon import nst_lexicon_installed
from app.srs.lemma_table import TableLemmatizer

pytestmark = pytest.mark.skipif(not nst_lexicon_installed(), reason="NST lexicon not built (python -m app.build_data)")


@pytest.fixture(scope="module")
def no():
    lem = TableLemmatizer("no", get_lemma_table_path("no"))
    yield lem
    lem.close()


def _lemmas(lem, sentence: str) -> dict[str, str]:
    return {t.surface: t.lemma for t in lem.analyze_sentence(sentence, "no")}


@pytest.mark.parametrize(
    ("sentence", "surface", "lemma"),
    [
        ("Spis maten din.", "Spis", "spise"),
        ("Administrer kontoen.", "Administrer", "administrere"),
        ("Adlyd loven.", "Adlyd", "adlyde"),
        ("Advar dem.", "Advar", "advare"),
    ],
)
def test_a_clipped_imperative_gets_its_infinitive(no, sentence, surface, lemma):
    assert _lemmas(no, sentence)[surface] == lemma


def test_fortsett_reads_as_fortsette(no):
    """The card that started it: 'Fortsett. Sporet går videre inn dit.'"""
    assert _lemmas(no, "Fortsett. Sporet går videre inn dit.")["Fortsett"] == "fortsette"


@pytest.mark.parametrize(
    ("sentence", "surface", "lemma"),
    [
        ("Han var hjemme.", "var", "være"),  # surface + e is a verb too (vare): a real lemma is kept
        ("Kom hit!", "Kom", "komme"),
        ("Hør på meg.", "Hør", "høre"),
        ("Vent litt.", "Vent", "venne"),  # wrong but a word: not this repair's to judge
        ("Han ble sveket.", "sveket", "sveke"),  # the table's own answer, kept: -et is a participle
    ],
)
def test_a_lemma_that_is_a_word_or_a_participle_is_kept(no, sentence, surface, lemma):
    table = no.readings(surface)
    default = next(r.lemma for r in table if r.is_default)
    assert default == lemma, "the control: this is the table's own answer"
    assert _lemmas(no, sentence)[surface] == lemma


def test_the_single_word_path_repairs_too(no):
    assert no.analyze("spis", "no")[0] == "spise"
    assert no.lemmatize("Administrer", "no") == "administrere"


def test_the_cache_version_names_the_repair(no):
    """Sentences cached before the repair are analysed again, not served from the cache."""
    from app.srs.lemmatizer import model_version_for

    assert "+verb-e1" in model_version_for(no)


def test_only_norwegian_registers_a_repair():
    assert get_lemma_repair("no") is not None
    assert get_lemma_repair("sl") is None
    assert get_lemma_repair("ceb") is None


class TestEvidenceMustAgree:
    """Each piece of evidence the repair needs, taken away one at a time."""

    @staticmethod
    def _reading(lemma: str):
        from app.srs.lemma_table import Reading

        return [Reading(upos="VERB", lemma=lemma, is_default=True)]

    def test_all_evidence_repairs(self):
        from app.plugins.languages.no.morphology import repair_clipped_verb_lemma as fix

        assert fix("spis", "VERB", "spi", lambda s: self._reading(s)) == "spise"

    def test_an_infinitive_the_table_does_not_lemmatize_to_itself_is_not_used(self):
        from app.plugins.languages.no.morphology import repair_clipped_verb_lemma as fix

        assert fix("spis", "VERB", "spi", lambda s: self._reading("annet")) == "spi"

    def test_a_surface_plus_e_that_is_no_verb_is_not_used(self):
        from app.plugins.languages.no.morphology import repair_clipped_verb_lemma as fix

        assert fix("xqz", "VERB", "xq", lambda s: self._reading(s)) == "xq"

    def test_other_word_classes_are_left_alone(self):
        from app.plugins.languages.no.morphology import repair_clipped_verb_lemma as fix

        assert fix("spis", "NOUN", "spi", lambda s: self._reading(s)) == "spi"


def test_without_the_lexicon_nothing_can_be_told(tmp_path):
    from app.plugins.languages.no.morphology import _nst_tags

    assert _nst_tags("spis", tmp_path / "missing.sqlite3") is None
