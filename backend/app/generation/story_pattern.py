"""A story lesson's planned affix pattern, and the closing drill built from it (tunatale-ve4p.7).

The owner, 2026-10-07: "Lessons should have an affix pattern." A thematic
lesson keeps its story and gains two things, neither of which calls a model:

**Before the story is written**, the prompt names a few roots and asks for each
in BOTH forms of the day's pattern (:func:`pattern_block`). Unasked, a story
uses a pattern on one or two roots in one form each, which is a handful of
words and not a pattern; the target is three roots in both cells
(``scripts/report_affix_exposure.py``). The roots come from the language's own
worded table, so every form asked for is one the language vouches for.

**After the story exists**, an affix drill on the roots the story actually
used is appended as the lesson's last section (:func:`add_closing_drill`). It
also asks for up to :data:`NEW` roots the story did NOT use, which it names and
does not model: the owner chose closing drills over standalone grammar lessons
(2026-10-13), and a root nobody modelled is the part of the grammar lesson
that tests the affix and not a remembered word. The drill records itself the
way a grammar lesson does, in ``generation_metadata["affix_drill"]``, so Mark
as Listened adds contrast cards for a story lesson with no code of its own.

The first lesson of a pattern asks in English. Later ones are cued by Cebuano
time words where the language has checked frames for the pattern (the owner,
2026-12-22, tunatale-frl5.3): :func:`_time_word_drill`, a substitution drill in
the story file's own shape, kept in ``generation_metadata["practice"]``.

A lesson ends on one practice, this drill or the learner's turn at a character
(``app.generation.story_role``) or nothing, and :func:`practice_for_day` says
which: the rule is ``app.exercises.choose``, the pattern the learner is on is
``app.generation.pattern_gate``. The prompt asks the story for it, and what was
asked is remembered until the publish builds it, on the lesson a model wrote or
in the curriculum for one pasted back by hand. So a pattern the learner passes
in between is still the one drilled. Once the lesson is stored it records its
practice, and every rebuild keeps it.
"""

from __future__ import annotations

import logging
import random
from collections.abc import Sequence
from dataclasses import asdict, replace

from app.exercises.choose import NOTHING, ROLE, TIME_WORDS, VERB, Choice, Snapshot, choose_practice, settled
from app.exercises.types import SUBSTITUTION
from app.generation.affix_drill import MIN_ROOTS, DrillRoot, build_affix_drill, drill_root
from app.generation.drill_lines import admitted_lines
from app.generation.grammar_lesson import (
    _SECOND_SENTENCE,
    _WORD,
    _fold,
    _understood,
    find_pattern,
    lesson_lines,
    pattern_title,
    understood_roots,
)
from app.generation.pattern_gate import next_progress, patterns_drilled
from app.generation.section_builder import build_affix_drill_section, build_story_drill_section
from app.generation.story_role import add_role, role_refusal
from app.languages import get_a1_morphology
from app.models.curriculum import Curriculum, CurriculumDay
from app.models.language import Language
from app.models.lesson import Lesson, Section, SectionType, lesson_story, story_scenes
from app.srs.a1_morphology import AffixPattern
from app.srs.anki_mirror.rollover import anki_today
from app.srs.lemmatizer import Lemmatizer
from app.srs.pattern_forms import FormReader
from app.storage.store import ContentStore

_log = logging.getLogger(__name__)

ASKED = 4  # roots the story is asked to use in both forms; the target is three
DRILLED = 3  # roots the closing drill models: it ends a lesson, it is not one
NEW = 2  # roots it asks for without modelling them
CLOSING_LINES = 2

#: Metadata key: what the prompt asked a generated story for, on its way to :func:`add_day_drill`, never stored.
PRACTICE_ASKED = "practice_asked"

TIME_WORD_SHOWN = 2  # its first steps, said for the learner: both forms, then another root
TIME_WORD_INSTRUCTION = "Say it with the new word."


def named_pattern(language_code: str, day: CurriculumDay) -> AffixPattern | None:
    """The pattern a thematic *day* names for itself, when the language has it."""
    bundle = get_a1_morphology(language_code)
    if bundle is None or day.kind != "thematic":
        return None
    return next((p for p in bundle.patterns if p.key == day.pattern), None)


