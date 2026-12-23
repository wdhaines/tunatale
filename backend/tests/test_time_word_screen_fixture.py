"""The payload the browser tests draw a time-word drill from is the one this backend makes (tunatale-frl5.3, row C8).

The e2e backend has no Cebuano, so ``frontend/tests/time-word-drill.spec.ts``
serves a committed file instead. It is built here, by the builder, the cue
manifest and the lesson serializer the app runs; only the times are invented
(two seconds a phrase). When it differs, write it again from ``backend/``::

    uv run python -m tests.test_time_word_screen_fixture
"""

from __future__ import annotations

import json
from dataclasses import asdict
from pathlib import Path

from app.api._serializers import serialize_lesson
from app.audio.cues import CueTiming, build_cue_manifest
from app.generation.story_pattern import add_closing_drill
from app.languages import get_a1_morphology, get_language
from app.models.lesson import Lesson, SectionType
from app.srs.database import SRSDatabase
from app.storage.store import ContentStore
from tests.test_grammar_lesson import _WAKE, _story_lesson

FIXTURE = Path(__file__).parents[2] / "frontend" / "tests" / "fixtures" / "time-word-drill.json"


def _payload() -> dict:
    lesson: Lesson = _story_lesson("An Evening Wake", _WAKE)
    pattern = next(p for p in get_a1_morphology("ceb").patterns if p.key == "mo-mi")
    add_closing_drill(lesson, get_language("ceb"), pattern, srs_db=None, lemmatizer=None, time_words=True)
    index = next(i for i, s in enumerate(lesson.sections) if s.section_type is SectionType.AFFIX_DRILL)
    timing = [CueTiming(index, i, 20 * i, 20 * i + 15) for i in range(len(lesson.sections[index].phrases))]
    served = serialize_lesson(
        "wake", lesson, srs_db=SRSDatabase(":memory:"), store=ContentStore(":memory:"), owner=True
    )
    return {
        "drill": served["drill"],
        "cues": [asdict(cue) | {"section_index": 0} for cue in build_cue_manifest(lesson, timing, 10)],
    }


def _written() -> str:
    return json.dumps(_payload(), ensure_ascii=False, indent=1) + "\n"


def test_the_browser_tests_payload_is_the_backends():
    assert FIXTURE.read_text(encoding="utf-8") == _written(), "see this file's docstring for how to write it again"


if __name__ == "__main__":
    FIXTURE.write_text(_written(), encoding="utf-8")
