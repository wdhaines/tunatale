"""Give a learner's TT deck, which has no Anki, its dictionary layers (tunatale-h0q3.2).

The owner's Cebuano cards get Wolff's spelling and layers through Anki
(``app.plugins.anki_sync.backfill_dictionary_fields``). A learner with no Anki
(user 2) has no note to pull them from, so this writes the extras into their TT
DB directly, through ``app.cards.dictionary_extras``: the same extras the pull
would make.

- Dry run by default; ``--apply`` first copies the DB to ``<db>.pre-h0q32-<stamp>``.
- Never overwrites unless ``--refresh``: then layers the dictionary now gives
  differently are replaced. Other extras on a card are always kept, ahead of the layers,
  and so is a same-meaning line ("also: áwto", tunatale-fau0.2) on the Also layer, which
  the dictionary does not give (tunatale-hzkt).
- Refuses a DB with any card linked to Anki: there the pull owns extras.

Run on the live side with the live instance's env (see docs/deployment.md):
    .venv/bin/python scripts/backfill_dictionary_extras.py --db data/users/2/tunatale_ceb.db --language ceb [--apply]
"""

from __future__ import annotations

import argparse
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

from app.cards.dictionary_extras import dictionary_extras
from app.cards.field_map import get_profile
from app.cards.vocab_notetype import ALSO_FIELD
from app.languages import get_vocab_notetype
from app.srs.database import SRSDatabase
from app.srs.db_collocations import _with_also_line


def _backup(path: Path) -> Path:
    dest = path.with_name(f"{path.name}.pre-h0q32-{datetime.now().strftime('%Y%m%dT%H%M%S')}")
    src, dst = sqlite3.connect(str(path)), sqlite3.connect(str(dest))
    try:
        src.backup(dst)
    finally:
        src.close()
        dst.close()
    return dest


def _same_meaning_lines(extras) -> list[str]:
    """The "also: ..." parts of *extras*' Also line: the same-meaning pairing, never a dictionary layer."""
    also = next((f.html for f in extras if f.label == ALSO_FIELD), "")
    return [part for part in also.split("; ") if part.startswith("also: ")]


def _keeping_same_meaning(layers, extras):
    for line in _same_meaning_lines(extras):
        layers = _with_also_line(layers, line)
    return layers


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--db", required=True, type=Path, help="The learner's TT DB file")
    parser.add_argument("--language", required=True, help="Language code (e.g. ceb)")
    parser.add_argument("--apply", action="store_true", help="Write; without it this is a dry run")
    parser.add_argument(
        "--refresh", action="store_true", help="Also replace layers the dictionary now gives differently"
    )
    args = parser.parse_args(argv)

    vocab = get_vocab_notetype(args.language)
    if vocab is None or not vocab.dictionary:
        print(f"Language {args.language!r} has no dictionary layers", file=sys.stderr)
        return 1
    if not args.db.is_file():
        print(f"{args.db} not found", file=sys.stderr)
        return 1
    db = SRSDatabase(str(args.db))
    try:
        rows = db.list_vocab_for_extras(args.language)
        if any(r.anki_note_id is not None for r in rows):
            print(
                f"{args.db} has cards linked to Anki: their layers come through Anki, not this script", file=sys.stderr
            )
            return 1
        labels = {spec.label for spec in get_profile(vocab.name, args.language).back_fields}
        plan, refresh, misses, already = [], [], [], 0
        for row in rows:
            layers = dictionary_extras(args.language, row.text, row.translation, row.disambig_key)
            others = tuple(e for e in row.extras if e.label not in labels)
            if not layers:
                misses.append(row)
            elif len(others) == len(row.extras):
                plan.append((row, (*row.extras, *layers)))
            elif args.refresh and row.extras != (fresh := (*others, *_keeping_same_meaning(layers, row.extras))):
                refresh.append((row, fresh))
            else:
                already += 1
        if args.apply and (plan or refresh):
            print(f"Backed up to {_backup(args.db)}", flush=True)
            for row, extras in plan + refresh:
                db.set_extras(row.id, extras)
    finally:
        db.close()

    tag, verb = ("[DONE]", "filled") if args.apply else ("[DRY RUN]", "would fill")
    print(
        f"{tag} {args.db}: {verb} {len(plan)} cards; refreshed {len(refresh)}; {already} already have them; "
        f"{len(misses)} not settled by the dictionary:"
    )
    for row in misses:
        print(f"  {row.text}\t{row.translation}")
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
