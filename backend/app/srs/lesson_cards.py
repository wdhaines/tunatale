"""A lesson's own card list, built into the units the mint writes (tunatale-h0q3.43).

A Story JSON may carry ``cards``: ``{"set": <slug>, "items": [...]}``, the
lesson's cards in the order they should reach the deck. The author orders them
(n+1: the words a sentence uses before the sentence). Format and its rules:
``tests/test_lesson_card_list.py`` (module docstring); ``lesson_io.validate_story``
enforces them.

Every card built here has ``source == COURSE_SOURCE``. That is what the Anki
writer reads to place a course card first-in-first-out, behind earlier course
cards and ahead of the frequency deck, instead of at the very front where TT's
other additions go.

A ``drill`` item names one of the story's own ``drills`` by its 1-based place
and makes drill cards (``app.srs.drill_card``, tunatale-5i1p.4): one rotating
card, or one per step for a question-and-answer drill. An ``exercise`` item
names one of its ``exercises`` the same way and makes one rotating card keyed
``ex-<n>`` (tunatale-h0q3.45); :func:`validate_exercises` holds their format.

Card keys use the list's ``set``, never the lesson id: a re-import mints a new
lesson id, and must not mint the same cards twice.

Nothing here writes anything.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, replace

from app.cards.pitch_line import canonical
from app.exercises.types import CHOICE, EXERCISE_KINDS
from app.models.language import Language
from app.models.syntactic_unit import SyntacticUnit
from app.srs.drill_card import SET_SLUG, answer_parts, drill_cards
from app.srs.sentence_card import SENTENCE_KEY_PREFIX, Cue, CueLine, Gloss, SentenceCard, blank_span, cue_key

COURSE_SOURCE = "course"

_SLUG = SET_SLUG  # one rule with the drill key's set part (drill_card.SET_SLUG)
_SENTENCE_FIELDS = ("speaker", "role", "text", "spoken", "english")
_BEFORE_FIELDS = ("role", "text", "spoken", "english")  # a narrator's line has no speaker name


@dataclass(frozen=True)
class LessonCard:
    """One card to mint, with the voice roles its audio needs (empty for a word)."""

    unit: SyntacticUnit
    role: str = ""  # the answer's voice role
    cue_role: str = ""  # the cue's voice role; "" when the card has no cue


def lesson_cards(story: dict) -> list[LessonCard]:
    """The cards a VALID story's ``cards`` block makes, in mint order; none when it has no block.

    It takes the whole story, never the card list alone, so that no caller can
    pass the list without the ``drills`` and ``exercises`` its items name: a
    ``drill`` item names one of ``drills`` by its 1-based place (tunatale-5i1p.4),
    one rotating card or one per step for a question-and-answer drill.
    """
    cards = story.get("cards")
    if not cards:
        return []
    drills = story.get("drills") or []
    exercises = story.get("exercises") or []
    built: list[LessonCard] = []
    for item in cards["items"]:
        if item["kind"] in ("drill", "exercise"):
            exercise = item["kind"] == "exercise"
            n = item["exercise"] if exercise else item["drill"]
            source = exercises if exercise else drills
            for card in drill_cards(cards["set"], n, source[n - 1], exercise=exercise):
                built.append(LessonCard(unit=replace(card.unit(), source=COURSE_SOURCE), role=item["role"]))
            continue
        if item["kind"] == "word":
            form = item["form"]
            built.append(
                LessonCard(
                    unit=SyntacticUnit(
                        text=form,
                        translation=item["translation"],
                        word_count=1,
                        difficulty=1,
                        source=COURSE_SOURCE,
                        lemma=item.get("lemma") or form,
                        card_type="vocab",
                        # Its TTS follows this list's lesson pin (tunatale-tegj.5).
                        source_lesson_id=cards["set"],
                    )
                )
            )
            continue
        cue = item["cue"]
        base = SentenceCard(
            lesson_id=cards["set"],
            line_index=item["line"],
            speaker=item["speaker"],
            text=item["text"],
            spoken=item["spoken"],
            english=item["english"],
            glosses=_gloss_tuple(item["glosses"]),
            cue=_cue(cue),
            picture=item.get("picture", ""),
            scene=item.get("scene", ""),
            pitch=canonical(item["pitch"]) if item.get("pitch") is not None else "",
            line_part=item.get("part", 0),
        )
        role = item["role"]
        cue_role = cue["role"] if cue is not None else ""
        # One unknown at a time: the blanks come before the whole sentence.
        for blank in item["blanks"]:
            blanked = base.with_blank(blank_span(base.text, blank["form"]), blank["gloss"])
            built.append(LessonCard(unit=replace(blanked.unit(), source=COURSE_SOURCE), role=role, cue_role=cue_role))
        if item["whole"]:
            built.append(LessonCard(unit=replace(base.unit(), source=COURSE_SOURCE), role=role, cue_role=cue_role))
    return built


def _gloss_tuple(glosses: list[dict]) -> tuple[Gloss, ...]:
    return tuple(Gloss(g["word"], g["gloss"]) for g in glosses)


def _cue(cue: dict | None) -> Cue | None:
    if cue is None:
        return None
    return Cue(
        speaker=cue["speaker"],
        text=cue["text"],
        spoken=cue["spoken"],
        english=cue["english"],
        glosses=_gloss_tuple(cue["glosses"]),
        before=tuple(
            CueLine(b["speaker"], b["role"], b["text"], b["spoken"], b["english"]) for b in cue.get("before", ())
        ),
    )


# --------------------------------------------------------------------------
# A cue another card shares (tunatale-fo9q)
# --------------------------------------------------------------------------


def _cue_position(spoken: str, line: int, scene_texts: list[str], start: int) -> int | None:
    """The 0-based place of the cue *spoken* among its scene's lines before *line*: the nearest one.

    ``None`` only for a list stored before the own-scene rule (PR #601 review F4):
    such a cue is left as it is.
    """
    return max((i for i in range(start, line - 1) if scene_texts[i] == spoken), default=None)


def fill_cue_context(story: dict, deck_cues: dict[tuple[str, ...], set[str]]) -> list[int]:
    """Give each cue that another card shares the scene lines before it, until it is unique; return the lines left shared.

    Owner 2026-12-15: a cue another card shares also plays the line before it, and
    reaches back until no other card shows the same cue. *deck_cues* maps each cue
    the deck holds (``Cue.chain``) to the line keys it cues; this list's own set is
    left out of it, since a re-import's rows are the same cards. A cue that reaches
    its scene's first line and is still shared takes the picture of that scene's
    opener, when the list gives one and the card has none; one with neither is
    returned, by line, for the caller to report. A ``before`` the author wrote is
    kept as written. Edits *story* in place; writes nothing else.

    Only this list's cards extend: a deck card it collides with keeps its bare
    cue, for good. Filling that card's own list again does not extend it, because
    the newcomer's cue now carries its earlier line and no longer matches. So the
    order lists are attached in decides which card is told apart (PR #601
    re-review F3: attach the later day first).
    """
    cards = story.get("cards") or {}
    scenes = story.get("scenes", [])
    lines = [line for scene in scenes for line in scene.get("lines", [])]
    scene_texts = [line["text"] for line in lines]
    scene_start: list[int] = []
    for scene in scenes:
        scene_start += [len(scene_start)] * len(scene.get("lines", []))
    # A line past the story's scenes (a stored list kept without them) has no lines to reach for.
    # A part after a line's first is cued by the part before it, never a scene line (tegj.28): only
    # part 1 of a parted line is keyed by its line here.
    items = [
        i
        for i in cards.get("items", [])
        if i.get("kind") == "sentence" and i.get("cue") and i["line"] <= len(scene_texts) and i.get("part", 1) == 1
    ]
    pos = {
        i["line"]: _cue_position(i["cue"]["spoken"], i["line"], scene_texts, scene_start[i["line"] - 1]) for i in items
    }
    items = [i for i in items if pos[i["line"]] is not None]
    listed = {i["line"]: i for i in cards.get("items", []) if i.get("kind") == "sentence" and "part" not in i}
    for line, parted in _parted(cards).items():
        listed[line] = _whole_of(parted, lines[line - 1])
    own = f"{SENTENCE_KEY_PREFIX}{cards.get('set')}:"
    deck = {chain: {k for k in keys if not k.startswith(own)} for chain, keys in deck_cues.items()}
    authored = {i["line"] for i in items if "before" in i["cue"]}

    def chain(item: dict) -> tuple[str, ...]:
        return item_cue_key(item)

    def shared(item: dict) -> bool:
        mine = chain(item)
        return bool(deck.get(mine)) or any(o is not item and chain(o) == mine for o in items)

    stuck: set[int] = set()
    changed = True
    while changed:
        changed = False
        for item in [i for i in items if i["line"] not in authored | stuck and shared(i)]:
            first = pos[item["line"]] - len(item["cue"].get("before", ())) - 1
            if first < scene_start[item["line"] - 1]:
                stuck.add(item["line"])
                continue
            item["cue"]["before"] = [_before_line(lines[first], listed.get(first + 1)), *item["cue"].get("before", ())]
            changed = True
    left = []
    for item in items:
        if not shared(item):
            continue
        opener = listed.get(scene_start[item["line"] - 1] + 1)
        if not item.get("picture") and opener is not None and opener.get("picture") and not opener.get("cue"):
            item["picture"] = opener["picture"]
            if opener.get("scene"):
                item["scene"] = opener["scene"]
        elif not item.get("picture"):
            left.append(item["line"])
    return left


def _parted(cards: dict) -> dict[int, list[dict]]:
    """A card list's parted lines, each with its parts in order (tegj.28)."""
    out: dict[int, list[dict]] = {}
    for item in cards.get("items", []):
        if item.get("kind") == "sentence" and "part" in item:
            out.setdefault(item["line"], []).append(item)
    return out


def _whole_of(parts: list[dict], line: dict) -> dict:
    """A parted line as one line of the list: its parts' text joined, the scene line's own English.

    No opener picture: a parted line is never an opener (its part 1 has the cue)."""
    first = parts[0]
    return {
        "speaker": first["speaker"],
        "role": first["role"],
        "text": " ".join(p["text"] for p in parts),
        "spoken": line["text"],
        "english": line["translation"],
    }


def item_cue_key(item: dict) -> tuple[str, ...]:
    """A card list item's cue as ``Cue.key`` gives it for the card it makes."""
    return cue_key([*(b["spoken"] for b in item["cue"].get("before", ())), item["cue"]["spoken"]])


def _before_line(line: dict, item: dict | None) -> dict:
    """A scene line as a cue's earlier line: the card list's own text and name for it when it lists it."""
    if item is not None:
        return {k: item[k] for k in ("speaker", "role", "text", "spoken", "english")}
    return {
        "speaker": line.get("character", ""),
        "role": line["speaker"],
        "text": line["text"],
        "spoken": line["text"],
        "english": line["translation"],
    }


def _validate_before(cue: dict, path: str, line: int, scene_texts: list[str], start: int, language) -> None:
    before = cue["before"]
    if not isinstance(before, list) or not before:
        raise ValueError(f"{path}.before must be a non-empty list")
    for k, b in enumerate(before):
        if not isinstance(b, dict):
            raise ValueError(f"{path}.before[{k}] must be an object")
        _validate_strings(b, _BEFORE_FIELDS, f"{path}.before[{k}]")
        if not isinstance(b.get("speaker"), str):
            raise ValueError(f"{path}.before[{k}].speaker must be a string (empty for a narrator)")
        _validate_role(b["role"], f"{path}.before[{k}].role", language)
    p = _cue_position(cue["spoken"], line, scene_texts, start)
    first = p - len(before)
    if first < start or [b["spoken"] for b in before] != scene_texts[first:p]:
        raise ValueError(f"{path}.before is not the {len(before)} line(s) just before its cue in its scene")


def validate_cards(
    cards: object,
    *,
    scene_texts: list[str],
    language: Language | None,
    drill_count: int = 0,
    exercise_count: int = 0,
    scene_start: list[int] | None = None,
) -> None:
    """Refuse a malformed ``cards`` block with a message naming the path (``cards.items[2].role ...``).

    *scene_texts* are the story's scene line texts in story order: position N is
    ``scene_texts[N - 1]``. A card's ``spoken`` must be one of them, and a
    sentence item's ``spoken`` must be the text at its ``line``.
    *drill_count* is how many ``drills`` the story has (a ``drill`` item names one), and
    *exercise_count* how many ``exercises`` (an ``exercise`` item names one);
    with a *language*, every ``role`` must be a key of its ``tts_voice_map``.
    *scene_start* gives, for each line, the 0-based index of its scene's first line
    (default: one scene); a cue must be an earlier line of the same scene.
    Called by ``lesson_io.validate_story`` when the story has a ``cards`` key.
    """
    line_texts = set(scene_texts)
    scene_start = scene_start if scene_start is not None else [0] * len(scene_texts)
    if not isinstance(cards, dict):
        raise ValueError("cards must be an object")
    card_set = cards.get("set")
    if not isinstance(card_set, str) or not _SLUG.fullmatch(card_set):
        raise ValueError(f"cards.set must be a lowercase slug (a-z, 0-9, hyphens), got {card_set!r}")
    items = cards.get("items")
    if not isinstance(items, list) or not items:
        raise ValueError("cards.items must be a non-empty list")
    seen_forms: set[str] = set()
    seen_lines: set[int] = set()
    parts: dict[int, list[tuple[str, dict]]] = {}  # a parted line's parts so far, with their paths (tegj.28)
    seen_drills: set[int] = set()
    seen_exercises: set[int] = set()
    for i, item in enumerate(items):
        path = f"cards.items[{i}]"
        if not isinstance(item, dict):
            raise ValueError(f"{path} must be an object")
        kind = item.get("kind")
        if kind not in ("word", "sentence", "drill", "exercise"):
            raise ValueError(f"{path}.kind must be 'word', 'sentence', 'drill' or 'exercise', got {kind!r}")
        if kind == "word":
            _validate_word(item, path, seen_forms)
        elif kind == "drill":
            _validate_drill(item, path, language, drill_count, seen_drills)
        elif kind == "exercise":
            _validate_drill(item, path, language, exercise_count, seen_exercises, field="exercise")
        else:
            _validate_sentence(item, path, line_texts, scene_texts, scene_start, language, seen_lines, parts)
    for line, listed in parts.items():
        if " ".join(p["spoken"] for _, p in listed) != scene_texts[line - 1]:
            raise ValueError(
                f"{listed[0][0]} parts of line {line} end at part {len(listed)} before the line does: "
                f"{scene_texts[line - 1]!r}"
            )


def _non_empty_str(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _validate_strings(entry: dict, fields: tuple[str, ...], path: str) -> None:
    for field in fields:
        if not _non_empty_str(entry.get(field)):
            raise ValueError(f"{path}.{field} must be a non-empty string")


def _validate_role(role: str, path: str, language: Language | None) -> None:
    if language is not None and role not in language.tts_voice_map:
        raise ValueError(f"{path} {role!r} is not in the {language.code} voice map")


def _validate_spoken(spoken: str, path: str, line_texts: set[str]) -> None:
    if spoken not in line_texts:
        raise ValueError(f"{path} {spoken!r} is not a line of this story")


def _validate_glosses(glosses: object, path: str) -> None:
    if not isinstance(glosses, list) or any(
        not isinstance(g, dict) or not _non_empty_str(g.get("word")) or not _non_empty_str(g.get("gloss"))
        for g in glosses
    ):
        raise ValueError(f"{path} must be a list of word/gloss objects with non-empty strings")


def _validate_word(item: dict, path: str, seen_forms: set[str]) -> None:
    _validate_strings(item, ("form", "translation"), path)
    if "lemma" in item and not _non_empty_str(item["lemma"]):
        raise ValueError(f"{path}.lemma must be a non-empty string")
    form = item["form"]
    if form in seen_forms:
        raise ValueError(f"{path}.form {form!r} is already listed")
    seen_forms.add(form)


def _positive_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 1


def _validate_drill(
    item: dict, path: str, language: Language | None, count: int, seen: set[int], *, field: str = "drill"
) -> None:
    n = item.get(field)
    if not _positive_int(n):
        raise ValueError(f"{path}.{field} must be a positive integer")
    if n > count:
        raise ValueError(f"{path}.{field} {n} is not a {field} of this story (it has {count})")
    if n in seen:
        raise ValueError(f"{path}.{field} {n} is already listed")
    seen.add(n)
    _validate_strings(item, ("role",), path)
    _validate_role(item["role"], f"{path}.role", language)


def _validate_part(item: dict, path: str, line: int, part: int, line_text: str, listed: list[tuple[str, dict]]) -> None:
    """Part *part* of scene line *line* (tunatale-tegj.28): the next part, and with the parts before it
    whole words from the line's start (one space at each join, punctuation kept on its word)."""
    if part <= len(listed):
        raise ValueError(f"{path}.part {part} of line {line} is already listed")
    if part != len(listed) + 1:
        raise ValueError(f"{path}.part {part} of line {line} is listed before part {len(listed) + 1}")
    listed.append((path, item))
    said = " ".join(p["spoken"] for _, p in listed)
    if said != line_text and not line_text.startswith(said + " "):
        raise ValueError(
            f"{path}.spoken {item['spoken']!r} is not whole words of line {line} {line_text!r} "
            f"after the parts before it"
        )


def _validate_part_cue(cue: dict, path: str, line: int, before: dict) -> None:
    """Part k's cue is part k-1 of its line, as the card list gives it (the xhigh list check, 12-16)."""
    fields = ("speaker", "role", "text", "spoken", "english")
    if not isinstance(cue, dict) or any(cue.get(f) != before[f] for f in fields):
        raise ValueError(f"{path}.cue must be part {before['part']} of line {line}, the part before it")
    _validate_glosses(cue.get("glosses"), f"{path}.cue.glosses")
    if "before" in cue:
        raise ValueError(f"{path}.cue.before: a part's cue is the part before it, and needs no earlier lines")


def _validate_sentence(
    item: dict,
    path: str,
    line_texts: set[str],
    scene_texts: list[str],
    scene_start: list[int],
    language: Language | None,
    seen_lines: set[int],
    parts: dict[int, list[tuple[str, dict]]],
) -> None:
    if "cue" not in item:
        raise ValueError(f"{path} is missing required field 'cue'")
    line = item.get("line")
    if not _positive_int(line):
        raise ValueError(f"{path}.line must be a positive integer")
    part = item.get("part")
    if "part" in item and not _positive_int(part):
        raise ValueError(f"{path}.part must be a positive integer")
    if line in seen_lines or (part is None and line in parts):
        raise ValueError(f"{path}.line {line} is already listed")
    if part is None:
        seen_lines.add(line)
    _validate_strings(item, _SENTENCE_FIELDS, path)
    _validate_role(item["role"], f"{path}.role", language)
    if line > len(scene_texts):
        raise ValueError(f"{path}.line {line} is past the story's last line ({len(scene_texts)})")
    if part is None:
        _validate_spoken(item["spoken"], f"{path}.spoken", line_texts)
        if scene_texts[line - 1] != item["spoken"]:
            raise ValueError(
                f"{path}.line {line} is scene line {scene_texts[line - 1]!r}, not its spoken {item['spoken']!r}"
            )
    else:
        _validate_part(item, path, line, part, scene_texts[line - 1], parts.setdefault(line, []))
    _validate_glosses(item.get("glosses"), f"{path}.glosses")
    cue = item["cue"]
    if cue is not None and not isinstance(cue, dict):
        raise ValueError(f"{path}.cue must be null or an object")
    if part is not None and part > 1:
        _validate_part_cue(cue, path, line, parts[line][-2][1])
    elif cue is not None:
        _validate_strings(cue, _SENTENCE_FIELDS, f"{path}.cue")
        _validate_role(cue["role"], f"{path}.cue.role", language)
        _validate_spoken(cue["spoken"], f"{path}.cue.spoken", line_texts)
        # A cue never reaches across a scene gap: a scene's first line opens on its picture (h0q3.62).
        if cue["spoken"] not in scene_texts[scene_start[line - 1] : line - 1]:
            raise ValueError(f"{path}.cue {cue['spoken']!r} is not an earlier line of its own scene")
        _validate_glosses(cue.get("glosses"), f"{path}.cue.glosses")
        if "before" in cue:
            _validate_before(cue, f"{path}.cue", line, scene_texts, scene_start[line - 1], language)
    picture = item.get("picture")
    if picture is not None and not isinstance(picture, str):
        raise ValueError(f"{path}.picture must be a string")
    scene = item.get("scene")
    if scene is not None and not isinstance(scene, str):
        raise ValueError(f"{path}.scene must be a string")
    if scene and not picture:
        raise ValueError(f"{path}.scene needs a picture: the back shows the label under it")
    if item.get("pitch") is not None:
        canonical(item["pitch"], f"{path}.pitch")
    whole = item.get("whole")
    if not isinstance(whole, bool):
        raise ValueError(f"{path}.whole must be true or false")
    blanks = item.get("blanks")
    if not isinstance(blanks, list):
        raise ValueError(f"{path}.blanks must be a list")
    text = item["text"]
    spans: set[tuple[int, int]] = set()
    for j, blank in enumerate(blanks):
        blank_path = f"{path}.blanks[{j}]"
        if not isinstance(blank, dict) or not _non_empty_str(blank.get("form")):
            raise ValueError(f"{blank_path}.form must be a non-empty string")
        if not _non_empty_str(blank.get("gloss")):
            raise ValueError(f"{blank_path}.gloss must be a non-empty string")
        form = blank["form"]
        try:
            span = blank_span(text, form)
        except ValueError:
            raise ValueError(f"{blank_path}.form {form!r} is not in {text!r}") from None
        if span in spans:
            raise ValueError(f"{blank_path}.form {form!r} is already a blank")
        spans.add(span)
    if not whole and not blanks:
        raise ValueError(f"{path} makes no card")


# --------------------------------------------------------------------------
# A story's exercises (tunatale-h0q3.45)
# --------------------------------------------------------------------------

_CLOZE_MARKS = ("{{", "}}", "::")
_STEP_TEXTS = ("cue", "cue_written", "answer", "answer_written", "english", "cue_english", "also", "who")


def _no_cloze_marks(value: str, path: str) -> None:
    if any(mark in value for mark in _CLOZE_MARKS):
        raise ValueError(f"{path} must not hold '{{{{', '}}}}' or '::' (the note's cloze syntax), got {value!r}")


def _blanks(answer: str, path: str) -> int:
    """How many ``[blanks]`` *answer* has; refused unless there is one and every bracket closes, never nested,
    and no blank is empty or only spaces (review R2: an empty pair was forgiven when another bracket followed)."""
    depth = count = start = 0
    empty = False
    for i, ch in enumerate(answer):
        if ch == "[":
            depth += 1
            start = i + 1
        elif ch == "]":
            depth -= 1
            count += 1
            empty = empty or not answer[start:i].strip()
        if depth not in (0, 1):
            break
    if depth != 0 or count == 0 or empty:
        raise ValueError(f"{path} must mark each blank as one [bracketed] span, at least one, got {answer!r}")
    return count


def _hidden_pattern(answer: str) -> list[bool]:
    return [part.hidden for part in answer_parts(answer)]


#: A picture is a file in the media dir, named in a URL as it is (review nit, tunatale-h0q3.86).
_PLAIN_FILE_NAME = re.compile(r"[^/\\#?\s]+")
#: An exercise's own texts beside its steps': each reaches the note or the card back.
_EXERCISE_TEXTS = ("title", "grammar", "instruction", "model", "model_written", "model_english")


def validate_exercises(exercises: object, validate_drill) -> None:
    """Refuse malformed ``exercises`` with a message naming the path (``exercises[0].steps[2].answer ...``).

    A ``choice`` exercise has a ``title``, a non-empty list of ``choices`` and steps whose
    ``answer`` marks its blanks with ``[brackets]`` (``answer_written``, when given, the
    same number). An exercise of a drill kind is checked as a drill, by *validate_drill*
    (``lesson_io``'s), and may have a ``title`` too. No text may hold the note's cloze
    syntax: the answer becomes the note's cloze, and every other text sits beside it.
    """
    if not isinstance(exercises, list):
        raise ValueError("exercises must be a list")
    for i, exercise in enumerate(exercises):
        path = f"exercises[{i}]"
        if not isinstance(exercise, dict):
            raise ValueError(f"{path} must be an object")
        kind = exercise.get("kind")
        if kind not in EXERCISE_KINDS:
            raise ValueError(f"{path}.kind must be one of {', '.join(EXERCISE_KINDS)}, got {kind!r}")
        _validate_strings(exercise, ("title",), path)
        for field in ("grammar", "picture"):
            if field in exercise and not _non_empty_str(exercise[field]):
                raise ValueError(f"{path}.{field} must be a non-empty string")
        if "picture" in exercise and not _PLAIN_FILE_NAME.fullmatch(exercise["picture"]):
            raise ValueError(f"{path}.picture must be a plain file name (no '/', '#', '?' or space)")
        for field in _EXERCISE_TEXTS:
            if isinstance(exercise.get(field), str):
                _no_cloze_marks(exercise[field], f"{path}.{field}")
        if kind != CHOICE.key:
            # A drill-kind exercise (Wolff 2-VI) is a drill, and an exercise's step fields besides (review R3).
            validate_drill(exercise, path)
            for j, step in enumerate(exercise["steps"]):
                _validate_step_texts(step, f"{path}.steps[{j}]")
            continue
        choices = exercise.get("choices")
        if not isinstance(choices, list) or not choices or not all(_non_empty_str(c) for c in choices):
            raise ValueError(f"{path}.choices must be a non-empty list of non-empty strings")
        for c in choices:
            _no_cloze_marks(c, f"{path}.choices")
        steps = exercise.get("steps")
        if not isinstance(steps, list) or not steps:
            raise ValueError(f"{path}.steps must be a non-empty list")
        for j, step in enumerate(steps):
            _validate_choice_step(step, f"{path}.steps[{j}]")


def _validate_choice_step(step: object, path: str) -> None:
    if not isinstance(step, dict):
        raise ValueError(f"{path} must be an object")
    _validate_strings(step, ("answer",), path)
    _validate_step_texts(step, path)
    blanks = _blanks(step["answer"], f"{path}.answer")
    if "answer_written" in step:
        if _blanks(step["answer_written"], f"{path}.answer_written") != blanks:
            raise ValueError(f"{path}.answer_written must have as many [blanks] as answer ({blanks})")
        # The card's gaps come from answer_written, the note's cloze from answer: the same parts (review nit).
        if _hidden_pattern(step["answer_written"]) != _hidden_pattern(step["answer"]):
            raise ValueError(f"{path}.answer_written must hide the same parts as answer")


def _validate_step_texts(step: dict, path: str) -> None:
    """A step's texts are non-empty strings free of cloze syntax, and its ``item`` a positive integer."""
    for field in _STEP_TEXTS:
        if field in step and not _non_empty_str(step[field]):
            raise ValueError(f"{path}.{field} must be a non-empty string")
        if field in step:
            _no_cloze_marks(step[field], f"{path}.{field}")
    if "item" in step and not _positive_int(step["item"]):
        raise ValueError(f"{path}.item must be a positive integer")
