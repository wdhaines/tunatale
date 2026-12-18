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
from app.audio.model_pin import pinned_model
from app.audio.render_cost import RenderEstimate, estimate_render, section_take
from app.models.lesson import Lesson, SectionType
from app.srs.drill_card import DrillCard


def exercise_lesson(card: DrillCard, language_code: str, voice: str, model: str | None = None) -> Lesson:
    """A lesson of one AFFIX_DRILL section saying every clip of *card* in *voice*, in ``media_kinds`` order.

    *model* is the Gemini model of the lesson whose card list names the exercise:
    a card's audio follows its lesson (tunatale-tegj.3), so a Wolff 1-2 exercise
    is looked up and said on 2.5 after the switch (tunatale-tegj.8).
    """
    section = affix_drill_card_section(card, language_code, voice)
    return Lesson(
        title=card.key, language_code=language_code, sections=[section], narrator_voice=None, gemini_model=model
    )


def _by_model(lessons: list[Lesson]) -> dict[str | None, list[Lesson]]:
    groups: dict[str | None, list[Lesson]] = {}
    for lesson in lessons:
        groups.setdefault(lesson.gemini_model, []).append(lesson)
    return groups


def price_exercises(lessons: list[Lesson], language_code: str, *, cache_dir: Path) -> RenderEstimate:
    """What synthesizing *lessons*' clips costs against *cache_dir*: the render estimate's own instrument.

    Priced one model at a time (one model per lesson), and summed.
    """
    parts = [
        estimate_render(
            Lesson(
                title="exercises",
                language_code=language_code,
                sections=[section for lesson in group for section in lesson.sections],
                narrator_voice=None,
                gemini_model=model,
            ),
            None,
            cache_dir=cache_dir,
        )
        for model, group in _by_model(lessons).items()
    ]
    return RenderEstimate(
        billable_chars=sum(p.billable_chars for p in parts),
        new_clips=sum(p.new_clips for p in parts),
        cached_clips=sum(p.cached_clips for p in parts),
        gemini_usd=sum(p.gemini_usd for p in parts),
    )


async def synthesize_exercises(lessons: list[Lesson], language_code: str, *, tts, cache_dir: Path) -> int:
    """Synthesize every clip of *lessons* that *cache_dir* lacks; return how many requests were sent."""
    sent = 0
    for model, group in _by_model(lessons).items():
        missing: dict[object, object] = {}  # by request key: one clip said twice is sent once
        for lesson in group:
            (section,) = lesson.sections
            for phrase, request in zip(section.phrases, section_requests(section, language_code, model), strict=True):
                take = section_take(
                    lesson, phrase.text, SectionType.AFFIX_DRILL, cache_dir=cache_dir, voice_id=phrase.voice_id
                )
                if take is None:
                    missing.setdefault(request.key, request)
        with pinned_model(model, "exercises"):
            await synthesize_requests(list(missing.values()), tts)
        sent += len(missing)
    return sent
