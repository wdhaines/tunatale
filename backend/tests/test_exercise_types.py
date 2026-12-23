"""The one list of exercise types (tunatale-frl5.1): what it says, and that the readers take it from there.

Design: ``.beads-tasks/briefs/design-exercise-library-2026-12-22.md`` § One home, § S1.
"""

from __future__ import annotations

import ast
from pathlib import Path
from typing import get_args

import pytest

from app.api.models import ItemDrill
from app.exercises import types
from app.exercises.types import EXERCISE_TYPES, CardPolicy, CueShape, exercise_type

#: What each kind was before the list existed, measured in the modules that named it (6e9f59e9).
#: key: (cue shape, voices, cards, opening line, line of the language's own table, in a story's drills, as an exercise)
BEFORE = {
    "substitution": ("swap", 1, "rotating", "Change the sentence.", "new_word", True, True),
    "transformation": ("pair", 1, "rotating", None, None, True, True),
    "true_false": ("statement", 1, "rotating", "True or false?", "true_false", True, True),
    "question_answer": ("question", 2, "per_step", "Answer the question.", "answer", True, False),
    "choice": ("blank", 1, "rotating", None, None, False, True),
}


def test_the_list_says_what_each_module_said():
    assert {
        t.key: (t.cue_shape, t.voices, t.cards, t.opening, t.instruction_line, t.in_drills, t.as_exercise)
        for t in EXERCISE_TYPES
    } == BEFORE


def test_every_type_says_what_it_trains_and_needs():
    assert all(t.trains and "steps" in t.needs for t in EXERCISE_TYPES)


def test_only_a_substitution_has_a_model_sentence():
    assert [t.key for t in EXERCISE_TYPES if t.has_model] == ["substitution"]
    assert [t.key for t in EXERCISE_TYPES if "model" in t.needs] == ["substitution"]


def test_the_measured_seconds_per_step():
    """Design § What was measured; a choice is a card only, so no lesson has ever timed one."""
    assert {t.key: t.seconds_per_step for t in EXERCISE_TYPES} == {
        "substitution": 10.8,
        "transformation": 11.2,
        "question_answer": 13.8,
        "true_false": 9.6,
        "choice": None,
    }


def test_a_type_is_found_by_its_key_and_an_unknown_one_is_refused():
    assert exercise_type("substitution") is types.SUBSTITUTION
    with pytest.raises(KeyError, match="dictation"):
        exercise_type("dictation")


def test_a3_the_api_offers_exactly_the_list():
    assert get_args(ItemDrill.model_fields["kind"].annotation) == tuple(t.key for t in EXERCISE_TYPES)


def test_what_a_story_may_hold():
    assert types.STORY_DRILL_KINDS == (
        "substitution",
        "transformation",
        "true_false",
        "question_answer",
    )
    assert types.EXERCISE_KINDS == ("substitution", "transformation", "true_false", "choice")


def test_the_list_imports_nothing_from_the_app():
    tree = ast.parse(Path(types.__file__).read_text(encoding="utf-8"))
    imported = {n.module for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)}
    imported |= {a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
    assert imported == {"__future__", "dataclasses", "enum", "typing"}


def test_the_closed_words_are_the_designs():
    assert set(CueShape) == {"swap", "pair", "question", "statement", "blank"}
    assert set(CardPolicy) == {"rotating", "per_step", "none"}
