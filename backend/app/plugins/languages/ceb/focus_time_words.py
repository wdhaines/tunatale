"""The time-word drill of the object-focus pattern, gi- / -on (tunatale-frl5.7).

Asking only for *-on* against *gi-* would drill the easy half: begun or not. What the
pattern teaches is that the thing you mean takes *ang* AND changes the verb. So a step's
cue is one of two kinds, the time word or the object with its *og* or *ang*::

    Imnon ko ang kape ugma.                 I'll drink the coffee tomorrow.
    + og kape      Moinom ko og kape ugma.     I'll drink coffee tomorrow.
    + ganiha       Miinom ko og kape ganiha.   I drank coffee earlier today.
    + ang kape     Giinom ko ang kape ganiha.  I drank the coffee earlier today.

The words are the checked rows' (``focus_sentences``) with a time word before the full stop.
Wolff sets the pair side by side (dictionary, introduction, note 23): "Palitun ku ang isdà,
I will buy the fish. Akuy mupalit ug isdà, I will buy some fish." A time word goes last:
first in the sentence it changes the verb ("Ugmà níya palita").

Left out, each because it has a second right answer or a form nobody taught here:
- *kada adlaw*: gi- goes with it too (Bunye & Yap 24 D, "Gigalam niya kini adlaw-adlaw").
- *wala*: the verb takes a third form ("Walà ku palita ang bábuy").
- *tan-aw*: it shares no noun with the others, so swapping to it would want a noun nobody said.
- the doer *siya*: it becomes *niya* with ang, a second change; *ko* is "I" and "by me".
"""

from __future__ import annotations

import random
from collections import Counter
from collections.abc import Sequence
from functools import cache
from itertools import pairwise
from typing import NamedTuple

from app.plugins.languages.ceb.focus_sentences import DOERS, FocusObject, focus_row, focus_sentence
from app.srs.a1_morphology import ChainStep, PatternChain

ROOTS = ("inom", "kaon", "dala")
# time word -> (whether it has begun, its English)
TIMES = {"ugma": (0, "tomorrow"), "unya": (0, "later"), "gahapon": (1, "yesterday"), "ganiha": (1, "earlier today")}

_MARKERS = ("og", "ang")
_ON, _GI = 2, 3  # the pattern's own cells of ``focus_sentence``; 0 and 1 are mo- and mi-
_MIN_ASKS = 10  # steps of the learner's own that need a form the sentence before did not say
_MIN_ASKS_PER_FORM = 4  # each of -on and gi-
_MIN_CHOSEN = 8  # of the learner's steps, those that change the affix
_MIN_FOCUS = 4  # of those, the ones an og or an ang changes
_AFFIX_WEIGHT = 3  # a step that changes the affix is drawn this many times as often as one that does not
_TRIES = 10_000  # random walks before giving up, loudly; the test holds the worst case far below


class _Said(NamedTuple):
    root: str
    noun: str
    focus: int  # 0: og, any of it; 1: ang, the one meant
    time: str

    @property
    def cell(self) -> int:
        return 2 * self.focus + TIMES[self.time][0]


def _objects(root: str) -> dict[str, FocusObject]:
    return {obj.noun: obj for obj in focus_row(root).objects}


def _say(said: _Said) -> tuple[str, str]:
    line = focus_sentence(focus_row(said.root), said.cell, DOERS[0], _objects(said.root)[said.noun])
    return f"{line.text[:-1]} {said.time}.", f"{line.english[:-1]} {TIMES[said.time][1]}."


def _cue(before: _Said, after: _Said) -> tuple[str, str] | None:
    """The one thing that turns *before* into *after*, with its English, or ``None`` when more than one changes."""
    changed = [name for name in _Said._fields if getattr(before, name) != getattr(after, name)]
    if len(changed) != 1:
        return None
    if changed == ["root"]:
        return after.root, focus_row(after.root).english
    if changed == ["time"]:
        return after.time, TIMES[after.time][1]
    obj = _objects(after.root)[after.noun]
    return f"{_MARKERS[after.focus]} {after.noun}", obj.the_english if after.focus else obj.english


@cache
def _moves() -> dict[_Said, tuple[tuple[tuple[str, str], _Said], ...]]:
    """Every sentence, and the sentences one cue away from it."""
    said = [_Said(r, noun, focus, t) for r in ROOTS for noun in _objects(r) for focus in (0, 1) for t in TIMES]
    return {a: tuple((cue, b) for b in said if (cue := _cue(a, b))) for a in said}


def _walk(first: str, rng: random.Random, steps: int, shown: int) -> list[tuple[tuple[str, str], _Said]] | None:
    """One random chain from *first*, or ``None`` when it runs dry or asks too little.

    Its first two steps are said for the learner and show both kinds of cue: *og* in place
    of *ang*, then a time that has begun.
    """
    model = _Said(first, rng.choice(list(_objects(first))), 1, "ugma")
    any_of_it = model._replace(focus=0)
    begun = any_of_it._replace(time=rng.choice([time for time, (cell, _) in TIMES.items() if cell]))
    said = [(("", ""), model), (_cue(model, any_of_it), any_of_it), (_cue(any_of_it, begun), begun)]
    used = {to for _, to in said}
    while len(said) <= steps:
        here = said[-1][1]
        moves = [move for move in _moves()[here] if move[1] not in used]
        if not moves:
            return None
        weights = [_AFFIX_WEIGHT if to.cell != here.cell else 1 for _, to in moves]
        said.append(rng.choices(moves, weights)[0])
        used.add(said[-1][1])
    own = [(a, b) for (_, a), (_, b) in pairwise(said)][shown:]
    asked = Counter(b.cell for a, b in own if (a.root, a.cell) != (b.root, b.cell))
    enough = (
        asked.total() >= _MIN_ASKS
        and min(asked[_ON], asked[_GI]) >= _MIN_ASKS_PER_FORM
        and sum(a.cell != b.cell for a, b in own) >= _MIN_CHOSEN
        and sum(a.focus != b.focus for a, b in own) >= _MIN_FOCUS
        and {s.root for _, s in said} == set(ROOTS)
    )
    return said if enough else None


def focus_time_chain(used: Sequence[str], seed: str, *, steps: int, shown: int) -> PatternChain:
    """The drill's chain: it opens on the first of *used* (the story's roots) that it can say."""
    rng = random.Random(seed)
    roots = tuple(dict.fromkeys([*(root for root in used if root in ROOTS), *ROOTS]))
    said = next(walk for _ in range(_TRIES) if (walk := _walk(roots[0], rng, steps, shown)))
    model, english = _say(said[0][1])
    return PatternChain(
        model=model,
        english=english,
        steps=tuple(ChainStep(cue, *_say(to), cue_english=gloss) for (cue, gloss), to in said[1:]),
        roots=roots,
    )
