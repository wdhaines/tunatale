#!/usr/bin/env python3
"""Give every Python source a modified time made from its content (tunatale-9i5k.4).

Python uses a compiled file only when the source's modified time and size are the ones written in
it. (pytest checks its rewritten test files by a hash of the source instead, so what the stamp
protects is the app's files.) In CI a checkout and ``uv sync`` both set today's time, so compiled files kept from
an earlier run would all be ignored. With the time made from the content, the same content is
always current and a changed file never is.

The time comes from the bytes on disk, not from the git index: a file edited after the checkout
would otherwise keep the time of its old content, and its old compiled file with it.

CI only (.github/actions/compiled-python). A laptop checkout keeps its times between runs.

Usage::

    python scripts/stamp_source_times.py <repo> <site-packages>
"""

from __future__ import annotations

import hashlib
import os
import subprocess
import sys
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Iterable


def content_time(data: bytes) -> int:
    """31 bits of *data*'s hash: a compiled file keeps the time in 32 bits, and git and tar read
    one past 2**31 differently from place to place."""
    return int.from_bytes(hashlib.sha256(data).digest()[:4]) & 0x7FFFFFFF or 1


def tracked_sources(repo: Path) -> list[Path]:
    """The Python files git tracks in *repo* that are there."""
    names = subprocess.run(["git", "-C", str(repo), "ls-files", "-z", "--", "*.py"], check=True, capture_output=True)
    return [path for name in names.stdout.decode().split("\0") if name and (path := repo / name).is_file()]


def stamp(files: Iterable[Path]) -> int:
    count = 0
    for path in files:
        when = content_time(path.read_bytes())
        os.utime(path, (when, when))
        count += 1
    return count


def main(argv: list[str] | None = None) -> int:
    repo, packages = map(Path, argv if argv is not None else sys.argv[1:])
    tracked, installed = stamp(tracked_sources(repo)), stamp(packages.rglob("*.py"))
    if not (tracked and installed):
        print(f"stamp_source_times: FAIL, {tracked} tracked and {installed} installed sources found")
        return 1
    print(f"stamp_source_times: {tracked} tracked and {installed} installed sources stamped")
    return 0


if __name__ == "__main__":
    sys.exit(main())
