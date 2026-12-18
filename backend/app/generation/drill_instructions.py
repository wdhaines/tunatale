"""The narrator's drill instructions in the learner's language (tunatale-h0q3.16).

A lesson file opts in with ``instructions_l2``. Three drill lines (say it with
the new word, answer the question, true or false) and the take-a-role line are
then said in English in the first :data:`ENGLISH_LESSONS` lessons that say them,
in both languages in the next, and in the learner's language alone after that.
Everything else the narrator says stays English: a grammar hint
(``instruction_note``), a one-off direction, the section titles and the
speakers' names.

The count is of lessons, never of listens: a lesson is rendered weeks before it
is heard. It reads the latest lesson of each EARLIER day, so making a day again
gives it the stage it had.

The words live in the language's own table
(``app.languages.get_drill_instructions_path``), each with its sources. Design:
``design-h0q3.16-cebuano-instructions-2026-12.md``.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING

from app.languages import get_drill_instructions_path
from app.models.language import Language
from app.models.lesson import (
    INSTRUCTION_ENGLISH_ROLE,
    Lesson,
    Phrase,
    Section,
    SectionType,
    lesson_story,
)

if TYPE_CHECKING:
    from app.storage.store import ContentStore

# How many lessons say a line in English before one says it in both languages.
ENGLISH_LESSONS = 3

TAKE_ROLE_LINE = "take_role"

# The line a drill of each kind opens on when it names none of its own. A
# transformation has none: what it changes differs from drill to drill.
_KIND_LINE = {"substitution": "new_word", "question_answer": "answer", "true_false": "true_false"}

# What a substitution drill says by default in a lesson that has not opted in
# (``section_builder.STORY_DRILL_INSTRUCTIONS``). An opted-in lesson says the
# new-word line instead: it says what to do, and Cebuano's own "change" reads
# as "again" on the learner's card.
_RETIRED = "Change the sentence."

# An authored take-a-role instruction: "Take Perla's part. Say her lines."
_TAKE_ROLE_ENGLISH = re.compile(r"^Take .+ Say (his|her|their) lines?\.$")


@dataclass(frozen=True)
class InstructionLine:
    """One line of a language's table: what the narrator says, and its English."""

    text: str
    english: str
    also: tuple[str, ...] = ()  # older English wordings of the same line


def instruction_lines(language: Language) -> dict[str, InstructionLine]:
    """*language*'s drill lines by key. Raises for a language that has no table."""
    path = get_drill_instructions_path(language.code)
    if path is None:
        raise ValueError(f"instructions_l2: {language.name} has no drill instructions of its own")
    lines = json.loads(path.read_text(encoding="utf-8"))["lines"]
    return {
        key: InstructionLine(line["text"], line["english"], tuple(line.get("also", ())))
        for key, line in lines.items()
        # A lesson writes its own take-a-role line per character; the table holds an example.
        if key != TAKE_ROLE_LINE
    }


def english_line(text: str, lines: dict[str, InstructionLine]) -> str | None:
    """Which line the narrator's English *text* is, or ``None`` for a one-off direction.

    A text that says the line and goes on ("Say it with the new word; the y
    joins ...") is that line: lessons made before ``instruction_note`` carry
    their hint that way.
    """
    if _TAKE_ROLE_ENGLISH.match(text):
        return TAKE_ROLE_LINE
    for key, line in lines.items():
        if text in line.also or re.match(rf"{re.escape(line.english.rstrip('.?'))}s?\b", text):
            return key
    return None


def carries_hint(text: str, lines: dict[str, InstructionLine]) -> bool:
    """Whether *text* says one of *lines* and then goes on, which an opted-in lesson may not."""
    key = english_line(text, lines)
    return key in lines and text not in (lines[key].english, *lines[key].also)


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


