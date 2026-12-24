"""A short note on a card whose word is used differently today (``modern_usage.tsv``, tunatale-h0q3.112)."""

from __future__ import annotations

from functools import cache

from app.plugins.languages.ceb.app_labels import meaning_words, table_rows


@cache
def _notes() -> dict[str, tuple[str, frozenset[str]]]:
    """word -> (its note, the English words that name the sense it is about)."""
    return {r["word"]: (r["note"], meaning_words(r["meaning"])) for r in table_rows("modern_usage.tsv")}


def modern_usage_note(word: str, english: str) -> str | None:
    """What today's Cebuano does differently from Wolff's, or None: no row, or *english* is another sense."""
    note, sense = _notes().get(word.strip().casefold(), (None, frozenset()))
    return note if sense & meaning_words(english) else None
