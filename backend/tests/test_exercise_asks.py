"""A drill of the lesson's own counts as a drill day of a pattern when it makes the learner choose the form (tunatale-frl5.2).

The owner, 2026-12-22: yes, when the learner chooses the form. An ask is a step
whose answer says a form that neither the cue nor, for a substitution, the
sentence before says. A drill counts for a pattern at four asks with every form
of the pattern asked. Oracle rows B1-B8:
``.beads-tasks/briefs/design-exercise-library-2026-12-22.md`` § S2.

Cebuano throughout: an affix pattern is a facet only its plugin registers.
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

import app.srs.pattern_forms as pattern_forms
from app.exercises.asks import asks
from app.generation.pattern_gate import next_pattern, progress, taught_prefixes
from app.languages import get_a1_morphology
from app.models.lesson import Lesson
from app.srs.pattern_forms import FormReader
from app.storage.store import ContentStore
from tests._helpers.localtz import local_timezone
from tests._helpers.pattern_gate import install_gate_lemmatizer

_PATTERNS = {p.key: p for p in get_a1_morphology("ceb").patterns}
MO, MI = _PATTERNS["mo-mi"].features


@pytest.fixture(autouse=True)
def _manila():
    with local_timezone("Asia/Manila"):
        yield


@pytest.fixture(autouse=True)
def lemmatizer(monkeypatch):
    return install_gate_lemmatizer(monkeypatch)


@pytest.fixture
def store():
    return ContentStore(":memory:")


def _drill(*steps: tuple[str, str], kind: str = "substitution", model: str = "Molakaw ko ugma.") -> dict:
    drill = {"kind": kind, "steps": [{"cue": cue, "answer": answer} for cue, answer in steps]}
    return drill | {"model": model} if kind == "substitution" else drill


# Each cue is a time word, so each answer's form is the learner's to choose.
TIME_WORDS = (
    ("gahapon", "Milakaw ko gahapon."),
    ("ugma", "Molakaw ko ugma."),
    ("gahapon", "Milakaw ko gahapon."),
    ("ugma", "Molakaw ko ugma."),
)


def _at(day: int, hour: int = 12) -> datetime:
    return datetime(2026, 10, day, hour, tzinfo=UTC)


def _lesson(srs_db, store, *drills: dict, heard=(), affix_drill: str | None = None, lesson_id: str = "wolff") -> None:
    lesson = Lesson(title=lesson_id, language_code="ceb", sections=[])
    lesson.generation_metadata["story"] = {"drills": list(drills)}
    if affix_drill:
        lesson.generation_metadata["affix_drill"] = {"pattern": affix_drill, "roots": [], "new_roots": []}
    store.save_lesson(lesson_id, "wolff", len(store.list_lessons()) + 1, lesson)
    for moment in heard:
        srs_db.record_listen(lesson_id, at=moment)


def _days(srs_db, store, pattern: str = "mo-mi") -> int:
    return progress("ceb", _PATTERNS[pattern], srs_db=srs_db, store=store, owner=True).drill_days


# --- an ask ---------------------------------------------------------------------


def test_a_form_the_cue_does_not_say_is_an_ask():
    assert asks(_drill(*TIME_WORDS), FormReader("ceb").forms) == {MO: 2, MI: 2}


def test_a_form_the_cue_hands_over_is_no_ask():
    handed = _drill(("milakaw", "Milakaw ko gahapon."), ("Molakaw", "Molakaw ko ugma."))
    assert asks(handed, FormReader("ceb").forms) == {}


def test_a_form_kept_from_the_sentence_before_is_no_ask_in_a_substitution():
    """The model says molakaw; so do both answers, and only another word changes."""
    kept = _drill(("karon", "Molakaw ko karon."), ("sila", "Molakaw sila karon."))
    assert asks(kept, FormReader("ceb").forms) == {}


def test_only_a_substitution_builds_on_the_sentence_before():
    """A question-and-answer step stands alone: the answer before it gives nothing away."""
    twice = _drill(("Kanus-a?", "Molakaw ko ugma."), ("Unsa?", "Molakaw ko."), kind="question_answer")
    assert asks(twice, FormReader("ceb").forms) == {MO: 2}


def test_a_step_with_no_cue_still_asks():
    drill = {"kind": "transformation", "steps": [{"answer": "Milakaw ko."}]}
    assert asks(drill, FormReader("ceb").forms) == {MI: 1}


def test_wolffs_marks_do_not_hide_that_the_cue_gave_the_form():
    assert asks(_drill(("Milákaw", "Milakaw ko gahapon.")), FormReader("ceb").forms) == {}


# --- the drill day --------------------------------------------------------------


def test_b1_four_asks_over_both_forms_are_a_drill_day(srs_db, store):
    _lesson(srs_db, store, _drill(*TIME_WORDS), heard=[_at(9)])
    assert _days(srs_db, store) == 1
    assert _days(srs_db, store, "maka-naka") == 0


def test_b2_a_drill_whose_cues_are_the_forms_does_not_count(srs_db, store):
    handed = [(answer.split()[0], answer) for _, answer in TIME_WORDS]
    _lesson(srs_db, store, _drill(*handed), heard=[_at(9)])
    assert _days(srs_db, store) == 0


def test_b3_four_asks_of_one_form_do_not_count(srs_db, store):
    one = [("Kanus-a?", "Milakaw ko gahapon.")] * 4
    _lesson(srs_db, store, _drill(*one, kind="question_answer"), heard=[_at(9)])
    assert _days(srs_db, store) == 0


def test_b4_three_asks_do_not_count(srs_db, store):
    _lesson(srs_db, store, _drill(*TIME_WORDS[:3]), heard=[_at(9)])
    assert _days(srs_db, store) == 0


def test_two_drills_below_the_bar_do_not_add_up(srs_db, store):
    _lesson(srs_db, store, _drill(*TIME_WORDS[:2]), _drill(*TIME_WORDS[:2]), heard=[_at(9)])
    assert _days(srs_db, store) == 0


def test_b5_only_a_listened_lesson_counts_and_one_day_counts_once(srs_db, store):
    _lesson(srs_db, store, _drill(*TIME_WORDS))
    assert _days(srs_db, store) == 0
    srs_db.record_listen("wolff", at=_at(9, 10))
    srs_db.record_listen("wolff", at=_at(9, 11))
    assert _days(srs_db, store) == 1


def test_b6_a_question_that_says_the_form_does_not_count(srs_db, store):
    asked = [(f"{answer.split()[0]} ka ba?", answer) for _, answer in TIME_WORDS]
    _lesson(srs_db, store, _drill(*asked, kind="question_answer"), heard=[_at(9)])
    assert _days(srs_db, store) == 0


def test_a_lessons_own_drill_and_its_affix_drill_on_one_pattern_are_one_day(srs_db, store):
    _lesson(srs_db, store, _drill(*TIME_WORDS), heard=[_at(9)], affix_drill="mo-mi")
    assert _days(srs_db, store) == 1


def test_a_lesson_can_count_for_its_affix_drill_and_for_its_own(srs_db, store):
    _lesson(srs_db, store, _drill(*TIME_WORDS), heard=[_at(9)], affix_drill="maka-naka")
    assert _days(srs_db, store) == 1
    assert _days(srs_db, store, "maka-naka") == 1


# --- when nothing is read ---------------------------------------------------------


def _refuse(code):
    raise AssertionError(f"the lemmatizer was asked for {code}")


def test_b8_a_language_with_no_patterns_asks_no_lemmatizer(srs_db, store, monkeypatch):
    monkeypatch.setattr(pattern_forms, "get_lemmatizer", _refuse)
    _lesson(srs_db, store, _drill(*TIME_WORDS), heard=[_at(9)])
    assert next_pattern("no", srs_db=srs_db, store=store, owner=True) is None
    assert taught_prefixes("no", srs_db=srs_db, store=store, owner=True) == frozenset()


def test_an_unlistened_lessons_drills_are_not_read(srs_db, store, monkeypatch):
    monkeypatch.setattr(pattern_forms, "get_lemmatizer", _refuse)
    _lesson(srs_db, store, _drill(*TIME_WORDS))
    # ma-na is review-only on the owner's deck, so it has no cards to read either.
    assert _days(srs_db, store, "ma-na") == 0
