"""Cebuano closed-class words in the lemma table (tunatale-u8nz.21).

The builder's rule (``apply_closed_class``) against tiny inputs, then the
committed table against the committed hand-curated list.
"""

from __future__ import annotations

import re

import pytest

from app.languages import get_lemma_table_path
from app.srs.lemma_resolver import ambiguous_items
from app.srs.lemma_table import TableLemmatizer
from scripts.build_cebuano_lemma_table import (
    CLOSED_CLASS,
    apply_closed_class,
    load_closed_class,
    load_closed_class_markers,
)

# ── the rule ──────────────────────────────────────────────────────────────────


def test_a_listed_surface_gets_the_listed_reading_as_its_only_default():
    rows = {("apan", "NOUN", "apan", 1)}
    out = apply_closed_class(rows, [("apan", "CCONJ", "apan", False)])
    assert out == {("apan", "NOUN", "apan", 0), ("apan", "CCONJ", "apan", 1)}


def test_a_listed_reading_wiktionary_already_has_is_promoted_not_duplicated():
    rows = {("kini", "NOUN", "kini", 0), ("kini", "ADV", "kini", 1), ("kini", "PRON", "kini", 0)}
    out = apply_closed_class(rows, [("kini", "PRON", "kini", False)])
    assert out == {("kini", "NOUN", "kini", 0), ("kini", "ADV", "kini", 0), ("kini", "PRON", "kini", 1)}


def test_a_surface_wiktionary_lacks_is_added():
    assert apply_closed_class(set(), [("mga", "DET", "mga", False)]) == {("mga", "DET", "mga", 1)}


def test_unlisted_surfaces_are_untouched():
    rows = {("tawo", "NOUN", "tawo", 1), ("ang", "PROPN", "ang", 1)}
    out = apply_closed_class(rows, [("ang", "DET", "ang", False)])
    assert ("tawo", "NOUN", "tawo", 1) in out


def test_an_only_row_drops_every_other_reading():
    """atong is ato + the linker; Wiktionary's PROPN aton is no reading of it, and a
    second reading sends every sentence with the word to the model (tunatale-iiwm.14)."""
    rows = {("atong", "PROPN", "aton", 1), ("atong", "PRON", "ato", 0), ("tawo", "NOUN", "tawo", 1)}
    out = apply_closed_class(rows, [("atong", "PRON", "ato", True)])
    assert out == {("atong", "PRON", "ato", 1), ("tawo", "NOUN", "tawo", 1)}


def test_load_reads_the_only_column(tmp_path):
    path = tmp_path / "cc.tsv"
    path.write_text(
        "surface\tupos\tlemma\tnote\tonly\natong\tPRON\tato\tx\tonly\nang\tDET\tang\ty\n",
        encoding="utf-8",
    )
    assert load_closed_class(path) == [("atong", "PRON", "ato", True), ("ang", "DET", "ang", False)]


def test_load_refuses_an_unknown_only_value(tmp_path):
    path = tmp_path / "cc.tsv"
    path.write_text("surface\tupos\tlemma\tnote\tonly\natong\tPRON\tato\tx\tyes\n", encoding="utf-8")
    with pytest.raises(ValueError, match="yes"):
        load_closed_class(path)


def test_load_refuses_an_unknown_upos(tmp_path):
    """A typo must fail the build, not ship a reading nothing recognises."""
    path = tmp_path / "cc.tsv"
    path.write_text("surface\tupos\tlemma\tnote\nang\tDETT\tang\tx\n", encoding="utf-8")
    with pytest.raises(ValueError, match="DETT"):
        load_closed_class(path)


def test_load_refuses_a_duplicate_surface(tmp_path):
    path = tmp_path / "cc.tsv"
    path.write_text("surface\tupos\tlemma\tnote\nang\tDET\tang\t\nang\tPRON\tang\t\n", encoding="utf-8")
    with pytest.raises(ValueError, match="ang"):
        load_closed_class(path)


# ── the committed table ───────────────────────────────────────────────────────


@pytest.fixture(scope="module")
def table():
    lemmatizer = TableLemmatizer("ceb", get_lemma_table_path("ceb"))
    yield lemmatizer
    lemmatizer.close()


@pytest.mark.parametrize(("surface", "upos", "lemma", "only"), load_closed_class(CLOSED_CLASS))
def test_every_listed_word_is_its_surfaces_default(table, surface, upos, lemma, only):
    defaults = [(r.upos, r.lemma) for r in table.readings(surface) if r.is_default]
    assert defaults == [(upos, lemma)]
    if only:
        assert [(r.upos, r.lemma) for r in table.readings(surface)] == [(upos, lemma)]


@pytest.mark.parametrize("sentence", ["Ang atong balay dako.", "Ang among lungsod gamay."])
def test_a_pronoun_with_the_linker_never_asks_the_model(table, sentence):
    """Owner, 2026-12-05: among drops Wolff's verb 'drag to perdition'; atong never was
    Wiktionary's aton (tunatale-iiwm.14). With one reading each, a generated lesson's
    sentence reaches the ato/amo card without the model choosing a tag."""
    assert ambiguous_items(sentence, table) == []


