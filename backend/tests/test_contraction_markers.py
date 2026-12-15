"""The marker in a joined word: counted once per use, shown in the reader (tunatale-u8nz.37).

Design: .beads-tasks/briefs/design-u8nz37-contraction-markers-2026-12.md § 4.3-4.5, oracle
O10-O15. ``kog`` reads as its host ``ko`` and names the ``og`` it dropped. The host card,
its listen and Grade rows and its reader token are unchanged (O13); the marker gets one
count per use (O11) and is never MINTED from a joined use, because a cloze built from
``kog`` would blank ``{{c1::kog}}`` (O12). A course word takes the book's markers or
none, never the table's (O10). The reader's tooltip shows the parts (O15).

Cebuano throughout: only the Cebuano table names markers. The real committed table,
built directly (tests pin ``settings.lemmatizer_type`` to lowercase).
"""

from __future__ import annotations

import dataclasses

import pytest

import app.api.srs as srs_mod
import app.languages as _langs
from app.languages import get_lemma_table_path, joined_parts_line
from app.models.language import Language
from app.models.lesson import Lesson, Phrase, Section, SectionType, story_markers
from app.models.syntactic_unit import SyntacticUnit
from app.srs.lemma_table import TableLemmatizer
from app.srs.transcript import extract_transcript


@pytest.fixture(scope="module")
def ceb():
    lemmatizer = TableLemmatizer("ceb", get_lemma_table_path("ceb"))
    yield lemmatizer
    lemmatizer.close()


class _NoMarkers:
    """The same table with every marker dropped: the code before the marker pass, for O13."""

    def __init__(self, inner: TableLemmatizer) -> None:
        self._inner = inner
        self._cache_version = inner._cache_version + "+no-markers"

    def lemmatize(self, word, language_code):
        return self._inner.lemmatize(word, language_code)

    def analyze(self, word, language_code):
        return self._inner.analyze(word, language_code)

    def analyze_sentence(self, sentence, language_code):
        return [dataclasses.replace(a, marker="") for a in self._inner.analyze_sentence(sentence, language_code)]


@pytest.fixture(autouse=True)
def _table(monkeypatch, ceb):
    monkeypatch.setattr(srs_mod, "get_lemmatizer", lambda code: ceb)


def _lesson(*lines: str, glosses: list[dict] | None = None) -> Lesson:
    lesson = Lesson(
        title="T",
        language_code="ceb",
        sections=[
            Section(
                section_type=SectionType.NATURAL_SPEED,
                phrases=[Phrase(text=t, voice_id="female-1", language_code="ceb", role="female-1") for t in lines],
            )
        ],
    )
    if glosses is not None:
        lesson.generation_metadata = {"story": {"dialogue_glosses": glosses}}
    return lesson


def _words(lesson, db):
    return srs_mod._analyze_lesson_words(lesson, db)


def _card(db, text: str, *, word_count: int = 1) -> int:
    db.add_collocation(
        SyntacticUnit(text=text, translation=f"t-{text}", word_count=word_count, difficulty=1, source="t", lemma=text),
        language_code="ceb",
    )
    return db.get_collocation_id_by_guid(db.get_collocation(text).guid)


# ── O11: the marker is counted once per use ────────────────────────────────────


def test_a_joined_use_and_a_free_use_each_count_the_marker(srs_db):
    words = _words(_lesson("Mopalit kog isda.", "Nagdala ko og kape."), srs_db)
    assert (words.occurrences["og"], words.occurrences["ko"]) == (2, 2)
    # the free use is the marker's sentence, surface and spelling; the joined one adds none
    assert words.first_sentence["og"] == "Nagdala ko og kape."
    assert words.first_surface["og"] == "og"
    assert words.surfaces["og"] == {"og"}
    # the host is the joined word's, as before
    assert words.first_surface["ko"] == "kog"


def test_control_before_the_marker_pass_og_counted_once(srs_db, monkeypatch, ceb):
    monkeypatch.setattr(srs_mod, "get_lemmatizer", lambda code: _NoMarkers(ceb))
    words = _words(_lesson("Mopalit kog isda.", "Nagdala ko og kape."), srs_db)
    assert words.occurrences["og"] == 1


@pytest.mark.parametrize(
    ("line", "marker"), [("Unsay imong ngalan?", "y"), ("Maayong buntag.", "nga"), ("Naa koy kwarta.", "y")]
)
def test_each_written_tail_counts_its_marker(srs_db, line, marker):
    assert _words(_lesson(line), srs_db).occurrences[marker] >= 1


