"""A key phrase an earlier lesson already taught does not come back as a key phrase (tunatale-14b9).

The owner, day 17 (Wolff 3 part 1): "Walay sapayan." was a key phrase there
after "Way sapayan." on days 2 and 6, and it sounded like part of an earlier
key phrase. At import, each key phrase is checked against the key phrases of
the days before it in the curriculum's order:

- the same phrase (case and punctuation aside): leaves Key Phrases;
- a phrase contained, word for word, in an earlier key phrase: leaves too;
- a short/long-form pair (a contraction the language lists): leaves too, as the
  same expression (xhigh call 2026-12-16).

The line itself always stays in the dialogue.
"""

from __future__ import annotations

import copy
import logging

import pytest
from httpx import ASGITransport, AsyncClient

from app.generation.key_phrase_repeats import Repeat, find_repeats
from app.generation.story import build_lesson_from_story
from app.languages import get_language
from app.main import app
from app.models.curriculum import Curriculum, CurriculumDay
from app.models.lesson import Lesson, SectionType
from app.srs.database import SRSDatabase
from app.storage.lesson_io import import_lesson
from app.storage.store import ContentStore
from tests._helpers.api_app_state import _clean_app_state  # noqa: F401

LANG = "no"


def _story(*phrases: str, lines: tuple[str, ...] = ()) -> dict:
    return {
        "title": f"Lesson {phrases[0] if phrases else lines[0]}",
        "key_phrases": [{"phrase": p, "translation": f"<{p}>"} for p in phrases],
        "scenes": [
            {
                "label": "S",
                "lines": [{"speaker": "female-1", "text": t, "translation": f"<{t}>"} for t in (*phrases, *lines)],
            }
        ],
    }


def _store(code: str = LANG, orders: dict[int, int] | None = None) -> ContentStore:
    store = ContentStore(":memory:")
    days = [
        CurriculumDay(
            day=d, title=f"d{d}", focus="f", learning_objective="o", collocations=[], order=(orders or {}).get(d)
        )
        for d in range(1, 10)
    ]
    store.save_curriculum("c1", Curriculum(id="c1", topic="t", language_code=code, cefr_level="A1", days=days))
    return store


def _import(store: ContentStore, day: int, story: dict, code: str = LANG) -> Lesson:
    return import_lesson(store, {"curriculum_id": "c1", "day": day, "story": story}, get_language(code))[1]


def _key_phrases(lesson: Lesson) -> list[str]:
    return [kp.phrase for kp in lesson.key_phrases]


def _section_text(lesson: Lesson, section_type: SectionType) -> list[str]:
    return [p.text for s in lesson.sections if s.section_type is section_type for p in s.phrases]


class TestAtImport:
    def test_an_exact_repeat_leaves_key_phrases_and_stays_in_the_dialogue(self):
        """(b) Case and punctuation aside."""
        store = _store()
        _import(store, 1, _story("Takk skal du ha."))

        lesson = _import(store, 2, _story("takk skal du ha", "God morgen."))

        assert _key_phrases(lesson) == ["God morgen."]
        assert "takk skal du ha" not in _section_text(lesson, SectionType.KEY_PHRASES)
        assert "takk skal du ha" in _section_text(lesson, SectionType.NATURAL_SPEED)
        assert [kp["phrase"] for kp in lesson.generation_metadata["story"]["key_phrases"]] == ["God morgen."]

    def test_a_contained_repeat_leaves_key_phrases(self):
        """(c) "toget" is a word of day 1's "Hvor er toget?"."""
        store = _store()
        _import(store, 1, _story("Hvor er toget?"))

        assert _key_phrases(_import(store, 2, _story("toget", "God morgen."))) == ["God morgen."]

    def test_containment_is_by_whole_words(self):
        """The control for (c): "get" is inside "toget" as letters, not as a word."""
        store = _store()
        _import(store, 1, _story("Hvor er toget?"))

        assert _key_phrases(_import(store, 2, _story("get", "God morgen."))) == ["get", "God morgen."]

    def test_a_first_time_phrase_stays(self):
        """(d) A longer phrase that contains an earlier one teaches more, and stays."""
        store = _store()
        _import(store, 1, _story("God morgen."))

        assert _key_phrases(_import(store, 2, _story("God morgen, Kari.", "Hvor er toget?"))) == [
            "God morgen, Kari.",
            "Hvor er toget?",
        ]

    def test_a_lesson_with_no_repeats_builds_as_before(self):
        """(e) The guard: identical to the build step alone."""
        store = _store()
        _import(store, 1, _story("God morgen."))
        story = _story("Hvor er toget?", lines=("Takk.",))

        lesson = _import(store, 2, copy.deepcopy(story))

        assert lesson.to_json() == build_lesson_from_story(story, language=get_language(LANG)).to_json()

    def test_earlier_follows_the_curriculums_order_not_the_day_number(self):
        """Day 5 comes first in the book's order, day 1 after day 2: only day 5 has been taught by day 2."""
        store = _store(orders={5: 1, 2: 2, 1: 3})
        _import(store, 5, _story("Takk."))
        _import(store, 1, _story("Ha det."))

        assert _key_phrases(_import(store, 2, _story("Takk.", "Ha det."))) == ["Ha det."]

    def test_the_days_own_earlier_import_does_not_count(self):
        """A re-import of the same day is not a later lesson."""
        store = _store()
        _import(store, 2, _story("Takk.", "Ha det."))

        assert _key_phrases(_import(store, 2, _story("Takk.", "Ha det."))) == ["Takk.", "Ha det."]

    def test_a_drop_is_logged(self, caplog):
        caplog.set_level(logging.WARNING)
        store = _store()
        _import(store, 1, _story("Takk."))

        _import(store, 2, _story("Takk.", "Ha det."))

        assert any("KEY_PHRASE_ALREADY_TAUGHT" in r.getMessage() and "Takk." in r.getMessage() for r in caplog.records)


