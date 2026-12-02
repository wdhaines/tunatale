"""Flag every linked lesson line whose cue its own speaker said, so the next sync rebuilds its note (tunatale-h0q3.80).

The "TT Sentence" note now marks such a cue (``.tt-same`` in ``CueSpeaker``), which
the CSS reads to put one person's two lines on one side. A note is rebuilt from its
line only when one of the line's rows carries a flag, so the notes minted before
the change keep the old field until something flags them. This flags one row per
line (any flag rebuilds the whole note: ``AnkiSync._push_sentence_line``). TT
database only; the sync does the Anki write. Run the CSS refresh too
(``app.plugins.anki_sync.refresh_sentence_notetype``), or the marker shows nothing.

Dry run by default; ``--apply`` writes. Run from ``backend/``::

    uv run python scripts/flag_same_speaker_lines.py --language ceb
    uv run python scripts/flag_same_speaker_lines.py --language ceb --db <path> --apply
"""

from __future__ import annotations

import argparse
import sys

from app.config import settings
from app.languages import resolve_db_path
from app.srs.database import SRSDatabase
from app.srs.drill_card import is_drill_key
from app.srs.sentence_card import sentence_card


def same_speaker_lines(db: SRSDatabase) -> dict[str, str]:
    """``{line key: guid of one linked row}`` for each line whose cue is by the line's own speaker."""
    found: dict[str, str] = {}
    for line in sorted(set(db.sibling_groups().values())):
        if is_drill_key(line):
            continue
        for guid, item, _ in db.list_sibling_rows(line):
            card = sentence_card(item.syntactic_unit)
            if item.anki_note_id is None or card is None or card.cue is None:
                continue
            if card.cue.speaker and card.cue.speaker == card.speaker:
                found[line] = guid
                break
    return found


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--language", required=True)
    ap.add_argument("--db", default=None, help="the learner's database (default: the configured one for --language)")
    ap.add_argument("--apply", action="store_true", help="write the flags (default: dry run)")
    args = ap.parse_args(argv)
    db_path = args.db or str(resolve_db_path(args.language, settings))
    db = SRSDatabase(db_path, pre_migration_backup_dir=settings.migration_backup_dir)
    lines = same_speaker_lines(db)
    for line, guid in lines.items():
        print(f"{line}\t{guid}")
        if args.apply:
            db.add_dirty_field(guid, "card_data")
    print(f"{len(lines)} lines {'flagged' if args.apply else 'would be flagged (dry run)'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
