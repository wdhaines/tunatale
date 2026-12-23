"""The exercise-kind checker (scripts/check_exercise_kinds.py, tunatale-frl5.1), oracle row A5."""
# ruff: noqa: I001 — import from scripts/ needs sys.path.insert before it

from __future__ import annotations

import sys
from pathlib import Path

import pytest

_SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"
sys.path.insert(0, str(_SCRIPTS))

from check_exercise_kinds import do_check  # noqa: E402

_BACKEND = Path(__file__).resolve().parent.parent


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "app" / "srs").mkdir(parents=True)
    (tmp_path / "app" / "exercises").mkdir()
    return tmp_path / "app"


@pytest.mark.parametrize(
    "line",
    [
        'if kind == "substitution": pass',
        'KINDS = ("true_false",)',
        'LINES = {"question_answer": "x"}',
        'card(kind="transformation")',
        'CHOICE = "choice"',
    ],
)
def test_a_kind_named_outside_the_list_fails_with_its_line(app, capsys, line):
    (app / "srs" / "planted.py").write_text(f"kind = None\n{line}\n", encoding="utf-8")
    assert do_check(app) == 1
    assert "FAIL: app/srs/planted.py:2 " in capsys.readouterr().out


def test_every_hit_is_reported(app, capsys):
    (app / "srs" / "planted.py").write_text('A = "choice"\nB = "choice"\n', encoding="utf-8")
    do_check(app)
    assert capsys.readouterr().out.count("FAIL:") == 2


def test_a_docstring_a_comment_and_a_longer_text_pass(app):
    (app / "srs" / "fine.py").write_text(
        '"""substitution"""\n\n\ndef f():\n    """choice"""\n    # "true_false"\n    return "a choice of words"\n',
        encoding="utf-8",
    )
    assert do_check(app) == 0


def test_the_list_itself_is_exempt(app):
    (app / "exercises" / "types.py").write_text('KEY = "substitution"\n', encoding="utf-8")
    assert do_check(app) == 0


def test_a_file_that_does_not_parse_fails(app):
    """Silence would read as clean."""
    (app / "srs" / "broken.py").write_text('def (:\n    "choice"\n', encoding="utf-8")
    with pytest.raises(SyntaxError):
        do_check(app)


def test_the_app_itself_is_clean(monkeypatch):
    monkeypatch.chdir(_BACKEND)
    assert do_check(Path("app")) == 0


def test_local_gate_and_ci_both_run_it():
    root = _BACKEND.parent
    for wiring in ("test.sh", ".github/workflows/ci.yml"):
        assert "scripts/check_exercise_kinds.py" in (root / wiring).read_text(encoding="utf-8"), wiring
