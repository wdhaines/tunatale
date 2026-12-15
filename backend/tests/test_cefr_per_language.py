"""A language plugin describes the CEFR levels in its own terms (tunatale-u8nz.35).

The one table (``prompts._CEFR_DESCRIPTIONS``) described the levels by tense: A1 'present
tense'. Cebuano marks reality status (realis / irrealis) and trigger on the verb, not tense, so
the model argued with the instruction ("At A1, 'present tense only' isn't fully achievable",
owner 2026-10-20). Now a plugin may supply its own text per level; the table stays the default.
Cebuano's wording is the owner's draft (2026-12-14), in the affix chart's terms: trigger, realis
and irrealis, never 'focus' and never 'tense' (memory project_affix_reference_terminology).
"""

from __future__ import annotations

import pytest

from app.generation.prompts import _CEFR_DESCRIPTIONS, _build_cefr_block
from app.languages import get_cefr_descriptions, get_language

LEVELS = ("A1", "A2", "B1", "B2")


def test_cebuano_describes_every_level_itself():
    own = get_cefr_descriptions("ceb")
    assert set(own) == set(LEVELS)
    for level in LEVELS:
        assert own[level] != _CEFR_DESCRIPTIONS[level]
        assert f"- {level}: {own[level]}" in _build_cefr_block(level, "ceb")
        assert _CEFR_DESCRIPTIONS[level] not in _build_cefr_block(level, "ceb")


@pytest.mark.parametrize("level", LEVELS)
def test_no_cebuano_level_speaks_of_tense_or_focus(level):
    text = _build_cefr_block(level, "ceb").lower()
    assert "tense" not in text and "focus" not in text


def test_cebuano_a1_names_the_agent_trigger_in_realis_and_irrealis():
    a1 = get_cefr_descriptions("ceb")["A1"]
    assert "agent trigger" in a1 and "realis" in a1 and "irrealis" in a1


@pytest.mark.parametrize("code", ["no", "sl", "tl"])
def test_a_language_without_its_own_text_keeps_the_default(code):
    # the control: Norwegian, Slovene and (parked) Tagalog read exactly as before
    assert get_cefr_descriptions(code) is None
    for level in LEVELS:
        assert _build_cefr_block(level, code) == (
            f"**CEFR Level:** {level}\nCalibrate all dialogue to this level:\n- {level}: {_CEFR_DESCRIPTIONS[level]}"
        )


def test_an_unknown_level_falls_back_to_the_languages_own_ladder():
    block = _build_cefr_block("C1", "ceb")
    for level, text in get_cefr_descriptions("ceb").items():
        assert f"- {level}: {text}" in block
    assert "tense" not in block.lower()


def test_an_unknown_language_keeps_the_default():
    assert get_cefr_descriptions("xx") is None
    assert _CEFR_DESCRIPTIONS["A1"] in _build_cefr_block("A1", "xx")


# ── every prompt builder that emits the block takes the language's text ─────────────────────


def test_the_review_prompt_takes_the_languages_text():
    from app.generation.story import _build_review_prompts

    prompts = _build_review_prompts(get_language("ceb"), "A1", ["balay"])
    assert get_cefr_descriptions("ceb")["A1"] in prompts.user_prompt
    assert _CEFR_DESCRIPTIONS["A1"] not in prompts.user_prompt


@pytest.mark.parametrize("strategy", ["WIDER", "DEEPER"])
def test_the_day_prompt_takes_the_languages_text(strategy):
    from app.generation.story import build_story_prompts
    from app.models.curriculum import CurriculumDay
    from app.models.strategy import ContentStrategy

    day = CurriculumDay(day=1, title="T", focus="f", collocations=["balay"], learning_objective="o")
    prompts = build_story_prompts(day, get_language("ceb"), ContentStrategy[strategy], "A2", owner=True)
    assert get_cefr_descriptions("ceb")["A2"] in prompts.user_prompt
    assert _CEFR_DESCRIPTIONS["A2"] not in prompts.user_prompt
