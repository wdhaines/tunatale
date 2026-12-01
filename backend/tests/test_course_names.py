"""Names and loans a course lesson marks, and what the Grade page offers of them (tunatale-iiwm.13).

- A word the lesson marks ``name``, ``person`` or ``loan`` is its own lemma, unless the
  lesson gives it a host: the table reads Kapitol as ka- + pitol, Abaya as abay.
- A ``person`` is never offered as a card; any other name (a place) still is.
- A demonstrative's card takes the spatial table's full English, as a pronoun's does.
"""

from __future__ import annotations

import pytest

import app.api.srs as srs_mod
from app.api.srs import _analyze_lesson_words, _resolve_gloss_translation, card_free_lemmas
from app.cards.spatial_picture import load_spatial_words, spatial_gloss
from app.generation.story import build_lesson_from_story, story_buildup_rules
from app.languages import get_language
from app.models.lesson import Lesson, Phrase, Section, SectionType, story_hosts, story_lemmas, story_people
from app.srs.transcript import extract_transcript
from tests._helpers.lemmatizer import StubLemmatizer

GLOSSES = [
    {"word": "Kapitol", "translation": "the Capitol", "kind": "loan"},
    {"word": "Abaya", "translation": "Abaya (a surname)", "kind": "person"},
    {"word": "Lahug", "translation": "Lahug (a district)", "kind": "name"},
    {"word": "Nyor", "translation": "Sir", "kind": "loan", "host": "senyor"},
    {"word": "balay", "translation": "house"},
]
TEXT = "Kapitol Abaya Lahug Nyor balay."
WRONG = {"kapitol": "pitol", "abaya": "abay", "lahug": "hug", "nyor": "x", "balay": "bay"}


def _misreads() -> StubLemmatizer:
    """The lemma table's wrong readings, alone and in a sentence."""
    lem = StubLemmatizer()
    for word, wrong in WRONG.items():
        for surface in (word, word.capitalize()):
            lem.set_lemma(surface, wrong)
            lem.set_analysis(surface, wrong)
            lem.set_analysis(f"{surface}.", wrong)
    return lem


def _lesson(glosses=GLOSSES, text: str = TEXT) -> Lesson:
    phrase = Phrase(text=text, voice_id="female-1", language_code="ceb", role="female-1")
    return Lesson(
        title="T",
        language_code="ceb",
        sections=[Section(section_type=SectionType.NATURAL_SPEED, phrases=[phrase])],
        generation_metadata={"story": {"dialogue_glosses": glosses}},
    )


EXPECTED = ["kapitol", "abaya", "lahug", "senyor"]


class TestStory:
    def test_a_marked_word_is_its_own_lemma_and_a_host_wins(self) -> None:
        story = {"dialogue_glosses": GLOSSES}
        assert story_lemmas(story) == dict(zip(["kapitol", "abaya", "lahug", "nyor"], EXPECTED, strict=True))

    def test_hosts_alone_are_unchanged(self) -> None:
        assert story_hosts({"dialogue_glosses": GLOSSES}) == {"nyor": "senyor"}

    def test_people_are_the_person_words_only(self) -> None:
        assert story_people({"dialogue_glosses": GLOSSES}) == {"abaya"}

    def test_a_hyphen_is_kept_so_the_token_is_found(self) -> None:
        story = {"dialogue_glosses": [{"word": "Coca-Cola", "translation": "x", "kind": "person"}, "junk"]}
        assert story_lemmas(story) == {"coca-cola": "coca-cola"}
        assert story_people(story) == {"coca-cola"}

    def test_a_person_is_never_broken_up(self) -> None:
        assert "abaya" in story_buildup_rules({"dialogue_glosses": GLOSSES}).skip_words


class TestLemma:
    def test_the_reader(self) -> None:
        from app.srs.database import SRSDatabase

        words = extract_transcript(_lesson(), SRSDatabase(":memory:"), _misreads()).dialogue_lines[0].words
        assert [w.lemma for w in words[:4]] == EXPECTED

    def test_a_listen_and_grade(self, srs_db, monkeypatch) -> None:
        monkeypatch.setattr(srs_mod, "get_lemmatizer", lambda _code: _misreads())
        assert set(EXPECTED) <= set(_analyze_lesson_words(_lesson(), srs_db).occurrences)

    def test_the_gloss_map(self) -> None:
        story = {
            "title": "T",
            "key_phrases": [],
            "scenes": [{"label": "S", "lines": [{"speaker": "female-1", "text": TEXT, "translation": "x"}]}],
            "dialogue_glosses": GLOSSES,
        }
        glosses = build_lesson_from_story(story, get_language("ceb")).generation_metadata["token_glosses"]
        assert glosses["senyor"] == "Sir"
        assert "abay" not in glosses


