"""Which CEFR level a prompt is written at, and where that level came from (tunatale-ny9k).

A plan's ``cefr_level`` is picked once, when the plan starts, and nothing moved it as
the learner did. For a plan that follows a course, the language's plugin maps each
course lesson (``CurriculumDay.group``) to a level (``get_course_steps``), and the
level is read from there (owner 2026-12-17):

- a lesson prompt takes its OWN day's course lesson, so generating Lesson 6 while
  the learner is on Lesson 5 is written at Lesson 6's level;
- the plan page, the planner's prompt, and a day in no course lesson take the
  furthest lesson the learner has studied in that plan;
- a review session, which belongs to no plan, takes the furthest one in any plan;
- the learner's own setting, one per language, wins everywhere until cleared;
- a plan that names no course lesson keeps its stored level.
"""

from __future__ import annotations

from typing import Literal, NamedTuple

from app.languages import CourseStep, get_course_steps
from app.models.curriculum import Curriculum, CurriculumDay
from app.srs.database import SRSDatabase
from app.storage.store import ContentStore

FALLBACK_LEVEL = "A2"
_OVERRIDE_KEY = "cefr_level_override"


class EffectiveLevel(NamedTuple):
    """A level and its source: the learner's setting, a course lesson (*label* names it), the plan's own, or
    ``default`` when there is no plan to take one from."""

    level: str
    source: Literal["override", "course", "plan", "default"]
    label: str = ""


def set_level_override(srs_db: SRSDatabase, level: str | None) -> None:
    """Make *level* the one used everywhere in this language; ``None`` goes back to the course's."""
    if level is None:
        srs_db.delete_anki_state_cache(_OVERRIDE_KEY)
    else:
        srs_db.set_anki_state_cache(_OVERRIDE_KEY, level)


def _override(srs_db: SRSDatabase | None) -> EffectiveLevel | None:
    row = srs_db.get_anki_state_cache(_OVERRIDE_KEY) if srs_db is not None else None
    return EffectiveLevel(row[0], "override") if row is not None else None


def _of(step: CourseStep) -> EffectiveLevel:
    return EffectiveLevel(step.level, "course", step.label)


def _studied_days(store: ContentStore, srs_db: SRSDatabase | None) -> set[tuple[str, int]]:
    """Every ``(curriculum_id, day)`` with a listen, whichever version of its lesson was heard."""
    if srs_db is None:
        return set()
    return set(store.days_of_lessons([each["lesson_id"] for each in srs_db.get_listened_lessons()]))


def _furthest(curriculum: Curriculum, studied: set[tuple[str, int]]) -> int | None:
    """The place in the course of the furthest lesson of *curriculum* the learner has studied."""
    order = list(get_course_steps(curriculum.language_code))
    places = [
        order.index(day.group) for day in curriculum.days if day.group in order and (curriculum.id, day.day) in studied
    ]
    return max(places, default=None)


def _plan_level(curriculum: Curriculum, studied: set[tuple[str, int]]) -> EffectiveLevel:
    steps = get_course_steps(curriculum.language_code)
    place = _furthest(curriculum, studied)
    if place is not None:
        return _of(list(steps.values())[place])
    # Nothing studied yet: the course's first lesson in this plan is where the learner starts.
    groups = {day.group for day in curriculum.days}
    first = next((step for group, step in steps.items() if group in groups), None)
    return _of(first) if first is not None else EffectiveLevel(curriculum.cefr_level, "plan")


def plan_level(curriculum: Curriculum, *, store: ContentStore, srs_db: SRSDatabase | None) -> EffectiveLevel:
    """The level *curriculum* is at now: what its page shows and what its planner is told."""
    return _override(srs_db) or _plan_level(curriculum, _studied_days(store, srs_db))


def day_level(
    curriculum: Curriculum, day: CurriculumDay, *, store: ContentStore, srs_db: SRSDatabase | None
) -> EffectiveLevel:
    """The level *day*'s lesson is written at."""
    step = get_course_steps(curriculum.language_code).get(day.group)
    if step is None:
        return plan_level(curriculum, store=store, srs_db=srs_db)
    return _override(srs_db) or _of(step)


def learner_level(language_code: str, *, store: ContentStore, srs_db: SRSDatabase | None) -> EffectiveLevel:
    """The level of content that belongs to no plan (a review session), and what Settings shows.

    With no course lesson studied it is the newest plan's (tunatale-9p9d). ⚠️ No plan at
    all is not an error: a review session must work without one, so it is A2, the default
    ``GenerateStoryRequest`` has always used. *store* holds one language's plans.
    """
    override = _override(srs_db)
    if override is not None:
        return override
    plans = [store.get_curriculum(row["id"]) for row in store.list_curricula()]  # newest first
    studied = _studied_days(store, srs_db)
    places = [place for plan in plans if (place := _furthest(plan, studied)) is not None]
    if places:
        return _of(list(get_course_steps(language_code).values())[max(places)])
    return _plan_level(plans[0], studied) if plans else EffectiveLevel(FALLBACK_LEVEL, "default")
