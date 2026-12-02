"""One ``Also`` field in every vocab notetype that shows a line under the word (tunatale-fau0.1).

The line holds a word's other form or same-meaning partner (``also: sein``) and
Cebuano's short/long partner (``short form: dì``). Design:
.beads-tasks/briefs/design-same-answer-words-2026-12.md § The field.

- A TT notetype whose field is still ``Short form`` (live Cebuano) has it
  RENAMED, its template block and CSS rule rewritten in place. No note changes:
  every value stays byte-identical, and so do ``notes.usn`` and ``notes.mod``.
- Any other target gains ``Also`` as its LAST field, so no ord moves, with the
  block written once right after the word on every side that writes the word.
  For TT's own notetypes the result is exactly what ``create_vocab_notetype``
  builds today. The imported frequency deck has its own layout, so its anchor is
  the word field closing its ``</div>``, and every side naming the word must
  hold that anchor exactly once.

Every change is planned before the first write, so a template this cannot read
raises and nothing is written to any notetype. All of it is ONE schema change:
``col.scm`` is bumped once, and AnkiWeb then demands one full upload. Workflow
(``.claude/rules/anki-sync.md``):

1. Sync every device first (phone, TT, then desktop Anki), so nothing is stranded
   on a device the full sync will overwrite.
2. Quit Anki (this tool needs exclusive write access via ``safe_open``).
3. ``uv run python -m app.plugins.anki_sync.add_also_field`` (``--dry-run`` first).
4. Open Anki → File → Sync → **Upload to AnkiWeb**.
5. After Anki closes again: ``uv run python -m app.plugins.anki_sync.normalize_usns``.
6. Re-anchor TT's own sync mirror (download-only)::

       uv run python -m app.plugins.anki_sync.sync_orchestrator --bootstrap

   Without it the next peer-sync aborts with ``FULL_SYNC (required=2)``.
7. Every other device (the phone) must choose **Download** at its next sync.

Idempotent: once every target has the field, a re-run changes nothing and bumps nothing.

Usage:
    uv run python -m app.plugins.anki_sync.add_also_field [--dry-run]
"""

from __future__ import annotations

import argparse
import re
import sqlite3
import time
from dataclasses import dataclass
from pathlib import Path

from app.cards.field_map import profiles_carrying
from app.cards.vocab_notetype import (
    ALSO_BLOCK,
    ALSO_CSS,
    ALSO_FIELD,
    LEGACY_SHORT_FORM_BLOCK,
    LEGACY_SHORT_FORM_CSS,
    LEGACY_SHORT_FORM_FIELD,
    SPELLING_BLOCK,
    VocabNotetype,
    build_field_config,
)
from app.config import settings
from app.languages import all_vocab_notetypes
from app.plugins.anki_sync.safety import safe_open
from app.srs.anki_mirror.protobuf_wire import find_len_field, pb_replace_or_insert_len

_FIELD_SEP = "\x1f"
# Protobuf field numbers: TemplateConfig q_format / a_format; NotetypeConfig css.
_QFMT, _AFMT, _CSS = 1, 2, 3


@dataclass(frozen=True)
class AlsoTarget:
    """A notetype that carries the Also line: TT's own (``vocab``) or an imported deck's."""

    name: str
    l2_field: str
    vocab: VocabNotetype | None = None

    def anchor(self) -> re.Pattern[str]:
        """Where the line goes: right after the word as this notetype writes it."""
        if self.vocab is not None:
            under = self.vocab.word_div + (SPELLING_BLOCK if self.vocab.dictionary else "")
            return re.compile(re.escape(under))
        # The imported deck bolds the word inside its own div (``<b>{{Norwegian word}}</b></div>``).
        return re.compile(re.escape("{{" + self.l2_field + "}}") + r"</b>\s*</div>")


def also_targets() -> list[AlsoTarget]:
    """Every notetype that should carry the Also field: TT's vocab notetypes that declare it,
    then each imported notetype whose profile reads it."""
    vocab = [AlsoTarget(v.name, v.l2_field, v) for v in all_vocab_notetypes() if v.also]
    tt_names = {t.name for t in vocab}
    imported = [
        AlsoTarget(name, profile.l2) for name, profile in profiles_carrying(ALSO_FIELD).items() if name not in tt_names
    ]
    return vocab + imported


@dataclass(frozen=True)
class _Plan:
    mid: int
    action: str  # "renamed" | "appended"
    ord_count: int
    templates: list[tuple[int, bytes]]
    notetype_config: bytes


