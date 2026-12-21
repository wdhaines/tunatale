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

Which pattern a day gets is :func:`pattern_for_day`: its own if it names one,
the one its lesson already drills if it has one, otherwise the pattern the
learner is on (``app.generation.pattern_gate``, tunatale-ve4p.26). The prompt
that asks for a pattern and the publish that builds the drill read the same
listens and cards minutes apart, so they agree unless the learner passes the
pattern in between; then the drill is built on whatever roots of the new
pattern the story happened to use, or not at all. Once the lesson is stored
it records its pattern, and every rebuild keeps it.
"""

from __future__ import annotations

import random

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
from app.generation.pattern_gate import next_pattern
from app.generation.section_builder import build_affix_drill_section
from app.languages import get_a1_morphology
from app.models.curriculum import Curriculum, CurriculumDay
from app.models.language import Language
from app.models.lesson import Lesson, SectionType
from app.srs.a1_morphology import AffixPattern
from app.srs.lemmatizer import Lemmatizer
from app.storage.store import ContentStore

ASKED = 4  # roots the story is asked to use in both forms; the target is three
DRILLED = 3  # roots the closing drill models: it ends a lesson, it is not one
NEW = 2  # roots it asks for without modelling them
CLOSING_LINES = 2


def named_pattern(language_code: str, day: CurriculumDay) -> AffixPattern | None:
    """The pattern a thematic *day* names for itself, when the language has it."""
    bundle = get_a1_morphology(language_code)
    if bundle is None or day.kind != "thematic":
        return None
    return next((p for p in bundle.patterns if p.key == day.pattern), None)


def pattern_for_day(
    curriculum: Curriculum, day: CurriculumDay, *, srs_db=None, store: ContentStore | None = None, owner: bool
) -> AffixPattern | None:
    """The affix pattern *day*'s story is planned around, or ``None``.

    ``None`` for a language that registers no patterns and for a grammar day,
    which is a drill on a pattern of its own and is planned elsewhere. A day
    that names a pattern the language has keeps it. So does a day whose lesson
    in *store* already drills one: a lesson made again, or rebuilt from its
    story, drills what it drilled, though the learner has moved on since.

    Any other thematic day takes the pattern the learner is on
    (``pattern_gate.next_pattern``). With no *srs_db* there are no listens or
    cards to read, so nothing has passed and that is the language's first.
    """
    bundle = get_a1_morphology(curriculum.language_code)
    if bundle is None or not bundle.patterns or day.kind != "thematic":
        return None
    named = named_pattern(curriculum.language_code, day)
    if named is not None:
        return named
    held = store.get_latest_lesson_by_day(curriculum.id, day.day) if store is not None else None
    recorded = (held[1].generation_metadata or {}).get("affix_drill") if held is not None else None
    drilled = find_pattern(curriculum.language_code, recorded["pattern"]) if recorded else None
    if drilled is not None:
        return drilled
    if srs_db is None or store is None:
        return bundle.patterns[0]
    return next_pattern(curriculum.language_code, srs_db=srs_db, store=store, owner=owner)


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
) -> None:
    """Append to *lesson* a drill of *pattern* on the roots its story used. In place.

    A root the story said in both forms leads; the rest follow in the order
    the story first says them, up to :data:`DRILLED`. Fewer than ``MIN_ROOTS``
    is a word and not a pattern, and the lesson is left as it was. So is a
    lesson that already recorded this drill, and a grammar lesson, which is one.
    A story that authored its own drills already has the lesson's one
    AFFIX_DRILL section: this drill's phrases join it, after the authored ones.
    A story with ``closing_drill: false`` gets none: a course lesson whose book
    drills its verbs itself (Wolff; tunatale-h0q3.122).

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
    """
    cells = pattern.halves[half] if half is not None else ()
    if lesson.kind != "thematic" or "affix_drill" in lesson.generation_metadata:
        return
    if (lesson.generation_metadata.get("story") or {}).get("closing_drill") is False:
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
    # A story may bring its own drills, which already hold the lesson's one
    # AFFIX_DRILL section (tunatale-h0q3.3). The affix drill joins them there,
    # authored steps first, rather than opening a second drill section the
    # player would play as two. ``affix_drill`` in the metadata is the
    # idempotency guard, so this runs once either way.
    authored = next((s for s in lesson.sections if s.section_type is SectionType.AFFIX_DRILL), None)
    if authored is None:
        lesson.sections.append(section)
    else:
        authored.phrases.extend(section.phrases)
    lesson.generation_metadata["affix_drill"] = {
        "pattern": pattern.key,
        "roots": roots,
        "new_roots": new_roots,
        "note": bool(note),
    }
    if half is not None:
        lesson.generation_metadata["affix_drill"]["half"] = half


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


def _half_for_day(store: ContentStore | None, curriculum: Curriculum, pattern: AffixPattern, day: int) -> int:
    """Which of *pattern*'s halves *day* drills: the next in turn after the earlier days'.

    A day whose lesson already drills a half keeps it, as a day keeps its
    pattern (``pattern_for_day``). With no store, the first.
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
) -> None:
    """Append to *lesson* the closing drill of the pattern its curriculum *day* is planned around. In place.

    The one call every writer of a curriculum day's lesson makes: the publish
    seam, and the script that rebuilds a stored lesson from its story. Nothing
    happens with no curriculum, for a day it does not hold, or for a day with
    no pattern.

    *store* holds the curriculum's lessons, which say whether the learner has
    been told what the pattern's forms are for. Until one says so the narrator
    tells them; with no store nothing says so.
    """
    planned = next((d for d in curriculum.days if d.day == day), None) if curriculum is not None else None
    pattern = (
        pattern_for_day(curriculum, planned, srs_db=srs_db, store=store, owner=owner) if planned is not None else None
    )
    if pattern is not None:
        half = _half_for_day(store, curriculum, pattern, day) if pattern.halves else None
        told = store is not None and _noted(store, curriculum.id, pattern, day, half)
        add_closing_drill(
            lesson, language, pattern, srs_db=srs_db, lemmatizer=lemmatizer, introduce=not told, half=half
        )
