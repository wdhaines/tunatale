"""An exercise card's speech (tunatale-h0q3.45, design ``design-h0q3.45-exercise-cards-2026-12.md`` § S4).

A course exercise is in no lesson audio, so its clips are made once, by
``scripts/voice_exercises.py``, never in a request: the script prices them
(:func:`price_exercises`) and stops; with ``--go`` it synthesizes the misses
(:func:`synthesize_exercises`) into the TTS cache. The mint and the listen then
attach them as they attach a drill's takes (``attach_lesson_card_audio``),
looking each clip up in the section :func:`exercise_lesson` builds; a clip the
cache lacks is logged and left out.

Each card's clips are said as the affix drill card's are (``affix_card_audio``:
the renderer's planned requests, never ``cloze_tts.synthesize_cloze_audios``,
which says ugma as ugna), in the voice of the card item's role. One section
builds the price, the synthesis and the lookup, so the three cannot name
different clips.
"""

from __future__ import annotations

from pathlib import Path

from app.audio.affix_card_audio import affix_drill_card_section, section_requests, synthesize_requests
from app.audio.render_cost import RenderEstimate, estimate_render, section_take
from app.models.lesson import Lesson, SectionType
from app.srs.drill_card import DrillCard


def exercise_lesson(card: DrillCard, language_code: str, voice: str) -> Lesson:
    """A lesson of one AFFIX_DRILL section saying every clip of *card* in *voice*, in ``media_kinds`` order."""
    section = affix_drill_card_section(card, language_code, voice)
    return Lesson(title=card.key, language_code=language_code, sections=[section], narrator_voice=None)


def price_exercises(lessons: list[Lesson], language_code: str, *, cache_dir: Path) -> RenderEstimate:
    """What synthesizing *lessons*' clips costs against *cache_dir*: the render estimate's own instrument."""
    whole = Lesson(
        title="exercises",
        language_code=language_code,
        sections=[section for lesson in lessons for section in lesson.sections],
        narrator_voice=None,
    )
    return estimate_render(whole, None, cache_dir=cache_dir)


async def synthesize_exercises(lessons: list[Lesson], language_code: str, *, tts, cache_dir: Path) -> int:
    """Synthesize every clip of *lessons* that *cache_dir* lacks; return how many requests were sent."""
    missing: dict[object, object] = {}  # by request key: one clip said twice is sent once
    for lesson in lessons:
        (section,) = lesson.sections
        for phrase, request in zip(section.phrases, section_requests(section, language_code), strict=True):
            take = section_take(
                lesson, phrase.text, SectionType.AFFIX_DRILL, cache_dir=cache_dir, voice_id=phrase.voice_id
            )
            if take is None:
                missing.setdefault(request.key, request)
    await synthesize_requests(list(missing.values()), tts)
    return len(missing)
