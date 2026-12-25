"""One "TT Sentence" note's fields, built from a lesson line's cards (tunatale-h0q3.55).

A line's cards — its blanks and its whole-line card — become clozes of one note,
so Anki buries them as siblings. The whole line is always cloze 1 and wraps the
blanks (a nested cloze; Anki renders the inner ones as plain text on the whole
card). The blanks take 2, 3, … in the order the lesson lists them. A line with no
whole card leaves cloze 1 unused, which Anki allows.

Nothing here writes anything. The field order is ``sentence_notetype.FIELD_NAMES``.
"""

from __future__ import annotations

import html
import re

from app.exercises.types import CHOICE
from app.srs.drill_card import DrillCard, DrillView
from app.srs.sentence_card import Cue, Gloss, SentenceCard, rich

#: The whole line's cloze number.
WHOLE_ORD = 1

#: The key ``drill_note_fields``' *media* gives an exercise's picture under (h0q3.84).
PICTURE_MEDIA = "picture"

_CLOZE_MARKS = ("{{", "}}", "::")


def _esc(s: str) -> str:
    return html.escape(s, quote=False)


def cloze_ords(cards: list[SentenceCard], taken: dict[str, int] | None = None, above: int = 0) -> dict[str, int]:
    """Each card's cloze number, by card key: the whole line 1, the blanks 2.. in list order.

    *taken* holds the numbers of cards already minted (an Anki card's ord is its
    cloze number - 1), which are kept: renumbering a cloze would hand its card,
    and its review history, to another blank. A blank without one takes the
    next number above every number in use, so a number freed by a deleted card
    is never handed to a different blank.

    *above* is the highest cloze number any card of the note still carries. A
    row deleted in TT keeps its card in Anki until the next push, and no row
    claims that card's number; without this floor the next new blank would be
    given it, and the card and its history with it (tunatale-h0q3.60).
    """
    lines = {(c.lesson_id, c.line_index) for c in cards}
    if len(lines) != 1:
        raise ValueError(f"a TT Sentence note holds one line's cards, got {sorted(lines)}")
    taken = {k: n for k, n in (taken or {}).items() if k in {c.key for c in cards}}
    ords: dict[str, int] = {}
    next_blank = max([WHOLE_ORD, above, *taken.values()]) + 1
    for card in cards:
        if card.key in ords:
            raise ValueError(f"card {card.key} listed twice")
        if card.key in taken:
            ords[card.key] = taken[card.key]
        elif card.blank is None:
            ords[card.key] = WHOLE_ORD
        else:
            ords[card.key] = next_blank
            next_blank += 1
    numbers = sorted(ords.values())
    for a, b in zip(numbers, numbers[1:], strict=False):
        if a == b:
            raise ValueError(f"cloze {a} given to two cards of {cards[0].line_key}")
    return ords


_CLOZE = re.compile(r"\{\{c(\d+)::(.*?)\}\}", re.DOTALL)
_WHOLE = re.compile(rf"\{{\{{c{WHOLE_ORD}::(.*)\}}\}}", re.DOTALL)


def cloze_numbers_in(text_field: str, line_text: str) -> dict[tuple[int, int] | None, int] | None:
    """The cloze number each blank of *line_text* carries in a note's ``Text`` field, by span.

    The inverse of the ``Text`` this module writes: ``None`` keys the whole-line
    cloze, a ``(start, end)`` span keys a blank. It is how a row with no card of
    its own finds the number, and so the card, its blank already has in the note
    (tunatale-h0q3.60): numbering such a line from scratch hands cards to other
    blanks and graves the rest.

    Returns ``None`` when the field is not this line (edited in Anki, or the
    line's text has changed since it was written) or carries a number twice: the
    spans then say nothing about which card is whose.
    """
    numbers: dict[tuple[int, int] | None, int] = {}
    inner = text_field
    whole = _WHOLE.fullmatch(text_field)
    if whole is not None:
        numbers[None] = WHOLE_ORD
        inner = whole.group(1)
    rebuilt: list[str] = []
    pos = last = 0
    for m in _CLOZE.finditer(inner):
        before, word = html.unescape(inner[last : m.start()]), html.unescape(m.group(2))
        start = pos + len(before)
        number = int(m.group(1))
        if number in numbers.values():
            return None
        numbers[(start, start + len(word))] = number
        rebuilt += [before, word]
        pos, last = start + len(word), m.end()
    rebuilt.append(html.unescape(inner[last:]))
    return numbers if "".join(rebuilt) == line_text else None


