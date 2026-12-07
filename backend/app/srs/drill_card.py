"""The drill card: one card per lesson drill, moving to the drill's next step each time one is passed (tunatale-5i1p.4).

Design: ``.beads-tasks/briefs/design-rotating-drill-card-2026-11.md``. The
scheduler spaces the PATTERN, not one sentence:

* **Which step:** ``step = passed mod steps``, where ``passed`` is the number of steps
  the card's answers have passed (``count_steps_passed``): a Hard, Good or Easy that left
  the card in REVIEW, unless it ended a relearning. So a card stays on its step while
  it learns (tunatale-5i1p.10) and a missed step comes back at the next review
  (tunatale-h0q3.73). Read from ``tt_revlog``, which holds TT's answers and
  the ones pulled from Anki, so TT and a sync agree on the step without storing
  it, and nothing here is ever written back to the row.
* **Front:** the sentence before, then the cue. For a substitution drill the
  sentence before is the model (step 0) or the previous step's answer; for a
  transformation drill it is one worked pair, the previous step's cue and
  answer (step 0 takes the last pair); a true/false statement stands alone.
  **Back:** the answer, and English only where the lesson gives a step one; then the
  prompt's English where authored (tunatale-h0q3.79): the sentence before (the model's
  ``model_english``, or the previous step's ``english``), and the cue's ``cue_english``.
* **A question-and-answer drill does not rotate:** it makes one card per step,
  the question as the cue, keyed ``sent:<set>:drill-<n>:<k>`` (k counts from
  1, as n does). Its view is always its own step.

The row (``card_type = "cloze"``, PRODUCTION only) is keyed
``sent:<set>:drill-<n>``: the ``sent:`` prefix keeps it in the sentence-card
plumbing, and its sibling group is its own key (one note, one card). Its
``text`` is the model for a substitution drill, else the first step's cue. The
key is the card's identity: a drill the lesson corrects is updated in place,
its text following the card while its guid stays as minted (tunatale-adxy,
``lesson_card_mint``).

Its JSON is a shape of its own, ``{"drill": {...}}``, beside
``SentenceCard``'s: ``SentenceCard.from_json`` reads it as ``None`` and this
module's ``from_json`` reads a sentence card as ``None``, so neither widens
what the other's rows serialise to. Every reader asks for :meth:`view` and
goes no further into the drill.

Each text may be written as well (``cue_written``, ``answer_written``,
``model_written``, tunatale-h0q3.63): the course's accented spelling, which is
what a view shows. The plain text stays what the audio says, the clip is looked
up by and the row's text and key come from.

The step view names the media row each clip lives in (``drill_model``,
``drill_cue_<k>``, ``drill_answer_<k>``, k = the 0-based step), so the review
payload and the note's fields (``sentence_note.drill_note_fields``) find a step's sound the same way.

**An exercise** (tunatale-h0q3.45, design ``design-h0q3.45-exercise-cards-2026-12.md``)
is a rotating card authored in the story's ``exercises``, never its ``drills``
(the drills are voiced into the lesson and drawn on the Drill tab; an exercise
is a card only). It is keyed ``sent:<set>:ex-<n>``, which :func:`is_drill_key`
accepts, so every drill reader takes it as it is. Its kind is ``choice``
(a sentence with blanks under the exercise's list of choices) or a rotating
drill kind. A ``choice`` step's ``answer`` marks what the card hides with
``[brackets]``, part of a word allowed (``[Kádto]ng``); a question step adds
the ``cue`` and hides its whole answer. Nothing is derived from the cue. The
row's cloze holds only the bracketed words, so a reader of the blank (the
pattern gate) is credited with what the card asks, not all it contains.

Nothing here writes anything.
"""

from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass

from app.models.syntactic_unit import SyntacticUnit
from app.srs.sentence_card import SENTENCE_KEY_PREFIX

#: Kinds that rotate: one card per drill.
ROTATING_KINDS = ("substitution", "transformation", "true_false")
#: An exercise's own kind: blanks to fill from a list of choices (tunatale-h0q3.45).
CHOICE = "choice"
#: The kinds an exercise may be: never one card per step.
EXERCISE_KINDS = (CHOICE, *ROTATING_KINDS)
#: Kinds that make one card per step.
PER_STEP_KINDS = ("question_answer",)

