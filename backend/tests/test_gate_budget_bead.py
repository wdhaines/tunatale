"""Tests for the SessionStart hook that says when CI or the local gate is over its time budget.

`gh` and `bd` are fakes on PATH that record their argv, and the shared .git folder is a
throwaway repo's, so nothing here reads GitHub or writes the live backlog. A check that
could not run must SAY so: silence is reserved for "measured, and within budget".
"""

from __future__ import annotations

import datetime as dt
import importlib.util
import json
import os
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

_REPO_ROOT = Path(__file__).resolve().parents[2]
_HOOK = _REPO_ROOT / ".claude" / "hooks" / "gate_budget_bead.py"
_T0 = dt.datetime(2026, 12, 1, tzinfo=dt.UTC)

_FAKE = """#!/usr/bin/env python3
import json, os, sys
from pathlib import Path
name = os.path.basename(sys.argv[0])
root = Path(os.environ["TT_FAKE_ROOT"])
with open(root / f"{name}-calls.jsonl", "a", encoding="utf-8") as handle:
    handle.write(json.dumps(sys.argv[1:]) + "\\n")
if (root / f"{name}-fails").exists():
    sys.stderr.write(f"fake {name} broke\\n")
    sys.exit(1)
if name == "gh":
    path = sys.argv[2]
    if "/jobs" in path:
        print((root / f"jobs-{path.split('/runs/')[1].split('/')[0]}.json").read_text())
    else:
        print((root / "runs.json").read_text())
elif sys.argv[1] == "list":
    print((root / "beads.json").read_text())
elif sys.argv[1] == "create":
    print('{"id": "tunatale-fake1"}')
"""


def _iso(moment):
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


@pytest.fixture
def env(tmp_path, monkeypatch):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name in ("gh", "bd"):
        (bin_dir / name).write_text(_FAKE)
        (bin_dir / name).chmod(0o755)
    monkeypatch.setenv("PATH", str(bin_dir) + os.pathsep + os.environ["PATH"])
    monkeypatch.setenv("TT_FAKE_ROOT", str(tmp_path))
    (tmp_path / "beads.json").write_text("null")
    repo = tmp_path / "repo"
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    monkeypatch.chdir(repo)
    spec = importlib.util.spec_from_file_location("gate_budget_bead", _HOOK)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    it = SimpleNamespace(module=module, root=tmp_path, git=repo / ".git")
    _ci(it, [170] * 40)
    _local(it, [170] * 40)
    return it


def _ci(env, backend_seconds):
    """One green run an hour, oldest first: `backend` takes the given time, `e2e` always 100 s."""
    runs = []
    for index, seconds in enumerate(backend_seconds):
        start = _T0 + dt.timedelta(hours=index)

        def at(offset, start=start):
            return _iso(start + dt.timedelta(seconds=offset))

        runs.append({"id": index + 1, "created_at": at(0)})
        jobs = [
            {
                "name": "backend",
                "conclusion": "success",
                "started_at": at(0),
                "completed_at": at(seconds),
                "steps": [
                    {"name": "Set up job", "started_at": at(0), "completed_at": at(20)},
                    {"name": "Run tests", "started_at": at(20), "completed_at": at(seconds)},
                ],
            },
            {
                "name": "e2e",
                "conclusion": "success",
                "started_at": at(0),
                "completed_at": at(100),
                "steps": [{"name": "Playwright", "started_at": at(0), "completed_at": at(100)}],
            },
            {"name": "never ran", "conclusion": "skipped", "started_at": at(0), "completed_at": at(9000), "steps": []},
        ]
        (env.root / f"jobs-{index + 1}.json").write_text(json.dumps({"jobs": jobs}))
    # GitHub lists the newest first.
    (env.root / "runs.json").write_text(json.dumps({"workflow_runs": runs[::-1]}))


_STEPS = [
    ("backend", "Ruff lint", 1),
    ("frontend", "Frontend format check", 1),
    ("frontend", "E2E smoke tests", 90),
    ("peer_sync", "Peer-sync round-trip", 60),
    ("peer_sync", "Walkthrough check", 40),
]


