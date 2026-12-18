"""A deterministic corpus of Cebuano words for differential tests of the Wolff lexicon (tunatale-ote1).

Design: .beads-tasks/briefs/design-lexicon-off-heap-2026-12.md § Corpus for the oracles.
Three sources, each (word, english, lemma):

- every sub-entry's Wolff and Handbook spellings, with its first sense's gloss as the English;
- the surfaces ``affixes.generate`` makes for a seeded sample of verb roots and the affixes
  their class formula licenses;
- the UI catalog's words, with their glosses.

:func:`outputs` gives every public method's answer for one row, as text, so that two
lexicons (before and after a change, or built two ways) can be compared row by row.
"""

from __future__ import annotations

import json
import random
from collections.abc import Iterator
from pathlib import Path

from app.plugins.languages.ceb import affixes
from app.plugins.languages.ceb.wolff_cards import WolffLexicon

Row = tuple[str, str, str]

_UI_CATALOG = Path(affixes.__file__).resolve().parent / "data" / "ui_catalog.json"


def _first_gloss(form: dict) -> str:
    return form["senses"][0]["gloss"] if form["senses"] else ""


def form_rows(lex: WolffLexicon) -> Iterator[Row]:
    """Every sub-entry's spellings, glossed by its first sense, with the entry's first head as lemma."""
    for rec in lex.entries:
        lemma = rec["heads"][0]
        for form in rec["forms"]:
            english = _first_gloss(form)
            for spelling in dict.fromkeys(s for s in (form["wolff"], form["hb"]) if s):
                yield spelling, english, lemma


def generated_rows(lex: WolffLexicon, roots: int, seed: int = 0) -> Iterator[Row]:
    """Affixed forms of *roots* verb roots picked by *seed*: every licensed affix, every surface."""
    verbs = [
        (rec["heads"][0], sense)
        for rec in lex.entries
        for sense in rec["forms"][0]["senses"][:1]
        if sense["pos"] == "v" and sense["cls"]
    ]
    for root, sense in random.Random(seed).sample(verbs, min(roots, len(verbs))):
        for affix in sorted(affixes.class_affixes(sense["cls"])):
            for cand in affixes.generate(root, affix):
                yield affixes.strip_marks(cand.surface), sense["gloss"], root


def ui_rows() -> Iterator[Row]:
    """The UI catalog's words, as the label switch reads them."""
    catalog = json.loads(_UI_CATALOG.read_text(encoding="utf-8"))
    for entry in catalog["messages"].values():
        for word in entry["words"]:
            if word.get("source") == "wolff":
                yield word["form"].lower(), word.get("gloss", ""), word["lemma"]


def corpus(lex: WolffLexicon, *, every: int = 1, roots: int = 200, ui_every: int = 1, seed: int = 0) -> list[Row]:
    """The three sources, de-duplicated in order; *every* and *ui_every* keep one sub-entry
    spelling and one UI word in that many (each row costs ~10 ms on a cold decoder)."""
    forms = list(form_rows(lex))[::every]
    ui = list(dict.fromkeys(ui_rows()))[::ui_every]
    return list(dict.fromkeys([*forms, *generated_rows(lex, roots, seed), *ui]))


def outputs(lex: WolffLexicon, row: Row) -> tuple[str, ...]:
    """Every public method's answer for *row*, as text; an exception is an answer too."""
    word, english, lemma = row
    calls = (
        lambda: lex.parts_line(word, english),
        lambda: lex.parts_line(word, english, root_rows=False),
        lambda: lex.lemma_parts_line(word, lemma, english),
        lambda: lex.chart_place(word, english),
        lambda: lex.card_fields(word, english),
        lambda: lex.surfaces(word),
        lambda: lex.by_rule(word, english),
        lambda: lex.prefix(word),
        lambda: lex.short_gloss(word),
        lambda: lex.full_form(word, english),
        lambda: lex.match(word, english),
    )
    out = []
    for call in calls:
        try:
            out.append(repr(call()))
        except Exception as exc:  # noqa: BLE001 — a raise is part of the behaviour compared
            out.append(f"raised {type(exc).__name__}: {exc}")
    return tuple(out)