def source_label(card: SentenceCard) -> str:
    """Where the line comes from, as the back's fold-out names it: ``Wolff 1 · line 4``."""
    title = card.lesson_id.replace("-", " ")
    part = f", part {card.line_part}" if card.line_part else ""  # a part of its line (tegj.28)
    return f"{title[:1].upper()}{title[1:]} · line {card.line_index}{part}"


def _text(cards: list[SentenceCard], ords: dict[str, int]) -> str:
    text = cards[0].text
    if any(mark in text for mark in ("{{", "}}", "::")):
        raise ValueError(f"cloze syntax in a line's text: {text!r}")
    blanks = sorted((c.blank, ords[c.key]) for c in cards if c.blank is not None)
    out, pos = [], 0
    for (start, end), n in blanks:
        if start < pos:
            raise ValueError(f"blanks overlap in {text!r}")
        out.append(_esc(text[pos:start]))
        out.append(f"{{{{c{n}::{_esc(text[start:end])}}}}}")
        pos = end
    out.append(_esc(text[pos:]))
    inner = "".join(out)
    if any(c.blank is None for c in cards):
        return f"{{{{c{WHOLE_ORD}::{inner}}}}}"
    return inner


def _gloss_rows(glosses: tuple[Gloss, ...]) -> str:
    return "".join(f'<div class="tt-w">{_esc(g.word)}</div><div class="tt-g">{rich(g.gloss)}</div>' for g in glosses)


def _sound(filename: str | None) -> str:
    return f"[sound:{filename}]" if filename else ""


def _cue_speaker(cue_speaker: str, speaker: str) -> str:
    """The cue's name, marked ``.tt-same`` when the answer's speaker said it too (h0q3.80).

    One person's two lines sit on one side (owner, option A). The template cannot
    compare two fields, so the note carries the fact and the CSS reads it.
    """
    if cue_speaker and cue_speaker == speaker:
        return f'<span class="tt-same">{_esc(cue_speaker)}</span>'
    return _esc(cue_speaker)


def sentence_note_fields(
    cards: list[SentenceCard],
    *,
    cue_audio: str | None,
    answer_audio: str | None,
    source: str,
    ords: dict[str, int] | None = None,
    pitch: str | None = None,
    cue_before_audio: list[str | None] | None = None,
) -> list[str]:
    """The note's fields in ``FIELD_NAMES`` order, for one line's *cards*, numbered *ords*
    (``cloze_ords``; computed fresh when omitted). *pitch* names the line's pitch-line
    drawing, which leads ``English``: the back alone shows that field (h0q3.46).

    A cue with lines before it (``Cue.before``, tunatale-fo9q) leads ``Cue`` with them,
    each a ``.tt-before`` the CSS draws small, and leads ``CueAudio`` with their takes
    (*cue_before_audio*, earliest first; ``None`` for one not attached), so both apps
    play them first. No notetype field is added."""
    ords = ords if ords is not None else cloze_ords(cards)
    line = cards[0]
    cue = line.cue
    blank_glosses = "".join(
        f'<div class="tt-bg" data-c="{ords[c.key]}"><b>{_esc(line.text[c.blank[0] : c.blank[1]])}</b> '
        f"{rich(c.blank_gloss)}</div>"
        for c in cards
        if c.blank is not None
    )
    cue_means = (
        ""
        if cue is None
        else (
            (f'<div class="tt-glosses">{_gloss_rows(cue.glosses)}</div>' if cue.glosses else "")
            + f'<div class="tt-en">{_esc(cue.english)}</div>'
        )
    )
    return [
        _text(cards, ords),
        _esc(line.speaker),
        _cue_speaker(cue.speaker, line.speaker) if cue is not None else "",
        "" if cue is None else _before_lines(cue) + _esc(cue.text),
        "" if cue is None else "".join(_sound(a) for a in (cue_before_audio or [])) + _sound(cue_audio),
        _sound(answer_audio),
        _picture(line),
        (f'<img class="tt-pitch" style="display:block;max-width:100%" src="{html.escape(pitch)}">' if pitch else "")
        + _esc(line.english),
        blank_glosses,
        _gloss_rows(line.glosses),
        cue_means,
        _esc(source),
    ]


