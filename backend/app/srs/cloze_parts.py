"""Put the verb parts on the inflection clozes minted before tunatale-h0q3.35.

A cloze minted since carries its parts line in ``grammar`` from the start
(``function_words.inflection_cloze_grammar``). One minted before carries the old hint
(``adto · go`` on a contrast card, ``uban — mag-: will do`` on an Inflect cloze). This
rewrites the field where the language's dictionary reads the word, root by the cloze's
lemma, and flags it: the next ``sync_push`` rebuilds the note's Back Extra, so the
collection is written by sync alone. A cloze the dictionary does not read keeps its hint.

TT database only. Run per learner with ``scripts/refresh_cloze_parts.py``.
"""

from __future__ import annotations

import html
from typing import NamedTuple

from app.languages import cloze_parts_line
from app.srs.database import SRSDatabase


class GrammarChange(NamedTuple):
    row_id: int
    text: str
    old: str
    new: str


def refresh_cloze_parts(db: SRSDatabase, language_code: str, *, apply: bool) -> list[GrammarChange]:
    """The inflection clozes whose hint becomes their parts line; written when *apply*."""
    with db._get_conn() as conn:
        rows = conn.execute(
            "SELECT id, text, lemma, translation, grammar FROM collocations "
            "WHERE card_type = 'cloze' AND disambig_key LIKE 'morph:%' ORDER BY id"
        ).fetchall()
    changes = []
    for row in rows:
        line = cloze_parts_line(language_code, row["text"], row["lemma"] or "", row["translation"] or "")
        new = html.escape(line, quote=False) if line else None
        if new is not None and new != (row["grammar"] or ""):
            changes.append(GrammarChange(row["id"], row["text"], row["grammar"] or "", new))
    if apply:
        for change in changes:
            db.set_grammar(change.row_id, change.new)
    return changes
