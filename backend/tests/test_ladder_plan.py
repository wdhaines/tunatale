"""The planner's build-up ladders for a gemini-3.8 lesson (tunatale-tegj.5 step 5).

On 3.8 a key phrase's build-up is ONE request: the steps in lesson order, then
the phrase as written (design-wolff3-38-test-2026-12.md § 2.2). The planner
says which phrases belong to which ladder and where each sits in it; the
adapter sends the ladder once and cuts it. Every Key Phrases occurrence of the
phrase plays the ladder's last piece, so the ladder is one voice take.
"""

from __future__ import annotations

from app.audio.synth_plan import plan_section
from app.generation.section_builder import build_key_phrases_section
from app.languages import get_language, get_phoneme_planner, get_preprocessor, get_slow_word, get_tts_locale
from app.models.lesson import Section, SectionType


def _key_phrases(*pairs: tuple[str, str]) -> Section:
    voices = get_language("ceb").tts_voice_map
    return build_key_phrases_section(
        [{"phrase": p, "translation": t} for p, t in pairs], voices, voices["narrator"], "ceb"
    )


def _plan(section: Section, *, ladders: bool):
    return plan_section(
        section,
        "ceb",
        preprocessor=get_preprocessor("ceb"),
        planner=get_phoneme_planner("ceb"),
        locale_for=get_tts_locale,
        slow_word=get_slow_word("ceb"),
        ladders=ladders,
    )


def test_a_build_up_is_one_ladder_its_steps_then_the_phrase_the_head_plays_the_last_piece():
    section = _key_phrases(("Salamat.", "Thank you."))
    texts = [p.text for p in section.phrases]
    # The full build: the phrase, its English, the steps, and the phrase again to close it.
    assert texts == ["Key Phrases", "Salamat.", "Thank you.", "Salamat.", "mat", "la", "lamat", "sa", "Salamat."]
    requests = _plan(section, ladders=True)

    ladder = requests[4].ladder
    assert [text for text, _ in ladder] == ["mat", "la", "lamat", "sa", "Salamat."]
    # The steps carry their readings (the adapter marks them); the phrase goes as written.
    assert [dict(reading) if reading else None for _, reading in ladder[:-1]] == [
        dict(requests[i].phonemes) for i in (4, 5, 6, 7)
    ]
    assert ladder[-1][1] is None
    assert [r.ladder_index for r in requests] == [None, 4, None, 4, 0, 1, 2, 3, 4]
    assert all(r.ladder == ladder for i, r in enumerate(requests) if i not in (0, 2))


def test_each_ladder_piece_is_one_clip_in_the_renderers_memo_even_a_step_said_twice():
    section = _key_phrases(("Oo.", "Yes."))
    requests = _plan(section, ladders=True)

    assert [r.ladder_index for r in requests] == [None, 2, None, 2, 0, 1, 2]
    # o and o are two pieces of the ladder; the phrase's three places are one.
    assert len({r.key for r in requests if r.ladder is not None}) == 3


def test_a_key_phrase_with_no_build_up_has_no_ladder():
    section = _key_phrases(("Salamat.", "Thank you."))
    del section.phrases[3:]
    requests = _plan(section, ladders=True)

    assert all(r.ladder is None for r in requests)


def test_a_build_up_that_does_not_close_on_the_phrase_still_ends_its_ladder_with_it():
    section = _key_phrases(("Salamat.", "Thank you."))
    del section.phrases[-1]
    requests = _plan(section, ladders=True)

    assert [text for text, _ in requests[1].ladder] == ["mat", "la", "lamat", "sa", "Salamat."]
    assert requests[1].ladder_index == 4


def test_without_ladders_and_outside_key_phrases_nothing_changes():
    section = _key_phrases(("Maayong buntag.", "Good morning."))
    assert all(r.ladder is None and r.ladder_index is None for r in _plan(section, ladders=False))

    drill = Section(section_type=SectionType.NATURAL_SPEED, phrases=section.phrases)
    assert all(r.ladder is None for r in _plan(drill, ladders=True))