# ── O12: a marker cloze is never minted from a joined use ──────────────────────


def test_a_marker_used_only_joined_is_no_row_and_no_candidate(srs_db):
    words = _words(_lesson("Mopalit kog isda."), srs_db)
    assert words.occurrences["og"] == 1
    assert "og" not in words.first_sentence
    assert "og" not in words.first_surface
    assert "og" not in words.surfaces


# ── O10: the course's markers win ──────────────────────────────────────────────


def test_story_markers_are_keyed_by_the_casefolded_word():
    story = {"dialogue_glosses": [{"word": "Kog", "host": "ko", "markers": ["og"]}, {"word": "x", "markers": "og"}]}
    assert story_markers(story) == {"kog": ("og",)}


@pytest.mark.parametrize(
    ("gloss", "line", "counted", "not_counted"),
    [
        ({"word": "kog", "host": "ko", "markers": ["og"]}, "Mopalit kog isda.", "og", None),
        # the table reads mang as man + nga; the book says man + ang
        ({"word": "mang", "host": "man", "markers": ["ang"]}, "Unsa mang ngalan nimo?", "ang", "nga"),
        # Asay is a person (a speaker in Wolff's book): the table's asa + y is no reading of it
        ({"word": "Asay", "kind": "person"}, "Salamat, Asay.", None, "y"),
        # a course host with no markers yet takes none until its re-import
        ({"word": "kog", "host": "ko"}, "Mopalit kog isda.", None, "og"),
    ],
)
def test_a_course_word_takes_the_books_markers_or_none(srs_db, gloss, line, counted, not_counted):
    words = _words(_lesson(line, glosses=[gloss]), srs_db)
    if counted is not None:
        assert words.occurrences[counted] == 1
    if not_counted is not None:
        assert not_counted not in words.occurrences


@pytest.mark.parametrize(("line", "marker"), [("Unsa mang ngalan nimo?", "nga"), ("Salamat, Asay.", "y")])
def test_control_without_the_course_reading_the_table_marks_it(srs_db, line, marker):
    assert _words(_lesson(line), srs_db).occurrences[marker] == 1


# ── O13: the host is unchanged ─────────────────────────────────────────────────


def _kog(db, lemmatizer):
    lesson = _lesson("Mopalit kog isda.")
    token = next(w for w in extract_transcript(lesson, db, lemmatizer).dialogue_lines[0].words if w.surface == "kog")
    return token.lemma, token.srs_item_id, token.srs_state, token.active_state, token.is_due


def test_the_hosts_reader_token_is_the_same_with_and_without_the_marker(srs_db, ceb):
    ko = _card(srs_db, "ko")
    assert _kog(srs_db, ceb) == _kog(srs_db, _NoMarkers(ceb))
    assert _kog(srs_db, ceb)[:2] == ("ko", ko)


def test_the_hosts_counts_and_rows_are_the_same_with_and_without_the_marker(srs_db, monkeypatch, ceb):
    _card(srs_db, "ko")
    lesson = _lesson("Mopalit kog isda.", "Nagdala ko og kape.")
    marked = _words(lesson, srs_db)
    monkeypatch.setattr(srs_mod, "get_lemmatizer", lambda code: _NoMarkers(ceb))
    unmarked = _words(lesson, srs_db)
    assert list(marked.first_sentence) == list(unmarked.first_sentence)
    assert marked.surfaces == unmarked.surfaces
    assert marked.occurrences - unmarked.occurrences == {"og": 1}


# ── O14: inside a phrase card, neither host nor marker ─────────────────────────


def test_a_joined_word_inside_a_phrase_card_credits_neither(srs_db):
    _card(srs_db, "kog isda", word_count=2)
    words = _words(_lesson("Mopalit kog isda."), srs_db)
    assert words.phrase_cards
    assert "og" not in words.occurrences
    assert "ko" not in words.occurrences


# ── O15: the reader's parts line ───────────────────────────────────────────────


def _parts(line: str, db, lemmatizer, glosses=None) -> dict[str, str | None]:
    tokens = extract_transcript(_lesson(line, glosses=glosses), db, lemmatizer).dialogue_lines[0].words
    return {w.surface: w.parts for w in tokens}


