"""The exercise types: one list that every module and check reads (tunatale-frl5.1).

A drill in a story file, a drill card and an exercise card each carry a ``kind``.
What a kind means is said here once: what its cue looks like, how many voices
speak, what cards it makes, what the narrator opens on. A reader asks the type
(``exercise_type(kind).voices``) or compares with its key
(``kind == SUBSTITUTION.key``) and never spells the name:
``scripts/check_exercise_kinds.py`` fails on a kind's name anywhere else in ``app/``.

This module imports nothing from the app, so any layer may read it. The keys are
stored, in story files and in card rows, so one is never renamed.

Design: ``.beads-tasks/briefs/design-exercise-library-2026-12-22.md``.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Literal

#: The keys as a type, for the API models; its order is the OpenAPI schema's.
ExerciseKind = Literal["substitution", "transformation", "true_false", "question_answer", "choice"]


class CueShape(StrEnum):
    """What the learner is given before the pause."""

    SWAP = "swap"  # the sentence before, and the one thing to change in it
    PAIR = "pair"  # a whole sentence to turn into its partner
    QUESTION = "question"
    STATEMENT = "statement"  # a sentence to judge
    BLANK = "blank"  # a sentence with gaps, and a list to fill them from


class CardPolicy(StrEnum):
    """The review cards one drill makes."""

    ROTATING = "rotating"  # one card, which moves to the next step when one is passed
    PER_STEP = "per_step"  # one card per step
    NONE = "none"


@dataclass(frozen=True)
class ExerciseType:
    key: ExerciseKind
    trains: str
    needs: tuple[str, ...]  # the fields a drill of this type cannot do without
    cue_shape: CueShape
    voices: int  # 2 = one asks and another answers
    cards: CardPolicy
    #: What the narrator opens on when the drill has no ``instruction`` of its own.
    #: ``None``: it must have one, since what it changes differs from drill to drill.
    opening: str | None
    #: The same line in the language's own ``drill_instructions`` table, by its key there.
    instruction_line: str | None
    #: Heard in a lesson, pauses included: the median over the live Wolff lessons, 2026-12-22.
    seconds_per_step: float | None
    in_drills: bool = True  # may stand in a story's ``drills``, which are voiced
    as_exercise: bool = True  # may stand in a story's ``exercises``, which are cards only

    @property
    def has_model(self) -> bool:
        """Whether it starts from a model sentence, which each step then changes."""
        return self.cue_shape is CueShape.SWAP


SUBSTITUTION = ExerciseType(
    key="substitution",
    trains="the form under pressure; word order and linkers",
    needs=("model", "steps"),
    cue_shape=CueShape.SWAP,
    voices=1,
    cards=CardPolicy.ROTATING,
    opening="Change the sentence.",
    instruction_line="new_word",
    seconds_per_step=10.8,
)
TRANSFORMATION = ExerciseType(
    key="transformation",
    trains="one rule at a time: negative, question, active to passive",
    needs=("instruction", "steps"),
    cue_shape=CueShape.PAIR,
    voices=1,
    cards=CardPolicy.ROTATING,
    opening=None,
    instruction_line=None,
    seconds_per_step=11.2,
)
TRUE_FALSE = ExerciseType(
    key="true_false",
    trains="understanding of a dialogue already heard",
    needs=("steps",),
    cue_shape=CueShape.STATEMENT,
    voices=1,
    cards=CardPolicy.ROTATING,
    opening="True or false?",
    instruction_line="true_false",
    seconds_per_step=9.6,
)
QUESTION_ANSWER = ExerciseType(
    key="question_answer",
    trains="meaning; answering at speed",
    needs=("steps",),
    cue_shape=CueShape.QUESTION,
    voices=2,
    cards=CardPolicy.PER_STEP,
    opening="Answer the question.",
    instruction_line="answer",
    seconds_per_step=13.8,
    as_exercise=False,  # an exercise is one card, never one per step
)
CHOICE = ExerciseType(
    key="choice",
    trains="the form, one blank at a time",
    needs=("choices", "steps"),
    cue_shape=CueShape.BLANK,
    voices=1,
    cards=CardPolicy.ROTATING,
    opening=None,
    instruction_line=None,
    seconds_per_step=None,  # never voiced into a lesson
    in_drills=False,
)

EXERCISE_TYPES: tuple[ExerciseType, ...] = (SUBSTITUTION, TRANSFORMATION, TRUE_FALSE, QUESTION_ANSWER, CHOICE)
_BY_KEY: dict[str, ExerciseType] = {t.key: t for t in EXERCISE_TYPES}

#: The kinds a story's ``drills`` may be.
STORY_DRILL_KINDS: tuple[str, ...] = tuple(t.key for t in EXERCISE_TYPES if t.in_drills)
#: The kinds a story's ``exercises`` may be.
EXERCISE_KINDS: tuple[str, ...] = tuple(t.key for t in EXERCISE_TYPES if t.as_exercise)


def exercise_type(kind: str) -> ExerciseType:
    """The type *kind* names. ``KeyError`` for a name not in the list."""
    return _BY_KEY[kind]
