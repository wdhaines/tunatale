"""Fingerprint a language DB's held LanGeek drawings before any live path needs them (tunatale-iiwm.15).

Run by the deploy right after the migration that adds ``media.fingerprint``
(schema v54), once per database, so the first LanGeek mint does not pay the
fill on a learner's add, a sync or the pre-stage. Idempotent: a second run
finds nothing to do.

    uv run python scripts/prewarm_image_fingerprints.py --language no \\
        [--db sqlite:///…/tunatale_no.db] [--media-dir …/media]
"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.cards.media.vocab_media import fill_langeek_fingerprints  # noqa: E402
from app.config import settings  # noqa: E402
from app.languages import resolve_language_context  # noqa: E402
from app.srs.database import SRSDatabase  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--language", required=True)
    parser.add_argument("--db", default=None, help="database URL (default: the language's configured DB)")
    parser.add_argument("--media-dir", default=None, help="media dir (default: settings.media_dir)")
    args = parser.parse_args(argv)
    db = SRSDatabase(args.db or resolve_language_context(args.language, settings).db_url)
    started = time.monotonic()
    count = fill_langeek_fingerprints(db, media_dir=Path(args.media_dir) if args.media_dir else None)
    print(f"{args.language}: fingerprinted {count} held LanGeek drawings in {time.monotonic() - started:.1f}s")
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
