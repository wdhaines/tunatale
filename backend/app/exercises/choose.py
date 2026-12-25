"""Which practice a story lesson ends on: the app's one choice (tunatale-frl5.5).

The owner, 2026-12-22: one practice a lesson, a verb pattern when one is due, else Take a
Role, else nothing, and never the same exercise on the same pattern two lessons running.
Nothing here reads a deck, a store or a clock: ``story_pattern.practice_for_day`` fills the
snapshot, once when the prompt is written and once when its lesson is published.

Design: ``.beads-tasks/briefs/design-exercise-library-2026-12-22.md`` § The rule.
"""

from __future__ import annotations

from dataclasses import dataclass

from app.models.curriculum import TAKE_ROLE_PRACTICE

VERB = "verb_pattern"
ROLE = TAKE_ROLE_PRACTICE
NOTHING = "nothing"

TIME_WORDS = "time_words"  # the ``practice`` type a time-word drill is recorded as

#: A pattern the learner has passed comes back when it was last heard this long ago.
#: The design's number, not a measurement.
RESTED_DAYS = 14


@dataclass(frozen=True)
class Snapshot:
    """What the choice depends on. A practice is named by its pattern's key, or by :data:`ROLE`."""

    is_story: bool = True
    refuses: bool = False  # the story says ``closing_drill: false``
    own: bool = False  # the story brings its own drills or role
    named: str = ""  # by the day itself
    recorded: str = ""  # by the lesson the day already holds
    asked: str | None = None  # by the prompt the story was written from; "" = nothing, None = not known
    replaces: bool = (
        False  # the day holds a lesson, and this one is its story again: rebuilt, or corrected and imported
    )
    # The lesson before this one in the course.
    before_patterns: frozenset[str] = frozenset()
    before_role: bool = False
    # The pattern gate: the pattern the learner is on or, with all passed, the one heard longest ago.
    pattern: str = ""
    passed: bool = False
    rested_days: int = 0
    # Whether the story can be acted. Not known while the prompt is written: a story asked for can.
    suits_role: bool = True


@dataclass(frozen=True)
class Choice:
    type: str
    focus: str  # the pattern's key; "" for the other two
    why: str

    @property
    def practice(self) -> str:
        """The choice in one word, as :class:`Snapshot` names a practice; "" for nothing."""
        return ROLE if self.type == ROLE else self.focus


def _named(practice: str, why: str) -> Choice:
    if practice == ROLE:
        return Choice(ROLE, "", why)
    return Choice(VERB, practice, why) if practice else Choice(NOTHING, "", why)


def settled(s: Snapshot) -> Choice | None:
    """What the lesson, its day or its prompt has already decided, or ``None``: the table then decides."""
    if not s.is_story:
        return _named("", "not a story")
    if s.refuses:
        return _named("", "the story wants none")
    if s.own and not s.recorded:
        return _named("", "the story brings its own")
    if s.named:
        return _named(s.named, "the day names it")
    if s.recorded:
        return _named(s.recorded, "the day's lesson has it")
    if s.asked is not None:
        return _named(s.asked, "the prompt asked for it" if s.asked else "the prompt asked for none")
    if s.replaces:
        return _named("", "the day's lesson has none")
    return None


def choose_practice(s: Snapshot) -> Choice:
    """The one practice a lesson gets."""
    if (already := settled(s)) is not None:
        return already
    repeated = s.pattern in s.before_patterns
    if s.pattern and not s.passed:
        if not repeated:
            return Choice(VERB, s.pattern, "the pattern the learner is on")
        if s.suits_role:
            return Choice(ROLE, "", "the lesson before drilled the pattern")
        return _named("", "the lesson before drilled the pattern, and the story suits no role")
    if s.suits_role and not s.before_role:
        return Choice(ROLE, "", "no pattern is due")
    if s.pattern and not repeated and s.rested_days >= RESTED_DAYS:
        return Choice(VERB, s.pattern, f"passed, and last heard {s.rested_days} days ago")
    return _named("", "no pattern is due, and no role: the lesson before had one or the story suits none")
