"""The narrator's drill instructions in the learner's language (tunatale-h0q3.16, tunatale-sph6).

A lesson file opts in with ``instructions_l2``. Three drill lines (say it with
the new word, answer the question, true or false) and the take-a-role line are
then said in English until the learner knows the line's words, and in the
learner's language alone after that. Everything else the narrator says stays
English: a grammar hint (``instruction_note``), a one-off direction, the section
titles and the speakers' names.

"Knows" is the screens' own rule, latch included (``srs.ui_switch``; owner,
2026-12-21): each line lists its ``words`` as a UI label does, and those not
marked ``"gates": false`` must be known. It is asked when the lesson is made and
stays in the recording, so a lesson made again can switch and one already
rendered does not. A take-a-role line is the lesson's own, so what is asked is
the word every one of them opens on.

The words live in the language's own table
(``app.languages.get_drill_instructions_path``), each with its sources. Design:
``design-h0q3.16-cebuano-instructions-2026-12.md``.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING

from app.languages import get_disambig_pos_keyed, get_drill_instructions_path
from app.models.language import Language
from app.models.lesson import (
    Lesson,
    Phrase,
    Section,
    SectionType,
    lesson_story,
)
from app.srs.ui_switch import switched_keys

if TYPE_CHECKING:
    from app.srs.database import SRSDatabase

TAKE_ROLE_LINE = "take_role"

# The line a drill of each kind opens on when it names none of its own. A
# transformation has none: what it changes differs from drill to drill.
_KIND_LINE = {"substitution": "new_word", "question_answer": "answer", "true_false": "true_false"}

# What a substitution drill says by default in a lesson that has not opted in
# (``section_builder.STORY_DRILL_INSTRUCTIONS``). An opted-in lesson says the
# new-word line instead: it says what to do, and Cebuano's own "change" reads
# as "again" on the learner's card.
_RETIRED = "Change the sentence."


@dataclass(frozen=True)
class InstructionLine:
    """One line of a language's table: what the narrator says, and its English."""

    text: str
    english: str
    also: tuple[str, ...] = ()  # older English wordings of the same line


def _table(language: Language) -> dict[str, dict]:
    """*language*'s lines by key, citations included. Raises for a language that has none."""
    path = get_drill_instructions_path(language.code)
    if path is None:
        raise ValueError(f"instructions_l2: {language.name} has no drill instructions of its own")
    return json.loads(path.read_text(encoding="utf-8"))["lines"]


def instruction_lines(language: Language) -> dict[str, InstructionLine]:
    """*language*'s drill lines by key. Raises for a language that has no table."""
    return {
        key: InstructionLine(line["text"], line["english"], tuple(line.get("also", ())))
        for key, line in _table(language).items()
        # A lesson writes its own take-a-role line per character; the table holds an example.
        if key != TAKE_ROLE_LINE
    }


def english_line(text: str, lines: dict[str, InstructionLine]) -> str | None:
    """Which line the narrator's English *text* is, or ``None`` for a one-off direction.

    A text that says the line and goes on ("Say it with the new word; the y
    joins ...") is that line: lessons made before ``instruction_note`` carry
    their hint that way.
    """
    for key, line in lines.items():
        if text in line.also or re.match(rf"{re.escape(line.english.rstrip('.?'))}s?\b", text):
            return key
    return None


def carries_hint(text: str, lines: dict[str, InstructionLine]) -> bool:
    """Whether *text* says one of *lines* and then goes on, which an opted-in lesson may not."""
    key = english_line(text, lines)
    return key is not None and text not in (lines[key].english, *lines[key].also)


def instruction_voice(language: Language) -> str:
    """The voice that says the instructions: the one that reads the key phrases.

    Never the narration voice, which asks the questions in the drills.
    """
    voice = language.key_phrase_voice
    if voice is None:
        raise ValueError(f"{language.name} has no key-phrase voice to say its instructions")
    return voice


def _drill_line(drill: dict, lines: dict[str, InstructionLine]) -> str | None:
    """The line *drill* opens on, or ``None`` for a one-off direction, which stays English."""
    own = drill.get("instruction")
    if not own or (own == _RETIRED and drill["kind"] == "substitution"):
        return _KIND_LINE[drill["kind"]]
    return english_line(own, lines)


class _Switch:
    """What one lesson says of each line: the lines the learner knows, and what it has said in their language."""

    def __init__(self, language: Language, srs_db: SRSDatabase) -> None:
        self._code = language.code
        self._voice = instruction_voice(language)
        self._known = switched_keys(
            srs_db, {"messages": _table(language)}, pos_keyed=get_disambig_pos_keyed(language.code)
        )
        self.said: dict[str, str] = {}  # the lines said in the learner's language, each with its English

    def opening(self, key: str, opener: Phrase, text: str, english: str) -> Phrase:
        """The phrase that stands where *opener* stood."""
        if key not in self._known:
            return replace(opener, text=english)
        self.said[text] = english
        return replace(opener, text=text, language_code=self._code, voice_id=self._voice)


def _switched_drills(
    section: Section, drills: list[dict], lines: dict[str, InstructionLine], switch: _Switch
) -> list[Phrase]:
    """*section*'s phrases, each of *drills*' instructions in the language it is said in.

    A drill opens on exactly one narrator phrase, so the k-th after the title is
    drill k's. A rule-built affix drill's own narration comes after them.
    """
    phrases = [section.phrases[0]]
    waiting = list(drills)
    for phrase in section.phrases[1:]:
        key = _drill_line(waiting.pop(0), lines) if phrase.role == "narrator" and waiting else None
        phrases.append(phrase if key is None else switch.opening(key, phrase, lines[key].text, lines[key].english))
    return phrases


def switch_instructions(lesson: Lesson, language: Language, *, srs_db: SRSDatabase | None) -> None:
    """Say *lesson*'s instructions in the language the learner is ready for. In place.

    The one call every writer of a curriculum day's lesson makes, after
    ``story_pattern.add_day_drill``. Nothing happens unless the lesson's story
    opts in, and one that does needs the learner's deck. What was said in the
    learner's language is recorded with its English in
    ``generation_metadata["instructions"]``, for the screens.
    """
    story = lesson_story(lesson)
    if not story.get("instructions_l2"):
        return
    if srs_db is None:
        raise ValueError("instructions_l2: the learner's deck decides which lines switch, and none was given")
    lines = instruction_lines(language)
    switch = _Switch(language, srs_db)
    for section in lesson.sections:
        if section.section_type is SectionType.AFFIX_DRILL:
            section.phrases = _switched_drills(section, story.get("drills") or [], lines, switch)
        elif section.section_type is SectionType.TAKE_ROLE:
            title, opener, *rest = section.phrases
            text = story["take_role"]["instructions_l2"][section.role]
            section.phrases = [title, switch.opening(TAKE_ROLE_LINE, opener, text, opener.text), *rest]
    lesson.generation_metadata["instructions"] = switch.said
