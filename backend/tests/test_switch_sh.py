"""switch.sh: the laptop is the primary instance, so its code does not wait for prod (owner, 2026-12-19).

`update` used to build only the commit prod ran, so every laptop deploy waited 5-15 minutes
for images to build and for the box to pull them. Now it takes main; `to-prod` is what
checks that prod can read the laptop's data.

Each test runs the real script from a throwaway clone with its own TT_LIVE_ROOT, so nothing
here reads or stops the real laptop instance. `uv` and `bun` are stubs.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
_GIT = ("git", "-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false")


class Sandbox:
    """A clone of a bare origin, with three commits on main and one that was never merged."""

    def __init__(self, tmp: Path) -> None:
        self.repo, self.root, bin_ = tmp / "repo", tmp / "live", tmp / "bin"
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", tmp / "origin"], check=True)
        subprocess.run(["git", "clone", "-q", tmp / "origin", self.repo], check=True, capture_output=True)
        self.git("checkout", "-q", "-B", "main")
        config = self.repo / "backend/app/config.py"
        config.parent.mkdir(parents=True)
        config.write_text("def tt_home(): ...\n")
        (self.repo / "frontend").mkdir()
        (self.repo / "frontend/package.json").write_text("{}\n")
        (self.repo / ".gitignore").write_text("switch.sh\ndata-transfer.sh\ncerts\n.env\n")
        self.commits = [self.commit(f"c{i}") for i in range(3)]
        self.git("push", "-q", "origin", "main")
        self.git("checkout", "-q", "-b", "unmerged")
        self.unmerged = self.commit("unmerged")
        self.git("checkout", "-q", "main")

        shutil.copy(REPO / "switch.sh", self.repo / "switch.sh")
        self._script(self.repo / "data-transfer.sh", 'echo "TRANSFER $*"')
        bin_.mkdir()
        self._script(bin_ / "uv", "exit 0")
        self._script(bin_ / "bun", "exit 0")
        self._script(bin_ / "tailscale", 'echo \'{"Self":{"DNSName":"mac.example."}}\'')
        self.bin = bin_

    @staticmethod
    def _script(path: Path, body: str) -> None:
        path.write_text(f"#!/usr/bin/env bash\n{body}\n")
        path.chmod(0o755)

    def git(self, *args: str) -> str:
        done = subprocess.run([*_GIT, "-C", str(self.repo), *args], check=True, capture_output=True, text=True)
        return done.stdout.strip()

    def commit(self, name: str) -> str:
        (self.repo / "frontend" / name).write_text(name)
        self.git("add", "-A")
        self.git("commit", "-q", "-m", name)
        return self.git("rev-parse", "HEAD")

    def laptop_at(self, ref: str, *, live: bool = True) -> None:
        (self.root / "run").mkdir(parents=True)
        self.git("worktree", "add", "-q", "--detach", str(self.root / "app"), ref)
        (self.root / "live.env").write_text(f"SYNC_ENABLED={'true' if live else 'false'}\n")
        (self.root / "run/built").write_text(ref + "\n")
        # The build calls this interpreter; the start's checks stop on it, before anything listens.
        python = self.root / "app/backend/.venv/bin/python"
        python.parent.mkdir(parents=True)
        self._script(python, '[ "$*" = "-m app.build_data" ]')

    def laptop_commit(self) -> str:
        done = subprocess.run(
            ["git", "-C", self.root / "app", "rev-parse", "HEAD"], check=True, capture_output=True, text=True
        )
        return done.stdout.strip()

    def run(
        self, *args: str, prod: str | None = None, env: dict[str, str] | None = None
    ) -> subprocess.CompletedProcess[str]:
        extra = env or {}
        env = {k: v for k, v in os.environ.items() if not k.startswith(("TT_", "GIT_"))} | extra
        env |= {"PATH": f"{self.bin}:{env['PATH']}", "TT_LIVE_ROOT": str(self.root)}
        if prod:
            env["TT_LIVE_REF"] = prod  # what prod is said to run
        return subprocess.run(
            [self.repo / "switch.sh", *args], env=env, capture_output=True, text=True, timeout=90, check=False
        )


@pytest.fixture
def box(tmp_path) -> Sandbox:
    return Sandbox(tmp_path)


def test_update_takes_main_without_asking_prod(box):
    """No TT_DEPLOY_USER and no reachable prod: the old `update` died here."""
    old, _, main = box.commits
    box.laptop_at(old)
    result = box.run("update")
    assert box.laptop_commit() == main, result.stderr
    assert (box.root / "run/built").read_text().strip() == main


def test_update_takes_a_named_commit(box):
    old, middle, _ = box.commits
    box.laptop_at(old)
    box.run("update", middle)
    assert box.laptop_commit() == middle


@pytest.mark.parametrize("which", ["unmerged", "missing"])
def test_update_refuses_a_commit_that_is_not_on_main(box, which):
    box.laptop_at(box.commits[0])
    result = box.run("update", box.unmerged if which == "unmerged" else "f" * 40)
    assert result.returncode != 0
    assert ("not on main" if which == "unmerged" else "no such commit") in result.stderr
    assert box.laptop_commit() == box.commits[0]


def test_a_commit_that_does_not_build_puts_the_laptop_back(box):
    """The old commit is rebuilt, not trusted: the failed build already changed files under it."""
    old, _, main = box.commits
    box.laptop_at(old)
    marker = box.root / "builds"
    box._script(
        box.bin / "bun",
        f'git rev-parse HEAD >> "{marker}"; [ "$(git rev-parse HEAD)" != {main} ]',
    )
    result = box.run("update")
    assert result.returncode != 0
    assert "did not build" in result.stderr
    assert box.laptop_commit() == old
    builds = marker.read_text().split()
    assert builds[0] == main and builds[-1] == old
    assert (box.root / "run/built").read_text().strip() == old


def test_to_prod_refuses_while_prod_lacks_the_laptops_commit(box):
    old, _, main = box.commits
    box.laptop_at(main)
    for args in (["to-prod"], ["to-prod", "--apply"]):
        result = box.run(*args, prod=old)
        assert result.returncode != 0
        assert f"./deploy.sh {main}" in result.stderr
        assert "TRANSFER" not in result.stdout


def test_to_prod_goes_ahead_when_prod_has_it(box):
    _, middle, main = box.commits
    box.laptop_at(middle)
    for prod in (middle, main):
        result = box.run("to-prod", prod=prod)
        assert result.returncode == 0, result.stderr
        assert "TRANSFER to-prod" in result.stdout


@pytest.mark.parametrize(("laptop", "prod", "expected"), [(2, 0, 2), (0, 2, 2), (1, 1, 1)])
def test_to_laptop_runs_the_newer_of_the_two_commits(box, laptop, prod, expected):
    box.laptop_at(box.commits[laptop], live=False)
    result = box.run("to-laptop", "--apply", prod=box.commits[prod])
    assert "TRANSFER to-dev --apply" in result.stdout, result.stderr
    assert box.laptop_commit() == box.commits[expected]


def test_status_says_how_many_takes_the_box_could_not_check(box):
    """tunatale-bcrf: the list travels with the TTS cache, and the owner is told what to run."""
    box.laptop_at(box.commits[0])
    assert "never checked" not in box.run("status").stdout
    listed = box.root / "data/.tunatale/tts-cache/unchecked"
    listed.mkdir(parents=True)
    for name in ("a.json", "b.json", "c.part"):
        (listed / name).write_text("{}")
    out = box.run("status").stdout
    assert "2 audio take(s)" in out and "./tt-live check-takes" in out


def _report(parked: str) -> str:
    runtime = {k: "1" for k in ("python", "sqlite", "openssl", "ffmpeg", "libopus", "lame", "utc_offset")}
    return json.dumps({"runtime": runtime, "packages": {}, "settings": {"parked_languages": parked}})


def _instances_report(box: Sandbox, *, laptop: str, prod: str | None) -> dict[str, str]:
    """Stub both sides' interpreters: each swallows the piped script and answers with its report."""
    scripts = box.repo / "backend/scripts"
    scripts.mkdir(parents=True, exist_ok=True)
    shutil.copy(REPO / "backend/scripts/compare_instances.py", scripts)
    python = box.root / "app/backend/.venv/bin/python"
    box._script(
        python,
        f'[ "$*" = "-m app.build_data" ] && exit 0\n[ "$1" = - ] || exit 1\ncat >/dev/null\n'
        f'echo "$DATABASE_URLS $PARKED_LANGUAGES" > "{box.root}/seen"\necho \'{_report(laptop)}\'',
    )
    answer = "exit 255" if prod is None else f"cat >/dev/null; echo '{_report(prod)}'"
    box._script(box.bin / "ssh", f'case "$*" in *compose*exec*) {answer} ;; esac')
    with (box.root / "live.env").open("a") as env:
        env.write("PARKED_LANGUAGES='[\"sl\"]'\n")
    (box.root / "app/backend/app/plugins/languages/ceb").mkdir(parents=True, exist_ok=True)
    return {"TT_DEPLOY_USER": "someone"}