@pytest.mark.parametrize(
    ("line", "surface", "parts"),
    [
        ("Mopalit kog isda.", "kog", "ko + -g (og)"),
        ("Unsay imong ngalan?", "Unsay", "unsa + -y"),
        ("Unsay imong ngalan?", "imong", "imo + -ng (nga)"),
        ("Ang akong balay.", "akong", "ako + -ng (nga)"),
        ("Daghang salamat.", "Daghang", "daghan + -g (nga)"),
        ("Naa pa say isda.", "say", "usab + -y"),
        # F4 (PR #556 review): the tail comes from the host, not from surface == lemma + g
        ("Ang akong igsoong babaye.", "igsoong", "igsuon + -g (nga)"),
        ("Moadto pang kita.", "pang", "pa + -ng (nga)"),
        # 07zk: sa -> s after a function word
        ("Mopuyo siyas Sugbo.", "siyas", "siya + -s (sa)"),
    ],
)
def test_a_joined_word_shows_its_parts(srs_db, ceb, line, surface, parts):
    assert _parts(line, srs_db, ceb)[surface] == parts


def test_a_joined_word_opens_no_chart(srs_db, ceb):
    tokens = extract_transcript(_lesson("Mopalit kog isda."), srs_db, ceb).dialogue_lines[0].words
    assert next(w for w in tokens if w.surface == "kog").chart is None


def test_a_course_words_own_line_wins(srs_db, ceb):
    gloss = {"word": "kog", "host": "ko", "markers": ["og"], "parts": "ko I + -g (og)"}
    assert _parts("Mopalit kog isda.", srs_db, ceb, [gloss])["kog"] == "ko I + -g (og)"


def test_a_plain_word_keeps_todays_line(srs_db, ceb):
    """isda has no parts; the joined line adds nothing to a word with no marker."""
    assert _parts("Mopalit kog isda.", srs_db, ceb)["isda"] is None
    assert _parts("Mopalit kog isda.", srs_db, _NoMarkers(ceb))["kog"] is None


@pytest.mark.parametrize(
    ("lemma", "marker", "line"),
    [
        ("kini", "si", "kini + -s (si)"),  # kinis
        ("didto", "sa", "didto + -s (sa)"),  # didtos
        ("balay", "ni", "balay + -ng (ni)"),  # balayng
        ("kini", "ang", "kini + -ng (ang)"),  # kining
        ("bisan", "ug", "bisan + -g (ug)"),  # bisag
        ("daghan", "ang", "daghan + -g (ang)"),  # daghang
    ],
)
def test_each_marker_writes_its_own_contraction(lemma, marker, line):
    """Wolff 3 F 2: ug -> g, sa and si -> s, nga, ang and ni -> ng (g after an n-final host)."""
    assert joined_parts_line("ceb", lemma, (marker,)) == line


def test_the_y_particle_writes_its_bare_tail():
    assert joined_parts_line("ceb", "unsa", ("y",)) == "unsa + -y"


@pytest.mark.parametrize("markers", [(), ("og", "y")])
def test_no_marker_or_more_than_one_writes_no_line(markers):
    """More than one marker: the course gives those words their own line."""
    assert joined_parts_line("ceb", "ko", markers) is None


def test_a_marker_cebuano_does_not_join_writes_no_line():
    """Only the markers Wolff 3 F 2 names have a tail; any other reads as no line, not a guess."""
    assert joined_parts_line("ceb", "kini", ("ka",)) is None


def _with_language(monkeypatch, **facets) -> None:
    monkeypatch.setattr(
        _langs,
        "_CONFIGS",
        {
            **_langs._CONFIGS,
            "xx": _langs.LanguageConfig(
                language=Language(code="xx", name="XX", native_name="XX", script="latin", tts_voice_map={}),
                **facets,
            ),
        },
    )


def test_the_tails_are_the_plugins_own(monkeypatch):
    """Core writes no tail of its own: a language's plugin says how its markers join (tunatale-xz8x)."""
    _with_language(monkeypatch, joined_parts_fn=lambda lemma, markers: f"{lemma} ~ {'/'.join(markers)}")
    assert joined_parts_line("xx", "host", ("q",)) == "host ~ q"


def test_a_language_with_no_joined_parts_writes_none(monkeypatch):
    """A marker in a language that supplies no tails reads as no line, never as Cebuano's."""
    _with_language(monkeypatch)
    assert joined_parts_line("xx", "kini", ("ang",)) is None
    assert joined_parts_line("zz-unregistered", "kini", ("ang",)) is None
