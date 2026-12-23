"""Which steps of a drill make the learner choose a form (tunatale-frl5.2).

An ask is a step whose answer says a form that the learner was not just handed:
neither the cue nor, where each step changes the sentence before it, that
sentence says it. ``+ gahapon`` ("yesterday") asks for the form; ``+ nagsakay``
gives it, and the step is then reading aloud.

What a form is belongs to the language, so the caller passes the reader. This
module imports nothing from the app outside ``exercises``.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Mapping

from app.exercises.types import exercise_type


def asks(drill: dict, forms: Callable[[str], Mapping[str, str]]) -> Counter[str]:
    """Per feature, how many steps of *drill* (as a story file writes it) ask for it.

    *forms* reads a text: each of its words that carries a feature, and the feature.
    """
    builds_on = exercise_type(drill["kind"]).has_model
    asked: Counter[str] = Counter()
    before = drill.get("model") or ""
    for step in drill["steps"]:
        given = set(forms(step.get("cue") or ""))
        if builds_on:
            given |= set(forms(before))
        asked.update(feature for word, feature in forms(step["answer"]).items() if word not in given)
        before = step["answer"]
    return asked
