"""CI's two Anki parity runs load only the files that carry the oracle marker (tunatale-9i5k.3).

A test whose marker the search cannot see would drop out of both runs and leave them green, so
every collection checks that the search finds each marked test's file.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from tests import conftest
from tests._helpers import oracle_files

BACKEND = Path(__file__).resolve().parents[1]


def _item(path: Path, *marks: str):
    return SimpleNamespace(
        path=path,
        nodeid=f"{path.name}::test_x",
        keywords=dict.fromkeys(marks),
        get_closest_marker=lambda name: name if name in marks else None,
        add_marker=lambda mark: None,
    )


def _collect(*items) -> None:
    config = SimpleNamespace(getoption=lambda name: False)
    conftest.pytest_collection_modifyitems(config, list(items))


def test_a_marker_the_search_cannot_see_stops_the_collection(tmp_path):
    hidden = tmp_path / "test_hidden.py"
    hidden.write_text("from tests.shared import parity\n\n@parity\ndef test_x(): ...\n")
    with pytest.raises(pytest.UsageError, match=r"test_hidden\.py::test_x"):
        _collect(_item(hidden, "oracle"))


def test_a_marker_the_search_sees_and_a_test_without_one_pass(tmp_path):
    seen, plain = tmp_path / "test_seen.py", tmp_path / "test_plain.py"
    seen.write_text("import pytest\n\npytestmark = pytest.mark.oracle\n")
    plain.write_text("def test_x(): ...\n")
    _collect(_item(seen, "oracle"), _item(plain))


def test_the_word_oracle_in_a_name_is_not_a_marker(tmp_path):
    """``-m oracle`` picks by marker; a keyword also holds the test's and the file's names."""
    plain = tmp_path / "test_oracle_words.py"
    plain.write_text("def test_oracle(): ...\n")
    item = _item(plain)
    item.keywords["oracle"] = None
    _collect(item)


def test_the_list_holds_test_files_at_any_depth_that_name_the_marker(tmp_path):
    for name, text in {
        "test_a.py": "@pytest.mark.oracle\n",
        "deep/test_b.py": "pytestmark = [pytest.mark.slow, pytest.mark.oracle]\n",
        "helper.py": "pytest.mark.oracle\n",
        "test_c.py": "pytest.mark.slow\n",
    }.items():
        (tmp_path / name).parent.mkdir(exist_ok=True)
        (tmp_path / name).write_text(text)
    assert oracle_files.listed(tmp_path) == [tmp_path / "deep/test_b.py", tmp_path / "test_a.py"]


def test_an_empty_list_fails_because_pytest_would_then_collect_everything(tmp_path, capsys):
    assert oracle_files.main(tmp_path) == 1
    assert capsys.readouterr().out == ""


def test_the_command_ci_runs_prints_files_that_exist():
    out = subprocess.run(
        [sys.executable, "-m", "tests._helpers.oracle_files"], cwd=BACKEND, capture_output=True, text=True, check=True
    ).stdout.split()
    assert "tests/test_anki_oracle_smoke.py" in out
    assert all((BACKEND / name).is_file() for name in out)


def test_both_parity_runs_in_ci_take_the_list():
    runs = [
        line
        for line in (BACKEND.parent / ".github/workflows/ci.yml").read_text().splitlines()
        if "-m oracle --run-oracle" in line and not line.lstrip().startswith("#")
    ]
    assert len(runs) == 2
    assert all("$files" in line and "TZ=" in line for line in runs)
