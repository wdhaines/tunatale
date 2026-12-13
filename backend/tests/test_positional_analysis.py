"""A line's analysis is read by POSITION, not by spelling (tunatale-xe2y).

``TableLemmatizer.analyze_sentence`` reads each token in context: title-case
``Nay`` is nanay and ``nay`` the particle na; ``ni`` before a name is the marker
and any other ``ni`` is kini. Both consumers of that analysis, the listen path
(``lemmatize_surfaces_in_context`` via ``line_readings``) and the Reader
(``extract_transcript``), used to key it by the lowercased surface, so the last
reading of a spelling won for every occurrence in the line
(findings-review-2026-12-04-batch2 § F1).
"""

from __future__ import annotations

from collections import Counter

import pytest
from httpx import ASGITransport, AsyncClient

from app.languages import get_lemma_table_path
from app.main import app
from app.models.lesson import Lesson, Phrase, Section, SectionType
from app.models.syntactic_unit import SyntacticUnit
from app.srs.database import SRSDatabase
from app.srs.lemma_table import TableLemmatizer
from app.srs.lemmatizer import TokenAnalysis, lemmatize_surfaces_in_context
from app.srs.tokenizer import tokenize
from app.srs.transcript import extract_transcript
from tests._helpers.lemmatizer import StubLemmatizer

#: (line, spelling, the reading of each occurrence of the spelling, in order)
ROWS = [
    ("Nay, wala nay bugas.", "nay", ["nanay", "na"]),
    ("Wala nay bugas, Nay.", "nay", ["na", "nanay"]),
    ("Pila man ni, ni Maria?", "ni", ["kini", "ni"]),
    ("Ang balay ni Maria, nindot ni.", "ni", ["ni", "kini"]),
]
#: One occurrence each: green before the fix too.
CONTROLS = [
    ("Nay, asa ka?", "nay", ["nanay"]),
    ("Wala nay bugas.", "nay", ["na"]),
]
ALL = ROWS + CONTROLS


@pytest.fixture(scope="module")
def ceb():
    lemmatizer = TableLemmatizer("ceb", get_lemma_table_path("ceb"))
    yield lemmatizer
    lemmatizer.close()


def _lesson(text: str) -> Lesson:
    return Lesson(
        title="T",
        language_code="ceb",
        sections=[
            Section(
                section_type=SectionType.NATURAL_SPEED,
                phrases=[Phrase(text=text, voice_id="female-1", language_code="ceb", role="female-1")],
            )
        ],
        key_phrases=[],
    )


def _seed_cards(db: SRSDatabase) -> dict[str, int]:
    for text, translation, card_type in (
        ("nanay", "mother", "vocab"),
        ("na", "already", "vocab"),
        ("kini", "this", "vocab"),
        ("ni", "of (name)", "cloze"),
    ):
        db.add_collocation(
            SyntacticUnit(
                text=text,
                translation=translation,
                word_count=1,
                difficulty=1,
                source="llm",
                lemma=text,
                card_type=card_type,
            ),
            language_code="ceb",
        )
    return {lemma: db.get_collocation_by_lemma_with_id(lemma)[0] for lemma in ("nanay", "na", "kini", "ni")}


# ── the lemmatizer itself reads each occurrence right (control for every row) ──


@pytest.mark.parametrize(("line", "spelling", "expected"), ALL)
def test_the_table_reads_each_occurrence_in_context(ceb, line, spelling, expected):
    analysis = ceb.analyze_sentence(line, "ceb")
    assert [ta.lemma for ta in analysis if ta.surface.casefold() == spelling] == expected


# ── the listen path ───────────────────────────────────────────────────────────


@pytest.mark.parametrize(("line", "spelling", "expected"), ALL)
def test_the_listen_path_reads_each_occurrence_by_position(ceb, line, spelling, expected):
    surfaces = tokenize(line)
    lemmas = lemmatize_surfaces_in_context(surfaces, line, ceb, "ceb")
    got = [lemma for surface, lemma in zip(surfaces, lemmas, strict=True) if surface.casefold() == spelling]
    assert got == expected