def _recorded_practice(language_code: str, lesson: Lesson | None) -> str:
    """The practice *lesson* was built with, as ``choose.Snapshot`` names one; "" for none."""
    metadata = (lesson.generation_metadata or {}) if lesson is not None else {}
    if (metadata.get("practice") or {}).get("type") == ROLE:
        return ROLE
    drilled = metadata.get("affix_drill")
    pattern = find_pattern(language_code, drilled["pattern"]) if drilled else None
    return pattern.key if pattern is not None else ""


def _practices_before(
    curriculum: Curriculum, day: CurriculumDay, store: ContentStore | None, patterns: Sequence[AffixPattern]
) -> tuple[frozenset[str], bool]:
    """The patterns drilled, and whether a role was played, in the lesson the course lists before *day*'s.

    A day with no lesson yet counts as what its exported prompt asked for: prompts for
    several days are copied before the first story comes back. One never asked is passed over.
    """
    if store is None:
        return frozenset(), False
    keys = [each.day for each in curriculum.ordered_days()]
    for key in reversed(keys[: keys.index(day.day)]):
        if (held := store.get_latest_lesson_by_day(curriculum.id, key)) is not None:
            drilled = patterns_drilled(held[1], patterns, lambda: FormReader(curriculum.language_code))
            return frozenset(drilled), any(s.section_type is SectionType.TAKE_ROLE for s in held[1].sections)
        if (asked := curriculum.practice_request(key)) is not None:
            return frozenset({asked} - {"", ROLE}), asked == ROLE
    return frozenset(), False


def practice_for_day(
    language_code: str,
    curriculum: Curriculum | None,
    day: CurriculumDay,
    *,
    srs_db=None,
    store: ContentStore | None = None,
    owner: bool,
    lesson: Lesson | None = None,
    asked: str | None = None,
) -> Choice:
    """The one practice *day*'s lesson ends on: ``exercises.choose``'s rule on what is stored now.

    The day may name it. So may the lesson it holds in *store*: made again, a day keeps
    the practice it had, though the learner has moved on since. *lesson* is the one being
    published and *asked* what its prompt asked for; neither is known while the prompt is
    written. A lesson no prompt asked for that replaces one with no practice gets none
    either: a corrected Wolff dialogue must not come back with a role.

    The deck is read only when none of those settles it. With no *srs_db* there are no
    listens or cards to read, so nothing has passed and the learner is on the language's
    first pattern. A language that registers none has a role or nothing.
    """
    story = lesson_story(lesson) if lesson is not None else {}
    pattern = named_pattern(language_code, day)
    held = store.get_latest_lesson_by_day(curriculum.id, day.day) if curriculum is not None and store else None
    snapshot = Snapshot(
        is_story=day.kind == "thematic",
        refuses=story.get("closing_drill") is False,
        own=bool(story.get("drills") or story.get("take_role")),
        named=pattern.key if pattern is not None else day.practice,
        recorded=_recorded_practice(language_code, held[1] if held is not None else None),
        replaces=lesson is not None and held is not None,
        # A pattern the language no longer has was asked for by nobody we can still answer.
        asked=asked if asked in ("", ROLE) or find_pattern(language_code, asked or "") is not None else None,
    )
    if settled(snapshot) is not None:
        return choose_practice(snapshot)
    if curriculum is None:
        return Choice(NOTHING, "", "no course to choose in")
    bundle = get_a1_morphology(language_code)
    patterns = bundle.patterns if bundle is not None else ()
    before_patterns, before_role = _practices_before(curriculum, day, store, patterns)
    snapshot = replace(
        snapshot,
        before_patterns=before_patterns,
        before_role=before_role,
        suits_role=lesson is None or role_refusal(lesson) is None,
    )
    if patterns and (srs_db is None or store is None):
        snapshot = replace(snapshot, pattern=patterns[0].key)
    elif patterns:
        current = next_progress(language_code, srs_db=srs_db, store=store, owner=owner)
        snapshot = replace(
            snapshot,
            pattern=current.pattern.key,
            passed=current.met,
            rested_days=(anki_today() - current.last_heard).days if current.last_heard is not None else 0,
        )
    return choose_practice(snapshot)


