"""What a "TT Sentence" note holds for a row: one assembly, for sync and the Review card (tunatale-h0q3.81).

``sentence_note`` builds the fields from a line's cards or a drill's step; this
module gathers what those builders are handed: which take is the cue and the
answer, which of a drill's clips and picture are on disk, which step a drill is
on. Sync writes the result into the note, and the Review payload serves the same
fields, so TT draws the card Anki draws.

Never reads the Anki collection: the Review payload calls this on the request
path (``anki-safety-core.md``). A line's cloze numbers are the caller's: sync
reads the note's cards for them; the Review card takes ``anki_ord`` from TT's own
rows (``review_note``).
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from app.cards.pitch_line import media_name
from app.cards.sentence_notetype import FIELD_NAMES
from app.models.srs_item import Direction, SRSItem
from app.srs.drill_card import DrillCard, drill_card
from app.srs.sentence_card import SentenceCard, cue_before_kind, sentence_card, sibling_group
from app.srs.sentence_note import (
    PICTURE_MEDIA,
    cloze_ords,
    drill_note_fields,
    drill_source_label,
    sentence_note_fields,
    source_label,
)

#: ``NoteParts.missing`` for a line with no answer take.
NO_ANSWER_TAKE = "answer"


@dataclass(frozen=True)
class NoteParts:
    """A note's fields in ``FIELD_NAMES`` order, the media files they name, and the parts left out.

    ``missing`` holds each part written without its file: a drill clip's media
    kind, ``PICTURE_MEDIA``, or ``NO_ANSWER_TAKE`` for a line. Sync logs them; the
    Review card has nothing to add.
    """

    fields: list[str]
    media: list[str]
    missing: tuple[str, ...] = ()


def line_note_parts(db, row_ids: list[int], cards: list[SentenceCard], ords: dict[str, int]) -> NoteParts:
    """A line's note, for its rows *row_ids* (one per card of *cards*) numbered *ords*.

    The takes are the lesson's own, attached to the line's rows as media when the
    cards were made (never synthesized here: the lesson already paid for them on a
    metered voice). Any row of the line carries the same takes.
    """
    cue_audio = next((a for c in row_ids if (a := db.get_media_filename(c, "audio_cue"))), None)
    answer_audio = next((a for c in row_ids if (a := db.get_sentence_audio_filename(c))), None)
    pitch = media_name(cards[0].pitch) if cards[0].pitch else None
    cue = cards[0].cue
    before = [
        next((a for c in row_ids if (a := db.get_media_filename(c, cue_before_kind(k)))), None)
        for k in range(1, len(cue.before) + 1 if cue is not None else 1)
    ]
    fields = sentence_note_fields(
        cards,
        cue_audio=cue_audio,
        answer_audio=answer_audio,
        source=source_label(cards[0]),
        ords=ords,
        pitch=pitch,
        cue_before_audio=before,
    )
    media = [m for m in (*before, cue_audio, answer_audio, cards[0].picture, pitch) if m]
    return NoteParts(fields, media, () if answer_audio else (NO_ANSWER_TAKE,))


def drill_note_parts(db, row_id: int, drill: DrillCard, media_dir: Path) -> NoteParts:
    """A drill note at the step its passed steps call for (h0q3.73).

    A part whose file is not in *media_dir* (TT's media dir) is left out and named
    in ``missing``: the note must not name a file the phone never gets.
    """
    view = drill.view(db.count_steps_passed(row_id))
    media: dict[str, str] = {}
    missing: list[str] = []
    for kind in (view.before_cue_media, view.before_media, view.cue_media, view.answer_media):
        if kind is None:
            continue
        name = db.get_media_filename(row_id, kind)
        if name is not None and (media_dir / name).exists():
            media[kind] = name
        else:
            missing.append(kind)
    if view.picture:
        if (media_dir / view.picture).exists():
            media[PICTURE_MEDIA] = view.picture
        else:
            missing.append(PICTURE_MEDIA)
    fields = drill_note_fields(view, media=media, source=drill_source_label(drill))
    return NoteParts(fields, list(media.values()), tuple(missing))


def review_note(db, row_id: int, item: SRSItem, media_dir: Path) -> dict | None:
    """The note the Review card draws for *item*: ``{"fields": {name: html}, "ord": n}``; None for other cards.

    A drill note has one card (ord 0). A line's cards are numbered from TT's own
    rows: a row's ``anki_ord`` (written by every pull) keeps its number, and the
    rest are numbered as the next sync would (``cloze_ords``). The rows are the
    line's rows on this row's note, and those not on a note yet, which the next
    sync adds to it. A row whose note cannot be built (``ValueError``: the sync
    holds it too) has none, and the Review card draws it as a plain cloze.
    """
    unit = item.syntactic_unit
    drill = drill_card(unit)
    if drill is not None:
        try:
            return _payload(drill_note_parts(db, row_id, drill, media_dir), 0)
        except ValueError:
            return None
    card = sentence_card(unit)
    if card is None:
        return None
    group = sibling_group(unit)
    rows = [(i, c) for _, i, c in db.list_sibling_rows(group) if i.anki_note_id in (None, item.anki_note_id)]
    if not any(c == row_id for _, c in rows):
        rows = [(item, row_id)]  # a row minted before sibling groups: its line is itself
    cards = [sentence_card(i.syntactic_unit) for i, _ in rows]
    taken = {}
    for c, (i, _) in zip(cards, rows, strict=True):
        ds = i.directions.get(Direction.PRODUCTION)
        if ds is not None and ds.anki_ord is not None:
            taken[c.key] = ds.anki_ord + 1
    try:
        ords = cloze_ords(cards, taken, max(taken.values(), default=0))
        parts = line_note_parts(db, [c for _, c in rows], cards, ords)
    except ValueError:
        return None
    return _payload(parts, ords[card.key] - 1)


def _payload(parts: NoteParts, ord_: int) -> dict:
    return {"fields": dict(zip(FIELD_NAMES, parts.fields, strict=True)), "ord": ord_}
