"""Tests for the SessionStart hook that readies a Claude Code cloud container for ./test.sh.

A fresh cloud container needed three manual steps before the full gate could run
(tunatale-1l26.13, 2026-11-04): the image's Chromium build did not match the repo's
Playwright, its headless shell was a wrapper adding font/LCD/colour flags CI never uses,
and UV_NATIVE_TLS made every uv call print a deprecation warning.

The hook keys on CLAUDE_CODE_REMOTE, which Claude Code sets to "true" in cloud sessions
and leaves unset in the local CLI (code.claude.com/docs/en/hooks.md). Locally it must do
nothing at all: no install, no env-file line. The fake `bunx` below is the whole download
boundary, so "no install" is an assertion about recorded argv.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

_REPO_ROOT = Path(__file__).resolve().parents[2]
_HOOK = _REPO_ROOT / ".claude" / "hooks" / "cloud_session_setup.py"

_FAKE_BUNX = """#!/usr/bin/env python3
import json, os, sys
from pathlib import Path
with open(os.environ["TT_FAKE_BUNX_CALLS"], "a", encoding="utf-8") as h:
    h.write(json.dumps({"argv": sys.argv[1:], "cwd": os.getcwd(),
                        "browsers": os.environ.get("PLAYWRIGHT_BROWSERS_PATH")}) + "\\n")
if os.environ.get("TT_FAKE_BUNX_FAIL"):
    sys.exit(3)
root = Path(os.environ["PLAYWRIGHT_BROWSERS_PATH"])
for name in os.environ["TT_FAKE_BUNX_MAKES"].split(","):
    (root / name).mkdir(parents=True, exist_ok=True)