def _worded(language_code: str, pattern: AffixPattern) -> list[DrillRoot]:
    """Every root the language can drill in *pattern*, in its table's order."""
    bundle = get_a1_morphology(language_code)
    ready = (drill_root(language_code, root, pattern) for root in bundle.pattern_roots(pattern))
    return [root for root in ready if isinstance(root, DrillRoot)]


def pattern_block(language_code: str, pattern: AffixPattern, *, srs_db=None) -> str:
    """The story-prompt block that asks for *pattern* on up to :data:`ASKED` roots.

    Roots the learner understands come first: only those can get a contrast
    card. The rest follow in the table's order. Ends with a blank line, so a
    template that has no block to place renders exactly as it did before.
    """
    understood = set(understood_roots(language_code, pattern, srs_db)) if srs_db is not None else set()
    asked = sorted(_worded(language_code, pattern), key=lambda root: root.root not in understood)[:ASKED]
    rows = [f"- {root.root}: " + ", ".join(f"{form} ({english})" for form, english in root.shown) for root in asked]
    title = pattern_title(pattern).removeprefix("Affix drill: ")
    return (
        f"**Verb Pattern for This Lesson: {title}**\n"
        "Use each of these verbs in BOTH forms somewhere in the dialogue, each in a line where it is natural:\n"
        + "\n".join(rows)
        + "\n\n"
    )


