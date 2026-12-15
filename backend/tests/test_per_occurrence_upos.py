"""Each occurrence's own word class reaches the card it picks or mints (tunatale-id1z).

The lesson's analysis used to keep one UPOS per spelling for the whole lesson
(``_LessonWords.surface_upos``, first reading wins), and every consumer read a
lemma's class off its surfaces in that map. When one spelling is two words, the
second word took the first one's class: in a line pair with Cebuano ``ni`` as
the name marker (DET) and as short ``kini`` (PRON), ``kini`` was read as a DET.
Live case on 2026-12-15: day 17 (l03a) reads ``mahimo`` both ADJ and VERB.

Now the classes are kept per lemma (``_LessonWords.upos``: lemma -> surface ->
UPOS), filled from each occurrence's own aligned analysis (``align_analyses``),
so ``kini`` sees only the readings that were kini.

The same lexicon as ``test_positional_analysis``: the real Cebuano table.
"""

from __future__ import annotations

import pytest

from app.languages import get_lemma_table_path
from app.models.lesson import Lesson, Phrase, Section, SectionType
from app.srs.lemma_table import TableLemmatizer


@pytest.fixture(scope="module")
def ceb():
    lemmatizer = TableLemmatizer("ceb", get_lemma_table_path("ceb"))
    yield lemmatizer
    lemmatizer.close()


def _lesson(*lines: str) -> Lesson:
    return Lesson(
        title="T",
        language_code="ceb",
        sections=[
            Section(
                section_type=SectionType.NATURAL_SPEED,
                phrases=[Phrase(text=t, voice_id="female-1", language_code="ceb", role="female-1") for t in lines],
            )
        ],
        key_phrases=[],
    )


def _words(monkeypatch, ceb, srs_db, *lines):
    import app.api.srs as srs_mod

    monkeypatch.setattr(srs_mod, "get_lemmatizer", lambda code: ceb)
    return srs_mod._analyze_lesson_words(_lesson(*lines), srs_db)


@pytest.mark.parametrize(
    "lines",
    [
        ("Kumusta ka ni Mis Wilby?", "Mao diay ni si Mis Wilby."),  # the marker first
        ("Mao diay ni si Mis Wilby.", "Kumusta ka ni Mis Wilby?"),  # kini first
        ("Ang balay ni Maria, nindot ni.",),  # both in one line
    ],
)
def test_each_lemma_sees_only_its_own_occurrences_class(monkeypatch, ceb, srs_db, lines):
    import app.api.srs as srs_mod

    words = _words(monkeypatch, ceb, srs_db, *lines)
    assert {"ni", "kini"} <= set(words.surfaces)
    assert words.upos_of("kini") == {"ni": "PRON"}
    assert words.upos_of("ni") == {"ni": "DET"}
    # the consumers read the lemma's own map
    assert srs_mod._lemma_upos(words.surfaces["kini"], words.upos_of("kini")) == "PRON"
    assert srs_mod._lemma_upos(words.surfaces["ni"], words.upos_of("ni")) == "DET"
    assert srs_mod._headword_upos("kini", "ni", words.surfaces["kini"], words.upos_of("kini")) == "PRON"


def test_a_lemma_the_lesson_never_uses_has_no_classes(monkeypatch, ceb, srs_db):
    words = _words(monkeypatch, ceb, srs_db, "Kumusta ka ni Mis Wilby?")
    assert words.upos_of("kini") == {}


def test_one_lemma_read_two_ways_keeps_its_first_reading(monkeypatch, ceb, srs_db):
    # the old map's rule (first reading wins), now within one lemma only
    words = _words(monkeypatch, ceb, srs_db, "Kumusta ka ni Mis Wilby?", "Kumusta ka?")
    assert words.upos_of("ka") == {"ka": "PRON"}


def test_a_spelling_with_one_reading_reads_as_it_did(monkeypatch, ceb, srs_db):
    # the control: every surface of the lesson keeps the class the old lesson-wide map gave it
    import app.api.srs as srs_mod
    from app.srs.lemmatizer import analyze_sentence_cached, model_version_for

    lines = ("Kumusta ka ni Mis Wilby?", "Wala nay bugas.")
    words = _words(monkeypatch, ceb, srs_db, *lines)
    old: dict[str, str] = {}
    for line in lines:
        for ta in analyze_sentence_cached(srs_db, ceb, line, "ceb", model_version_for(ceb)):
            old.setdefault(ta.surface.casefold(), ta.upos)
    for lemma, surfaces in words.surfaces.items():
        assert srs_mod._lemma_upos(surfaces, words.upos_of(lemma)) == srs_mod._lemma_upos(surfaces, old), lemma
