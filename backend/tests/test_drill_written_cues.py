"""A drill cue carries its written spelling beside the spoken one (tunatale-h0q3.82)."""

from __future__ import annotations

import json

import pytest
from httpx import ASGITransport, AsyncClient

from app.main import app
from app.models.lesson import Lesson, story_drill_spellings
from app.storage.store import ContentStore
from tests._helpers.api_app_state import _clean_app_state  # noqa: F401

STEP = {"cue": "si Huwan", "answer": "Nia si Huwan.", "cue_written": "si Juan", "answer_written": "Nîa si Juan."}
DRILL = {
    "kind": "substitution",
    "model": "Nia siya.",
    "model_written": "Nîa siyá.",
    "steps": [STEP, {"cue": "sila", "answer": "x"}],
}


class TestSpellings:
    def test_model_cue_and_answer(self) -> None:
        assert story_drill_spellings({"drills": [DRILL]}) == {
            "Nia siya.": "Nîa siyá.",
            "si Huwan": "si Juan",
            "Nia si Huwan.": "Nîa si Juan.",
        }

    def test_none_without_drills(self) -> None:
        assert story_drill_spellings({}) == {} == story_drill_spellings({"drills": None})

    def test_a_text_written_two_ways_is_shown_as_spoken(self) -> None:
        other = {**STEP, "cue_written": "si Júan"}
        assert "si Huwan" not in story_drill_spellings({"drills": [{"kind": "transformation", "steps": [STEP, other]}]})


def _cue(text: str, role: str) -> dict:
    return {"index": 0, "section_type": "affix_drill", "role": role, "language_code": "ceb", "text": text}


async def _audio(store, lesson_id: str) -> dict:
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.get(f"/api/audio/lesson/{lesson_id}")
    assert resp.status_code == 200, resp.text
    return resp.json()


@pytest.mark.parametrize("story", [{"drills": [DRILL]}, {}])
async def test_the_audio_route_writes_it_on_drill_cues_only(story: dict) -> None:
    store = ContentStore(":memory:")
    app.state.content_store = store
    lesson = Lesson(title="T", language_code="ceb", generation_metadata={"story": story})
    store.save_lesson("l1", "c1", 1, lesson)
    line = {**_cue("si Huwan", "female-1"), "section_type": "natural_speed"}
    cues = [_cue("si Huwan", "prompt"), _cue("sila", "prompt"), line]
    store.save_audio_file("full", "l1", None, cues_json=json.dumps(cues))
    store.save_audio_file("sec", "l1", None, section_type="affix_drill", section_index=0, cues_json=json.dumps(cues))
    body = await _audio(store, "l1")
    want = ["si Juan" if story else None, None, None]
    assert [c.get("written") for c in body["cues"]] == want
    assert [c.get("written") for c in body["sections"][0]["cues"]] == want
    assert [c["text"] for c in body["cues"]] == ["si Huwan", "sila", "si Huwan"]