def _before_lines(cue: Cue) -> str:
    """The lines a shared cue carries before it (fo9q): who said each, then what, small."""
    return "".join(
        f'<div class="tt-before"><span class="tt-bw">{_esc(b.speaker)}</span> {_esc(b.text)}</div>'
        if b.speaker
        else f'<div class="tt-before">{_esc(b.text)}</div>'
        for b in cue.before
    )


def _picture(line: SentenceCard) -> str:
    """The Picture field: an opener's picture, then its scene label, which the CSS hides on the front (h0q3.62)."""
    if not line.picture:
        return ""
    scene = f'<div class="tt-scene">{_esc(line.scene)}</div>' if line.scene else ""
    return f'<img src="{html.escape(line.picture)}">{scene}'


def drill_source_label(card: DrillCard) -> str:
    """Where a drill card comes from: ``Wolff 1 practice 1 · drill 2``, or an affix drill card's pattern."""
    from app.srs.affix_drill_card import affix_set_title  # built on the drill-card modules this one imports

    affix = affix_set_title(card.card_set)
    if affix is not None:
        return affix
    if card.exercise:
        return card.title
    title = card.card_set.replace("-", " ")
    return f"{title[:1].upper()}{title[1:]} · drill {card.drill}"


def _step_label(view: DrillView) -> str:
    """A rotating card's place in its steps, ``4 / 16``, for ``CueSpeaker`` (h0q3.81).

    Drills and exercises have no cue speaker, so the template's label above the cue
    is free, and both apps draw it from the note. No English word: card fronts
    never show English, and a bare count needs no translation. A question-and-answer
    step card has no step to count.
    """
    return f'<span class="tt-step">{view.step + 1} / {view.of}</span>' if view.rotates else ""


def drill_note_fields(view: DrillView, *, media: dict[str, str], source: str) -> list[str]:
    """A drill card's note fields in ``FIELD_NAMES`` order, for the step *view* shows (tunatale-5i1p.5).

    The same notetype as a lesson line, no new field: ``Text`` is the step's answer
    as cloze 1, then its English where the lesson gives the step one (``.tt-pe``, as
    under each part of the cue: in the answer's bubble, hidden on the front by the
    CSS); ``Cue`` is the parts of the prompt, one row each with its play
    button and its English (:func:`_drill_cue`, layout A); ``CueAudio`` is empty
    (the takes are in the rows) and ``AnswerAudio`` plays the answer. *media* maps a part's media kind (``view.*_media``)
    to its file; a part missing from it has no ``[sound:]``. ``English`` is only
    where an exercise's item is from. No speaker: the
    bubbles show none; ``CueSpeaker`` carries the step count instead (``_step_label``). A ``choice`` step (an exercise's) is ``_choice_note_fields``.
    """
    if view.kind == CHOICE.key:
        return _choice_note_fields(view, media=media, source=source)
    for text in (view.answer, view.english):
        if any(mark in text for mark in _CLOZE_MARKS):
            raise ValueError(f"cloze syntax in a drill step's answer or its English: {text!r}")
    return [
        f"{{{{c{WHOLE_ORD}::{_esc(view.answer)}}}}}{_part_english(view.english)}",
        "",
        _step_label(view),
        _drill_cue(view, media),
        "",
        _sound(media.get(view.answer_media)),
        "",
        _where_line(view),
        "",
        "",
        "",
        _esc(source),
    ]


