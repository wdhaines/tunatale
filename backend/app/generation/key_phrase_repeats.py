"""Key phrases an earlier lesson already taught (tunatale-14b9).

The owner, on day 17: "Walay sapayan." came as a key phrase after "Way
sapayan." on days 2 and 6, and sounded like part of an earlier key phrase.
At import, each key phrase is compared with the key phrases of the days that
come before it in the curriculum's order (``Curriculum.ordered_days``):

- ``same``: the phrase again, case and punctuation aside. It leaves Key Phrases.
- ``contained``: its words run, in order, inside an earlier key phrase. It
  leaves too: the learner drilled it as part of that one.
- ``short_form``: the same words but for a short/long form the language lists
  (a contraction, ``way``/``walay``, or a short-form pair, ``ron``/``karon``),
  either way round. It leaves too: it is the same expression (xhigh call
  2026-12-16; Wolff's dictionary, sapayan: "walay — you're welcome",
  illustrated with "Way sapayan").

What counts as taught is the curriculum's key phrases only, never the deck:
reading the deck at import would make a lesson depend on when it was imported.

The line stays in the dialogue whatever the verdict; only its Key Phrases slot goes.
"""

from __future__ import annotations

import copy
import logging
import re
from dataclasses import dataclass
from typing import TYPE_CHECKING

from app.languages import contraction_rivals, short_form_pairs

if TYPE_CHECKING:
    from collections.abc import Iterable, Sequence

    from app.storage.store import ContentStore

_log = logging.getLogger(__name__)

SAME, CONTAINED, SHORT_FORM = "same", "contained", "short_form"
_WORD = re.compile(r"[^\W_]+(?:[-'’][^\W_]+)*")


@dataclass(frozen=True)
class Repeat:
    """*phrase* repeats *earlier*, a key phrase of *day*, as *kind*."""

    phrase: str
    earlier: str
    day: int
    kind: str


def _words(text: str) -> tuple[str, ...]:
    return tuple(_WORD.findall(text.lower()))


def _inside(short: Sequence[str], long: Sequence[str]) -> bool:
    n = len(short)
    return n > 0 and any(tuple(long[i : i + n]) == tuple(short) for i in range(len(long) - n + 1))


def _full_forms(code: str) -> tuple[dict[str, tuple[str, ...]], set[frozenset[str]]]:
    """Each contraction's first full form as words, and every short/long word pair, of *code*."""
    expand = {short: _words(full[0]) for short, full in contraction_rivals(code).items() if full}
    pairs = {frozenset((p.short.lower(), p.long.lower())) for p in short_form_pairs(code)}
    return expand, pairs


def _expanded(words: Sequence[str], expand: dict[str, tuple[str, ...]]) -> tuple[str, ...]:
    return tuple(w for word in words for w in expand.get(word, (word,)))


def _alike(a: Sequence[str], b: Sequence[str], pairs: set[frozenset[str]]) -> bool:
    return len(a) == len(b) and all(x == y or frozenset((x, y)) in pairs for x, y in zip(a, b, strict=True))


def find_repeats(phrases: Iterable[str], earlier: Sequence[tuple[int, str]], code: str) -> list[Repeat]:
    """The first earlier key phrase each of *phrases* repeats, if any; *earlier* is ``(day, phrase)`` in order."""
    expand, pairs = _full_forms(code)
    found: list[Repeat] = []
    for phrase in phrases:
        words = _words(phrase)
        hit = None
        for day, old in earlier:
            old_words = _words(old)
            if words == old_words:
                hit = Repeat(phrase, old, day, SAME)
            elif _inside(words, old_words):
                hit = Repeat(phrase, old, day, CONTAINED)
            elif (expand or pairs) and _alike(_expanded(words, expand), _expanded(old_words, expand), pairs):
                hit = Repeat(phrase, old, day, SHORT_FORM)
            else:
                continue
            break
        if hit is not None:
            found.append(hit)
    return found


def taught_before(store: ContentStore, curriculum_id: str, day: int) -> list[tuple[int, str]]:
    """``(day, key phrase)`` of every day before *day* in the curriculum's order, from each day's latest lesson.

    A day the curriculum does not list comes after every day it does.
    """
    curriculum = store.get_curriculum(curriculum_id)
    if curriculum is None:
        return []
    days = [d.day for d in curriculum.ordered_days()]
    before = days[: days.index(day)] if day in days else days
    taught: list[tuple[int, str]] = []
    for d in before:
        latest = store.get_latest_lesson_by_day(curriculum_id, d)
        if latest is not None:
            taught.extend((d, kp.phrase) for kp in latest[1].key_phrases)
    return taught


def drop_taught_key_phrases(store: ContentStore, curriculum_id: str, day: int, story: dict, code: str) -> dict:
    """*story* without the key phrases an earlier day taught (same, contained or a short-form pair), each logged.

    Returns *story* itself when nothing repeats, else a copy: the caller's dict is never changed.
    """
    phrases = [kp["phrase"] for kp in story.get("key_phrases", []) if isinstance(kp, dict) and kp.get("phrase")]
    repeats = find_repeats(phrases, taught_before(store, curriculum_id, day), code)
    for r in repeats:
        _log.warning(
            "KEY_PHRASE_ALREADY_TAUGHT day=%d phrase=%r kind=%s earlier=%r (day %d)",
            day,
            r.phrase,
            r.kind,
            r.earlier,
            r.day,
        )
    drop = {r.phrase for r in repeats}
    if not drop:
        return story
    story = copy.deepcopy(story)
    story["key_phrases"] = [
        kp for kp in story["key_phrases"] if not (isinstance(kp, dict) and kp.get("phrase") in drop)
    ]
    return story
