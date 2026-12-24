"""Take a Role on a story lesson: the learner plays one character over a few neighbouring scenes (tunatale-frl5.4).

Wolff's lessons author their roles in the story file (``take_role``). A lesson the
model writes has none, so when its day is to end on a role
(``story_pattern.practice_for_day``) two things happen, neither a model call:

**Before the story is written**, :data:`ROLE_BLOCK` asks for a ``character`` on every
spoken line. A voice is not a character: only a name can be told "take this part".

**After it exists**, :func:`add_role` picks the scenes, leaves their narration out and
appends the same TAKE_ROLE sections Wolff's lessons have. Every line is a copy of the
dialogue's own phrase, so no clip of the learner's language is new.

What was chosen is kept in ``generation_metadata["practice"]``, never in the story, so
an export stays what was written.
"""

from __future__ import annotations

import logging
from collections import Counter

from app.generation.section_builder import (
    build_en_translated_section,
    build_natural_speed_section,
    build_take_role_sections,
)
from app.models.curriculum import TAKE_ROLE_PRACTICE
from app.models.language import Language
from app.models.lesson import Lesson, SectionType, lesson_story

_log = logging.getLogger(__name__)

# A line takes 4 to 10 s to act, so one scene (6 to 11 lines) is about a minute and too
# short; the design's numbers (design-exercise-library-2026-12-22.md § The rule).
MIN_LINES, MAX_LINES = 15, 40
MIN_CAST, MAX_CAST = 2, 4
LEARNER_LINES = 5  # a character with fewer is heard, and not offered

_NARRATION = frozenset({"narration", "narrator"})

ROLE_BLOCK = """\
**Characters in This Lesson**
The learner will act one of the characters, so every line a character speaks also says who speaks it:
{"speaker": "male-1", "character": "the character's name", "text": "...", "translation": "..."}
- Use 2 to 4 characters, each with a personal name, spelled the same way every time.
- Each character keeps ONE voice through the whole lesson, and no two characters share a voice.
- The same characters carry on from scene to scene, and each speaks at least 5 lines.
- A "narration" line has no "character".

"""


class _Refused(Exception):
    """Why a story gets no role; the message goes to the log."""


def _cast_scenes(scenes: list) -> list[dict]:
    """The labelled scenes with only the lines a character says, their names checked.

    Refused over the whole story and not only the scenes picked, so a slip in the
    names never decides quietly which scenes are played.
    """
    voices: dict[str, str] = {}
    cast: list[dict] = []
    for scene in scenes:
        if not scene.get("label"):
            continue  # the dialogue sections leave it out too
        lines = []
        for line in scene.get("lines", []):
            voice = (line.get("speaker") or "").lower()
            if voice in _NARRATION or not voice or not line.get("text"):
                continue
            character = line.get("character")
            if not isinstance(character, str) or not character.strip():
                raise _Refused(f"no character on the line {line['text']!r}")
            if not line.get("translation"):
                raise _Refused(f"no English for the line {line['text']!r}")
            name = character.strip()
            if voices.setdefault(name, voice) != voice:
                raise _Refused(f"{name} speaks as {voices[name]} and as {voice} on the line {line['text']!r}")
            lines.append({**line, "character": name})
        if lines:
            cast.append({**scene, "lines": lines})
    return cast


def pick_scenes(cast: list[dict]) -> list[dict]:
    """The neighbouring scenes of *cast* to play: the most lines that fit, the earliest on a tie."""
    best: list[dict] = []
    best_lines = 0
    for first in range(len(cast)):
        for last in range(first, len(cast)):
            run = cast[first : last + 1]
            said = Counter(line["character"] for scene in run for line in scene["lines"])
            fits = (
                MIN_LINES <= said.total() <= MAX_LINES
                and MIN_CAST <= len(said) <= MAX_CAST
                and max(said.values()) >= LEARNER_LINES
            )
            if fits and said.total() > best_lines:
                best, best_lines = run, said.total()
    if not best:
        raise _Refused(
            f"no neighbouring scenes with {MIN_LINES} to {MAX_LINES} lines, {MIN_CAST} to {MAX_CAST} characters "
            f"and one who says {LEARNER_LINES}"
        )
    return best


def role_refusal(lesson: Lesson) -> str | None:
    """Why *lesson*'s story cannot be acted, or ``None`` when it can."""
    try:
        pick_scenes(_cast_scenes(lesson_story(lesson).get("scenes") or []))
    except _Refused as why:
        return str(why)
    return None


def add_role(lesson: Lesson, language: Language) -> None:
    """Append to *lesson* the tracks where the learner plays a character of its story. In place.

    Left alone: a lesson that is not a story, one whose story brings its own practice
    (``take_role`` or ``drills``) or says ``closing_drill: false``, and one that has a
    role already. A story whose names cannot be trusted, or that is too short, keeps
    its lesson and gets no role: ``PRACTICE_ROLE_REFUSED`` says why.
    """
    story = lesson_story(lesson)
    if lesson.kind != "thematic" or any(s.section_type is SectionType.TAKE_ROLE for s in lesson.sections):
        return
    if story.get("take_role") or story.get("drills") or story.get("closing_drill") is False:
        return
    try:
        scenes = pick_scenes(_cast_scenes(story.get("scenes") or []))
    except _Refused as why:
        _log.warning("PRACTICE_ROLE_REFUSED lesson=%r why=%s", lesson.title, why)
        return
    names = list(dict.fromkeys(line["character"] for scene in scenes for line in scene["lines"]))
    voices = language.tts_voice_map
    sections = build_take_role_sections(
        scenes,
        build_natural_speed_section(scenes, voices, voices["narrator"], language.code),
        build_en_translated_section(
            scenes, voices, voices["narrator"], language.code, en_voice_map=language.tts_en_voice_map
        ),
        # No "his" or "her" lines: the app does not know.
        {name: f"Take {name}'s part." for name in names},
        language.code,
        {name: name for name in names},
        min_lines=LEARNER_LINES,
    )
    lesson.sections.extend(sections)
    lesson.generation_metadata["practice"] = {
        "type": TAKE_ROLE_PRACTICE,
        "characters": list(dict.fromkeys(section.role for section in sections)),
        "scenes": [scene["label"] for scene in scenes],
    }
