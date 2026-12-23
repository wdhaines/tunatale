"""scripts/stamp_source_times.py: a file's modified time says what is in it (tunatale-9i5k.4).

Python trusts a compiled file when the source's modified time and size match the ones written in
it. CI restores compiled files from an earlier run, so a wrong time on an app file is a test that
passes on old code. (pytest checks its rewritten test files by a hash of the source instead.)
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from scripts.stamp_source_times import content_time, main, stamp, tracked_sources


def _repo(tmp_path: Path, files: dict[str, str]) -> Path:
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    for name, text in files.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    subprocess.run(["git", "-C", str(tmp_path), "add", "."], check=True)
    return tmp_path


def test_the_same_content_gives_the_same_time_wherever_it_lies(tmp_path):
    (tmp_path / "a.py").write_text("x = 1\n")
    (tmp_path / "b.py").write_text("x = 1\n")
    os.utime(tmp_path / "b.py", (5, 5))
    stamp([tmp_path / "a.py", tmp_path / "b.py"])
    assert (tmp_path / "a.py").stat().st_mtime == (tmp_path / "b.py").stat().st_mtime


def test_one_changed_character_gives_another_time():
    assert content_time(b"x = 1\n") != content_time(b"x = 2\n")


def test_a_time_fits_the_field_a_compiled_file_keeps_it_in():
    times = [content_time(str(n).encode()) for n in range(2000)]
    assert len(set(times)) == 2000
    assert all(0 < t < 2**31 for t in times)
    assert max(times) > 2**30  # the high bits are used


def test_a_file_edited_after_the_checkout_is_stamped_from_what_it_holds_now(tmp_path):
    """The index still names the old content; a stamp taken from it would call old code current."""
    repo = _repo(tmp_path, {"app/a.py": "x = 1\n"})
    (repo / "app/a.py").write_text("x = 2\n")
    stamp(tracked_sources(repo))
    assert (repo / "app/a.py").stat().st_mtime == content_time(b"x = 2\n")


def test_an_untracked_file_and_a_file_that_is_not_python_are_left_alone(tmp_path):
    repo = _repo(tmp_path, {"app/a.py": "x = 1\n", "app/data.json": "{}"})
    (repo / "app/new.py").write_text("x = 1\n")
    for name in ("app/data.json", "app/new.py"):
        os.utime(repo / name, (7, 7))
    assert tracked_sources(repo) == [repo / "app/a.py"]
    stamp(tracked_sources(repo))
    assert {(repo / n).stat().st_mtime for n in ("app/data.json", "app/new.py")} == {7}


def test_a_tracked_file_that_was_deleted_is_skipped(tmp_path):
    repo = _repo(tmp_path, {"a.py": "x = 1\n", "b.py": "x = 1\n"})
    (repo / "a.py").unlink()
    assert tracked_sources(repo) == [repo / "b.py"]


def test_outside_a_git_repo_it_fails(tmp_path):
    with pytest.raises(subprocess.CalledProcessError):
        tracked_sources(tmp_path)


def test_a_compiled_file_is_used_again_until_the_source_changes(tmp_path):
    """The whole point, asked of Python itself: a new checkout keeps the compiled file, an edit
    of the same length does not."""
    source = tmp_path / "mod.py"
    source.write_text("print('old')\n")
    stamp([source])
    env = os.environ | {"PYTHONPYCACHEPREFIX": str(tmp_path / "compiled")}  # as CI sets it

    def run() -> str:
        cmd = [sys.executable, "-c", "import mod"]
        return subprocess.run(cmd, cwd=tmp_path, env=env, capture_output=True, text=True, check=True).stdout.strip()

    env.pop("PYTHONDONTWRITEBYTECODE", None)
    assert run() == "old"  # writes the compiled file
    # tell it apart from the source: swap a constant inside it, same length
    (compiled,) = (tmp_path / "compiled").rglob("mod.*.pyc")
    compiled.write_bytes(compiled.read_bytes().replace(b"old", b"pyc"))
    env["PYTHONDONTWRITEBYTECODE"] = "1"

    assert run() == "pyc"
    source.write_text("print('old')\n")  # a fresh checkout: same content, today's time
    assert run() == "old"
    stamp([source])
    assert run() == "pyc"
    source.write_text("print('new')\n")
    stamp([source])
    assert run() == "new"


def test_main_stamps_the_repo_and_the_installed_packages(tmp_path, capsys):
    repo = _repo(tmp_path / "repo", {"a.py": "x = 1\n"})
    packages = tmp_path / "site-packages"
    (packages / "pkg").mkdir(parents=True)
    (packages / "pkg/m.py").write_text("y = 1\n")
    assert main([str(repo), str(packages)]) == 0
    assert (repo / "a.py").stat().st_mtime == content_time(b"x = 1\n")
    assert (packages / "pkg/m.py").stat().st_mtime == content_time(b"y = 1\n")
    assert "1 tracked and 1 installed" in capsys.readouterr().out


def test_main_fails_when_it_finds_no_packages(tmp_path):
    """A wrong path would leave every package to be compiled again, in silence."""
    repo = _repo(tmp_path / "repo", {"a.py": "x = 1\n"})
    assert main([str(repo), str(tmp_path / "nowhere")]) == 1