@pytest.mark.parametrize(("line", "spelling", "expected"), ALL)
def test_a_listen_counts_each_occurrence_as_its_own_word(ceb, srs_db, monkeypatch, line, spelling, expected):
    import app.api.srs as srs_mod

    monkeypatch.setattr(srs_mod, "get_lemmatizer", lambda code: ceb)
    words = srs_mod._analyze_lesson_words(_lesson(line), srs_db)
    want = Counter(expected)
    assert {lemma: words.occurrences[lemma] for lemma in ("nanay", "na", "kini", "ni")} == {
        lemma: want[lemma] for lemma in ("nanay", "na", "kini", "ni")
    }


# ── the Reader: the card each occurrence links to (WordSpan's srs_item_id) ────


@pytest.mark.parametrize(("line", "spelling", "expected"), ALL)
def test_the_reader_links_each_occurrence_to_its_own_card(ceb, line, spelling, expected):
    db = SRSDatabase(":memory:")
    ids = _seed_cards(db)
    words = extract_transcript(_lesson(line), db, ceb).dialogue_lines[0].words
    got = [(w.lemma, w.srs_item_id) for w in words if w.surface.casefold() == spelling]
    assert got == [(lemma, ids[lemma]) for lemma in expected]


@pytest.mark.parametrize(("line", "spelling", "expected"), ALL)
async def test_the_transcript_route_links_each_occurrence_to_its_own_card(
    ceb, api_app_state, monkeypatch, line, spelling, expected
):
    import app.api.srs as srs_mod

    monkeypatch.setattr(srs_mod, "get_lemmatizer", lambda code: ceb)
    ids = _seed_cards(api_app_state)
    app.state.content_store.save_lesson("lesson-ceb", "curriculum-1", 1, _lesson(line))

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.get("/api/srs/content/lesson-ceb/transcript")

    assert response.status_code == 200
    words = response.json()["dialogue_lines"][0]["words"]
    got = [(w["lemma"], w["srs_item_id"]) for w in words if w["surface"].casefold() == spelling]
    assert got == [(lemma, ids[lemma]) for lemma in expected]


# ── the Reader's word class is per position too (the card a homograph picks) ──


def test_the_reader_reads_each_occurrences_word_class_by_position():
    """Two cards for one spelling, told apart by word class: each occurrence picks by its OWN tag."""
    db = SRSDatabase(":memory:")
    ids = {}
    for key, translation in (("noun", "plane"), ("verb", "to fly")):
        db.add_collocation(
            SyntacticUnit(
                text="fly",
                translation=translation,
                word_count=1,
                difficulty=1,
                source="anki",
                lemma="fly",
                disambig_key=key,
            ),
            language_code="no",
        )
        with db._get_conn() as conn:
            ids[key] = conn.execute("SELECT id FROM collocations WHERE disambig_key = ?", (key,)).fetchone()[0]
    line = "Et fly kan fly."
    stub = StubLemmatizer()
    stub.set_sentence(
        line,
        [
            TokenAnalysis(surface="Et", lemma="en", upos="DET"),
            TokenAnalysis(surface="fly", lemma="fly", upos="NOUN"),
            TokenAnalysis(surface="kan", lemma="kunne", upos="AUX"),
            TokenAnalysis(surface="fly", lemma="fly", upos="VERB"),
        ],
    )
    lesson = _lesson(line)
    lesson.language_code = "no"
    lesson.sections[0].phrases[0].language_code = "no"
    words = extract_transcript(lesson, db, stub).dialogue_lines[0].words
    assert [w.srs_item_id for w in words if w.surface == "fly"] == [ids["noun"], ids["verb"]]


# ── the alignment itself ───────────────────────────────────────────────────────


def test_align_pairs_each_surface_with_the_next_matching_token():
    from app.srs.lemmatizer import align_analyses

    analysis = [TokenAnalysis("Nay", "nanay"), TokenAnalysis(",", ","), TokenAnalysis("nay", "na")]
    assert [ta.lemma if ta else None for ta in align_analyses(["Nay", "nay"], analysis)] == ["nanay", "na"]


def test_align_falls_back_to_the_spellings_reading_when_the_tokens_run_out():
    """A surface the in-order walk cannot place still gets its spelling's reading, as before."""
    from app.srs.lemmatizer import align_analyses

    analysis = [TokenAnalysis("a", "x")]
    assert [ta.lemma for ta in align_analyses(["a", "a"], analysis)] == ["x", "x"]


def test_align_gives_none_for_a_surface_the_analysis_lacks():
    from app.srs.lemmatizer import align_analyses

    assert align_analyses(["zz"], [TokenAnalysis("a", "x")]) == [None]
