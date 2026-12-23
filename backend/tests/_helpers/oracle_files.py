"""The test files that carry ``@pytest.mark.oracle``, for CI's two Anki parity runs (tunatale-9i5k.3).

``pytest -m oracle`` collects the whole suite (24,800 tests) to pick 217. CI names these files
instead. The same search guards itself: ``tests/conftest.py`` stops any collection that holds a
marked test in a file the search misses.

Usage, from backend/::

    files=$(uv run python -m tests._helpers.oracle_files)   # exits 1 when it finds none
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Iterable

    import pytest

TESTS = Path(__file__).resolve().parents[1]


def names_the_marker(path: Path) -> bool:
    return "mark.oracle" in path.read_text(encoding="utf-8")


def listed(tests: Path = TESTS) -> list[Path]:
    return sorted(path for path in tests.rglob("test_*.py") if names_the_marker(path))


def missed(items: Iterable[pytest.Item]) -> list[str]:
    """The marked tests whose file :func:`listed` would leave out."""
    marked = [item for item in items if item.get_closest_marker("oracle")]
    seen = {path: names_the_marker(path) for path in {item.path for item in marked}}
    return [item.nodeid for item in marked if not seen[item.path]]


def main(tests: Path = TESTS) -> int:
    files = listed(tests)
    if not files:
        print("oracle_files: no test file names the marker; pytest would collect everything", file=sys.stderr)
        return 1
    print(*(path.relative_to(tests.parent) for path in files), sep="\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