#: A card set's name: the card list's own rule (``lesson_cards`` validates ``set`` with
#: it), so every set a card list accepts makes a key :func:`is_drill_key` recognises.
SET_SLUG = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
_DRILL_KEY = re.compile(rf"sent:{SET_SLUG.pattern}:(?:drill-[1-9][0-9]*(?::[1-9][0-9]*)?|ex-[1-9][0-9]*)")
#: One hidden span of a ``choice`` answer: no bracket inside, never empty.
_HIDDEN = re.compile(r"\[([^\[\]]+)\]")

MODEL_MEDIA = "drill_model"


def cue_media(k: int) -> str:
    return f"drill_cue_{k}"


def answer_media(k: int) -> str:
    return f"drill_answer_{k}"


_DRILL_MEDIA = re.compile(rf"{MODEL_MEDIA}|drill_(?:cue|answer)_[0-9]+")


def is_drill_media(kind: str) -> bool:
    """Whether *kind* is one of a drill card's clips (``drill_model``, ``drill_cue_<k>``, ``drill_answer_<k>``).

    TT owns these rows: a drill note references only the step it shows, so the
    Anki->TT media refresh must not collapse the other steps' clips (tunatale-5i1p.9).
    """
    return _DRILL_MEDIA.fullmatch(kind) is not None


def is_drill_key(key: str) -> bool:
    """Whether *key* is a drill card's: ``sent:<set>:drill-<n>``, ``sent:<set>:drill-<n>:<k>`` or ``sent:<set>:ex-<n>``, whole."""
    return _DRILL_KEY.fullmatch(key) is not None


def answer_parts(answer: str) -> tuple[Part, ...]:
    """*answer* split at its ``[brackets]``: the hidden spans and the text between them, in order."""
    parts: list[Part] = []
    at = 0
    for m in _HIDDEN.finditer(answer):
        if m.start() > at:
            parts.append(Part(answer[at : m.start()], False))
        parts.append(Part(m.group(1), True))
        at = m.end()
    if at < len(answer):
        parts.append(Part(answer[at:], False))
    return tuple(parts)


def unbracketed(answer: str) -> str:
    """*answer* as said and as the row's text: the brackets gone, nothing else changed."""
    return _HIDDEN.sub(r"\1", answer)


def bracket_cloze(answer: str) -> str:
    """*answer* with each bracket as ``{{c1::…}}``: one card, every blank of it hidden at once."""
    return _HIDDEN.sub(r"{{c1::\1}}", answer)


@dataclass(frozen=True)
class Part:
    """A piece of a ``choice`` step's answer: a blank (``hidden``) or the text around it."""

    text: str
    hidden: bool


@dataclass(frozen=True)
class DrillStep:
    cue: str = ""  # "" only for an exercise's fill-in step: the sentence would say its answer
    answer: str = ""
    english: str = ""
    cue_written: str = ""  # the spelling the card shows; "" = as spoken
    answer_written: str = ""
    item: int = 0  # an exercise step's item number in its book; 0 = none
    also: str = ""  # a second answer the book's key accepts
    who: str = ""  # who speaks to whom, as the book's picture says it ("C → A")
    # The cue's English, for the back only (tunatale-h0q3.79): a substitution cue's gloss
    # ("earlier today"), a transformation's sentence to change, a question's English.
    cue_english: str = ""

    @property
    def cue_shown(self) -> str:
        return self.cue_written or self.cue

    @property
    def answer_shown(self) -> str:
        return self.answer_written or self.answer


_STEP_FIELDS = tuple(DrillStep.__dataclass_fields__)
#: Fields an exercise added (tunatale-h0q3.45): left out when empty, as a spelling is, so every stored drill
#: row serialises byte for byte as before they existed.
_OPTIONAL = frozenset(
    {"item", "also", "who", "exercise", "title", "grammar", "choices", "picture", "cue_english", "model_english"}
)


def _without_unwritten(pairs: list[tuple[str, object]]) -> dict:
    return {k: v for k, v in pairs if v or not (k.endswith("_written") or k in _OPTIONAL)}