def _lines_said(lesson: Lesson, lines: dict[str, InstructionLine]) -> tuple[set[str], set[str]]:
    """The lines *lesson*'s drill and take-a-role tracks say in English, and in its own language."""
    by_text = {line.text: key for key, line in lines.items()}
    english: set[str | None] = set()
    l2: set[str | None] = set()
    for section in lesson.sections:
        if section.section_type not in (SectionType.AFFIX_DRILL, SectionType.TAKE_ROLE):
            continue
        for phrase in section.phrases:
            if phrase.role != "narrator":
                continue
            if phrase.language_code != lesson.language_code:
                english.add(english_line(phrase.text, lines))
            elif section.section_type is SectionType.TAKE_ROLE:
                l2.add(TAKE_ROLE_LINE)
            else:
                l2.add(by_text.get(phrase.text))
    return english - {None}, l2 - {None}


class _Switch:
    """What one lesson says of each line: its stage, and the lines it has said so far."""

    def __init__(
        self, language: Language, lines: dict[str, InstructionLine], store: ContentStore, curriculum_id: str, day: int
    ) -> None:
        self._code = language.code
        self._voice = instruction_voice(language)
        self._english: dict[str, int] = {}
        self._l2: set[str] = set()
        self.said: dict[str, str] = {}  # the lines said in the learner's language, each with its English
        for entry in store.get_lesson_days(curriculum_id):
            if entry["day"] < day:
                earlier = store.get_latest_lesson_by_day(curriculum_id, entry["day"])[1]
                english, l2 = _lines_said(earlier, lines)
                self._l2 |= l2
                for key in english:
                    self._english[key] = self._english.get(key, 0) + 1

    def opening(self, key: str, opener: Phrase, text: str, english: str, *, again: bool) -> list[Phrase]:
        """The phrases that stand where *opener* stood. *again*: this recording has said the line already."""
        if key not in self._l2 and self._english.get(key, 0) < ENGLISH_LESSONS:
            return [replace(opener, text=english)]
        self.said[text] = english
        said = [replace(opener, text=text, language_code=self._code, voice_id=self._voice)]
        if key not in self._l2 and not again:
            said.append(replace(opener, text=english, role=INSTRUCTION_ENGLISH_ROLE))
        return said


def _switched_drills(
    section: Section, drills: list[dict], lines: dict[str, InstructionLine], switch: _Switch
) -> list[Phrase]:
    """*section*'s phrases with each of *drills*' instructions at its stage.

    A drill opens on exactly one narrator phrase, so the k-th after the title is
    drill k's. A rule-built affix drill's own narration comes after them.
    """
    phrases = [section.phrases[0]]
    waiting = list(drills)
    opened: set[str] = set()
    for phrase in section.phrases[1:]:
        key = _drill_line(waiting.pop(0), lines) if phrase.role == "narrator" and waiting else None
        if key is None:
            phrases.append(phrase)
            continue
        line = lines[key]
        phrases.extend(switch.opening(key, phrase, line.text, line.english, again=key in opened))
        opened.add(key)
    return phrases


def switch_instructions(
    lesson: Lesson, language: Language, curriculum_id: str, day: int, *, store: ContentStore
) -> None:
    """Say *lesson*'s instructions at the stage its curriculum *day* has reached. In place.

    The one call every writer of a curriculum day's lesson makes, after
    ``story_pattern.add_day_drill``. Nothing happens unless the lesson's story
    opts in. What was said in the learner's language is recorded with its
    English in ``generation_metadata["instructions"]``, for the screens.
    """
    story = lesson_story(lesson)
    if not story.get("instructions_l2"):
        return
    lines = instruction_lines(language)
    switch = _Switch(language, lines, store, curriculum_id, day)
    for section in lesson.sections:
        if section.section_type is SectionType.AFFIX_DRILL:
            section.phrases = _switched_drills(section, story.get("drills") or [], lines, switch)
        elif section.section_type is SectionType.TAKE_ROLE:
            # Each track is a recording of its own, so each says both languages in a "both" lesson.
            title, opener, *rest = section.phrases
            text = story["take_role"]["instructions_l2"][section.role]
            section.phrases = [title, *switch.opening(TAKE_ROLE_LINE, opener, text, opener.text, again=False), *rest]
    lesson.generation_metadata["instructions"] = switch.said
