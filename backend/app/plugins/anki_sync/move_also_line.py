"""Move the Also line off the recognition front onto the back, in every notetype that has it (tunatale-dqsl).

Owner, 2026-12-21: on the front the line often gives the answer away. The front keeps only
a line the field marks (``vocab_notetype.mark_same_front``), which the sync's
``mark_same_fronts`` phase gives to a card whose front another live card shares.

- The recognition front's block becomes ``ALSO_FRONT_BLOCK``.
- The recognition back gains the line under the answer. The imported frequency deck's back
  writes the word, and so the line, itself: it stays as it is.
- The CSS gains ``ALSO_FRONT_CSS``. TT's own notetypes end up as ``create_vocab_notetype`` builds them.

Everything is planned before the first write, so a template this cannot read raises and
nothing is written. Data-only, as ``refresh_sentence_notetype`` is: template text and CSS
sync incrementally, so ``col.scm`` stays and no full upload is needed. Idempotent.

⚠️ Defaults to ``settings.tt_collection_path``, the collection live peer-sync pushes from.
Run it there, then sync; the phone and the desktop receive it at their next sync.

    uv run python -m app.plugins.anki_sync.move_also_line --dry-run
    uv run python -m app.plugins.anki_sync.move_also_line
"""

from __future__ import annotations

import argparse
import sqlite3
import sys
import time
from pathlib import Path

from app.cards.vocab_notetype import ALSO_BLOCK, ALSO_FRONT_BLOCK, ALSO_FRONT_CSS, with_also_on_the_back
from app.config import settings
from app.plugins.anki_sync.add_also_field import AlsoTarget, also_targets
from app.plugins.anki_sync.safety import safe_open
from app.srs.anki_mirror.protobuf_wire import find_len_field, pb_replace_or_insert_len

_QFMT, _AFMT, _CSS = 1, 2, 3  # TemplateConfig q_format / a_format; NotetypeConfig css


def _text(config: bytes, field: int) -> str:
    return (find_len_field(config, field) or b"").decode()


def _plan(conn: sqlite3.Connection, target: AlsoTarget) -> tuple[int, bytes, bytes] | str:
    """``(notetype id, its config, its recognition template's config)`` to write, or ``"absent"`` / ``"current"``."""
    row = conn.execute("SELECT id, config FROM notetypes WHERE name = ?", (target.name,)).fetchone()
    if row is None:
        return "absent"
    mid, notetype = row[0], bytes(row[1] or b"")
    template = bytes(conn.execute("SELECT config FROM templates WHERE ntid = ? AND ord = 0", (mid,)).fetchone()[0])
    front, back = _text(template, _QFMT), _text(template, _AFMT)
    if front.count(ALSO_FRONT_BLOCK) == 1 and ALSO_BLOCK not in front:
        return "current"
    if front.count(ALSO_BLOCK) != 1:
        raise ValueError(
            f"{target.name!r} does not write the Also line exactly once on its recognition front: {front!r}"
        )
    front = front.replace(ALSO_BLOCK, ALSO_FRONT_BLOCK)
    if ALSO_BLOCK not in back:
        back = with_also_on_the_back(back)
    template = pb_replace_or_insert_len(template, _QFMT, front.encode())
    template = pb_replace_or_insert_len(template, _AFMT, back.encode())
    css = _text(notetype, _CSS) + ALSO_FRONT_CSS
    return mid, pb_replace_or_insert_len(notetype, _CSS, css.encode()), template


def move_also_line(conn: sqlite3.Connection, *, now_ms: int | None = None, dry_run: bool = False) -> dict[str, str]:
    """Move the line in every notetype in *conn*. Returns ``{name: "moved" | "current" | "absent"}``.

    The caller owns the ``safe_open`` envelope; this commits its own transaction.
    """
    plans = {t.name: _plan(conn, t) for t in also_targets()}
    work = [p for p in plans.values() if not isinstance(p, str)]
    status = {name: p if isinstance(p, str) else "moved" for name, p in plans.items()}
    if dry_run or not work:
        return status
    now_ms = now_ms if now_ms is not None else int(time.time() * 1000)
    now_ts = now_ms // 1000
    for mid, notetype, template in work:
        conn.execute(
            "UPDATE templates SET config = ?, mtime_secs = ?, usn = -1 WHERE ntid = ? AND ord = 0",
            (template, now_ts, mid),
        )
        conn.execute("UPDATE notetypes SET config = ?, mtime_secs = ?, usn = -1 WHERE id = ?", (notetype, now_ts, mid))
    conn.execute("UPDATE col SET mod = ?", (now_ms,))  # NOT scm (data-only), NOT usn (Layer 61)
    conn.commit()
    return status


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--collection", type=Path, default=None, help="default: settings.tt_collection_path")
    parser.add_argument("--backup-dir", type=Path, default=None, help="default: settings.anki_backup_dir")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)
    path = args.collection or settings.tt_collection_path
    print(f"collection: {path}", flush=True)
    with safe_open(path, backup_dir=args.backup_dir or settings.anki_backup_dir, mode="rw") as ctx:
        result = move_also_line(ctx.conn, dry_run=args.dry_run)
    for name, status in result.items():
        print(f"{'[DRY RUN] ' if args.dry_run else ''}{name!r}: {status}", flush=True)
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