@dataclass(frozen=True)
class DrillView:
    """What one review of a drill card shows, and which media row plays each part."""

    step: int  # 0-based
    of: int
    kind: str
    cue: str  # "" for an exercise's fill-in step
    answer: str  # as shown, without brackets
    english: str
    before: str | None  # the sentence before (substitution), or the worked pair's answer (transformation)
    before_cue: str | None  # the worked pair's cue (transformation only)
    cue_media: str | None  # None when the step has no cue
    answer_media: str
    before_media: str | None
    before_cue_media: str | None
    # An exercise's (tunatale-h0q3.45); empty for a drill.
    parts: tuple[Part, ...] = ()  # a choice step's answer, split at its blanks
    choices: tuple[str, ...] = ()
    also: str = ""
    who: str = ""
    where: str = ""  # "Wolff 1 · exercise IV, item 1 · grammar 1 A 2"
    picture: str = ""  # a media file name
    rotates: bool = True  # False for a question-and-answer step card: one card per step, no step to count
    # The prompt's English, for the back only (tunatale-h0q3.79): "" where none is authored,
    # None where the part itself is (``before``, ``before_cue``).
    before_english: str | None = None
    before_cue_english: str | None = None
    cue_english: str = ""


@dataclass(frozen=True)
class DrillCard:
    card_set: str
    drill: int  # 1-based place in the story's ``drills``
    kind: str
    model: str  # a substitution drill's model sentence; "" for the other kinds
    steps: tuple[DrillStep, ...]
    step: int | None = None  # a question-and-answer card's own step (0-based); None = rotating
    model_written: str = ""
    # An exercise's (tunatale-h0q3.45): *drill* is then its place in the story's ``exercises``.
    exercise: bool = False
    title: str = ""  # "Wolff 1 · exercise IV"
    grammar: str = ""  # the grammar section it practises, "1 A 2"
    choices: tuple[str, ...] = ()
    picture: str = ""
    model_english: str = ""  # the model sentence's English, the back of step 1 (tunatale-h0q3.79)

    @property
    def key(self) -> str:
        if self.exercise:
            return f"{SENTENCE_KEY_PREFIX}{self.card_set}:ex-{self.drill}"
        base = f"{SENTENCE_KEY_PREFIX}{self.card_set}:drill-{self.drill}"
        return base if self.step is None else f"{base}:{self.step + 1}"

    @property
    def text(self) -> str:
        """The row's text: the model, the first cue, this step's cue, or a choice card's first answer.
        The guid is minted from it once and never recomputed, so a correction moves the text and not the
        guid (tunatale-adxy)."""
        if self.step is not None:
            return self.steps[self.step].cue
        if self.kind == CHOICE:
            return unbracketed(self.steps[0].answer)
        return self.model if self.kind == "substitution" else self.steps[0].cue

    def _where(self, step: DrillStep) -> str:
        where = self.title
        if step.item:
            where = f"{where}, item {step.item}"
        return f"{where} · grammar {self.grammar}" if self.grammar else where

    def step_at(self, passed: int) -> int:
        """The step shown after *passed* steps passed (tunatale-5i1p.10, h0q3.73).

        Learning answers do not move it, and a missed step stays until a review of it is
        not Again. *passed* is ``SRSDatabase.count_steps_passed``, never ``reps``.
        """
        return self.step if self.step is not None else passed % len(self.steps)

    def view(self, passed: int) -> DrillView:
        """The step a card shows after *passed* steps passed."""
        s = self.step_at(passed)
        this = self.steps[s]
        before = before_cue = before_media = before_cue_media = before_english = before_cue_english = None
        if self.step is None and self.kind == "substitution":
            if s == 0:
                before, before_media = self.model_written or self.model, MODEL_MEDIA
                before_english = self.model_english
            else:
                before, before_media = self.steps[s - 1].answer_shown, answer_media(s - 1)
                before_english = self.steps[s - 1].english
        elif self.step is None and self.kind == "transformation":
            p = (s - 1) % len(self.steps)
            before_cue, before_cue_media = self.steps[p].cue_shown, cue_media(p)
            before, before_media = self.steps[p].answer_shown, answer_media(p)
            before_cue_english, before_english = self.steps[p].cue_english, self.steps[p].english
        choice = self.kind == CHOICE
        return DrillView(
            step=s,
            of=len(self.steps),
            kind=self.kind,
            cue=this.cue_shown,
            answer=unbracketed(this.answer_shown) if choice else this.answer_shown,
            english=this.english,
            before=before,
            before_cue=before_cue,
            cue_media=cue_media(s) if this.cue else None,
            answer_media=answer_media(s),
            before_media=before_media,
            before_cue_media=before_cue_media,
            parts=answer_parts(this.answer_shown) if choice else (),
            choices=self.choices,
            also=this.also,
            who=this.who,
            where=self._where(this) if self.exercise else "",
            picture=self.picture,
            rotates=self.step is None,
            before_english=before_english,
            before_cue_english=before_cue_english,
            cue_english=this.cue_english,
        )

    def words(self) -> set[str]:
        """The words this card asks for, casefolded and as spoken (tunatale-5i1p.13).

        A choice card's blanks; a rotating drill's cue, split at ``", "`` (``"tua, didto"``). A
        question-and-answer step's cue is a question, not a word, so it asks for none. The spoken
        text, never the written one: it is unaccented, as a lemma is.
        """
        if self.kind == CHOICE:
            return {p.text.casefold() for s in self.steps for p in answer_parts(s.answer) if p.hidden}
        if self.step is not None:
            return set()
        return {w.strip().casefold() for s in self.steps for w in s.cue.split(", ") if w.strip()}

    def media_kinds(self) -> list[tuple[str, str]]:
        """``(media kind, the text its clip says)`` for every clip any view of this card plays."""
        wanted: list[tuple[str, str]] = []
        if self.step is None and self.kind == "substitution":
            wanted.append((MODEL_MEDIA, self.model))
        indices = range(len(self.steps)) if self.step is None else (self.step,)
        for k in indices:
            if self.steps[k].cue:
                wanted.append((cue_media(k), self.steps[k].cue))
            answer = self.steps[k].answer
            # Only a choice step marks its blanks with brackets; a drill's answer is voiced as written (R5).
            wanted.append((answer_media(k), unbracketed(answer) if self.kind == CHOICE else answer))
        return wanted

    def to_json(self) -> str:
        """A drill with no written spelling serialises as it did before there was one, so its stored rows hold."""
        return json.dumps({"drill": asdict(self, dict_factory=_without_unwritten)}, ensure_ascii=False)

    @classmethod
    def from_json(cls, raw: str | None) -> DrillCard | None:
        """The card *raw* holds, or ``None`` for anything that is not one (a bad row never breaks a render)."""
        try:
            d = json.loads(raw or "")["drill"]
            return cls(
                card_set=d["card_set"],
                drill=d["drill"],
                kind=d["kind"],
                model=d["model"],
                steps=tuple(DrillStep(**s) for s in d["steps"]),
                step=d["step"],
                model_written=d.get("model_written", ""),
                exercise=d.get("exercise", False),
                title=d.get("title", ""),
                grammar=d.get("grammar", ""),
                choices=tuple(d.get("choices", ())),
                picture=d.get("picture", ""),
                model_english=d.get("model_english", ""),
            )
        except ValueError, TypeError, KeyError:
            return None

    def unit(self) -> SyntacticUnit:
        """The card as TT stores it: a production-only cloze carrying the whole drill in ``card_data``."""
        return SyntacticUnit(
            text=self.text,
            translation="",
            word_count=max(1, len(self.text.split())),
            difficulty=1,
            source="user",
            disambig_key=self.key,
            card_type="cloze",
            source_sentence=bracket_cloze(self.steps[0].answer) if self.kind == CHOICE else f"{{{{c1::{self.text}}}}}",
            source_lesson_id=self.card_set,
            card_data=self.to_json(),
        )


