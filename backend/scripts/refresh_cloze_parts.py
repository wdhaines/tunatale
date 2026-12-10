"""Put the verb parts on the inflection clozes minted before tunatale-h0q3.35.

Rewrites each such cloze's ``grammar`` (its grey hint) with its parts line and flags it,
so the next sync rebuilds the Anki note's Back Extra (``app.srs.cloze_parts``). TT
database only; back the database up before ``--apply``.

Dry run by default; ``--apply`` writes. Run from ``backend/``, once per learner::

    uv run python scripts/refresh_cloze_parts.py --db <tunatale_ceb.db>
    uv run python scripts/refresh_cloze_parts.py --db <tunatale_ceb.db> --apply
"""

from __future__ import annotations

import argparse
import sys

from app.config import settings
from app.srs.cloze_parts import refresh_cloze_parts
from app.srs.database import SRSDatabase


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--db", required=True, help="the learner's TT database (tunatale_ceb.db)")
    parser.add_argument("--language", default="ceb")
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    db = SRSDatabase(args.db, pre_migration_backup_dir=settings.migration_backup_dir)
    changes = refresh_cloze_parts(db, args.language, apply=args.apply)
    for c in changes:
        print(f"{c.row_id}\t{c.text}\t{c.old!r}\n\t-> {c.new}")
    print(f"{len(changes)} cloze(s) {'written' if args.apply else 'to write (dry run)'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
