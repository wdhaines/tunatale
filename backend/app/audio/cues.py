"""Pure cue-manifest builder — derives refs from Lesson structure + frame timing."""

from __future__ import annotations

from dataclasses import dataclass, field

from app.generation.section_builder import key_phrase_groups
from app.models.lesson import (
    DRILL_PROMPT_ROLE,
    DRILL_START_SENTENCE_ROLE,
    INSTRUCTION_FOLLOWER_ROLES,
    TAKE_ROLE_CONTEXT,
    TAKE_ROLE_NAME,
    TAKE_ROLE_YOUR_TURN,
    Lesson,
    Phrase,
    SectionType,
    unmarked,
)


@dataclass
class Cue:
    """One phrase of a render as the screens get it. ``text`` is the phrase's own,
    a marked word without its braces (``lesson.unmarked``): what is on a screen."""

    index: int
    start_ms: int
    end_ms: int
    section_index: int | None
    section_type: str | None
    phrase_index: int
    role: str
    language_code: str
    text: str
    ref: dict | None = field(default=None)


@dataclass
class CueTiming:
    section_index: int | None
    phrase_index: int
    start_frame: int
    end_frame: int


_L2_FIRST_TRANSLATED = (SectionType.TRANSLATED, SectionType.SLOW_TRANSLATED)
_EN_FIRST_TRANSLATED = (SectionType.EN_TRANSLATED, SectionType.SLOW_EN_TRANSLATED)


def _next_is_l2(section, timing: list[CueTiming], idx: int, l2_code: str) -> bool:
    """Whether the phrase after ``timing[idx]`` is an L2 line (translation-first lookahead)."""
    if idx + 1 >= len(timing):
        return False
    next_phrase = section.phrases[timing[idx + 1].phrase_index]
    return next_phrase.language_code == l2_code


def _is_form(phrase: Phrase, l2_code: str) -> bool:
    """Whether a drill phrase is a form: the target language, unless the narrator says it (tunatale-h0q3.16)."""
    return phrase.language_code == l2_code and phrase.role != "narrator"


def _opens_on_a_form(section, timing: list[CueTiming], idx: int, l2_code: str) -> bool:
    """Whether the narrator's line at ``timing[idx]`` leads into a form that is not a prompt.

    What follows an instruction (its hint, a drill's opening) is part of its block,
    so the phrase asked about is the first one after them.
    """
    after = (section.phrases[te.phrase_index] for te in timing[idx + 1 :])
    following = next((p for p in after if p.role not in INSTRUCTION_FOLLOWER_ROLES), None)
    return following is not None and _is_form(following, l2_code) and following.role != DRILL_PROMPT_ROLE


def _build_dialogue_refs(lesson: Lesson, timing: list[CueTiming], section_idx: int) -> list[Cue]:
    """Build cues for a dialogue section.

    Covers natural_speed / slow_speed (L2 lines only) and the bilingual
    sections in both orderings: translated / slow_translated pair the narrator
    translation with the *preceding* L2 line; en_translated / slow_en_translated
    pair it with the *following* L2 line (translation-first). Either way the
    translation cue shares its L2 line's ``line`` ref so the player groups them.
    """
    section = lesson.sections[section_idx]
    cues: list[Cue] = []
    l2_code = lesson.language_code
    line_n = 0
    # In L2-first translated, track whether we're "awaiting" a translation for
    # the last L2 line.
    pending_line: int | None = None

    for i, te in enumerate(timing):
        phrase = section.phrases[te.phrase_index]
        is_l2 = phrase.language_code == l2_code
        is_narrator = phrase.role == "narrator"

        if is_l2:
            ref: dict = {"kind": "line", "target_index": line_n}
            pending_line = line_n
            line_n += 1
        elif section.section_type in _L2_FIRST_TRANSLATED and is_narrator and pending_line is not None:
            ref = {"kind": "line", "target_index": pending_line}
            pending_line = None
        elif section.section_type in _EN_FIRST_TRANSLATED and is_narrator and _next_is_l2(section, timing, i, l2_code):
            # Translation-first: this narrator line translates the L2 line that
            # follows it, which will take the upcoming line index (line_n).
            ref = {"kind": "line", "target_index": line_n}
        else:
            ref = {"kind": "narration"}
            pending_line = None

        cues.append(
            Cue(
                index=0,
                start_ms=0,
                end_ms=0,
                section_index=section_idx,
                section_type=section.section_type.value,
                phrase_index=te.phrase_index,
                role=phrase.role,
                language_code=phrase.language_code,
                text=unmarked(phrase.text),
                ref=ref,
            )
        )
    return cues