class TestNeverOffered:
    def test_people_join_the_ignore_list_and_places_do_not(self, srs_db) -> None:
        srs_db.add_ignored_lemma("ceb", "Uy")
        assert card_free_lemmas(srs_db, _lesson()) == {"uy", "abaya"}

    def test_control_a_lesson_with_no_people_adds_nothing(self, srs_db) -> None:
        assert card_free_lemmas(srs_db, _lesson([GLOSSES[2]])) == set()


class TestDemonstrativeGloss:
    @pytest.mark.parametrize(
        ("word", "gloss"),
        [
            ("kana", "that (near you, not me)"),
            ("kini", "this (near you and me)"),
            ("to", "that (far from both of us)"),
            ("kiri", "this (near me, not you)"),
        ],
    )
    def test_a_demonstrative_has_its_full_english(self, word: str, gloss: str) -> None:
        assert spatial_gloss(word, "ceb") == gloss
        assert _resolve_gloss_translation(word, {word: "that"}, {word}, word, language_code="ceb") == gloss

    @pytest.mark.parametrize("word", ["balay", "ibabaw"])
    def test_control_another_word_keeps_the_lessons(self, word: str) -> None:
        assert spatial_gloss(word, "ceb") is None
        assert _resolve_gloss_translation(word, {word: "x"}, {word}, word, language_code="ceb") == "x"

    async def test_a_reader_add_takes_it_too(self, api_app_state) -> None:
        from httpx import ASGITransport, AsyncClient

        from app.common.guid import compute_guid
        from app.main import app

        body = {"surface": "kana", "lemma": "kana", "sentence": "Kana ba?", "language_code": "ceb"}
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            resp = await client.post("/api/srs/items/base", json={**body, "translation": "that"})
        assert resp.status_code == 200
        card = api_app_state.get_collocation_by_guid(compute_guid("kana", "ceb", ""))
        assert card.syntactic_unit.translation == "that (near you, not me)"

    def test_every_table_gloss_is_for_a_drawn_word(self) -> None:
        import json

        from app.languages import get_spatial_path

        table = json.loads(get_spatial_path("ceb").read_text(encoding="utf-8"))["glosses"]
        assert set(table) <= set(load_spatial_words("ceb"))


class TestPhraseSpans:
    """A phrase card is keyed by the lemmatizer, so its span is matched on the lemmatizer's lemmas,
    before the lesson's own readings replace them (tunatale-h08n, a regression of #463)."""

    CASES = pytest.mark.parametrize(
        ("phrase", "glosses"),
        [
            ("gyud nang", [{"word": "nang", "translation": "that", "host": "na"}]),
            ("pitol Abaya", [{"word": "Abaya", "translation": "a surname", "kind": "person"}]),
            ("gyud nang", []),  # the control: no reading of the lesson's own
            ("pitol Abaya", []),
        ],
    )

    @staticmethod
    def _setup(db, phrase: str, glosses: list[dict], monkeypatch):
        from app.models.syntactic_unit import SyntacticUnit

        lem = _misreads()
        monkeypatch.setattr(srs_mod, "get_lemmatizer", lambda _code: lem)
        unit = SyntacticUnit(text=phrase, translation="x", word_count=2, difficulty=1, source="user", card_type="vocab")
        db.add_collocation(unit, "ceb")
        return lem, _lesson(glosses, f"Mao {phrase} balaya.")

    @CASES
    def test_a_listen_matches_it(self, srs_db, monkeypatch, phrase: str, glosses: list[dict]) -> None:
        _, lesson = self._setup(srs_db, phrase, glosses, monkeypatch)
        assert len(_analyze_lesson_words(lesson, srs_db).phrase_cards) == 1

    @CASES
    def test_the_reader_paints_it(self, srs_db, monkeypatch, phrase: str, glosses: list[dict]) -> None:
        lem, lesson = self._setup(srs_db, phrase, glosses, monkeypatch)
        words = extract_transcript(lesson, srs_db, lem).dialogue_lines[0].words
        assert [w.collocation_span_id is not None for w in words] == [False, True, True, False]
