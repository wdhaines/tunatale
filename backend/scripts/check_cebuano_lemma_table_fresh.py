#!/usr/bin/env python
"""Check the committed Cebuano lemma table matches a rebuild (tunatale-ysn9).

The kaikki extract it is built from lives outside the repo, so CI cannot rebuild
it. This rebuilds into a temporary folder and compares; nothing in the repo is
written. deploy.sh runs it on the laptop, where the extract exists.
"""

from __future__ import annotations

import argparse
import contextlib
import gzip
import io
import sys
import tempfile
from pathlib import Path

from scripts.build_cebuano_lemma_table import DEFAULT_SOURCE, OUTPUT
from scripts.build_cebuano_lemma_table import build_committed as default_build

NAME = "check_cebuano_lemma_table_fresh"


def _lines(path: Path) -> list[str]:
    with gzip.open(path, "rt", encoding="utf-8") as fh:
        return fh.read().splitlines()


def check(table: Path, source: Path, build=default_build) -> int:
    if not source.exists():
        print(f"{NAME}: SKIPPED, {source} not found (the build's input lives off-repo)")
        return 0
    with tempfile.TemporaryDirectory() as tmp:
        rebuilt_path = Path(tmp) / "rebuilt.tsv.gz"
        with contextlib.redirect_stdout(io.StringIO()):
            build(source, rebuilt_path)
        rebuilt = _lines(rebuilt_path)
    committed = _lines(table)
    if committed == rebuilt:
        print(f"{NAME}: OK, {len(rebuilt)} lines match a rebuild")
        return 0
    lost, gained = sorted(set(committed) - set(rebuilt)), sorted(set(rebuilt) - set(committed))
    print(f"{NAME}: STALE")
    print(f"only in the committed file: {len(lost)}; only in the rebuild: {len(gained)}")
    for sign, lines in (("-", lost), ("+", gained)):
        for line in lines[:10]:
            print(f"{sign} {line}")
    if not lost and not gained:
        print("the lines are the same but in a different order")
    print("cd backend && uv run python scripts/build_cebuano_lemma_table.py")
    print("then: uv run --with pyarrow python scripts/build_cebuano_frequency.py")
    return 1


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--table", type=Path, default=OUTPUT)
    ap.add_argument("--source", type=Path, default=DEFAULT_SOURCE)
    args = ap.parse_args(argv)
    return check(args.table, args.source)


if __name__ == "__main__":
    sys.exit(main())
