"""The cost report prices a gemini-3.8 lesson per request (tunatale-tegj.5 step 6).

A 3.8 lesson is priced in the requests the 3.8 adapter sends
(``Gemini38TTSService.planned``): one per ladder, one per distinct lone word,
one per line. Audio is billed at $9 per 1M audio tokens until 2026-12-31 and $18
from 2027-01-01, plus the text tokens the research scripts billed ($0.50 per 1M,
4 characters a token). A lone request's billed seconds are its kind's fit on
the research rounds' billed usage (edge silence plus seconds per character,
review F4); a ladder's are its speech at the teacher style's pace
(``gemini38_tts.CHARS_PER_SECOND``) plus round 5's 1.1 s per piece. A 2.5 lesson is priced exactly as before.
"""

from __future__ import annotations

from datetime import date

import pytest

from app.audio import gemini38_tts
from app.audio.gemini38_tts import Gemini38TTSService
from app.audio.render_cost import price_lessons
from app.audio.slicer import PARENT_RATE
from app.generation.section_builder import build_key_phrases_section
from app.languages import get_language, get_phoneme_planner, get_preprocessor, get_slow_word, get_tts_locale
from app.models.lesson import Lesson

V38 = "gemini-3.8-flash-tts"
VOICE = "ceb-PH-KoreGemini"


def _lesson(model: str | None) -> Lesson:
    voices = get_language("ceb").tts_voice_map
    section = build_key_phrases_section(
        [{"phrase": "Salamat.", "translation": "Thank you."}], voices, voices["narrator"], "ceb"
    )
    return Lesson(
        title="A lesson", language_code="ceb", sections=[section], narrator_voice=voices["narrator"], gemini_model=model
    )


def _price(lesson: Lesson, tmp_path, *, today: date = date(2026, 12, 14), slicer: bool = False, planner=True):
    return price_lessons(
        [lesson],
        language_code="ceb",
        preprocessor=get_preprocessor("ceb"),
        planner=get_phoneme_planner("ceb") if planner else None,
        target_locale=get_tts_locale("ceb"),
        syllabify_fn=(lambda word: ["x", "y"]) if slicer else None,
        slicer_enabled=slicer,
        parent_rate=PARENT_RATE,
        slow_word_fn=get_slow_word("ceb"),
        cache_dir=tmp_path,
        today=today,
    )


@pytest.mark.parametrize(("today", "usd_per_million"), [(date(2026, 12, 31), 9.0), (date(2027, 1, 1), 18.0)])
def test_a_build_up_is_one_request_priced_by_what_it_speaks(tmp_path, today, usd_per_million):
    cost = _price(_lesson(V38), tmp_path, today=today)

    spoken = "mat la lamat sa Salamat."
    seconds = len(spoken) / gemini38_tts.CHARS_PER_SECOND + 1.1 * 5
    (planned,) = _planned_ladder(tmp_path)
    text_usd = (len(planned.sent) + len(planned.style)) / 4 * 0.50 / 1e6

    assert (cost.gemini_phrase.distinct, cost.gemini_phrase.misses, cost.gemini_phrase.chars) == (1, 1, len(spoken))
    assert cost.gemini_phrase.audio_tokens == pytest.approx(seconds * 25)
    assert cost.gemini_usd == pytest.approx(seconds * 25 * usd_per_million / 1e6 + text_usd)


def _planned_ladder(tmp_path):
    """The ladder the report should have planned: read back from the real planner's request."""
    from app.audio.synth_plan import plan_section

    lesson = _lesson(V38)
    requests = plan_section(
        lesson.sections[0],
        "ceb",
        preprocessor=get_preprocessor("ceb"),
        planner=get_phoneme_planner("ceb"),
        locale_for=get_tts_locale,
        slow_word=get_slow_word("ceb"),
        ladders=True,
    )
    request = next(r for r in requests if r.ladder is not None)
    return Gemini38TTSService(cache_dir=tmp_path, model=V38).planned(
        request.text, request.voice_id, ladder=request.ladder
    )


