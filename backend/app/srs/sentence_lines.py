"""A lesson's sentence lines, as the screens that mine them read them (tunatale-h0q3.66).

Design: ``.beads-tasks/briefs/design-sentence-mining-2026-11.md`` § Design 1-2.
Grade's plan and Read both call :func:`sentence_lines`, so the two screens cannot
disagree about a line.

A line is any line of the story's scenes (tunatale-h0q3.68). One the lesson's
card list names is the list's card; any other is built from the scene line
(:func:`line_card`), keyed by the list's ``set`` when the lesson has a list, else
by the content id. Its tokens are its written words, split here and never in the page: a word is
``\\w`` characters with an internal hyphen or apostrophe kept inside
(``Per-Ola's``). One word per blank mined; a list blank the lesson made over
several words (``na lang``) is one token over all of them (review F3). A word
the list blanks only part of (a linker suffix) carries that part, and toggling
the word toggles the part.

Each token, and the whole-line card, is:

* ``on``: a card exists, or the list will mint it when the lesson is studied;
* ``declined``: a list card the learner turned off (a not-wanted mark,
  ``sentence_card_marks``), which nothing mints again;
* ``off``: no card.

``origin`` is ``lesson`` for the list's own cards and ``mine`` for the rest.

Nothing here writes anything.
"""

from __future__ import annotations

import re
import unicodedata
from collections import Counter
from dataclasses import dataclass, replace
from difflib import SequenceMatcher

from app.models.lesson import Lesson, SectionType
from app.models.srs_item import Direction, SRSItem
from app.srs.lesson_cards import COURSE_SOURCE, lesson_cards
from app.srs.pattern_forms import FormReader, lesson_word_pattern
from app.srs.sentence_card import Cue, Gloss, SentenceCard, sentence_card
from app.srs.tokenizer import tokenize

WORD = re.compile(r"\w+(?:['’-]\w+)*")

ON, OFF, DECLINED = "on", "off", "declined"


@dataclass(frozen=True)
class LineToken:
    start: int
    end: int
    part: tuple[int, int] | None  # the span the list blanks inside this word, when it is not the whole word
    state: str
    origin: str
    reviewed: bool
    gloss: str
    in_deck: bool = False  # a row holds this card; a listed card the deck lacks is ``on`` and not in it
    # The word says a form of the day's pattern and Grade offers it as a blank (``PatternForms``).
    # Its state stays ``off``: Grade turns it on within the day's budget, Read leaves it a hint.
    suggested: bool = False
    # A word the list blanks only part of: the rest of it before the part, as a card of its own
    # (tunatale-h0q3.70). Tapping it blanks the stem and leaves the part's card alone.
    stem: LineToken | None = None

    @property
    def span(self) -> tuple[int, int]:
        """The blank this token toggles."""
        return self.part or (self.start, self.end)


@dataclass(frozen=True)
class SentenceLine:
    line_key: str
    position: int
    speaker: str
    text: str
    english: str
    linked: bool  # its note is in Anki: the line keeps at least one card
    tokens: tuple[LineToken, ...]
    whole: LineToken
    # For each word the lesson speaks, the index of its token (words pair by index, "gar" with "går");
    # None when the counts differ. Two words of one list blank share a token.
    spoken_map: list[int] | None
    # The line's index in the transcript's ``dialogue_lines`` (Read's Cloze…); None when the voice does not say it.
    dialogue_index: int | None = None
    # Its rows hold another text than the lesson's line now: any edit of it is refused
    # (``sentence_mining.LineChanged``), so nothing is offered on it (review N2).
    stale: bool = False
    # A part of its line (tunatale-tegj.28): which part, 1-based, and how many the line has; 0 and 0
    # for a whole line. Not ``part``: a token's ``part`` is a span inside one word (h0q3.70).
    line_part: int = 0
    line_parts: int = 0


@dataclass(frozen=True)
class ListLine:
    """What the lesson says of one line: its base card, which of its cards the list makes (none, for a
    line the list does not name), and the voice roles that say the line and its cue."""

    card: SentenceCard  # the whole line, no blank
    blanks: frozenset[tuple[int, int]]
    whole: bool
    role: str = ""  # the line's voice role
    cue_role: str = ""  # its cue's; "" when the line has no cue
    parts: int = 0  # how many parts the list gives the line (tegj.28); 0 for a line listed whole

    def key(self, span: tuple[int, int] | None) -> str:
        return self.card.with_blank(span, "").key if span else self.card.key

    def listed(self, span: tuple[int, int] | None) -> bool:
        return self.whole if span is None else span in self.blanks


