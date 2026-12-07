"""A render records where each drill and Natural Speed take is (tunatale-5i1p.18).

A drill card mints when its lesson is marked studied, possibly long after the render. Its clips
were found by planning the lesson again with the running code, so any change that re-keys a
step stranded every take rendered before it. ``render_lesson_audio`` now stores the take files
in the lesson (``generation_metadata["takes"]``), which ``section_take`` reads first.
"""

from __future__ import annotations

from app.audio import render_service
from app.audio.render_cost import section_take
from app.generation.section_builder import build_story_drill_section
from app.models.lesson import Lesson, SectionType
from app.storage.store import ContentStore
from tests.test_drill_card import DRILLS
from tests.test_lesson_take import NB_A, NB_B, _instrument_paths


class _Renderer:
    """Writes the section files and the takes a real render would leave in the cache."""

    def __init__(self, cache):
        self.cache = cache

    async def render(self, lesson, output_path, section_paths=None, *, on_progress=None):
        for (text, voice, enunciated), path in _instrument_paths(lesson, self.cache).items():
            if not enunciated:
                path.write_bytes(f"{text}|{voice}".encode())
        for sp in section_paths or []:
            sp.parent.mkdir(parents=True, exist_ok=True)
            sp.write_bytes(b"sec")
        return []


async def test_a_render_stores_its_takes_and_a_rekey_still_finds_them(tmp_path, monkeypatch):
    cache = tmp_path / "cache"
    cache.mkdir()
    monkeypatch.setattr(render_service.settings, "tts_cache_dir", cache)
    monkeypatch.setattr(render_service.settings, "audio_dir", tmp_path / "audio")
    section = build_story_drill_section(
        DRILLS[:2], [], {"male-1": NB_A, "female-1": NB_B}, narrator_voice="en-US-JennyNeural", l2_code="no"
    )
    lesson = Lesson(title="Drills", language_code="no", sections=[section])
    store = ContentStore(":memory:")
    store.save_lesson("l1", "cur", 1, lesson)

    await render_service.render_lesson_audio(
        store=store, renderer=_Renderer(cache), audio_dir=tmp_path / "audio", lesson_id="l1", lesson=lesson
    )

    stored = store.get_lesson("l1")
    assert stored.generation_metadata["takes"][SectionType.AFFIX_DRILL.value]
    for phrase in stored.sections[0].phrases:  # a later planner change re-keys every step
        phrase.rate = "+7%"
    path = section_take(stored, "De er der.", SectionType.AFFIX_DRILL, cache_dir=cache)
    assert path is not None and path.read_bytes() == f"De er der.|{NB_A}".encode()