def add_closing_drill(
    lesson: Lesson,
    language: Language,
    pattern: AffixPattern,
    *,
    srs_db,
    lemmatizer: Lemmatizer | None,
    introduce: bool = False,
    half: int | None = None,
    time_words: bool = False,
) -> None:
    """Append to *lesson* a drill of *pattern* on the roots its story used. In place.

    A root the story said in both forms leads; the rest follow in the order
    the story first says them, up to :data:`DRILLED`. Fewer than ``MIN_ROOTS``
    is a word and not a pattern, and the lesson is left as it was. So is a
    lesson that already recorded this drill, and a grammar lesson, which is one.
    A story that authored its own drills already has the lesson's one
    AFFIX_DRILL section: this drill's phrases join it, after the authored ones.
    A story with ``closing_drill: false`` never reaches here (:func:`practice_for_day`):
    a course lesson whose book drills its verbs itself (Wolff; tunatale-h0q3.122).

    Up to :data:`NEW` more roots are asked for and not modelled. Each is one
    the learner understands, whose forms mean what the root means
    (``DrillRoot.transparent``), and which this story never said. Which of
    them is drawn from the lesson's title, so a lesson rebuilt from its story
    asks for the same ones and the next lesson for others. None with no
    *srs_db*: there is no deck to say what is understood.

    The drill ends on whole lines of the story only where the learner has every
    word (``drill_lines.admitted_lines``). What this lesson teaches counts as
    had: the drilled forms, and the words of its key phrases. With no *srs_db*
    no line is admitted. *lemmatizer* of ``None`` is the language's own.

    Before those come the language's own lines for the pattern
    (``A1Morphology.pattern_lines``), one from each modelled root in turn: what
    did not happen, and what usually does, which are where an English tense
    picks the wrong form (tunatale-ve4p.25). They are the drill's to teach, so
    no deck is asked about their words. *introduce* has the narrator say what
    the pattern's forms are for; whether it did is recorded with the drill.

    A pattern taught as whole sentences (Cebuano gi- / -on) needs no story of
    its own: a story seldom says it unasked, so after the roots it did say, in
    the order it first said them, the roots the learner understands and that
    are not transparent join the drill. Its lines are the story's own, and only
    one that says a cell of the pattern itself.

    *half* drills one of the pattern's ``halves`` only, its cells and its note,
    and is recorded with the drill. ``None`` drills the whole pattern.

    *time_words* asks in the language itself instead (:func:`_time_word_drill`)
    where it has checked frames for *pattern*; elsewhere it changes nothing.
    ``affix_drill`` records the roots the English drill would have had, because
    the pattern's card is chosen from them; the drill's own are in ``practice``.
    """
    cells = pattern.halves[half] if half is not None else ()
    if lesson.kind != "thematic" or "affix_drill" in lesson.generation_metadata:
        return
    story = list(dict.fromkeys(lesson_lines(lesson)))
    first_said: dict[str, int] = {}
    for word in (_fold(word) for text, _ in story for word in _WORD.findall(text)):
        first_said.setdefault(word, len(first_said))

    used: list[tuple[bool, int, DrillRoot]] = []
    for root in _worded(language.code, pattern):
        said = [first_said[_fold(form)] for form in root.forms if _fold(form) in first_said]
        if said:
            used.append((len(said) < len(root.forms), min(said), root))
    said = {root.root for *_, root in used}
    told_roots = [root.root for *_, root in sorted(used, key=lambda entry: entry[1])]
    understood = _understood(language.code, pattern, srs_db) if srs_db is not None else {}
    if pattern.sentences:
        # A story seldom says gi- or -on unasked, and the sentences need no
        # story: a focus day whose story missed the pattern drills it anyway,
        # so the roots it did not say join the ones it did, understood and not
        # transparent, in the table's order.
        told = [root for *_, root in sorted(used, key=lambda entry: entry[1])]
        joined = [root for name, root in understood.items() if not root.transparent and name not in said]
        drilled = list(dict.fromkeys([*told, *joined]))[:DRILLED]
    else:
        drilled = [root for *_, root in sorted(used, key=lambda entry: entry[:2])[:DRILLED]]
    if len(drilled) < MIN_ROOTS:
        return
    unsaid = [name for name, root in understood.items() if root.transparent and name not in said]
    new_roots = random.Random(f"{lesson.title}:{pattern.key}").sample(unsaid, min(NEW, len(unsaid)))

    if time_words and (practice := _time_word_drill(lesson, language, pattern, told_roots)) is not None:
        lesson.generation_metadata["practice"] = practice
        lesson.generation_metadata["affix_drill"] = {
            "pattern": pattern.key,
            "roots": [root.root for root in drilled],
            "new_roots": new_roots,
            "note": True,
        }
        voices = language.tts_voice_map
        section = build_story_drill_section(practice["drills"], [], voices, voices["narrator"], language.code)
        _append_drill(lesson, section, titled=False)
        return

    if cells:
        drilled = [root.only(cells) for root in drilled]
    forms = {_fold(form) for root in drilled for form in root.forms}
    # What a line has to say to end the drill: a sentence pattern's first two
    # cells are only the contrast it stands against.
    shown = {_fold(form) for root in drilled for form in root.forms[root.contrast :]}
    taught = forms | {_fold(word) for key_phrase in lesson.key_phrases for word in _WORD.findall(key_phrase.phrase)}
    admitted = admitted_lines(lesson, srs_db=srs_db, lemmatizer=lemmatizer, taught=taught)
    whole = [
        line
        for line in story
        if line[1]
        and not _SECOND_SENTENCE.search(line[0].strip())
        and any(_fold(word) in shown for word in _WORD.findall(line[0]))
        and line[0] in admitted
    ]
    roots = [root.root for root in drilled]
    lines_of = get_a1_morphology(language.code).pattern_lines
    written = [lines for root in roots if (lines := lines_of(root, pattern))] if lines_of is not None else []
    framed = [written[i % len(written)][i] for i in range(len(written[0]))] if written else []
    notes = pattern.half_notes[half] if half is not None else pattern.notes
    note = notes if introduce else ()
    drill = build_affix_drill(
        language.code,
        pattern,
        roots=roots,
        new_roots=new_roots,
        lines=[*framed, *sorted(whole, key=lambda line: len(line[0].split()))[:CLOSING_LINES]],
        note=note,
        cells=cells,
    )
    voices = language.tts_voice_map
    section = build_affix_drill_section(
        drill, narrator_voice=voices["narrator"], l2_voice=voices.get("key-phrases") or voices["female-1"]
    )
    _append_drill(lesson, section)
    lesson.generation_metadata["affix_drill"] = {
        "pattern": pattern.key,
        "roots": roots,
        "new_roots": new_roots,
        "note": bool(note),
    }
    if half is not None:
        lesson.generation_metadata["affix_drill"]["half"] = half