def line_set(lesson: Lesson, content_id: str) -> str:
    """The set a lesson's line keys use (``sent:<set>:<pos>``): its card list's ``set``, else the
    ``line_set`` an import carried into it (PR #449 review F1), else its own content id."""
    story = lesson.generation_metadata.get("story") or {}
    cards = story.get("cards")
    if cards:
        return cards["set"]
    return lesson.generation_metadata.get("line_set") or content_id


def list_lines(lesson: Lesson, content_id: str) -> dict[tuple[int, int], ListLine]:
    """Every line of the lesson, by (position, part), in story order: the list's card where the list
    names the line, else the scene line's own (tunatale-h0q3.68). A line the list gives in parts is one
    entry per part, ``(position, k)``, and none for the whole line (tegj.28); any other is ``(position, 0)``."""
    story = lesson.generation_metadata.get("story") or {}
    lines: dict[tuple[int, int], tuple[SentenceCard, set, list, str, str]] = {}
    for card in lesson_cards(story):
        sentence = sentence_card(card.unit)
        if sentence is None:
            continue
        base, blanks, whole, _, _ = lines.setdefault(
            (sentence.line_index, sentence.line_part), (_base(sentence), set(), [False], card.role, card.cue_role)
        )
        if sentence.blank is None:
            whole[0] = True
        else:
            blanks.add(sentence.blank)
    parts = Counter(pos for pos, part in lines if part)
    found = {
        (pos, part): ListLine(base, frozenset(blanks), whole[0], role, cue_role, parts[pos] if part else 0)
        for (pos, part), (base, blanks, whole, role, cue_role) in lines.items()
    }
    named = {pos for pos, _ in found}
    set_id = line_set(lesson, content_id)
    glosses = _lesson_glosses(lesson)
    scene_lines = _scene_lines(story)
    labels = _speaker_labels(scene_lines)
    for pos, (line, before) in enumerate(scene_lines, start=1):
        if pos not in named:
            card = _scene_card(set_id, pos, line, before, glosses, labels)
            # Lowercased, as the section builder resolves a voice (review N1).
            role, cue_role = line["speaker"].lower(), before["speaker"].lower() if before else ""
            found[(pos, 0)] = ListLine(card, frozenset(), False, role, cue_role)
    return dict(sorted(found.items()))


def left_over_lines(
    db, lesson: Lesson, content_id: str, lines: dict[tuple[int, int], ListLine]
) -> dict[tuple[int, int], ListLine]:
    """The lines the deck still holds in a shape the lesson no longer gives, keyed as :func:`list_lines`
    keys them: a whole line now in parts, or the parts of a line now whole (tunatale-36i0).

    *lines* is the lesson's :func:`list_lines`, which cannot name these: their rows sit under another
    key of the same position. Their text is the rows' own, and none of their cards is the list's.
    """
    found: dict[tuple[int, int], SentenceCard] = {}
    known = {listed.card.line_key for listed in lines.values()}
    positions = {pos for pos, _ in lines}
    for group in db.list_sibling_groups(f"sent:{line_set(lesson, content_id)}:"):
        if group in known:
            continue
        cards = [sentence_card(item.syntactic_unit) for _, item, _ in db.list_sibling_rows(group)]
        card = next((c for c in cards if c is not None), None)
        if card is not None and card.line_index in positions:
            found[(card.line_index, card.line_part)] = _base(card)
    parts = Counter(pos for pos, part in found if part)
    out: dict[tuple[int, int], ListLine] = {}
    for (pos, part), card in found.items():
        first = lines.get((pos, 0)) or lines[(pos, 1)]  # says the position's role, and its cue's
        cue_role = first.role if part > 1 else first.cue_role
        out[(pos, part)] = ListLine(card, frozenset(), False, first.role, cue_role, parts[pos] if part else 0)
    return out


def has_mined_lines(db, set_id: str) -> bool:
    """Whether a line keyed under *set_id* holds a row the learner mined (not the course's)."""
    return any(
        item.syntactic_unit.source != COURSE_SOURCE
        for group in db.list_sibling_groups(f"sent:{set_id}:")
        for _, item, _ in db.list_sibling_rows(group)
        if sentence_card(item.syntactic_unit) is not None
    )


