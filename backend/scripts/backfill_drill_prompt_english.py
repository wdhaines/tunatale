"""Give each minted affix drill card its prompt's English (tunatale-h0q3.79).

An affix drill card is frozen at mint (``app.srs.affix_drill_card``), so a card
minted before h0q3.79 has no ``model_english`` and no ``cue_english`` and its back
shows only the answer's English. This rebuilds the card's chain from the card's own
roots (root A from the model, root C from the step whose cue is a root), refuses
unless every rebuilt step's cue, answer and English equal the stored ones, and then
copies only the two English fields across. Nothing else on the row moves.

The write is ``rewrite_lesson_rows`` with the row flagged, so the next push
rebuilds the note's back (the Anki side is sync's job). TT database only.

Dry run by default; ``--apply`` writes. Run from ``backend/``, once per learner::

    uv run python scripts/backfill_drill_prompt_english.py --db <tunatale_ceb.db>
    uv run python scripts/backfill_drill_prompt_english.py --db <tunatale_ceb.db> --apply
"""

from __future__ import annotations

import argparse
import sys
from dataclasses import replace

from app.config import settings
from app.generation.grammar_lesson import find_pattern
from app.plugins.languages.ceb import affix_patterns as ap
from app.srs.database import SRSDatabase
from app.srs.drill_card import DrillCard, drill_card

_PREFIX = "sent:affix-"


def _rebuilt(card: DrillCard, code: str) -> DrillCard | None:
    """*card* with its chain's English, or ``None`` when its chain cannot be rebuilt exactly."""
    pattern = find_pattern(code, card.card_set.removeprefix("affix-"))
    frames = ap._CHAINS.get(pattern.key) if pattern is not None else None
    if frames is None:
        return None
    roots = [s.cue for s in card.steps if s.cue not in ap._CUE_GLOSSES]
    a = next(
        (
            r
            for r in ap.chain_roots(pattern)
            if (w := ap._worded(r, pattern, ap.GLOSSES_PATH)) and ap._say(*frames[0][:2], w)[0] == card.model
        ),
        None,
    )
    if a is None or len(roots) != 1:
        return None
    chain = ap.pattern_chain(pattern, [a], lambda root: root == roots[0])
    if chain is None or chain.model != card.model:
        return None
    if [(s.cue, s.answer, s.english) for s in chain.steps] != [(s.cue, s.answer, s.english) for s in card.steps]:
        return None
    steps = tuple(replace(s, cue_english=c.cue_english) for s, c in zip(card.steps, chain.steps, strict=True))
    return replace(card, model_english=chain.english, steps=steps)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--db", required=True, help="the learner's TT database (tunatale_ceb.db)")
    parser.add_argument("--language", default="ceb")
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    db = SRSDatabase(args.db, pre_migration_backup_dir=settings.migration_backup_dir)
    with db._get_conn() as conn:
        rows = conn.execute(
            "SELECT id FROM collocations WHERE disambig_key LIKE ? ORDER BY id", (f"{_PREFIX}%",)
        ).fetchall()
    updates, failed = [], 0
    for (row_id,) in rows:
        _, item, _ = db.get_collocation_by_id(row_id)
        card = drill_card(item.syntactic_unit)
        fixed = _rebuilt(card, args.language) if card is not None else None
        if fixed is None:
            print(f"{row_id}\t{item.syntactic_unit.disambig_key}\tREFUSED: the chain does not rebuild exactly")
            failed += 1
            continue
        if fixed == card:
            print(f"{row_id}\t{card.key}\talready has it")
            continue
        print(f"{row_id}\t{card.key}\tmodel: {fixed.model} | {fixed.model_english}")
        for s in fixed.steps:
            print(f"\t+ {s.cue} | {s.cue_english}")
        updates.append((row_id, fixed.unit(), True))
    if args.apply and updates:
        db.rewrite_lesson_rows(updates, {})
    print(f"{len(updates)} row(s) {'written' if args.apply else 'to write (dry run)'}, {failed} refused")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
