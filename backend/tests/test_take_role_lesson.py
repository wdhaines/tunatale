"""Take a Role as its own lesson (tunatale-h0q3.110).

Design and oracle: ``.beads-tasks/briefs/design-wolff-lesson-order-2026-12.md`` § Take a Role as a lesson,
rows R1-R11. A role lesson keeps its dialogue inside ``take_role.scenes`` and has no top-level
``scenes``: the readers that mint cards (Grade's sentence lines, the lesson card list, the card part
of a price) read ``story["scenes"]`` and so see nothing, which is the point (R3). The readers that
build what the lesson SAYS read both places (R11).

The fixture is the take-a-role file's own invented dialogue, moved inside ``take_role``.
"""

from __future__ import annotations

import copy

import pytest
from httpx import ASGITransport, AsyncClient

import app.api.srs as srs_mod
from app.generation.story import build_lesson_from_story
from app.languages import get_language
from app.main import app
from app.models.lesson import Lesson, SectionType, lesson_outline, story_said, story_scenes
from app.storage.lesson_io import export_lesson, import_lesson, validate_story
from app.storage.store import ContentStore
from tests._helpers.api_app_state import _clean_app_state  # noqa: F401
from tests._helpers.lemmatizer import StubLemmatizer
from tests.test_take_a_role import _story

_CEB = get_language("ceb")


def _role_story() -> dict:
    """The dialogue lesson's scenes, moved inside take_role; no key phrases, no top-level scenes."""
    dialogue = _story()
    take_role = {**dialogue["take_role"], "scenes": dialogue["scenes"]}
    return {"title": "Take a Role: At the door", "take_role": take_role}


def _build(story: dict) -> Lesson:
    validate_story(story, language=_CEB)
    return build_lesson_from_story(copy.deepcopy(story), language=_CEB)


# --- R1: sections ---------------------------------------------------------------


def test_r1_a_role_lesson_is_its_take_role_sections_and_nothing_else():
    lesson = _build(_role_story())
    assert {s.section_type for s in lesson.sections} == {SectionType.TAKE_ROLE}


def test_r1_its_sections_are_the_dialogue_lessons_take_role_sections_phrase_for_phrase():
    """Same phrases, so the same clips: the dialogue lesson's role tracks are already rendered."""
    role = _build(_role_story())
    dialogue = _build(_story())
    assert role.sections == [s for s in dialogue.sections if s.section_type is SectionType.TAKE_ROLE]


def test_r1_a_role_lesson_measures_no_dialogue_words():
    """No new-word count (R4) and nothing to gloss: its lines belong to the dialogue lesson."""
    meta = _build(_role_story()).generation_metadata
    assert meta["sentence_translations"] == {}
    assert meta["token_glosses"] == {}
    assert meta["story"]["take_role"]["scenes"]


# --- R9: what a role lesson may not carry ------------------------------------------


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("key_phrases", [{"phrase": "Maayong buntag.", "translation": "Good morning."}]),
        ("drills", [{"kind": "substitution", "model": "Sige.", "steps": [{"cue": "a", "answer": "b"}]}]),
        ("cards", {"set": "x", "items": []}),
        ("exercises", []),
        ("scenes", [{"label": "At the door", "lines": []}]),
    ],
)
def test_r9_a_role_lesson_with_another_part_is_refused_by_name(field, value):
    story = {**_role_story(), field: value}
    with pytest.raises(ValueError, match=rf"take_role\.scenes.*{field}"):
        validate_story(story, language=_CEB)


def test_r9_control_the_dialogue_lesson_with_key_phrases_and_scenes_is_valid():
    validate_story(_story(), language=_CEB)


def test_r9_take_role_scenes_must_be_a_list():
    story = _role_story()
    story["take_role"]["scenes"] = {"label": "At the door"}
    with pytest.raises(ValueError, match=r"take_role\.scenes must be a list"):
        validate_story(story, language=_CEB)