def _gate(start, tests, *, red=False, tree="t"):
    clock = {}
    lines = []
    for group, name, seconds in [*_STEPS, ("backend", "Tests", tests - 1)]:
        clock[group] = clock.get(group, 0) + seconds
        rc = "1" if red and name == "Tests" else "0"
        end = _iso(start + dt.timedelta(seconds=clock[group]))
        lines.append((end, f"{end}\t{group}\t{name}\t{rc}\t{seconds:.1f}\t3.18\t{tree}\n"))
    return [line for _, line in sorted(lines, key=lambda pair: pair[0])]


def _local(env, walls, **kwargs):
    lines = [
        line
        for i, wall in enumerate(walls)
        for line in _gate(_T0 + dt.timedelta(hours=i), wall, tree=f"t{i}", **kwargs)
    ]
    (env.git / "tt-test-history.log").write_text("".join(lines))


def _calls(env, name):
    path = env.root / f"{name}-calls.jsonl"
    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


def _run(env, capsys):
    assert env.module.main() == 0
    return capsys.readouterr().out


def _option(args, flag):
    return args[args.index(flag) + 1]


def test_the_budgets_are_the_owners_targets_plus_ten_percent(env):
    assert (env.module.CI_TARGET_S, env.module.LOCAL_TARGET_S, env.module.MARGIN) == (180, 180, 1.10)


def test_under_budget_is_silent(env, capsys):
    assert _run(env, capsys) == ""
    assert [call[0] for call in _calls(env, "bd")] == ["list"]


def test_between_target_and_budget_is_silent(env, capsys):
    _ci(env, [197] * 40)
    _local(env, [197] * 40)
    assert _run(env, capsys) == ""


def test_ci_over_budget_names_the_job_and_the_step_that_grew(env, capsys):
    _ci(env, [150] * 20 + [260] * 20)
    assert _run(env, capsys) == (
        "Over the time budget: CI takes 4 min 20 s (budget 3 min 18 s): bd show tunatale-fake1  (close it when handled)\n"
    )
    create = _calls(env, "bd")[1]
    assert create[0] == "create"
    assert _option(create, "-l") == "gate-slow"
    description = _option(create, "-d")
    assert "CI: median 4 min 20 s over the last 20 green runs, budget 3 min 18 s" in description
    assert "`backend` ended last in 20 of 20" in description
    assert "`Run tests` grew most: 130 s to 240 s" in description


def test_local_over_budget_names_the_group_and_step(env, capsys):
    _local(env, [150] * 20 + [240] * 20)
    assert "the local gate takes 4 min 0 s (budget 3 min 18 s)" in _run(env, capsys)
    description = _option(_calls(env, "bd")[1], "-d")
    assert "`backend` ended last in 20 of 20" in description
    assert "`Tests` grew most: 149 s to 239 s" in description


def test_slow_runs_among_fast_ones_are_silent(env, capsys):
    _ci(env, [170] * 21 + [400] * 9 + [170] * 10)
    _local(env, [170] * 21 + [400] * 9 + [170] * 10)
    assert _run(env, capsys) == ""


def test_too_few_runs_says_the_check_could_not_run(env, capsys):
    _ci(env, [400] * 19)
    _local(env, [400] * 3)
    out = _run(env, capsys)
    assert out == (
        "gate-budget: CI not checked: 19 of 20 green runs; the local gate not checked: 3 of 20 full passing gates\n"
    )
    assert "create" not in [call[0] for call in _calls(env, "bd")]


def test_failing_gh_says_so_and_the_local_gate_is_still_judged(env, capsys):
    (env.root / "gh-fails").touch()
    _local(env, [240] * 40)
    out = _run(env, capsys)
    assert "gate-budget: CI not checked: gh failed: fake gh broke" in out
    assert "the local gate takes 4 min 0 s" in out


def test_missing_gh_says_so(env, capsys, monkeypatch):
    (env.root / "bin" / "gh").unlink()
    monkeypatch.setattr(env.module, "GH", "gh-that-is-not-installed")
    assert "gate-budget: CI not checked: gh failed: " in _run(env, capsys)


def test_github_is_asked_once_a_day_and_never_twice_about_one_run(env, capsys, monkeypatch):
    _run(env, capsys)
    assert len(_calls(env, "gh")) == 41
    _run(env, capsys)
    assert len(_calls(env, "gh")) == 41
    later = dt.datetime.now(dt.UTC) + dt.timedelta(hours=25)
    monkeypatch.setattr(env.module, "_now", lambda: later)
    _run(env, capsys)
    assert len(_calls(env, "gh")) == 42


