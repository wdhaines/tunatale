"""A 3.8 lesson's card takes are the files the 3.8 adapter wrote (review F1, PR #577).

Sentence and drill cards play their lesson's Natural Speed and Drill takes
(design § 2.5, owner § 9.1 option A). ``record_takes`` and ``section_take``
addressed every Gemini take through the 2.5 key scheme, so on a 3.8 lesson they
named files that never exist and every card shipped silent. Here each take
section is rendered request by request through ``Gemini38TTSService`` against a
fake Vertex, exactly as planned (``test_synth_plan_parity`` pins the plan to the
renderer), and the files the cards would play are read back.
"""

from __future__ import annotations

import respx

from app.audio.model_pin import pinned_model
from app.audio.render_cost import _planned_requests, record_takes, section_take
from app.languages import get_tts_spelling_for_tts_locale
from app.models.lesson import Lesson, Phrase, Section, SectionType
from tests.test_gemini38_tts import MODEL, URL, _reply, _svc

KORE = "ceb-PH-KoreGemini"
CHARON = "ceb-PH-CharonGemini"
LINES = [("Pila bay plete?", KORE), ("Naa ba si Huwan?", CHARON)]
DRILL = [("Nia si Huwan dinhi.", CHARON), ("dinhi", KORE)]


def _lesson() -> Lesson:
    def section(kind, rows):
        return Section(kind, [Phrase(text, voice, "ceb") for text, voice in rows])

    return Lesson(
        title="Wolff 3",
        language_code="ceb",
        narrator_voice="en-US-AndrewNeural",
        sections=[section(SectionType.NATURAL_SPEED, LINES), section(SectionType.AFFIX_DRILL, DRILL)],
        gemini_model=MODEL,
    )


async def _render(lesson: Lesson, cache, tmp_path) -> None:
    # The language's own spelling, as the live adapter sends it: record_takes and section_take address the
    # take by it ("Naa ba si Huwan?" is cached as "Na-a ...", tunatale-tegj.18).
    svc = _svc(cache_dir=cache, spell=get_tts_spelling_for_tts_locale)
    with pinned_model(MODEL, "a 3.8 lesson"):
        for section in lesson.sections:
            for i, (_phrase, r) in enumerate(_planned_requests(lesson, section)):
                await svc.synthesize(
                    r.text,
                    r.voice_id,
                    tmp_path / f"{section.section_type.value}-{i}.mp3",
                    rate=r.rate,
                    phonemes=r.phonemes,
                    enunciation=r.enunciation,
                    line=r.line,
                    stress_spelling=r.stress_spelling,
                    ladder=r.ladder,
                    ladder_index=r.ladder_index,
                )


@respx.mock
async def test_every_recorded_take_of_a_3_8_lesson_is_a_file_the_render_wrote(tmp_path):
    respx.post(URL).mock(side_effect=lambda request: _reply(request.content[-60:]))
    cache = tmp_path / "c"
    lesson = _lesson()
    await _render(lesson, cache, tmp_path)

    record_takes(lesson, cache_dir=cache)

    takes = lesson.generation_metadata["takes"]
    rows = takes[SectionType.NATURAL_SPEED.value] + takes[SectionType.AFFIX_DRILL.value]
    assert [(text, voice) for text, voice, _ in rows] == LINES + DRILL
    assert {name for *_, name in rows} == {p.name for p in cache.iterdir()}


@respx.mock
async def test_section_take_finds_a_3_8_take_by_plan_when_none_was_recorded(tmp_path):
    respx.post(URL).mock(side_effect=lambda request: _reply(request.content[-60:]))
    cache = tmp_path / "c"
    lesson = _lesson()
    await _render(lesson, cache, tmp_path)

    for kind, rows in ((SectionType.NATURAL_SPEED, LINES), (SectionType.AFFIX_DRILL, DRILL)):
        for text, voice in rows:
            path = section_take(lesson, text, kind, cache_dir=cache, voice_id=voice)
            assert path is not None and path.parent == cache, (text, path)
    assert len({section_take(lesson, t, SectionType.NATURAL_SPEED, cache_dir=cache) for t, _ in LINES}) == 2
