"""A language plugin describes the CEFR levels in its own terms (tunatale-u8nz.35).

The one table (``prompts._CEFR_DESCRIPTIONS``) described the levels by tense: A1 'present
tense'. Cebuano marks reality status (realis / irrealis) and trigger on the verb, not tense, so
the model argued with the instruction ("At A1, 'present tense only' isn't fully achievable",
owner 2026-10-20). Now a plugin may supply its own text per level; the table stays the default.
Cebuano's wording is the owner's draft (2026-12-14), in the affix chart's terms: trigger, realis
and irrealis, never 'focus' and never 'tense' (memory project_affix_reference_terminology).
"""

from __future__ import annotations

import re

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


# ---------------------------------------------------------------------------
# Wolff's order (owner 2026-12-17 on PR #588: "tie the pacing to the order that Wolff introduces
# each verb type and other grammatical concept"). Each level names only what Wolff's lessons in
# its range introduce. Review: .beads-tasks/briefs/findings-review-2026-12-16-pr588.md.
# "Introduces" = the grammar section that analyses it, not a first unanalysed use in a dialogue.
# ---------------------------------------------------------------------------

LESSONS = {"A1": (1, 5), "A2": (6, 9), "B1": (10, 15), "B2": (16, 99)}  # B2 = Beginning Cebuano Part Two

# A phrase a level line may name -> the Wolff lesson that introduces it (section in the comment).
WOLFF_LESSON = {
    "mo-/mi-": 4,  # 4 A chart (volitional), 5 C 1
    "mag-/nag-": 4,  # 4 A chart (durative), 5 C 2
    "maN-/naN-": 4,  # 4 A chart, 5 C 4
    "maka-/naka-": 4,  # 4 A chart (potential), 5 C 3
    "ug, pero, kay": 3,  # kay L1 s. 9; pero 2 B k; ug L3 s. 16, 27, 29
    "kun": 5,  # kun 'if, when', L5
    "-on/gi-": 6,  # 6 A direct passive
    "-an/gi-...-an": 8,  # 8 A local passive
    "potentials (ma-, na-": 6,  # 6 A 4 potentials of the passives
    "dependent form (-a, -i": 6,  # 6 A 3 c (-a), 8 A chart (-i)
    "imperative (lutoa": 6,  # 6 A 3 c (2), 6 a 34; bantayi 8 a 27
    "pag- and inig-": 9,  # 9 B 1 a 'when' clauses
    "trigger (i-)": 10,  # 10 A instrumental passive
    "stative ma-/na-": 11,  # 11 B ka- verbs
    "paN- in the patient": 11,  # 11 A chart
    "bare base or pag-": 11,  # 11 C 1 agent imperative
    "causative pa-": 12,  # 12 C
    "accidental -an/-i": 14,  # 14 E
    "nga before a clause": 12,  # 12 E 3, 12 E 5 sentence complements
    "emphasis": 6,  # 6 A 1 e, 8 B 3 (fronting: 3 B 2)
}
# Rows a line may leave unnamed: the wording describes the idea without the word.
_MAY_BE_UNNAMED = {"emphasis"}  # A2 says "the trigger follows what the sentence is about"


def _names(line: str, phrase: str) -> bool:
    return re.search(rf"(?<![\w-]){re.escape(phrase)}(?![\w])", line, re.IGNORECASE) is not None


@pytest.mark.parametrize("phrase", sorted(WOLFF_LESSON))
def test_every_named_item_is_at_the_level_of_its_wolff_lesson(phrase):
    lesson = WOLFF_LESSON[phrase]
    for level, line in get_cefr_descriptions("ceb").items():
        if _names(line, phrase):
            low, high = LESSONS[level]
            assert low <= lesson <= high, f"{level} names {phrase!r}, which Wolff introduces in Lesson {lesson}"


@pytest.mark.parametrize("phrase", sorted(set(WOLFF_LESSON) - _MAY_BE_UNNAMED))
def test_every_tabled_item_is_named_somewhere(phrase):
    """So the table cannot go stale: a row no line names is a row nothing checks."""
    assert any(_names(line, phrase) for line in get_cefr_descriptions("ceb").values()), phrase
