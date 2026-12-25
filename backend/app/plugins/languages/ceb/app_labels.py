"""The line under a card's word that says where the app uses it (``app_labels.tsv``, tunatale-iiwm.18)."""

from __future__ import annotations

import csv
import re
from functools import cache
from pathlib import Path

_DATA = Path(__file__).parent / "data"
#: English words that say nothing about which sense a card teaches.
_SMALL = frozenset({"a", "an", "the", "to", "of", "be", "is", "in", "on"})


def table_rows(name: str) -> list[dict[str, str]]:
    """The rows of a tab-separated data file with ``#`` comments."""
    with open(_DATA / name, encoding="utf-8") as fh:
        return list(csv.DictReader((line for line in fh if not line.startswith("#")), delimiter="\t"))


@cache
def _labels() -> dict[str, tuple[str, frozenset[str]]]:
    """word -> (its line, the words of the English its app card teaches)."""
    taught = {r["text"]: meaning_words(r["english"]) for r in table_rows("ui_cards.tsv")}
    return {
        r["word"]: (f"in the app: {r['label']} ({r['english']})", taught[r["word"]])
        for r in table_rows("app_labels.tsv")
    }


def meaning_words(text: str) -> frozenset[str]:
    """The words of an English gloss that say which sense it is."""
    return frozenset(re.findall(r"[a-z]+", text.lower())) - _SMALL


def app_label_line(word: str, english: str) -> str | None:
    """``in the app: Ipakita (Show)`` for *word*'s card, or None: no row, or *english* is another sense."""
    line, taught = _labels().get(word.strip().casefold(), (None, frozenset()))
    return line if taught & meaning_words(english) else None