def test_compare_passes_when_the_two_instances_match(box):
    box.laptop_at(box.commits[2])
    env = _instances_report(box, laptop="x", prod="x")
    result = box.run("compare", env=env)
    assert result.returncode == 0, result.stderr
    assert "match" in result.stdout
    # The laptop answers with the settings its server runs on, not the dev server's.
    assert (box.root / "seen").read_text() == f'{{"ceb": "sqlite:///{box.root}/data/tunatale_ceb.db"}} ["sl"]\n'


def test_compare_fails_when_they_differ(box):
    box.laptop_at(box.commits[2])
    result = box.run("compare", env=_instances_report(box, laptop="x", prod="y"))
    assert result.returncode == 1
    assert "PARKED_LANGUAGES" in result.stdout


@pytest.mark.parametrize("args", [("to-prod",), ("to-prod", "--apply"), ("to-laptop",)])
def test_a_switch_ends_by_naming_what_differs_and_still_switches(box, args):
    box.laptop_at(box.commits[2], live=args[0] == "to-prod")
    env = _instances_report(box, laptop="x", prod="y")
    result = box.run(*args, prod=box.commits[2], env=env)
    assert result.returncode == 0, result.stderr
    assert result.stdout.index("TRANSFER") < result.stdout.index("PARKED_LANGUAGES")


def test_an_instance_that_cannot_be_read_is_said_not_passed(box):
    box.laptop_at(box.commits[2])
    result = box.run("compare", env=_instances_report(box, laptop="x", prod=None))
    assert result.returncode == 2
    assert "NOT compared" in result.stderr


def test_deploy_compares_after_the_box_is_healthy():
    deploy = (REPO / "deploy.sh").read_text()
    assert deploy.index('echo "==> deployed $TAG"') < deploy.index('"$REPO_ROOT/switch.sh" compare')
