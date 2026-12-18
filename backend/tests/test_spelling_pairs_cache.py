"""read_spelling_pairs reads its table once until the file changes (tunatale-38ke).

GET /api/srs/due-counts over 41 lessons re-read spelling_variants.tsv 1480 times
(profiled 2026-12-18: 0.16 s of 0.69 s once the connection was held).
"""

from __future__ import annotations

import os

from app.languages import read_spelling_pairs


def _write(path, rows: str, mtime_ns: int) -> None:
    path.write_text("variant\tmain\n" + rows, encoding="utf-8")
    os.utime(path, ns=(mtime_ns, mtime_ns))


def test_an_unchanged_file_is_parsed_once(tmp_path):
    path = tmp_path / "spelling_variants.tsv"
    _write(path, "Frem\tFram\n", 1_000_000_000_000_000_000)

    first = read_spelling_pairs(path)

    assert first == {"frem": "fram"}
    assert read_spelling_pairs(path) is first


def test_a_changed_file_is_read_again(tmp_path):
    path = tmp_path / "spelling_variants.tsv"
    _write(path, "frem\tfram\n", 1_000_000_000_000_000_000)
    assert read_spelling_pairs(path) == {"frem": "fram"}

    _write(path, "sein\tsen\n", 1_000_000_001_000_000_000)

    assert read_spelling_pairs(path) == {"sein": "sen"}


def test_two_files_are_cached_apart(tmp_path):
    a, b = tmp_path / "a.tsv", tmp_path / "b.tsv"
    _write(a, "frem\tfram\n", 1_000_000_000_000_000_000)
    _write(b, "sein\tsen\n", 1_000_000_000_000_000_000)

    assert read_spelling_pairs(a) == {"frem": "fram"}
    assert read_spelling_pairs(b) == {"sein": "sen"}