def test_a_ladder_whose_pieces_are_all_cached_is_a_hit(tmp_path):
    (planned,) = _planned_ladder(tmp_path)
    for f in planned.files[:-1]:
        f.write_bytes(b"x")
    assert _price(_lesson(V38), tmp_path).gemini_phrase.misses == 1

    planned.files[-1].write_bytes(b"x")
    cost = _price(_lesson(V38), tmp_path)
    assert (cost.gemini_phrase.hits, cost.gemini_phrase.misses, cost.gemini_usd) == (1, 0, 0.0)


def test_a_2_5_lesson_is_priced_as_before(tmp_path):
    """The control: the same section on 2.5 is a request per distinct piece at 2.5's rate."""
    cost = _price(_lesson(None), tmp_path)

    assert cost.gemini_phrase.distinct == 5
    assert cost.gemini_usd == pytest.approx(cost.gemini_phrase.audio_tokens * 10.0 / 1e6)


@pytest.mark.parametrize(("model", "sliced"), [(V38, False), (None, True)])
def test_a_ladder_piece_is_never_priced_as_a_slice(tmp_path, model, sliced):
    """The renderer never slices a ladder piece, so the report never prices one."""
    # No planner: a chunk with a reading is never sliced on either model.
    cost = _price(_lesson(model), tmp_path, slicer=True, planner=False)

    assert bool(cost.gemini_slicer.distinct) is sliced


def test_a_slow_line_is_one_request_per_distinct_word_with_no_ladder_pause(tmp_path):
    from app.models.lesson import Phrase, Section, SectionType

    voice = get_language("ceb").tts_voice_map["female-1"]
    lesson = Lesson(
        title="A lesson",
        language_code="ceb",
        sections=[Section(SectionType.SLOW_SPEED, [Phrase("Liza, salamat Liza.", voice, "ceb")])],
        gemini_model=V38,
    )

    cost = _price(lesson, tmp_path)

    assert (cost.gemini_phrase.distinct, cost.gemini_phrase.chars) == (2, len("Liza") + len("salamat"))
    # Each lone word at the piece fit: its edge silence plus its characters (review F4).
    assert cost.gemini_phrase.audio_tokens == pytest.approx((0.69 + 0.0840 * 4 + 0.69 + 0.0840 * 7) * 25)


# Billed seconds per request, fit on the research rounds' usage (review F4, findings-review-2026-12-14):
# s = edge silence + s/char * characters spoken. The ladder keeps round 5's model, and a fragment is fit on
# the live lessons' own clips (tunatale-tegj.6).
@pytest.mark.parametrize(
    ("text", "kw", "overhead", "per_char"),
    [
        ("Pila bay plete?", dict(line=True), 0.51, 0.0856),  # round 2 D, STYLE_D, n=30
        ("dayon.", {}, 0.69, 0.0840),  # R3-piece, n=60
        ("sa baay", {}, 0.91, 0.0459),  # live drill steps, n=82
        ("sila", dict(phonemes={"sila": "si.ˈla"}, stress_spelling="si-LA"), 0.91, 0.0710),  # ST-MN, n=29
    ],
)
def test_each_kind_is_priced_from_its_billed_usage_fit(text, kw, overhead, per_char):
    from pathlib import Path

    from app.audio.render_cost import gemini38_billed_seconds

    (planned,) = Gemini38TTSService(cache_dir=Path("/nowhere"), model=V38).planned(text, VOICE, **kw)

    assert gemini38_billed_seconds(planned) == pytest.approx(overhead + per_char * len(planned.spoken))


def test_a_ladder_keeps_its_speech_plus_pause_per_piece_model(tmp_path):
    from app.audio.render_cost import gemini38_billed_seconds

    (planned,) = _planned_ladder(tmp_path)

    assert gemini38_billed_seconds(planned) == pytest.approx(
        len(planned.spoken) / gemini38_tts.CHARS_PER_SECOND + 1.1 * planned.pieces
    )