class TestAShortFormPair:
    def test_walay_after_way_leaves_key_phrases(self, caplog):
        """(a) Day 17's "Walay sapayan." after "Way sapayan." on day 2 is the same expression (xhigh call
        2026-12-16: Wolff's dictionary, sapayan, "walay — you're welcome", illustrated with "Way sapayan"),
        so it leaves Key Phrases like a repeat; the line stays in the dialogue."""
        caplog.set_level(logging.WARNING)
        store = _store("ceb")
        _import(store, 2, _story("Way sapayan."), "ceb")

        lesson = _import(store, 7, _story("Walay sapayan.", "Maayong buntag."), "ceb")

        assert _key_phrases(lesson) == ["Maayong buntag."]
        assert any(
            "KEY_PHRASE_ALREADY_TAUGHT" in r.getMessage()
            and "Walay sapayan." in r.getMessage()
            and "kind=short_form" in r.getMessage()
            for r in caplog.records
        )

    def test_way_after_walay_leaves_too(self):
        """Both directions: the short form after its long form is the same expression."""
        assert [r.kind for r in find_repeats(["Way sapayan."], [(2, "Walay sapayan.")], "ceb")] == ["short_form"]

    def test_find_repeats_names_the_pair_and_the_day(self):
        found = find_repeats(["Walay sapayan."], [(2, "Way sapayan."), (6, "Way sapayan.")], "ceb")

        assert found == [Repeat("Walay sapayan.", "Way sapayan.", 2, "short_form")]

    def test_a_word_pair_from_the_short_form_list_counts_too(self):
        """``ron`` / ``karon`` is one of the language's short forms."""
        assert [r.kind for r in find_repeats(["Mangadto ta karon?"], [(3, "Mangadto ta ron?")], "ceb")] == [
            "short_form"
        ]

    def test_kiring_is_not_a_short_form_of_kining(self):
        """Two words, not one: *kiri* is near the speaker only, *kini* near both (Wolff; tunatale-tegj.17).

        Control: kanang/kining, a pair no list ever held, reports nothing either.
        """
        assert find_repeats(["Kiring balaya."], [(1, "Kining balaya.")], "ceb") == []
        assert find_repeats(["Kanang balaya."], [(1, "Kining balaya.")], "ceb") == []

    def test_a_language_with_no_short_forms_reports_no_pair(self):
        assert find_repeats(["Takk skal du ha."], [(1, "Tusen takk.")], LANG) == []


class TestTheImportRoute:
    @pytest.fixture
    def store(self):
        from app.generation.pipeline import LessonPipeline
        from app.llm.activity import ActivityLog

        store = _store()
        app.state.content_store = store
        app.state.language = get_language(LANG)
        app.state.srs_db = SRSDatabase(":memory:")
        app.state.pipeline = LessonPipeline(
            story_generator=None,
            renderer=None,
            audio_dir=None,
            content_stores={LANG: store},
            languages={LANG: get_language(LANG)},
            srs_dbs={},
            activity_log=ActivityLog(maxlen=100),
            llm_client=None,
        )
        return store

    async def test_drops_a_repeat_too(self, store):
        _import(store, 1, _story("Takk skal du ha."))
        story = _story("Takk skal du ha.", "God morgen.")
        story["dialogue_glosses"] = [{"word": "takk", "translation": "thanks"}]
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
            resp = await c.post("/api/story/import", json={"curriculum_id": "c1", "day": 2, "story": story})

        assert resp.status_code == 201, resp.text
        assert _key_phrases(store.get_latest_lesson_by_day("c1", 2)[1]) == ["God morgen."]