def _build_drill_refs(lesson: Lesson, timing: list[CueTiming], section_idx: int) -> list[Cue]:
    """Build cues for a drill section: a step's cue and its answer are one item.

    That grouping is the drill's unit every way it occurs, the narrator naming a
    form before it is built up, a prompt before its answer, and an authored
    story drill's cue before the answer it expects — so the cues share one
    ``drill`` ref and the player's sentence step and repeat latch move by the
    item. English with no form after it (the section title, "Listen and
    repeat.", a story drill's instruction) is narration.

    An authored drill's L2 prompt opens its own item (tunatale-h0q3.3): the
    answer after it belongs to the question, not to whatever the previous drill
    ended on. An English line therefore opens an item only when the L2 phrase
    after it is not a prompt — when it is, the prompt itself opens the item and
    the English before it is the narrator's introduction. The section always
    opens on an English title, so a form never comes before the first item;
    ``max`` only keeps a malformed section's index from going negative.

    The sentence said again after "Now you." opens its own item too, so Back
    during the learner's first cue lands on the sentence that cue changes, not
    on the start of the drill (owner 2026-12-21, tunatale-3rhp).

    The narrator's instruction may itself be in the target language, and its
    English or a hint may follow it (tunatale-h0q3.16). The three are one block
    with one ref, opened or not by what comes after the block.

    Never a ``line`` ref: that is an index into the transcript's dialogue, and
    a drill item is not in it.
    """
    section = lesson.sections[section_idx]
    cues: list[Cue] = []
    l2_code = lesson.language_code
    # The item the cues are in; an L2 prompt, or an English line with a
    # non-prompt form after it, opens the next one. Every form until then stays
    # in it, so a built-up form (whole, its pieces, whole again) is ONE item, as
    # a key phrase is.
    item_n = -1
    ref: dict = {"kind": "narration"}

    for i, te in enumerate(timing):
        phrase = section.phrases[te.phrase_index]
        if phrase.role in INSTRUCTION_FOLLOWER_ROLES:
            pass  # the block's: the ref its instruction has
        elif _is_form(phrase, l2_code):
            if phrase.role in (DRILL_PROMPT_ROLE, DRILL_START_SENTENCE_ROLE):
                item_n += 1
            ref = {"kind": "drill", "target_index": max(item_n, 0)}
        elif _opens_on_a_form(section, timing, i, l2_code):
            item_n += 1
            ref = {"kind": "drill", "target_index": item_n}
        else:
            ref = {"kind": "narration"}
        cues.append(
            Cue(
                index=0,
                start_ms=0,
                end_ms=0,
                section_index=section_idx,
                section_type=section.section_type.value,
                phrase_index=te.phrase_index,
                role=phrase.role,
                language_code=phrase.language_code,
                text=unmarked(phrase.text),
                ref=ref,
            )
        )
    return cues


def _opens_take_role_item(role: str, before: str) -> bool:
    """Whether a Take a Role phrase of *role*, after one of role *before*, starts a new item.

    A name opens the item of the turn it announces, so the line after a name stays
    in it. The learner's own name (YOUR_TURN) stays in the item of the cue before
    it, so step-back replays the cue, unless nothing precedes it but narration (the
    scene opens with the learner's turn). tunatale-h0q3.92. The narrator's "Next"
    inside a turn opens nothing, so the turn stays one item (tunatale-h0q3.96).
    """
    if role == TAKE_ROLE_NAME:
        return True
    if role == TAKE_ROLE_YOUR_TURN:
        return before == "narrator"
    return role in (DRILL_PROMPT_ROLE, TAKE_ROLE_CONTEXT) and before != TAKE_ROLE_NAME


def _build_take_role_refs(lesson: Lesson, timing: list[CueTiming], section_idx: int) -> list[Cue]:
    """Build cues for a Take a Role section: a cue and the learner's whole turn are one item.

    A prompt (the line or the English before the learner's, or the scene label
    when the learner's line opens the scene) opens an item, and so does a
    context line, which is an item of its own. The learner's lines stay in the
    item open before them, so a turn of several sentences is one item and the
    player's step-back and repeat latch move by the turn. The title, the
    instruction and a scene label that cues nothing are narration. Never a
    ``line`` ref: the item is the track's, not the transcript's.
    """
    section = lesson.sections[section_idx]
    cues: list[Cue] = []
    item_n = -1
    before = "narrator"
    for te in timing:
        phrase = section.phrases[te.phrase_index]
        if _opens_take_role_item(phrase.role, before):
            item_n += 1
        before = phrase.role
        if phrase.role == "narrator" or phrase.role in INSTRUCTION_FOLLOWER_ROLES:
            ref: dict = {"kind": "narration"}
        else:
            ref = {"kind": "drill", "target_index": item_n}
        cues.append(
            Cue(
                index=0,
                start_ms=0,
                end_ms=0,
                section_index=section_idx,
                section_type=section.section_type.value,
                phrase_index=te.phrase_index,
                role=phrase.role,
                language_code=phrase.language_code,
                text=unmarked(phrase.text),
                ref=ref,
            )
        )
    return cues