def _base(card: SentenceCard) -> SentenceCard:
    return card.with_blank(None, "") if card.blank is not None else card


def _scene_lines(story: dict) -> list[tuple[dict, dict | None]]:
    """Each scene line, with the line before it in the same scene (``None`` for a scene's first)."""
    out: list[tuple[dict, dict | None]] = []
    for scene in story.get("scenes", []):
        before = None
        for line in scene.get("lines", []):
            out.append((line, before))
            before = line
    return out


#: Scene speakers that are no character: their lines show no speaker label (owner 2026-12-14).
_NARRATION_ROLES = ("narration", "narrator")


def _speaker_labels(scene_lines: list[tuple[dict, dict | None]]) -> dict[str, str]:
    """The label each voice role of the lesson shows on its cards, by lowercased role (tunatale-h0q3.75).

    A role is a TTS voice, not a person (in wolff-01b male-1 is two people), so no name
    can be borrowed for it: each voice is lettered A, B, C... in the order it first
    speaks, across every scene. Narration is no character and shows no label.
    """
    labels: dict[str, str] = {role: "" for role in _NARRATION_ROLES}
    for line, _ in scene_lines:
        role = line["speaker"].lower()
        if role not in labels:
            labels[role] = _letter(sum(1 for v in labels.values() if v))
    return labels