def test_r9_take_role_scenes_lines_are_checked_like_a_dialogues_and_named_by_their_place():
    story = _role_story()
    del story["take_role"]["scenes"][0]["lines"][1]["translation"]
    with pytest.raises(ValueError, match=r"take_role\.scenes\[0\]\.lines\[1\].*translation"):
        validate_story(story, language=_CEB)


def test_r9_every_role_line_needs_its_character():
    story = _role_story()
    del story["take_role"]["scenes"][1]["lines"][0]["character"]
    with pytest.raises(ValueError, match=r"take_role\.scenes\[1\]\.lines\[0\].*character"):
        validate_story(story, language=_CEB)


# --- R11: the readers of a story's scenes -------------------------------------------


def test_r11_story_scenes_reads_the_dialogue_or_a_role_lessons_lines():
    assert story_scenes(_story()) == _story()["scenes"]
    assert story_scenes(_role_story()) == _story()["scenes"]
    assert story_scenes({"title": "x"}) == []
    assert story_scenes({"take_role": {"instructions": {}}}) == []


def test_r11_story_said_reads_a_role_lessons_lines():
    """Without it a role line gets another reading than its dialogue twin, and the price shows misses."""
    dialogue, role = _story(), _role_story()
    dialogue["scenes"][0]["lines"][0]["said"] = "Maayong buntag."
    role["take_role"]["scenes"][0]["lines"][0]["said"] = "Maayong buntag."
    assert story_said(role) == story_said(dialogue) == {"Maayong buntag.": "Maayong buntag."}


@pytest.fixture
def store():
    with ContentStore(":memory:") as s:
        yield s


def test_r11_export_gives_back_the_role_lesson_as_imported(store):
    file = {"curriculum_id": "c1", "day": 1, "story": _role_story()}
    lesson_id, _ = import_lesson(store, copy.deepcopy(file), _CEB)
    assert export_lesson(store, lesson_id)["story"] == file["story"]


# --- R4: the curriculum row -------------------------------------------------------


def test_r4_a_role_lessons_outline_is_take_a_role():
    assert lesson_outline(_build(_role_story())) == {"parts": ["take_role"], "drills": []}


def test_r4_control_a_dialogue_lesson_with_take_role_still_reads_as_its_dialogue():
    assert lesson_outline(_build(_story())) == {"parts": ["key_phrases", "dialogue"], "drills": []}


# --- R3: Grade offers nothing ---------------------------------------------------------


@pytest.fixture
def _stub_lemmatizer(monkeypatch):
    monkeypatch.setattr(srs_mod, "get_lemmatizer", lambda code: StubLemmatizer())


async def _get(lesson: Lesson, srs_db, path: str) -> dict:
    content = ContentStore(":memory:")
    content.save_lesson("lesson-1", "curriculum-1", 1, lesson)
    app.state.srs_db = srs_db
    app.state.content_store = content
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        r = await c.get(path)
    assert r.status_code == 200, r.text
    return r.json()


def _offered(plan: dict) -> list:
    """Everything a Grade page offers: cards, and each list of suggestions."""
    offered = list(plan["cards"])
    for value in plan["suggestions"].values():
        if isinstance(value, list):
            offered += value
    return offered


async def test_r3_grade_offers_a_role_lesson_no_line_word_or_card(_stub_lemmatizer, srs_db):
    plan = await _get(_build(_role_story()), srs_db, "/api/srs/content/lesson-1/grade-plan")
    lines = await _get(_build(_role_story()), srs_db, "/api/srs/content/lesson-1/sentence-lines")
    assert _offered(plan) == []
    assert plan["line_spellings"] == {}
    assert lines["lines"] == []


async def test_r3_control_the_dialogue_lesson_offers_its_lines_and_words(_stub_lemmatizer, srs_db):
    plan = await _get(_build(_story()), srs_db, "/api/srs/content/lesson-1/grade-plan")
    lines = await _get(_build(_story()), srs_db, "/api/srs/content/lesson-1/sentence-lines")
    assert _offered(plan) != []
    assert lines["lines"] != []