def _build_key_phrases_refs(lesson: Lesson, timing: list[CueTiming], section_idx: int) -> list[Cue]:
    """Build cues for the key_phrases section from the section's own group structure.

    The groups come from :func:`key_phrase_groups`, which reads the stored
    section's shape. It does NOT re-run the breakdown rules over
    ``lesson.key_phrases`` to work out how many phrases each one occupies: a
    stored section is a snapshot laid out under the rules as they were then, and
    re-deriving the count from today's rules makes every re-render of an older
    lesson die with a phrase-count mismatch — after all the TTS is done. Measured
    2026-09-29, 8 of 11 stored Norwegian lessons failed that arithmetic.

    Each timing entry is mapped to its group by ``te.phrase_index``, so timing is
    free to skip phrases without the group boundaries shifting underneath it.
    A structural inconsistency is still loud: a group count that disagrees with
    ``lesson.key_phrases``, or a timing entry landing in no group at all, raises.
    """
    section = lesson.sections[section_idx]
    cues: list[Cue] = []
    l2_code = lesson.language_code

    groups = key_phrase_groups(section, l2_code)
    if len(groups) != len(lesson.key_phrases):
        raise ValueError(
            f"Key phrase phrase-count mismatch: section has {len(groups)} key-phrase "
            f"group(s), lesson declares {len(lesson.key_phrases)} key phrase(s)"
        )

    group_of: dict[int, int] = {phrase_index: k for k, group in enumerate(groups) for phrase_index in group}

    phrase_idx = 0  # index into timing entries

    # Section title (first phrase) → narration
    if timing and timing[0].phrase_index == 0:
        phrase = section.phrases[0]
        cues.append(
            Cue(
                index=0,
                start_ms=0,
                end_ms=0,
                section_index=section_idx,
                section_type=SectionType.KEY_PHRASES.value,
                phrase_index=0,
                role=phrase.role,
                language_code=phrase.language_code,
                text=unmarked(phrase.text),
                ref={"kind": "narration"},
            )
        )
        phrase_idx += 1

    for te in timing[phrase_idx:]:
        k = group_of.get(te.phrase_index)
        if k is None:
            raise ValueError(
                f"Key phrase phrase-count mismatch: phrase {te.phrase_index} of section "
                f"{section_idx} belongs to no key-phrase group"
            )
        phrase = section.phrases[te.phrase_index]
        cues.append(
            Cue(
                index=0,
                start_ms=0,
                end_ms=0,
                section_index=section_idx,
                section_type=SectionType.KEY_PHRASES.value,
                phrase_index=te.phrase_index,
                role=phrase.role,
                language_code=phrase.language_code,
                text=unmarked(phrase.text),
                ref={"kind": "key_phrase", "target_index": k},
            )
        )

    return cues


def build_cue_manifest(lesson: Lesson, timing: list[CueTiming], rate: int) -> list[Cue]:
    """Build the full cue manifest from lesson structure and frame timing.

    Args:
        lesson: The lesson being rendered.
        timing: Per-phrase timing entries in render (chronological) order.
        rate: Sample rate of the audio buffer (frames per second).

    Returns:
        List of Cue objects in chronological order.
    """
    all_cues: list[Cue] = []

    # Group timing by section_index
    section_groups: dict[int | None, list[CueTiming]] = {}
    for te in timing:
        section_groups.setdefault(te.section_index, []).append(te)

    # Title (section_index is None)
    title_timing = section_groups.get(None, [])
    if title_timing:
        all_cues.append(
            Cue(
                index=0,
                start_ms=0,
                end_ms=0,
                section_index=None,
                section_type=None,
                phrase_index=0,
                role="narrator",
                language_code="en",
                text=lesson.title,
                ref={"kind": "narration"},
            )
        )

    # Process sections in order
    for section_idx, section in enumerate(lesson.sections):
        sec_timing = section_groups.get(section_idx, [])
        if not sec_timing:
            continue

        if section.section_type == SectionType.KEY_PHRASES:
            cues = _build_key_phrases_refs(lesson, sec_timing, section_idx)
        elif section.section_type == SectionType.AFFIX_DRILL:
            cues = _build_drill_refs(lesson, sec_timing, section_idx)
        elif section.section_type == SectionType.TAKE_ROLE:
            cues = _build_take_role_refs(lesson, sec_timing, section_idx)
        else:
            cues = _build_dialogue_refs(lesson, sec_timing, section_idx)

        all_cues.extend(cues)

    # Assign index, start_ms, end_ms, fill in title's phrase/language
    for i, cue in enumerate(all_cues):
        cue.index = i
        te = timing[i]
        cue.start_ms = round(te.start_frame / rate * 1000)
        cue.end_ms = round(te.end_frame / rate * 1000)

    # Set title cue language to narrator voice language
    if all_cues and all_cues[0].section_index is None:
        all_cues[0].language_code = "en"

    return all_cues