"""


def _project(tmp_path: Path, revision: str = "1255") -> Path:
    project = tmp_path / "project"
    core = project / "frontend" / "node_modules" / "playwright-core"
    core.mkdir(parents=True)
    browsers = [
        {"name": "chromium", "revision": revision},
        {"name": "chromium-headless-shell", "revision": revision},
        {"name": "firefox", "revision": "1490"},
    ]
    (core / "browsers.json").write_text(json.dumps({"browsers": browsers}), encoding="utf-8")
    return project


def _run(tmp_path: Path, project: Path, *, remote: str | None, **extra: str):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    bunx = bin_dir / "bunx"
    bunx.write_text(_FAKE_BUNX, encoding="utf-8")
    bunx.chmod(0o755)
    env_file = tmp_path / "env-file"
    env_file.write_text("export ALREADY=1\n", encoding="utf-8")
    calls = tmp_path / "calls.jsonl"
    env = {
        "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
        "HOME": str(tmp_path / "home"),
        "CLAUDE_PROJECT_DIR": str(project),
        "CLAUDE_ENV_FILE": str(env_file),
        "TT_FAKE_BUNX_CALLS": str(calls),
        "TT_FAKE_BUNX_MAKES": "chromium-1255,chromium_headless_shell-1255",
        "TT_CLOUD_BROWSERS": str(tmp_path / "browsers"),
        **extra,
    }
    if remote is not None:
        env["CLAUDE_CODE_REMOTE"] = remote
    result = subprocess.run(
        [sys.executable, str(_HOOK)], input='{"source": "startup"}', capture_output=True, text=True, env=env
    )
    recorded = [json.loads(line) for line in calls.read_text().splitlines()] if calls.exists() else []
    return result, env_file.read_text(encoding="utf-8"), recorded


@pytest.mark.parametrize("remote", [None, "", "false"])
def test_does_nothing_outside_a_cloud_session(tmp_path, remote):
    result, env_text, calls = _run(tmp_path, _project(tmp_path), remote=remote)
    assert result.returncode == 0
    assert calls == []
    assert env_text == "export ALREADY=1\n"
    assert result.stdout == ""
    assert not (tmp_path / "browsers").exists()


def test_in_the_cloud_installs_the_repos_chromium_build_into_its_own_folder(tmp_path):
    project = _project(tmp_path)
    result, _, calls = _run(tmp_path, project, remote="true")
    assert result.returncode == 0, result.stderr
    assert calls == [
        {
            "argv": ["playwright", "install", "chromium"],
            "cwd": str(project / "frontend"),
            "browsers": str(tmp_path / "browsers"),
        }
    ]
    assert (tmp_path / "browsers" / "chromium_headless_shell-1255").is_dir()


def test_in_the_cloud_points_playwright_at_its_folder_and_fixes_the_uv_env(tmp_path):
    result, env_text, _ = _run(tmp_path, _project(tmp_path), remote="true")
    assert result.returncode == 0, result.stderr
    lines = env_text.splitlines()
    assert lines[0] == "export ALREADY=1"  # appended, never overwritten: other hooks' lines survive
    assert f"export PLAYWRIGHT_BROWSERS_PATH={tmp_path / 'browsers'}" in lines
    assert "unset UV_NATIVE_TLS" in lines
    assert "export UV_SYSTEM_CERTS=1" in lines


def test_the_env_lines_take_effect_when_sourced(tmp_path):
    # CLAUDE_ENV_FILE is sourced by the shell before each command, so `unset` is ordinary shell.
    _, _, _ = _run(tmp_path, _project(tmp_path), remote="true")
    env_file = tmp_path / "env-file"
    out = subprocess.run(
        ["bash", "-c", f'. "{env_file}"; echo "${{UV_NATIVE_TLS-unset}} $UV_SYSTEM_CERTS $PLAYWRIGHT_BROWSERS_PATH"'],
        capture_output=True,
        text=True,
        env={"PATH": os.environ["PATH"], "UV_NATIVE_TLS": "true"},
    )
    assert out.stdout.split() == ["unset", "1", str(tmp_path / "browsers")]


def test_an_installed_build_is_not_downloaded_again(tmp_path):
    for name in ("chromium-1255", "chromium_headless_shell-1255"):
        (tmp_path / "browsers" / name).mkdir(parents=True)
    result, env_text, calls = _run(tmp_path, _project(tmp_path), remote="true")
    assert result.returncode == 0
    assert calls == []
    assert f"export PLAYWRIGHT_BROWSERS_PATH={tmp_path / 'browsers'}" in env_text.splitlines()


def test_the_build_number_comes_from_the_repos_playwright(tmp_path):
    # A Playwright bump moves the build: an older build in the folder does not count.
    (tmp_path / "browsers" / "chromium-1248").mkdir(parents=True)
    (tmp_path / "browsers" / "chromium_headless_shell-1248").mkdir(parents=True)
    _, _, calls = _run(tmp_path, _project(tmp_path, revision="1255"), remote="true")
    assert len(calls) == 1


def test_a_failed_download_is_loud_but_never_blocks_the_session(tmp_path):
    result, env_text, _ = _run(tmp_path, _project(tmp_path), remote="true", TT_FAKE_BUNX_FAIL="1")
    assert result.returncode == 0
    assert "Chromium" in result.stdout and "FAILED" in result.stdout
    assert "export UV_SYSTEM_CERTS=1" in env_text.splitlines()  # the uv fix does not depend on it


def test_without_frontend_deps_it_says_what_to_run(tmp_path):
    project = tmp_path / "bare"
    project.mkdir()
    result, env_text, calls = _run(tmp_path, project, remote="true")
    assert result.returncode == 0
    assert calls == []
    assert "bun install" in result.stdout
    assert "export UV_SYSTEM_CERTS=1" in env_text.splitlines()


def test_the_hook_is_wired_as_a_session_start_hook():
    settings = json.loads((_REPO_ROOT / ".claude" / "settings.json").read_text(encoding="utf-8"))
    commands = [h["command"] for group in settings["hooks"]["SessionStart"] for h in group["hooks"]]
    assert any("cloud_session_setup.py" in c for c in commands)