def _append_drill(lesson: Lesson, section: Section, *, titled: bool = True) -> None:
    """Add a built drill's *section* to *lesson*, joining its own drills' section when it has one.

    A story may bring its own drills, which already hold the lesson's one
    AFFIX_DRILL section (tunatale-h0q3.3). The built drill joins them there,
    authored steps first, rather than opening a second drill section the player
    would play as two. ``affix_drill`` in the metadata is the idempotency guard,
    so this runs once either way. *titled* ``False`` leaves the joining section's
    title out: the screens read each narrator line after the first as one more
    drill's instruction.
    """
    authored = next((s for s in lesson.sections if s.section_type is SectionType.AFFIX_DRILL), None)
    if authored is None:
        lesson.sections.append(section)
    else:
        authored.phrases.extend(section.phrases if titled else section.phrases[1:])


def _drill_speaker(lesson: Lesson, language: Language) -> str:
    """Who says a time-word drill: the dialogue's first character who is not the instructions' voice.

    ``female-1`` for a story with no dialogue to borrow from, as an authored drill has.
    """
    speaking = [
        speaker
        for scene in story_scenes(lesson_story(lesson))
        for line in scene.get("lines", [])
        if (speaker := line.get("speaker", "").lower()) not in ("", "narration", "narrator")
    ]
    voices = language.tts_voice_map
    own = [speaker for speaker in speaking if voices.get(speaker) != language.key_phrase_voice]
    return next(iter([*own, *speaking]), "female-1")


def _time_word_drill(lesson: Lesson, language: Language, pattern: AffixPattern, story_roots: list[str]) -> dict | None:
    """The drill that asks for *pattern*'s forms with the language's own time words, or ``None`` (tunatale-frl5.3).

    ``None`` for a pattern the language has no checked frames for. *story_roots*
    are the roots the story said, in its order: the drill opens on the first of
    them a frame can say. Written the way a story file writes a substitution
    drill, so everything that voices and draws one takes it as it is.
    """
    build = get_a1_morphology(language.code).time_word_chain
    chain = build(pattern, story_roots, lesson.title) if build is not None else None
    if chain is None:
        return None
    return {
        "type": TIME_WORDS,
        "pattern": pattern.key,
        "roots": [root for root in chain.roots if root in story_roots],
        "new_roots": [root for root in chain.roots if root not in story_roots],
        "drills": [
            {
                "kind": SUBSTITUTION.key,
                "speaker": _drill_speaker(lesson, language),
                "instruction": TIME_WORD_INSTRUCTION,
                "instruction_note": " ".join(pattern.notes),
                "model": chain.model,
                "shown": TIME_WORD_SHOWN,
                "shown_english": chain.english,
                "steps": [asdict(step) for step in chain.steps],
            }
        ],
    }


def _earlier_drills(store: ContentStore, curriculum_id: str, pattern: AffixPattern, day: int) -> list[dict]:
    """What each lesson of an earlier day recorded of its *pattern* drill, in day order.

    Earlier DAYS only: the lesson *day* holds now is the one being replaced.
    """
    drills = []
    for entry in store.get_lesson_days(curriculum_id):
        if entry["day"] < day:
            earlier = store.get_latest_lesson_by_day(curriculum_id, entry["day"])[1]
            recorded = (earlier.generation_metadata or {}).get("affix_drill") or {}
            if recorded.get("pattern") == pattern.key:
                drills.append(recorded)
    return drills


def _noted(store: ContentStore, curriculum_id: str, pattern: AffixPattern, day: int, half: int | None) -> bool:
    """Whether a lesson of an earlier day already told the learner what *pattern*'s forms are for.

    For a split pattern, what *half*'s forms are for: each half has its own
    note. A drill made before the note existed recorded none, so the pattern
    is still owed it.
    """
    return any(r.get("note") and r.get("half") == half for r in _earlier_drills(store, curriculum_id, pattern, day))


