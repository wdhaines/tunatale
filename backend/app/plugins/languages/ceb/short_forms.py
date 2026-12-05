"""Short forms, a first-class concept in Cebuano (tunatale-0rlg, the owner 2026-10-29).

Every word in a short/long pair says so on one line, the card's ``Short form``
field. One rule decides how many cards a pair has: interchangeable forms share a
card (``dili`` and ``di``), and that card names its short form (or, where writers use
the short form so it is the card, its long form: ``bay`` names ``abáy``); a short form with
its own grammar has its own card (the pronoun clitics, Wolff, Beginning Cebuano
3 B 4), and that card names the word it shortens, while the long word names it
back.

The pairs come from two tables: ``spelling_variants.tsv`` (``kind`` short or long)
the pronoun table's ``short_forms`` and the
demonstratives' (``spatial.json``, tunatale-tofg.19). The marks are Wolff's: a pair spelled as
one comma front comes back marked ('dili, di' -> 'dílì, dì').
"""

from __future__ import annotations

import csv
from functools import lru_cache
from pathlib import Path

from app.cards.pronoun_picture import load_senses, load_short_forms, shared_card_senses
from app.cards.spatial_picture import load_spatial_second_senses, load_spatial_short_forms
from app.languages import ShortFormPair

_CODE = "ceb"
_VARIANTS = Path(__file__).parent / "data" / "spelling_variants.tsv"


@lru_cache(maxsize=1)
def _variant_rows() -> tuple[dict[str, str], ...]:
    with open(_VARIANTS, encoding="utf-8") as fh:
        return tuple(csv.DictReader((line for line in fh if not line.startswith("#")), delimiter="\t"))


@lru_cache(maxsize=1)
def _short_cards() -> frozenset[str]:
    """The kind=long rows' main spellings: a short form that is its shared card (bay, not abay)."""
    return frozenset(row["main"] for row in _variant_rows() if row["kind"] == "long")


@lru_cache(maxsize=1)
def short_form_pairs() -> tuple[ShortFormPair, ...]:
    """Every pair: the shared cards' from the spelling table, then the pronouns' own."""
    rows = _variant_rows()
    shared = [
        ShortFormPair(short=row["variant"], long=row["main"], shares_card=True)
        if row["kind"] == "short"
        else ShortFormPair(short=row["main"], long=row["variant"], shares_card=True)
        for row in rows
        if row["kind"] in ("short", "long")
    ]
    merged = shared_card_senses(_CODE)
    own = [
        ShortFormPair(
            short=short, long=long, shares_card=(short, short_key) in merged, short_key=short_key, long_key=long_key
        )
        for short, short_key, long, long_key in (*load_short_forms(_CODE), *load_spatial_short_forms(_CODE))
    ]
    return (*shared, *own)


def _marked(pair: ShortFormPair, english: str) -> tuple[str, str]:
    """``(long, short)`` with Wolff's marks; as the table spells them when he does not settle the pair."""
    from app.plugins.languages.ceb.wolff_cards import Miss, load_lexicon

    fields = load_lexicon().card_fields(f"{pair.long}, {pair.short}", english)
    parts = () if isinstance(fields, Miss) else tuple(p.strip() for p in fields.spelling.split(","))
    return (parts[0], parts[1]) if len(parts) == 2 and all(parts) else (pair.long, pair.short)


def short_form_line(word: str, english: str, disambig: str = "") -> str | None:
    """What the card ``(word, disambig)`` says about its partner, or None when it is in no pair.

    A comma front ('dili, di', not yet renamed) is its long form. A key that names
    no second sense, such as a word class a deck put in the field, is the word's
    own sense.
    """
    text = word.split(",")[0].strip().casefold()
    key = disambig.strip()
    if (text, key) not in load_senses(_CODE) and (text, key) not in load_spatial_second_senses(_CODE):
        key = ""
    for pair in short_form_pairs():
        if (pair.long, pair.long_key) == (text, key):
            return f"short form: {_marked(pair, english)[1]}"
    for pair in short_form_pairs():
        if (not pair.shares_card or pair.short in _short_cards()) and (pair.short, pair.short_key) == (text, key):
            return f"short for {_marked(pair, english)[0]}"
    if any(text in (pair.short, pair.long) for pair in short_form_pairs()):
        return None  # the tables settle this word: a shared card's short form says nothing
    return _wolff_pointer(text, english)


def _wolff_pointer(text: str, english: str) -> str | None:
    """Wolff's own 'short for' pointer for a word the tables do not pair (tunatale-iiwm.11).

    Only the short side: Wolff lists a short form under its full word for hundreds of
    entries, and naming them back is a separate call for the owner.
    """
    from app.plugins.languages.ceb.wolff_cards import load_lexicon

    full = load_lexicon().full_form(text, english)
    return f"short for {full}" if full else None