def _template_sides(conn: sqlite3.Connection, mid: int, name: str) -> list[tuple[int, bytes, str, str]]:
    sides = []
    for ord_, cfg in conn.execute("SELECT ord, config FROM templates WHERE ntid = ? ORDER BY ord", (mid,)):
        cfg = bytes(cfg or b"")
        q, a = find_len_field(cfg, _QFMT), find_len_field(cfg, _AFMT)
        if q is None or a is None:
            raise ValueError(f"Template ord {ord_} of {name!r} has no template text to edit")
        sides.append((ord_, cfg, q.decode(), a.decode()))
    return sides


def _plan_rename(target: AlsoTarget, mid: int, names: tuple[str, ...], nt_config: bytes, conn) -> _Plan:
    templates = []
    found = 0
    for ord_, cfg, q, a in _template_sides(conn, mid, target.name):
        for side in (q, a):
            if side.count(LEGACY_SHORT_FORM_BLOCK) > 1:
                raise ValueError(f"{target.name!r} template ord {ord_} writes the Short form block more than once")
            # Any other mention ({{Short form}}, {{^Short form}}...) would be left naming a field that is gone.
            if LEGACY_SHORT_FORM_FIELD in side.replace(LEGACY_SHORT_FORM_BLOCK, ""):
                raise ValueError(f"{target.name!r} template ord {ord_} names Short form outside its block: {side!r}")
            found += side.count(LEGACY_SHORT_FORM_BLOCK)
        new_q, new_a = (s.replace(LEGACY_SHORT_FORM_BLOCK, ALSO_BLOCK) for s in (q, a))
        cfg = pb_replace_or_insert_len(cfg, _QFMT, new_q.encode())
        templates.append((ord_, pb_replace_or_insert_len(cfg, _AFMT, new_a.encode())))
    if not found:
        raise ValueError(f"{target.name!r} never writes the Short form block, so there is nothing to rename")
    css = (find_len_field(nt_config, _CSS) or b"").decode()
    if css.count(LEGACY_SHORT_FORM_CSS) != 1:
        raise ValueError(f"{target.name!r} does not carry the Short form CSS rule exactly once")
    css = css.replace(LEGACY_SHORT_FORM_CSS, ALSO_CSS)
    return _Plan(mid, "renamed", len(names), templates, pb_replace_or_insert_len(nt_config, _CSS, css.encode()))


def _plan_append(target: AlsoTarget, mid: int, names: tuple[str, ...], nt_config: bytes, conn) -> _Plan:
    if target.vocab is not None and names != target.vocab.field_names[:-1]:
        raise ValueError(f"{target.name!r} has the field roster {names!r}, not one this migration knows how to extend")
    anchor, word = target.anchor(), "{{" + target.l2_field + "}}"
    templates = []
    written = 0
    for ord_, cfg, q, a in _template_sides(conn, mid, target.name):
        new = []
        for side in (q, a):
            if word in side:
                hits = anchor.findall(side)
                if len(hits) != 1:
                    raise ValueError(
                        f"{target.name!r} template ord {ord_} does not write the word as {anchor.pattern!r} "
                        f"exactly once — refusing to guess its layout: {side!r}"
                    )
                side = side.replace(hits[0], hits[0] + ALSO_BLOCK)
                written += 1
            new.append(side)
        cfg = pb_replace_or_insert_len(cfg, _QFMT, new[0].encode())
        templates.append((ord_, pb_replace_or_insert_len(cfg, _AFMT, new[1].encode())))
    if not written:
        raise ValueError(f"{target.name!r} never writes {word} in any template, so the line has nowhere to go")
    css = (find_len_field(nt_config, _CSS) or b"") + ALSO_CSS.encode()
    return _Plan(mid, "appended", len(names), templates, pb_replace_or_insert_len(nt_config, _CSS, css))


def _plan(conn: sqlite3.Connection, target: AlsoTarget) -> _Plan | str:
    """What to do to *target*: a plan, or ``"absent"`` / ``"exists"``. Raises on anything it cannot read."""
    row = conn.execute("SELECT id, config FROM notetypes WHERE name = ?", (target.name,)).fetchone()
    if row is None:
        return "absent"
    mid, nt_config = row[0], bytes(row[1] or b"")
    names = tuple(r[0] for r in conn.execute("SELECT name FROM fields WHERE ntid = ? ORDER BY ord", (mid,)))
    if ALSO_FIELD in names and LEGACY_SHORT_FORM_FIELD in names:
        raise ValueError(f"{target.name!r} has both {ALSO_FIELD!r} and {LEGACY_SHORT_FORM_FIELD!r}")
    if ALSO_FIELD in names:
        return "exists"
    if LEGACY_SHORT_FORM_FIELD in names:
        return _plan_rename(target, mid, names, nt_config, conn)
    return _plan_append(target, mid, names, nt_config, conn)