def _letter(n: int) -> str:
    """A, B, ... Z, then AA, AB, ...: a lesson never runs out of labels."""
    return _letter(n // 26 - 1) + chr(ord("A") + n % 26) if n >= 26 else chr(ord("A") + n)


def _lesson_glosses(lesson: Lesson) -> dict[str, str]:
    return {word.casefold(): gloss for word, gloss in (lesson.generation_metadata.get("token_glosses") or {}).items()}


def _line_glosses(line: dict, glosses: dict[str, str]) -> tuple[Gloss, ...]:
    """The gloss of each word of a scene line, as written, in order: the line's own sense of it
    (``senses``, tunatale-iiwm.19), else the lesson's gloss of its spelling.

    A spelling is listed once, unless its uses in this line differ ("Di na na mahangyo?"): then
    once per use, so that :func:`own_gloss` can tell which use a blank is.
    """
    # ``senses`` counts words as ``tokenize`` does: the written pieces that hold more than punctuation.
    pieces = [m for m in re.finditer(r"\S+", line["text"]) if tokenize(m.group())]
    senses = {pieces[p].span(): gloss for p, gloss in line.get("senses") or [] if 0 <= p < len(pieces)}
    uses: list[Gloss] = []
    for m in WORD.finditer(line["text"]):
        said = next((g for (start, end), g in senses.items() if start <= m.start() and m.end() <= end), None)
        gloss = said or glosses.get(m.group().casefold())
        if gloss is not None:
            uses.append(Gloss(m.group(), gloss))
    meanings: dict[str, set[str]] = {}
    for use in uses:
        meanings.setdefault(use.word.casefold(), set()).add(use.gloss)
    out: list[Gloss] = []
    seen: set[str] = set()
    for use in uses:
        key = use.word.casefold()
        if key not in seen or len(meanings[key]) > 1:
            seen.add(key)
            out.append(use)
    return tuple(out)


def _scene_card(
    set_id: str, position: int, line: dict, before: dict | None, glosses: dict, labels: dict[str, str]
) -> SentenceCard:
    """The whole-line card of a scene line no list names: the line as the lesson says it, its
    speakers lettered (:func:`_speaker_labels`)."""
    cue = None
    if before is not None:
        cue = Cue(
            speaker=labels[before["speaker"].lower()],
            text=before["text"],
            spoken=before["text"],
            english=before["translation"],
            glosses=_line_glosses(before, glosses),
        )
    return SentenceCard(
        lesson_id=set_id,
        line_index=position,
        speaker=labels[line["speaker"].lower()],
        text=line["text"],
        spoken=line["text"],
        english=line["translation"],
        glosses=_line_glosses(line, glosses),
        cue=cue,
    )


def line_card(lesson: Lesson, position: int, content_id: str) -> SentenceCard | None:
    """The whole-line card of the line at *position*: the list's, else the scene line's; None past the
    story, and for a line the list gives in parts (tegj.28), which has no whole-line card."""
    found = list_lines(lesson, content_id).get((position, 0))
    return found.card if found is not None else None


def words(text: str) -> list[tuple[int, int]]:
    return [m.span() for m in WORD.finditer(text)]


def _reviewed(item: SRSItem) -> bool:
    prod = item.directions.get(Direction.PRODUCTION)
    return prod is not None and (prod.reps > 0 or prod.last_review is not None)


def own_gloss(card: SentenceCard, span: tuple[int, int]) -> str:
    """The line's own gloss of the word at *span* (case ignored), or "".

    A card that lists the word once per use (:func:`_line_glosses`) gives this use's.
    """
    word = card.text[span[0] : span[1]].casefold()
    listed = [g.gloss for g in card.glosses if g.word.casefold() == word]
    uses = [m.start() for m in WORD.finditer(card.text) if m.group().casefold() == word]
    if len(listed) == len(uses) and span[0] in uses:
        return listed[uses.index(span[0])]
    return listed[0] if listed else ""


def read_line(db, listed: ListLine, marks: set[str]) -> SentenceLine:
    """One line of the read model: *listed* against the rows the deck holds and the marks."""
    card = listed.card
    rows = {
        made.key: item
        for _, item, _ in db.list_sibling_rows(card.line_key)
        if (made := sentence_card(item.syntactic_unit)) is not None
    }

    def token(start: int, end: int, part: tuple[int, int] | None, span: tuple[int, int] | None) -> LineToken:
        key = listed.key(span)
        item = rows.get(key)
        if item is not None:
            origin = "lesson" if item.syntactic_unit.source == COURSE_SOURCE else "mine"
            return LineToken(start, end, part, ON, origin, _reviewed(item), _gloss(span), in_deck=True)
        if listed.listed(span):
            return LineToken(start, end, part, DECLINED if key in marks else ON, "lesson", False, _gloss(span))
        return LineToken(start, end, part, OFF, "mine", False, _gloss(span))

    def _gloss(span):
        return own_gloss(card, span) if span else ""

    tokens = []
    # A list blank spanning several words (live: "na lang") is one token over all of them.
    spans = [(s, e) for s, e in words(card.text)]
    for blank in sorted(listed.blanks):
        inside = [w for w in spans if blank[0] <= w[0] and w[1] <= blank[1]]
        if len(inside) > 1:
            spans = [w for w in spans if w not in inside] + [blank]
    for start, end in sorted(spans):
        part = next((b for b in listed.blanks if start <= b[0] and b[1] <= end and b != (start, end)), None)
        made = token(start, end, part, part or (start, end))
        # A stem only beside a suffix of ONE word. A list may nest blanks (validation refuses only
        # exact duplicates): a part inside a multi-word blank keeps the token one tap (review F2).
        if part is not None and part[1] == end and len(words(card.text[start:end])) == 1:
            made = replace(made, stem=token(start, part[0], None, (start, part[0])))
        tokens.append(made)
    stale = any(item_text != card.text for item_text in (sentence_card(i.syntactic_unit).text for i in rows.values()))
    shown, spoken = words(card.text), words(card.spoken)
    return SentenceLine(
        line_key=card.line_key,
        position=card.line_index,
        speaker=card.speaker,
        text=card.text,
        english=card.english,
        linked=any(item.anki_note_id is not None for item in rows.values()),
        tokens=tuple(tokens),
        whole=token(0, len(card.text), None, None),
        spoken_map=[_token_of(tokens, w) for w in shown] if len(shown) == len(spoken) else None,
        stale=stale,
        line_part=card.line_part,
        line_parts=listed.parts,
    )


def _said(lesson: Lesson) -> list[str]:
    """What the transcript shows, line by line: the Natural Speed phrases in the lesson's language.

    The same walk as ``drill_lines.py`` and ``transcript.extract_transcript``: one transcript line each.
    """
    story = next((s for s in lesson.sections if s.section_type is SectionType.NATURAL_SPEED), None)
    if story is None:
        return []
    return [phrase.text for phrase in story.phrases if phrase.language_code == lesson.language_code]


def _plain(text: str) -> str:
    """*text* as its words, case and accents aside: a list's ``går`` matches a take's ``gar``."""
    folded = "".join(c for c in unicodedata.normalize("NFKD", text.casefold()) if not unicodedata.combining(c))
    return " ".join(m.group() for m in WORD.finditer(folded))


def _dialogue_indexes(lesson: Lesson, lines: list[tuple[int, SentenceCard]]) -> list[int | None]:
    """Each card's transcript line: the lines and what the voice says, aligned by text in order.

    *lines* is ``(position, card)`` in story order. The parts of a line share its position and are
    aligned as the whole line they join into, so every part gets the line's index (tegj.28 review F2).

    Measured 2026-11-22 on the live Cebuano lessons and review sessions: 17 of 17 with scenes align
    one to one. The alignment is a longest-matching-blocks diff, not a greedy walk (review N1): a line
    the voice says otherwise matches nothing and takes no later line's saying, and a spoken line the
    story lacks shifts nothing after it.
    """
    said = [_plain(text) for text in _said(lesson)]
    positions = list(dict.fromkeys(pos for pos, _ in lines))
    joined = {pos: " ".join(card.spoken for p, card in lines if p == pos) for pos in positions}
    wants = [_plain(joined[pos]) for pos in positions]
    at: dict[int, int] = {}
    for block in SequenceMatcher(None, wants, said, autojunk=False).get_matching_blocks():
        for k in range(block.size):
            at[positions[block.a + k]] = block.b + k
    return [at.get(pos) for pos, _ in lines]


def _token_of(tokens: list[LineToken], word: tuple[int, int]) -> int:
    """The index of the token holding *word* (every word of the card's text is inside one)."""
    return next(i for i, t in enumerate(tokens) if t.start <= word[0] and word[1] <= t.end)


class PatternForms:
    """The forms of the word pattern a lesson drills, read as the pace gate reads a blank.

    Design § 8 (tunatale-ve4p.37). ``says`` is whether one word says one of the pattern's forms;
    ``suggest`` marks, across a lesson's lines, the first word of each such form that no card or
    not-wanted mark already covers.
    """

    def __init__(self, lesson: Lesson) -> None:
        self.pattern = lesson_word_pattern(lesson)
        self._reader = FormReader(lesson.language_code) if self.pattern is not None else None

    def says(self, word: str) -> bool:
        """Whether *word* (one written word) says a form of the lesson's pattern."""
        if self._reader is None or len(words(word)) != 1:
            return False
        return bool(self._reader.said(word) & set(self.pattern.features))

    def suggest(self, lines: list[tuple[ListLine, SentenceLine]], marks: set[str]) -> list[SentenceLine]:
        """*lines* with the suggested tokens marked: one per form, story order, a form no card or mark has."""
        if self._reader is None:
            return [line for _, line in lines]
        have: set[str] = set()
        offer: set[tuple[str, tuple[int, int]]] = set()
        for listed, line in lines:
            for token in line.tokens:
                word = line.text[token.start : token.end]
                if token.part is not None or not self.says(word):
                    continue
                if token.state != OFF or listed.key(token.span) in marks:
                    have.add(self._reader.form(word))
                elif not line.stale:  # never offer an edit plan_line_edits would refuse (review N2)
                    offer.add((line.line_key, token.span))
        out: list[SentenceLine] = []
        for _, line in lines:
            tokens = []
            for token in line.tokens:
                if (line.line_key, token.span) in offer:
                    form = self._reader.form(line.text[token.start : token.end])
                    if form not in have:
                        have.add(form)
                        token = replace(token, suggested=True)
                tokens.append(token)
            out.append(replace(line, tokens=tuple(tokens)))
        return out


def sentence_lines(db, lesson: Lesson, content_id: str) -> list[SentenceLine]:
    """Every line of *lesson*, in story order; a lesson with no card list keys its lines by *content_id*.

    In a lesson that drills a word pattern, the first word of each of its forms no card covers is
    ``suggested`` (design § 8).

    A line the deck holds in another shape than the list gives (:func:`left_over_lines`) is a line too,
    beside the list's, so its cards can be turned off; a form is suggested on the list's line first.
    """
    marks = db.sentence_card_marks()
    by_key = list_lines(lesson, content_id)
    listed = list(by_key.values())
    indexes = _dialogue_indexes(lesson, [(pos, line.card) for (pos, _), line in by_key.items()])
    read = [
        (line, replace(read_line(db, line, marks), dialogue_index=index))
        for line, index in zip(listed, indexes, strict=True)
    ]
    at = {pos: index for (pos, _), index in zip(by_key, indexes, strict=True)}
    for (pos, _), line in left_over_lines(db, lesson, content_id, by_key).items():
        read.append((line, replace(read_line(db, line, marks), dialogue_index=at[pos])))
    return sorted(PatternForms(lesson).suggest(read, marks), key=lambda line: (line.position, line.line_part))
