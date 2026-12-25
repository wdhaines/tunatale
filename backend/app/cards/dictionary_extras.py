"""A card's dictionary layers as TT extras, for a deck that has no Anki behind it.

The owner's cards get the layers through Anki: the note's dictionary fields
(``vocab_notetype.DICTIONARY_FIELDS``), then the pull's ``extract_back_fields``.
A learner with no Anki has no note to pull from, so TT builds the same extras
itself, through the same profile, so a card shows the same thing either way
(tunatale-h0q3.2).
"""

from __future__ import annotations

from dataclasses import replace

from app.cards.field_map import get_profile
from app.cards.vocab_notetype import ALSO_FIELD
from app.languages import dictionary_note_fields, get_vocab_notetype
from app.models.syntactic_unit import BackField

_ALSO_SEP = "; "


def also_line(extras: tuple[BackField, ...]) -> str | None:
    """The card's Also line from its extras (the line under the word), or None when it has none."""
    return next((f.html for f in extras if f.label == ALSO_FIELD), None)


def also_keeping_same_meaning(given: str, current: str) -> str:
    """*given* (the dictionary's Also line, maybe empty) with the same-meaning parts of *current* after it.

    The Also line holds two things: the dictionary's short-form line and the pairing TT
    writes (``also: áwto``, tunatale-fau0.2). The dictionary never writes ``also: ``, so
    everything else in *current* is an older answer of the dictionary's (tunatale-fau0.6).
    """
    parts = given.split(_ALSO_SEP) if given else []
    kept = [p for p in current.split(_ALSO_SEP) if p.startswith("also: ") and p not in parts]
    return _ALSO_SEP.join([*parts, *kept])


def set_also(extras: tuple[BackField, ...], line: str) -> tuple[BackField, ...]:
    """*extras* with *line* as the Also line, in the place it has; no Also line when *line* is empty."""
    if not line:
        return tuple(f for f in extras if f.label != ALSO_FIELD)
    if also_line(extras) is None:
        return (*extras, BackField(ALSO_FIELD, line, "headword"))
    return tuple(replace(f, html=line) if f.label == ALSO_FIELD else f for f in extras)


def dictionary_extras(code: str, word: str, english: str, disambig: str = "") -> tuple[BackField, ...]:
    """The extras the pull would make for *word* / *english* / *disambig*; ``()`` when there are none."""
    vocab = get_vocab_notetype(code)
    profile = get_profile(vocab.name, code) if vocab is not None and vocab.dictionary else None
    if profile is None:
        return ()
    fields = dictionary_note_fields(code, word, english, disambig)
    return tuple(
        BackField(label=spec.label, html=fields[spec.field_name], tier=spec.tier)
        for spec in profile.back_fields
        if fields.get(spec.field_name)
    )


def note_layers_for_meaning(code: str, word: str, english: str, disambig: str = "") -> dict[str, str]:
    """The dictionary layers of a note whose meaning became *english*, by Anki field name (tunatale-fau0.10).

    Every layer is named: one this meaning does not have is "", so the old meaning's is
    cleared. Empty when the dictionary has no answer, so the note keeps what it holds.
    The Also line is not a layer; it follows its own rule (:func:`also_keeping_same_meaning`).
    """
    fields = dictionary_note_fields(code, word, english, disambig)
    if not fields.keys() - {ALSO_FIELD}:  # a short-form line comes whatever the English is: no answer about it
        return {}
    profile = get_profile(get_vocab_notetype(code).name, code)
    return {
        spec.field_name: fields.get(spec.field_name, "")
        for spec in profile.back_fields
        if spec.field_name != ALSO_FIELD
    }


def extras_for_new_meaning(
    code: str, word: str, english: str, disambig: str, current: tuple[BackField, ...]
) -> tuple[BackField, ...]:
    """A card's *current* extras once its meaning is *english*: the layers are picked again (tunatale-v7c4.5).

    What the dictionary did not write stays: extras that are not layers, ahead of
    them, and a same-meaning part of the Also line. Layers the new meaning does not
    settle are dropped, since they were the old meaning's. A language with no
    dictionary has no layers, so *current* comes back as it is.
    """
    vocab = get_vocab_notetype(code)
    if vocab is None or not vocab.dictionary:
        return current
    labels = {spec.label for spec in get_profile(vocab.name, code).back_fields}
    layers = dictionary_extras(code, word, english, disambig)
    layers = set_also(layers, also_keeping_same_meaning(also_line(layers) or "", also_line(current) or ""))
    return (*(e for e in current if e.label not in labels), *layers)