def _asks_in_time_words(
    store: ContentStore | None, curriculum: Curriculum, pattern: AffixPattern, day: int, *, told: bool
) -> bool:
    """Whether *day*'s drill of *pattern* is cued in the language itself: once an earlier day *told* what it is for.

    A day whose lesson already drills the pattern keeps the kind of drill it
    has, as it keeps its pattern: made again, it asks as the learner heard it ask.
    """
    held = store.get_latest_lesson_by_day(curriculum.id, day) if store is not None else None
    metadata = (held[1].generation_metadata or {}) if held is not None else {}
    if (metadata.get("affix_drill") or {}).get("pattern") == pattern.key:
        return (metadata.get("practice") or {}).get("type") == TIME_WORDS
    return told


def _half_for_day(store: ContentStore | None, curriculum: Curriculum, pattern: AffixPattern, day: int) -> int:
    """Which of *pattern*'s halves *day* drills: the next in turn after the earlier days'.

    A day whose lesson already drills a half keeps it, as a day keeps its
    pattern (:func:`practice_for_day`). With no store, the first.
    """
    if store is None:
        return 0
    held = store.get_latest_lesson_by_day(curriculum.id, day)
    recorded = (held[1].generation_metadata or {}).get("affix_drill") or {} if held is not None else {}
    if recorded.get("pattern") == pattern.key and recorded.get("half") is not None:
        return recorded["half"]
    return len(_earlier_drills(store, curriculum.id, pattern, day)) % len(pattern.halves)


def add_day_drill(
    lesson: Lesson,
    language: Language,
    curriculum: Curriculum | None,
    day: int,
    *,
    srs_db,
    lemmatizer: Lemmatizer | None,
    store: ContentStore | None = None,
    owner: bool,
    rebuilt: bool = False,
) -> None:
    """Append to *lesson* the practice its curriculum *day* ends on: a role, or its pattern's closing drill. In place.

    The one call every writer of a curriculum day's lesson makes: the publish
    seam, and the script that rebuilds a stored lesson from its story (*rebuilt*:
    it gets the practice it had, or none). Nothing happens with no curriculum or
    for a day it does not hold. Which practice is :func:`practice_for_day`'s; a
    story that cannot carry it gets no other. ``PRACTICE_CHOSEN`` logs what each
    lesson got, "nothing" included.

    *store* holds the curriculum's lessons, which say whether the learner has
    been told what the pattern's forms are for. Until one says so the narrator
    tells them; with no store nothing says so.
    """
    asked = lesson.generation_metadata.pop(PRACTICE_ASKED, None)
    planned = next((d for d in curriculum.days if d.day == day), None) if curriculum is not None else None
    if planned is None:
        return
    if rebuilt:
        asked = None
    elif asked is None:
        asked = curriculum.practice_request(day)
    choice = practice_for_day(
        curriculum.language_code,
        curriculum,
        planned,
        srs_db=srs_db,
        store=store,
        owner=owner,
        lesson=lesson,
        asked=asked,
    )
    if choice.type == ROLE:
        add_role(lesson, language)
    elif choice.type == VERB:
        pattern = find_pattern(language.code, choice.focus)
        half = _half_for_day(store, curriculum, pattern, day) if pattern.halves else None
        told = store is not None and _noted(store, curriculum.id, pattern, day, half)
        add_closing_drill(
            lesson,
            language,
            pattern,
            srs_db=srs_db,
            lemmatizer=lemmatizer,
            introduce=not told,
            half=half,
            time_words=_asks_in_time_words(store, curriculum, pattern, day, told=told),
        )
    _log_chosen(lesson, day, choice)


def _log_chosen(lesson: Lesson, day: int, choice: Choice) -> None:
    """One line on what *lesson* got, which is not always what was chosen: a story may not carry it."""
    practice = lesson.generation_metadata.get("practice") or {}
    drill = lesson.generation_metadata.get("affix_drill")
    why = choice.why
    if choice.type == ROLE and practice:
        got, focus = ROLE, ",".join(practice["characters"])
    elif choice.type == VERB and drill:
        got, focus = practice.get("type", "affix_drill"), drill["pattern"]
    else:
        got, focus = NOTHING, "-"
        if choice.type != NOTHING:
            why = f"{why}, but the story cannot carry {choice.practice}"
    _log.info("PRACTICE_CHOSEN lesson=%r day=%d type=%s focus=%s why=%s", lesson.title, day, got, focus, why)