def add_also_field(conn: sqlite3.Connection, *, now_ms: int | None = None, dry_run: bool = False) -> dict[str, str]:
    """Give every target notetype in *conn* the Also field. Returns ``{notetype name: status}``.

    Status is ``"renamed"``, ``"appended"``, ``"exists"`` or ``"absent"``. Every
    target is planned before the first write: one that cannot be read raises
    ``ValueError`` and nothing is written. With ``dry_run`` it only plans. The
    caller owns the ``safe_open`` envelope; this commits its own transaction.
    """
    plans = {t.name: _plan(conn, t) for t in also_targets()}
    status = {name: p if isinstance(p, str) else p.action for name, p in plans.items()}
    work = [p for p in plans.values() if not isinstance(p, str)]
    if dry_run or not work:
        return status

    now_ms = now_ms if now_ms is not None else int(time.time() * 1000)
    now_ts = now_ms // 1000
    for plan in work:
        if plan.action == "renamed":
            # A rename touches no note: the value stays at its ord under the new name.
            conn.execute(
                "UPDATE fields SET name = ? WHERE ntid = ? AND name = ?",
                (ALSO_FIELD, plan.mid, LEGACY_SHORT_FORM_FIELD),
            )
        else:
            conn.execute(
                "INSERT INTO fields (ntid, ord, name, config) VALUES (?, ?, ?, ?)",
                (plan.mid, plan.ord_count, ALSO_FIELD, build_field_config()),
            )
            # One more separator for the new trailing field, or Check Database finds the
            # note one field short. Content change → usn = -1 + mod = now (anki-sync.md).
            conn.execute(
                "UPDATE notes SET flds = flds || ?, usn = -1, mod = ? WHERE mid = ?", (_FIELD_SEP, now_ts, plan.mid)
            )
        for ord_, config in plan.templates:
            conn.execute(
                "UPDATE templates SET config = ?, mtime_secs = ?, usn = -1 WHERE ntid = ? AND ord = ?",
                (config, now_ts, plan.mid, ord_),
            )
        conn.execute(
            "UPDATE notetypes SET config = ?, mtime_secs = ?, usn = -1 WHERE id = ?",
            (plan.notetype_config, now_ts, plan.mid),
        )
    # A field change is a schema change: bump col.scm (forces the one-time full upload)
    # and col.mod, once for all of them. Do NOT touch col.usn (Layer 61).
    conn.execute("UPDATE col SET scm = ?, mod = ?", (now_ms, now_ms))
    conn.commit()
    return status


def run(
    *, anki_collection_path: Path | None = None, anki_backup_dir: Path | None = None, dry_run: bool = False
) -> dict[str, str]:
    """Migrate the desktop collection. Returns ``{notetype name: status}`` (planned, under ``dry_run``)."""
    if anki_collection_path is None:
        anki_collection_path = settings.anki_collection_path
    if anki_backup_dir is None:
        anki_backup_dir = settings.anki_backup_dir

    with safe_open(anki_collection_path, backup_dir=anki_backup_dir, mode="rw") as ctx:
        result = add_also_field(ctx.conn, dry_run=dry_run)

    for name, status in result.items():
        print(f"{'[DRY RUN] ' if dry_run else ''}{name!r}: {status}", flush=True)
    if dry_run:
        return result
    if {"renamed", "appended"} & set(result.values()):
        print(
            "[DONE] The Also field is in place (col.scm bumped once).\n"
            "  Next: open Anki → File → Sync → Upload to AnkiWeb, quit Anki, then run\n"
            "        uv run python -m app.plugins.anki_sync.normalize_usns\n"
            "        uv run python -m app.plugins.anki_sync.sync_orchestrator --bootstrap\n"
            "  Then choose Download on every other device (the phone) at its next sync.",
            flush=True,
        )
    else:
        print(
            "[SKIP] Every notetype already has its Also field (or is not in this collection) — no change.", flush=True
        )
    return result


def _cli() -> None:  # pragma: no cover
    parser = argparse.ArgumentParser(description="Give the vocab notetypes one Also field (schema change)")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    run(dry_run=args.dry_run)


if __name__ == "__main__":  # pragma: no cover
    _cli()
