"""One ffmpeg, libopus and LAME everywhere, built from pinned sources (tunatale-xnv9.10).

Measured 2026-12-20: the laptop ran Homebrew's ffmpeg 9.1 with libopus 1.6.1 and LAME 4.0,
which any upgrade moved, and the box Debian's 7.1.6 with 1.5.2 and 3.100. ``build-ffmpeg.sh``
is what all four places use now, so the ways to drift are a place that installs another one,
or an environment that does not put the build first on PATH.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from scripts import compare_instances as ci

REPO = Path(__file__).resolve().parents[2]
SCRIPT = REPO / "build-ffmpeg.sh"
TEXT = SCRIPT.read_text()
PINS = {name: re.search(rf"^{name}_VERSION=(\S+)$", TEXT, re.M)[1] for name in ("FFMPEG", "OPUS", "LAME")}


def _code(path: str) -> str:
    """A file without its comments."""
    return "\n".join(line for line in (REPO / path).read_text().splitlines() if not line.lstrip().startswith("#"))


def test_every_source_is_an_exact_version_with_its_sha256():
    assert all(re.fullmatch(r"\d+(\.\d+)+", v) for v in PINS.values()), PINS
    sources = re.findall(r'^  "(\S+) ([0-9a-f]{64}) (https://[^"]+)"$', TEXT, re.M)
    assert [s[0].split(".")[0] for s in sources] == ["ffmpeg", "opus", "lame"]


@pytest.mark.ffmpeg
def test_this_environment_runs_the_pinned_build():
    """Red here means: ./build-ffmpeg.sh (conftest.py then puts it first on PATH)."""
    assert ci.ffmpeg_versions() == {"ffmpeg": PINS["FFMPEG"], "libopus": PINS["OPUS"], "lame": PINS["LAME"]}
    # Homebrew's filled in for a build that had none, and only CI noticed (2026-12-21).
    assert shutil.which("ffprobe") == str(Path(shutil.which("ffmpeg")).with_name("ffprobe"))


@pytest.mark.ffmpeg
def test_the_build_links_nothing_a_machine_could_swap():
    said = subprocess.run(["ffmpeg", "-version"], capture_output=True, text=True, check=True).stdout
    assert "--disable-autodetect" in said and "--enable-shared" not in said


def _fake_home(tmp_path: Path, *, sha: str = "") -> tuple[Path, dict[str, str]]:
    """The script in a folder of its own, its downloads served by a stub curl."""
    script = tmp_path / "build-ffmpeg.sh"
    script.write_text(TEXT)
    script.chmod(0o755)
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    curl = bin_ / "curl"
    curl.write_text(
        '#!/usr/bin/env bash\necho called >> "$0.log"\nwhile [ "$1" != -o ]; do shift; done\necho tampered > "$2"\n'
    )
    curl.chmod(0o755)
    (bin_ / "nasm").write_text("#!/bin/sh\n")
    (bin_ / "nasm").chmod(0o755)
    return script, {**os.environ, "PATH": f"{bin_}:{os.environ['PATH']}", "TT_FFMPEG_HOME": str(tmp_path / "home")}


def test_a_source_that_is_not_the_pinned_one_stops_the_build(tmp_path):
    script, env = _fake_home(tmp_path)
    done = subprocess.run([script], env=env, capture_output=True, text=True)
    assert done.returncode == 1
    assert "is not the pinned source" in done.stderr
    assert done.stdout == ""
    assert not list((tmp_path / "home").glob("*/bin")), "a stopped build must not be found by the next run"
    assert not list((tmp_path / "home").glob(".build-*")), "and leaves nothing behind"


def test_a_finished_build_is_found_again_without_a_download_until_the_script_changes(tmp_path):
    script, env = _fake_home(tmp_path)
    key = subprocess.run(
        [
            "bash",
            "-c",
            'f="$1"; (sha256sum "$f" 2>/dev/null || shasum -a 256 "$f") | cut -c1-12; uname -s; uname -m',
            "_",
            script,
        ],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.split()
    built = tmp_path / "home" / "-".join(key) / "bin"
    built.mkdir(parents=True)
    for name in ("ffmpeg", "ffprobe"):
        (built / name).write_text("#!/bin/sh\n")
        (built / name).chmod(0o755)
    done = subprocess.run([script], env=env, capture_output=True, text=True)
    assert (done.returncode, done.stdout.strip()) == (0, str(built))
    assert not (tmp_path / "bin/curl.log").exists()
    script.write_text(TEXT + "\n# a new flag\n")
    assert subprocess.run([script], env=env, capture_output=True, text=True).returncode == 1
    assert (tmp_path / "bin/curl.log").exists(), "a changed script must build again"


@pytest.mark.parametrize("path", ["build-ffmpeg.sh", ".github/actions/setup-ffmpeg/action.yml"])
def test_no_pipe_ends_before_its_input_does(path):
    """`ffmpeg -encoders | grep -q` stops reading at the match; under pipefail the broken pipe
    then failed a good build on Linux, and passed on the Mac by timing (2026-12-21)."""
    assert not re.search(r"\|\s*(grep\s+-\w*q|head\b)", _code(path))


def test_the_image_takes_the_build_and_not_debians():
    code = _code("Dockerfile")
    assert "build-ffmpeg.sh" in code
    installs = re.findall(r"apt-get install.*?(?=&&|$)", code.replace("\\\n", " "), re.S)
    assert installs and not any(re.search(r"\bffmpeg\b", line) for line in installs)


def test_ci_takes_the_build_and_caches_it_by_the_script():
    code = _code(".github/actions/setup-ffmpeg/action.yml")
    assert "build-ffmpeg.sh" in code
    assert "hashFiles('build-ffmpeg.sh')" in code
    assert not re.search(r"install[^\n]*\bffmpeg\b(?!\.sh)", code)


@pytest.mark.parametrize("path", ["test.sh", "start-dev.sh", "switch.sh"])
def test_every_script_that_starts_the_app_puts_the_build_first(path):
    assert "build-ffmpeg.sh" in _code(path)