def test_the_ambiguity_probe_still_sees_an_ambiguous_word(table):
    """Control for the test above: nagdala reads VERB dala or NOUN nagdala, so an empty
    list there means one reading, not a probe that finds nothing."""
    assert [item[2] for item in ambiguous_items("Nagdala siya og bag.", table)] == ["Nagdala"]


@pytest.mark.parametrize("surface", ["wala", "kini", "ka"])
def test_words_that_are_vocab_cards_keep_a_content_upos(table, surface):
    """Both learners' decks hold wala and kini as vocab cards. Cebuano's cloze
    route no longer reads UPOS at all (function_words.json's ``pos`` is empty
    since 2026-10-14), but a closed-class default would still misreport them to
    everything else that reads the tag. ``ka`` keeps PRON too: it IS a pronoun,
    and it reaches the cloze route through the ``include`` list (the user,
    2026-09-28)."""
    default = next(r for r in table.readings(surface) if r.is_default)
    assert default.upos not in {"ADP", "DET", "CCONJ", "SCONJ", "PART"}


def test_wiktionarys_own_readings_survive_as_non_defaults(table):
    readings = {(r.upos, r.lemma, r.is_default) for r in table.readings("apan")}
    assert ("NOUN", "apan", False) in readings
    assert ("CCONJ", "apan", True) in readings


@pytest.mark.parametrize(
    ("surface", "root"),
    [("nagdala", "dala"), ("naghikog", "hikog"), ("nagbuhi", "buhi"), ("gibuhi", "buhi"), ("gipangandoy", "pangandoy")],
)
def test_an_affixed_verb_wiktionary_also_heads_as_a_noun_defaults_to_its_root(table, surface, root):
    """Wiktionary heads ``nagdala`` as a noun ("the protagonist"), and a noun
    headword keeps its own reading by default, so "Nagdala siya og bag" taught
    nothing about ``dala`` (the user, 2026-10-03). The verb is the default now;
    the noun survives for the context resolver to pick."""
    readings = {(r.upos, r.lemma, r.is_default) for r in table.readings(surface)}
    assert ("VERB", root, True) in readings
    assert ("NOUN", surface, False) in readings


@pytest.mark.parametrize(
    ("surface", "host"),
    [("unsay", "unsa"), ("kinsay", "kinsa"), ("koy", "ko"), ("naay", "naa"), ("walay", "wala"), ("siyay", "siya")],
)
def test_a_word_carrying_the_y_particle_reads_as_its_host(table, surface, host):
    """``-y`` is its own particle, not part of the word (Wolff's Dictionary,
    headword y: the subject marker after a predicate, "Unsay ímung gibúhat?", and
    "there is (isn't) any" after náa/walà, "Walay táwu"; Wolff's course 3 B 5).
    So ``unsay`` is unsa + y and must reach the unsa card: on the live deck it had
    become a card of its own, "what is" (the owner, 2026-10-16: "Why do I still
    have unsay?"). Same UPOS as the host's default, so it behaves like the host."""
    host_default = next(r for r in table.readings(host) if r.is_default)
    defaults = [(r.upos, r.lemma) for r in table.readings(surface) if r.is_default]
    assert defaults == [(host_default.upos, host)]


# ── the marker column (tunatale-u8nz.37) ──────────────────────────────────────

#: A note that names a joined marker: "unsa + y", "basin + ug", "+ the linker".
_NOTE_NAMES_A_MARKER = re.compile(r"\+ (?:y|og|ug|nga|ang|the linker)\b")


def _closed_class_rows():
    import csv

    with open(CLOSED_CLASS, encoding="utf-8") as fh:
        body = [line for line in fh if line.strip() and not line.startswith("#")]
    return list(csv.DictReader(body, delimiter="\t"))


@pytest.mark.parametrize("row", _closed_class_rows(), ids=lambda r: r["surface"])
def test_a_row_whose_note_names_a_marker_says_which_one(row):
    """A contraction hand row names its marker (or '-', none: 'not pasaka + y'); the
    marker pass would miss some (ning: ni's default lemma is ni, not kini)."""
    if _NOTE_NAMES_A_MARKER.search(row["note"] or ""):
        assert row.get("marker"), f"{row['surface']}: the note names a marker; give it, or '-'"


def test_the_note_check_sees_a_note_that_names_a_marker():
    """Control: the pattern finds each of the shapes the notes use, and not an affix."""
    found = [n for n in ("unsa + y", "basin + ug", "dayon + og", "+ the linker", "mo- + gawas", "dala + -on")]
    assert [bool(_NOTE_NAMES_A_MARKER.search(n)) for n in found] == [True, True, True, True, False, False]


@pytest.mark.parametrize(("key", "marker"), sorted(load_closed_class_markers(CLOSED_CLASS).items()))
def test_every_listed_marker_reaches_the_table(table, key, marker):
    surface, upos, lemma = key
    reading = next(r for r in table.readings(surface) if (r.upos, r.lemma) == (upos, lemma))
    assert reading.marker == marker
