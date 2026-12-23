#!/usr/bin/env python3
"""SessionStart: ready a Claude Code CLOUD container for the full ./test.sh (tunatale-1l26.13).

A fresh cloud container needed three manual steps before the gate ran in full (2026-11-04):
the image's Chromium build did not match the repo's Playwright, its headless shell was a
wrapper adding --font-render-hinting=none / --disable-lcd-text / --force-color-profile=srgb
(CI runs the plain binary), and UV_NATIVE_TLS made every uv call print a deprecation warning.

In a cloud session (CLAUDE_CODE_REMOTE == "true", which Claude Code sets there and leaves
unset in the local CLI: code.claude.com/docs/en/hooks.md) this hook:

0. installs the frontend deps from the lockfile (`bun install --frozen-lockfile`) when
   frontend/node_modules is missing: the first cloud gate (2026-12-16) died at
   `oxfmt: command not found` because this hook only said to run it;
1. installs the Chromium build the repo's Playwright pins (read from
   frontend/node_modules/playwright-core/browsers.json, never a literal) into a folder of its
   own, unless that build is already there;
2. points PLAYWRIGHT_BROWSERS_PATH at that folder, so Playwright runs the real binary it
   downloaded, never the image's wrapper;
3. unsets UV_NATIVE_TLS and sets UV_SYSTEM_CERTS=1;
4. sets TT_CPU_BUDGET_SCALE, which ./test.sh passes on as --cpu-budget-scale: the container
   is x86 Linux and reads ~1.7x the laptop after calibration (tests/_helpers/cpu_budget.py),
   so the first cloud gate failed two tests on budget. CI runs on arm64 and needs none.

(2) to (4) go to CLAUDE_ENV_FILE, appended, so other hooks' lines survive. That file is
sourced by the shell before each command, which is why a plain `unset` line works.

Locally it does nothing. It never blocks a session: a failure prints one loud line and the
hook still exits 0. The owner allows cdn.playwright.dev (it redirects to
storage.googleapis.com) in the cloud environment's network settings, or the download fails.
"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

#: The ``--cpu-budget-scale`` of an x86 Linux machine, measured on GitHub's (2026-11-05).
#: ci.yml passes none: its budget job runs on arm64 since tunatale-9i5k.7.
X86_CPU_BUDGET_SCALE = "1.8"


def _chromium_builds(frontend: Path) -> list[str] | None:
    """Folder names Playwright installs for chromium and its headless shell, or None without deps."""
    manifest = frontend / "node_modules" / "playwright-core" / "browsers.json"
    if not manifest.is_file():
        return None
    revisions = {b["name"]: b["revision"] for b in json.loads(manifest.read_text(encoding="utf-8"))["browsers"]}
    return [f"chromium-{revisions['chromium']}", f"chromium_headless_shell-{revisions['chromium-headless-shell']}"]


def main() -> int:
    if os.environ.get("CLAUDE_CODE_REMOTE") != "true":
        return 0
    project = Path(os.environ.get("CLAUDE_PROJECT_DIR") or Path.cwd())
    frontend = project / "frontend"
    browsers = Path(os.environ.get("TT_CLOUD_BROWSERS") or Path.home() / ".cache" / "tt-playwright")

    if not (frontend / "node_modules").is_dir() and (frontend / "package.json").is_file():
        done = subprocess.run(
            ["bun", "install", "--frozen-lockfile"], cwd=frontend, capture_output=True, text=True
        )
        if done.returncode != 0:
            print(f"cloud setup: `bun install` FAILED (exit {done.returncode}); the frontend half of ./test.sh will not run")
        else:
            print("cloud setup: installed the frontend deps (bun install --frozen-lockfile)")

    builds = _chromium_builds(frontend)
    if builds is None:
        print("cloud setup: no frontend deps yet; run `cd frontend && bun install`, then start a new session")
    elif not all((browsers / name).is_dir() for name in builds):
        browsers.mkdir(parents=True, exist_ok=True)
        done = subprocess.run(
            ["bunx", "playwright", "install", "chromium"],
            cwd=frontend,
            env={**os.environ, "PLAYWRIGHT_BROWSERS_PATH": str(browsers)},
            capture_output=True,
            text=True,
        )
        if done.returncode != 0:
            print(
                f"cloud setup: Chromium download FAILED (exit {done.returncode}); is cdn.playwright.dev "
                "allowed in the environment's network settings? e2e will not run"
            )
        else:
            print(f"cloud setup: installed {', '.join(builds)} into {browsers}")

    env_file = os.environ.get("CLAUDE_ENV_FILE")
    if env_file:
        with open(env_file, "a", encoding="utf-8") as out:
            out.write(f"export PLAYWRIGHT_BROWSERS_PATH={browsers}\n")
            out.write("unset UV_NATIVE_TLS\n")
            out.write("export UV_SYSTEM_CERTS=1\n")
            out.write(f"export TT_CPU_BUDGET_SCALE={X86_CPU_BUDGET_SCALE}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
