#!/usr/bin/env python3
"""Flags an exercise kind spelled out in ``app/`` outside ``app/exercises/`` (tunatale-frl5.1).

What a kind means (its cue, its voices, its cards) is said once, in
``app/exercises/types.py``. A ``kind == "substitution"`` elsewhere is a second
place that knows, and the next kind would have to find it. Any string equal to a
kind's key counts, whether compared, listed, a dict key or an argument; docstrings,
comments and longer texts that only contain the word do not. The keys are read from
the list, so a new type is covered the day it is added.

There is no allowlist: ask the type (``exercise_type(kind).voices``) or compare with
its key (``kind == SUBSTITUTION.key``).

Usage, from ``backend/``::

    uv run python scripts/check_exercise_kinds.py    # exit 0 = clean
"""

from __future__ import annotations

import ast
import sys
from pathlib import Path

from _checker_lib import _relative_path
from check_language_literals import _docstring_ids

from app.exercises.types import EXERCISE_TYPES

APP_DIR = Path("app")
_KINDS = frozenset(t.key for t in EXERCISE_TYPES)


def scan_file(filepath: Path) -> list[tuple[str, int]]:
    """``[(kind, line), ...]`` for each kind *filepath* spells out. One that has a kind's name and does not parse raises."""
    source = filepath.read_text(encoding="utf-8")
    if not any(kind in source for kind in _KINDS):
        return []  # nothing to find, and parsing every file of the app takes a second
    tree = ast.parse(source, filename=str(filepath))
    docstrings = _docstring_ids(tree)
    return [
        (node.value, node.lineno)
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant)
        and isinstance(node.value, str)
        and node.value in _KINDS
        and id(node) not in docstrings
    ]


def do_check(app_dir: Path = APP_DIR) -> int:
    exit_code = 0
    for pyfile in sorted(app_dir.rglob("*.py")):
        if pyfile.is_relative_to(app_dir / "exercises"):
            continue
        for kind, line in scan_file(pyfile):
            print(f"FAIL: {_relative_path(pyfile)}:{line} spells out `{kind}`: read it from app/exercises/types.py")
            exit_code = 1
    return exit_code


if __name__ == "__main__":
    sys.exit(do_check())
