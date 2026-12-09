"""Review probes for PR #547 (tunatale-tegj.4): the two pin paths no test held.

``record_takes`` / ``section_take`` (a card plays its lesson's take) and the slicer
leg of ``collect_keys`` (price, sweep, re-roll of a parent word) both read the
lesson's pin. Before these tests, dropping the pin from either left the whole
backend suite green (21,916 passed), because every existing test runs with the
pin equal to the configured model, where the two addresses coincide. Each test
here moves the configured model away from the pin, which is the state after
tunatale-tegj.8 switches it.
"""

from __future__ import annotations

from pathlib import Path

from app.audio.gemini_tts import GeminiTTSService
from app.audio.model_pin import LEGACY_GEMINI_MODEL
from app.audio.render_cost import collect_keys, gemini_cache_path, record_takes, section_take
from app.languages import get_preprocessor
from app.models.lesson import Lesson, Phrase, Section, SectionType

VOICE = "ceb-PH-KoreGemini"
NEW_MODEL = "gemini-3.8-flash-tts"
LINE = "Maayong buntag."


def _natural_lesson(model: str | None) -> Lesson:
    return Lesson(
        title="Day 1",
        language_code="ceb",
        narrator_voice="en-US-AndrewNeural",
        sections=[
            Section(
                section_type=SectionType.NATURAL_SPEED,
                phrases=[Phrase(text=LINE, voice_id=VOICE, language_code="ceb")],
            )
        ],
        gemini_model=model,
    )


def _takes(lesson: Lesson, cache_dir: Path) -> list:
    lesson.generation_metadata = {}
    record_takes(lesson, cache_dir=cache_dir)
    return lesson.generation_metadata["takes"][SectionType.NATURAL_SPEED.value]


def test_record_takes_follows_the_pin_not_the_setting(tmp_path, monkeypatch):
    pinned = _natural_lesson(LEGACY_GEMINI_MODEL)
    monkeypatch.setattr("app.config.settings.gemini_tts_model", LEGACY_GEMINI_MODEL)
    before = _takes(pinned, tmp_path)
    monkeypatch.setattr("app.config.settings.gemini_tts_model", NEW_MODEL)

    assert _takes(pinned, tmp_path) == before


def test_control_an_unpinned_lessons_take_moves_with_the_setting(tmp_path, monkeypatch):
    """Proves the test above can fail: the setting is read, and it moves the file."""
    unpinned = _natural_lesson(None)
    monkeypatch.setattr("app.config.settings.gemini_tts_model", LEGACY_GEMINI_MODEL)
    before = _takes(unpinned, tmp_path)
    monkeypatch.setattr("app.config.settings.gemini_tts_model", NEW_MODEL)

    assert _takes(unpinned, tmp_path) != before


def test_section_take_finds_a_pinned_lessons_clip_after_the_setting_moves(tmp_path, monkeypatch):
    """A lesson with no recorded takes (rendered before 5i1p.18) is looked up by plan."""
    pinned = _natural_lesson(LEGACY_GEMINI_MODEL)
    monkeypatch.setattr("app.config.settings.gemini_tts_model", LEGACY_GEMINI_MODEL)
    [[_text, _voice, name]] = _takes(pinned, tmp_path)
    (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
    (tmp_path / name).write_bytes(b"the 2.5 take")
    pinned.generation_metadata = {}
    monkeypatch.setattr("app.config.settings.gemini_tts_model", NEW_MODEL)

    assert section_take(pinned, LINE, SectionType.NATURAL_SPEED, cache_dir=tmp_path) == tmp_path / name


def test_the_slicer_leg_addresses_a_parent_word_under_the_lessons_pin(tmp_path):
    def lesson(title: str, model: str) -> Lesson:
        chunk = Phrase(text="maa", voice_id=VOICE, language_code="ceb", source_word="maayong", syllable_span=(0, 1))
        return Lesson(
            title=title,
            language_code="ceb",
            narrator_voice="en-US-AndrewNeural",
            sections=[Section(section_type=SectionType.NATURAL_SPEED, phrases=[chunk])],
            gemini_model=model,
        )

    keys = collect_keys(
        [lesson("Day 1", LEGACY_GEMINI_MODEL), lesson("Day 3", NEW_MODEL)],
        language_code="ceb",
        preprocessor=get_preprocessor("ceb"),
        planner=None,
        target_locale="ceb-PH",
        syllabify_fn=lambda word: ["ma", "a", "yong"],
        slicer_enabled=True,
        parent_rate="-40%",
        slow_word_fn=None,
    )
    gemini = GeminiTTSService(cache_dir=tmp_path, model=NEW_MODEL)

    parents = {gemini_cache_path(gemini, value) for value in keys.gemini_slicer.values()}

    assert len(parents) == 2
    assert gemini._cache_path("maayong", VOICE, "-40%", model=LEGACY_GEMINI_MODEL) in parents
