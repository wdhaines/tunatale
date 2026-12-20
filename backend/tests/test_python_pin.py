"""One Python patch version everywhere, named in one file (tunatale-fc8f).

Measured 2026-12-18: both prods ran 3.14.2, the dev checkout 3.14.10 and CI 3.14.11, so
nothing tested what prod ran; the cyclic collector's thresholds differ between those versions.
``backend/.python-version`` is what uv reads in all four places, so the only ways to drift are
a version written somewhere else, or an environment that ignores the file.
"""

from __future__ import annotations

import platform
import re
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
PIN = (REPO / "backend/.python-version").read_text().strip()


def test_the_pin_names_an_exact_patch_version():
    assert re.fullmatch(r"3\.\d+\.\d+", PIN), PIN


def test_this_environment_runs_the_pinned_version():
    """Red here means: cd backend && uv sync --all-groups."""
    assert platform.python_version() == PIN


def test_every_ci_install_reads_the_pin():
    """uv finds the file from the folder it runs in, and not every job runs in backend/."""
    installs = [
        (lines[i - 1].strip(), line.strip())
        for path in sorted((REPO / ".github").rglob("*.yml"))
        for lines in [path.read_text().splitlines()]
        for i, line in enumerate(lines)
        if "uv python install" in line
    ]
    assert len(installs) >= 5, "the search no longer finds CI's installs"
    for before, install in installs:
        assert before.startswith("working-directory: backend")
        assert install.endswith("uv python install")


def test_the_image_takes_its_python_from_the_pin():
    """A `uv:python3.14-*` base brings its own Python: that tag was ten months old."""
    lines = (REPO / "Dockerfile").read_text().splitlines()
    uv_bases = [line for line in lines if line.startswith("FROM") and "astral-sh/uv:" in line]
    assert uv_bases
    for base in uv_bases:
        assert re.search(r"astral-sh/uv:\d+\.\d+\.\d+-[a-z]", base), f"pin uv itself: {base}"
    copies = [i for i, line in enumerate(lines) if line.startswith("COPY") and "backend/.python-version" in line]
    installs = [i for i, line in enumerate(lines) if "uv python install" in line]
    syncs = [i for i, line in enumerate(lines) if "uv sync" in line]
    assert copies and installs and syncs
    assert copies[0] < installs[0] < syncs[0]
    assert lines[installs[0]].endswith("uv python install")