def drill_cards(card_set: str, n: int, drill: dict, *, exercise: bool = False) -> list[DrillCard]:
    """The cards a story's drill *n* (1-based) makes: one rotating card, or one per step for question-and-answer.

    *exercise*: *drill* is the story's exercise *n*, which makes one rotating card keyed ``ex-<n>``.
    """
    steps = tuple(DrillStep(**{f: s[f] for f in _STEP_FIELDS if f in s}) for s in drill["steps"])
    kind = drill["kind"]
    base = DrillCard(
        card_set=card_set,
        drill=n,
        kind=kind,
        model=drill.get("model", ""),
        steps=steps,
        model_written=drill.get("model_written", ""),
        exercise=exercise,
        title=drill.get("title", "") if exercise else "",
        grammar=drill.get("grammar", "") if exercise else "",
        choices=tuple(drill.get("choices", ())) if exercise else (),
        picture=drill.get("picture", "") if exercise else "",
        model_english=drill.get("model_english", ""),
    )
    if kind in PER_STEP_KINDS:
        return [DrillCard(**{**base.__dict__, "step": k}) for k in range(len(steps))]
    return [base]


def drill_card(unit: SyntacticUnit) -> DrillCard | None:
    """The drill card *unit* is, or ``None`` for any other card."""
    if not is_drill_key(unit.disambig_key):
        return None
    return DrillCard.from_json(unit.card_data)