def _drill_cue(view: DrillView, media: dict[str, str]) -> str:
    """A drill step's cue as layout A draws it (tunatale-h0q3.105, the owner's pick): one row per part.

    Each row is the part's play button, then its text, then its English (``.tt-pe``,
    tunatale-h0q3.79) under it. The CSS hides ``.tt-pe`` on the front, so the front
    stays Cebuano, and shows it on the back, inside the cue bubble. The parts' takes
    sit in their rows rather than in ``CueAudio``: each play button is beside the
    line it plays, and both apps autoplay the front's sounds in the order the rows
    say them (a worked pair's cue, the sentence before, then the cue). The rows are:

    - a plain step: the cue;
    - a substitution: the sentence before, then ``+ cue`` (``.tt-sub``);
    - a transformation: the worked pair's ``cue``, its ``→ answer`` (a row each, so each has
      its own play button: the owner, tunatale-fcoz), then ``cue → ?`` (``.tt-sub``).
    """
    sound = lambda kind: _sound(media.get(kind)) if kind else ""  # noqa: E731
    if view.before is None:
        return _part(sound(view.cue_media), view.cue, view.cue_english)
    if view.before_cue is None:
        first = _part(sound(view.before_media), view.before, view.before_english)
        return first + _part(sound(view.cue_media), f"+ {view.cue}", view.cue_english, sub=True)
    pair = _part(sound(view.before_cue_media), view.before_cue, view.before_cue_english)
    pair += _part(sound(view.before_media), f"→ {view.before}", view.before_english)
    return pair + _part(sound(view.cue_media), f"{view.cue} → ?", view.cue_english, sub=True)


def _part(sounds: str, text: str, english: str | None, *, sub: bool = False) -> str:
    """One row of a drill's cue: its sounds, its text, and its English under it where there is one."""
    cls = "tt-part tt-sub" if sub else "tt-part"
    return f'<div class="{cls}">{sounds}<div><div>{_esc(text)}</div>{_part_english(english)}</div></div>'


def _part_english(english: str | None) -> str:
    """The English under a cue's part or under the answer, which the CSS shows on the back only."""
    return f'<div class="tt-pe">{_esc(english)}</div>' if english else ""


def _where_line(view: DrillView) -> str:
    """Where an exercise's item is from, under its English; a lesson drill has none (review R1)."""
    return f'<div class="tt-where">{_esc(view.where)}</div>' if view.where else ""


def _choice_note_fields(view: DrillView, *, media: dict[str, str], source: str) -> list[str]:
    """An exercise step's note fields (tunatale-h0q3.84): the same 12 fields, no new template.

    ``Text`` is the answer with EVERY blank as cloze 1, inside ``span.tt-fill``:
    two numbers would make two cards of a card that rotates as one. ``Cue`` is the
    question, if the step has one, then the choices; ``CueAudio`` plays only a
    question (a fill-in's sentence would say its answer). ``Speaker`` is who speaks
    to whom, ``Picture`` the line art when *media* has it (``PICTURE_MEDIA``: on
    disk, so it travels with the note), ``English`` the Key's second answer, the
    English and where the item is from, ``CueSpeaker`` the step count. Cloze
    syntax in any text is refused.
    """
    texts = (
        [p.text for p in view.parts] + list(view.choices) + [view.cue, view.also, view.who, view.english, view.where]
    )
    for text in texts:
        if any(mark in text for mark in _CLOZE_MARKS):
            raise ValueError(f"cloze syntax in an exercise step: {text!r}")
    fill = "".join(f"{{{{c{WHOLE_ORD}::{_esc(p.text)}}}}}" if p.hidden else _esc(p.text) for p in view.parts)
    question = f"<span>{_esc(view.cue)}</span>" if view.cue else ""
    choices = '<div class="tt-choices">' + "".join(f"<span>{_esc(c)}</span>" for c in view.choices) + "</div>"
    picture = media.get(PICTURE_MEDIA)
    english = (
        (f'<div class="tt-also">also {_esc(view.also)}</div>' if view.also else "")
        + _esc(view.english)
        + _where_line(view)
    )
    return [
        f'<span class="tt-fill">{fill}</span>',
        _esc(view.who),
        _step_label(view),
        question + choices,
        _sound(media.get(view.cue_media)) if view.cue_media else "",
        _sound(media.get(view.answer_media)),
        f'<img class="tt-lineart" src="{html.escape(picture)}">' if picture else "",
        english,
        "",
        "",
        "",
        _esc(source),
    ]