def test_a_failed_answer_is_not_cached(env, capsys):
    (env.root / "gh-fails").touch()
    assert "CI not checked" in _run(env, capsys)
    (env.root / "gh-fails").unlink()
    assert _run(env, capsys) == ""


def test_a_broken_cache_is_asked_again(env, capsys):
    (env.git / "tt-ci-times.json").write_text("{not json")
    assert _run(env, capsys) == ""
    assert len(_calls(env, "gh")) == 41


def test_red_and_partial_gates_do_not_count(env, capsys):
    log = env.git / "tt-test-history.log"
    good = log.read_text()
    red = "".join(line for i in range(30) for line in _gate(_T0 + dt.timedelta(days=9, hours=i), 400, red=True))
    partial = "".join(
        _gate(_T0 + dt.timedelta(days=20, hours=i), 400, tree=f"p{i}")[0] for i in range(30)
    )  # stopped after one step
    log.write_text(good + red + partial)
    assert _run(env, capsys) == ""


def test_two_gates_on_one_tree_are_two_runs(env, capsys):
    """A backend step of the second gate logs before its first frontend step does."""
    lines = [line for i in range(20) for line in _gate(_T0 + dt.timedelta(hours=i), 170, tree="same")]
    (env.git / "tt-test-history.log").write_text("".join(lines))
    assert _run(env, capsys) == ""


def test_open_bead_is_updated_only_when_its_text_differs(env, capsys):
    _ci(env, [260] * 40)
    _run(env, capsys)
    text = _option(_calls(env, "bd")[1], "-d")
    bead = {"id": "tunatale-open", "status": "open", "closed_at": None, "description": text}
    (env.root / "beads.json").write_text(json.dumps([bead]))
    assert "bd show tunatale-open" in _run(env, capsys)
    assert _calls(env, "bd")[-1][0] == "list"
    (env.root / "beads.json").write_text(json.dumps([bead | {"description": "stale"}]))
    _run(env, capsys)
    assert _calls(env, "bd")[-1][:2] == ["update", "tunatale-open"]


def test_open_bead_with_everything_back_in_budget_asks_to_be_closed(env, capsys):
    bead = {"id": "tunatale-open", "status": "open", "closed_at": None, "description": "old"}
    (env.root / "beads.json").write_text(json.dumps([bead]))
    assert _run(env, capsys) == "CI and the local gate are back within their time budgets: close tunatale-open\n"


def test_after_a_close_only_newer_runs_can_open_another(env, capsys):
    _ci(env, [260] * 40)
    closed = {"id": "tunatale-old", "status": "closed", "description": "old"}
    after_33 = closed | {"closed_at": _iso(_T0 + dt.timedelta(hours=32, minutes=30))}
    (env.root / "beads.json").write_text(json.dumps([after_33]))
    assert _run(env, capsys) == "gate-budget: CI not checked: 7 of 20 green runs since tunatale-old was closed\n"
    after_10 = closed | {"closed_at": _iso(_T0 + dt.timedelta(hours=9, minutes=30))}
    (env.root / "beads.json").write_text(json.dumps([after_10]))
    assert "bd show tunatale-fake1" in _run(env, capsys)


def test_failing_bd_still_says_what_is_over(env, capsys):
    (env.root / "bd-fails").touch()
    _ci(env, [260] * 40)
    out = _run(env, capsys)
    assert "CI takes 4 min 20 s" in out
    assert "gate-budget: bd failed: fake bd broke" in out


def test_an_unexpected_error_is_one_line_and_exit_zero(env, capsys, monkeypatch):
    def boom():
        raise RuntimeError("no")

    monkeypatch.setattr(env.module, "_common_dir", boom)
    assert _run(env, capsys) == "gate-budget: error: RuntimeError('no')\n"


def test_the_step_names_it_needs_are_still_in_test_sh(env):
    source = (_REPO_ROOT / "test.sh").read_text()
    for name in env.module.FULL_GATE_STEPS:
        assert f'"{name}"' in source


def test_the_hook_is_wired_and_reads_the_real_workflow(env):
    assert "gate_budget_bead.py" in (_REPO_ROOT / ".claude" / "settings.json").read_text()
    assert (_REPO_ROOT / ".github" / "workflows" / env.module.WORKFLOW).exists()
