#!/usr/bin/env python3
"""Say at SessionStart when CI or the local gate is over its time budget (tunatale-9i5k.8).

CI doubled in three months and nobody was told. One run proves nothing (GitHub's machines come
in two speeds, 1.4x apart), so this reads medians: the last 20 green CI runs on main, and the
last 20 full passing local gates. While either is over, one rolling bead (label `gate-slow`)
says which job ends last and which step grew.

Advisory: it always exits 0. Silence means "measured, and within budget"; a check that could
not run prints a line. Closing the bead means "handled": only runs after that can open another.
"""

from __future__ import annotations

import datetime as dt
import json
import os
import statistics
import subprocess
import sys
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from take_gave_up_bead import BDFailure, create_bead, load_beads, open_bead, update_bead  # noqa: E402

# The owner's targets (2026-12-23), and how far over one a median may go.
CI_TARGET_S = 180
LOCAL_TARGET_S = 180
MARGIN = 1.10

WINDOW = 20  # runs in a median, and in the median before it that growth is measured against
LABEL = "gate-slow"
GH = "gh"
WORKFLOW = "ci.yml"
ASK_EVERY = dt.timedelta(hours=24)
# A gate counts when each of its three parallel groups got to its end.
FULL_GATE_STEPS = ("Tests", "E2E smoke tests", "Peer-sync round-trip", "Walkthrough check")
# A laptop that slept through a gate; real ones take 3 to 6 minutes.
ASLEEP_S = 1500

TITLE = "CI or the local gate is over its time budget (rolling; close when handled)"
INTRO = (
    "Kept by .claude/hooks/gate_budget_bead.py; the budgets are at its top, and the last campaign is "
    "briefs/design-ci-speed-2026-12-23.md. Close this bead when handled: only runs after that count."
)


class Unmeasured(Exception):
    """This side could not be judged; the reason is printed."""


def _now():
    return dt.datetime.now(dt.timezone.utc)


def _parse(stamp):
    return dt.datetime.fromisoformat(stamp.replace("Z", "+00:00"))


def _seconds(start, end):
    return (_parse(end) - _parse(start)).total_seconds()


def _clock(seconds):
    whole = round(seconds)
    return f"{whole // 60} min {whole % 60} s"


def _common_dir():
    proc = subprocess.run(["git", "rev-parse", "--git-common-dir"], capture_output=True, text=True, check=True)
    return Path(proc.stdout.strip()).resolve()


# A run is {"at": start, "wall": seconds, "jobs": {name: {"end": seconds from start, "steps": {name: seconds}}}}.
# A local gate has the same shape, with its parallel groups as the jobs.


def _gh(path):
    try:
        proc = subprocess.run([GH, "api", path], capture_output=True, text=True, timeout=15)
    except (OSError, subprocess.SubprocessError) as exc:
        raise Unmeasured(f"gh failed: {exc}") from exc
    if proc.returncode != 0:
        reason = (proc.stderr.strip() or proc.stdout.strip() or f"exit {proc.returncode}").splitlines()[0]
        raise Unmeasured(f"gh failed: {reason}")
    try:
        return json.loads(proc.stdout)
    except ValueError as exc:
        raise Unmeasured(f"gh failed: {exc}") from exc


def _ci_run(run_id):
    payload = _gh(f"repos/{{owner}}/{{repo}}/actions/runs/{run_id}/jobs?per_page=100")
    jobs = [job for job in payload["jobs"] if job["conclusion"] == "success"]
    if not jobs:
        raise Unmeasured(f"green run {run_id} has no finished job")
    start = min(job["started_at"] for job in jobs)
    return {
        "at": start,
        "wall": _seconds(start, max(job["completed_at"] for job in jobs)),
        "jobs": {
            job["name"]: {
                "end": _seconds(start, job["completed_at"]),
                "steps": {
                    step["name"]: _seconds(step["started_at"], step["completed_at"])
                    for step in job["steps"]
                    if step.get("started_at") and step.get("completed_at")
                },
            }
            for job in jobs
        },
    }


def ci_runs(cache_path):
    """The newest green runs on main, oldest first. A green run never changes, so each is fetched once."""
    try:
        cache = json.loads(cache_path.read_text(encoding="utf-8"))
        known, asked_at = cache["runs"], _parse(cache["asked_at"])
    except (OSError, ValueError, KeyError, TypeError):
        known, asked_at = {}, None
    if asked_at is None or _now() - asked_at >= ASK_EVERY:
        listing = _gh(
            f"repos/{{owner}}/{{repo}}/actions/workflows/{WORKFLOW}/runs"
            f"?branch=main&event=push&status=success&per_page={2 * WINDOW}"
        )
        ids = [str(run["id"]) for run in listing["workflow_runs"]]
        new = [run_id for run_id in ids if run_id not in known]
        with ThreadPoolExecutor(max_workers=8) as pool:
            fetched = dict(zip(new, pool.map(_ci_run, new)))
        known = {run_id: fetched.get(run_id) or known[run_id] for run_id in ids}
        partial = cache_path.with_name(f"{cache_path.name}.{os.getpid()}")
        partial.write_text(json.dumps({"asked_at": _now().isoformat(), "runs": known}), encoding="utf-8")
        partial.replace(cache_path)
    return sorted(known.values(), key=lambda run: run["at"])


def local_gates(history_path):
    """Full passing gates from test.sh's step history, oldest first."""
    try:
        lines = history_path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError as exc:
        raise Unmeasured(str(exc)) from exc
    gates = []
    current = {}
    for line in lines:
        fields = line.split("\t")
        if len(fields) < 7:  # before the tree id was recorded
            continue
        end, group, name, code, elapsed, _load, tree = fields[:7]
        # A gate runs each step once, so a step seen again on the same tree is the next gate.
        if tree not in current or name in current[tree]:
            current[tree] = {}
            gates.append(current[tree])
        current[tree][name] = (group, _parse(end), code, float(elapsed))

    runs = []
    for steps in gates:
        if any(code != "0" for _, _, code, _ in steps.values()) or not set(FULL_GATE_STEPS) <= set(steps):
            continue
        start = min(end - dt.timedelta(seconds=elapsed) for _, end, _, elapsed in steps.values())
        jobs = {}
        for name, (group, end, _, elapsed) in steps.items():
            job = jobs.setdefault(group, {"end": 0.0, "steps": {}})
            job["end"] = max(job["end"], (end - start).total_seconds())
            job["steps"][name] = elapsed
        wall = max(job["end"] for job in jobs.values())
        if wall <= ASLEEP_S:
            runs.append({"at": start.strftime("%Y-%m-%dT%H:%M:%SZ"), "wall": wall, "jobs": jobs})
    return sorted(runs, key=lambda run: run["at"])


def _step_medians(runs, job):
    seconds = {}
    for run in runs:
        for name, value in run["jobs"].get(job, {"steps": {}})["steps"].items():
            seconds.setdefault(name, []).append(value)
    return {name: statistics.median(values) for name, values in seconds.items()}


def explain(runs):
    """Which job ended last most often, and which of its steps grew most against the runs before."""
    recent, before = runs[-WINDOW:], runs[-2 * WINDOW : -WINDOW]
    last = Counter(max(run["jobs"], key=lambda name: run["jobs"][name]["end"]) for run in recent)
    job, times = last.most_common(1)[0]
    text = f"`{job}` ended last in {times} of {len(recent)}"
    old, new = _step_medians(before, job), _step_medians(recent, job)
    if not old:
        return f"{text}; no earlier runs to compare its steps with."
    step = max(new, key=lambda name: new[name] - old.get(name, 0))
    if new[step] - old.get(step, 0) < 2:
        return f"{text}; none of its steps grew against the {len(before)} runs before."
    return (
        f"{text}; its step `{step}` grew most: {old.get(step, 0):.0f} s to {new[step]:.0f} s "
        f"(medians, against the {len(before)} runs before)."
    )


def judge(runs, kind, target, closed):
    """The median in seconds when it is over budget, else None. Raises Unmeasured on too few runs."""
    if len(runs) < WINDOW:
        raise Unmeasured(f"{len(runs)} of {WINDOW} {kind}")
    median = statistics.median(run["wall"] for run in runs[-WINDOW:])
    if median <= target * MARGIN:
        return None
    if closed:
        since = sum(run["at"] > closed["closed_at"] for run in runs)
        if since < WINDOW:
            raise Unmeasured(f"{since} of {WINDOW} {kind} since {closed['id']} was closed")
    return median


def _run():
    shared = _common_dir()
    problems = []
    try:
        beads = load_beads(LABEL)
    except BDFailure as exc:
        beads = None
        problems.append(f"bd failed: {exc}")
    closed = max(
        (bead for bead in beads or [] if bead.get("status") == "closed" and bead.get("closed_at")),
        key=lambda bead: bead["closed_at"],
        default=None,
    )

    over, paragraphs, unmeasured = [], [], []
    for name, kind, target, read in (
        ("CI", "green runs", CI_TARGET_S, lambda: ci_runs(shared / "tt-ci-times.json")),
        ("the local gate", "full passing gates", LOCAL_TARGET_S, lambda: local_gates(shared / "tt-test-history.log")),
    ):
        try:
            runs = read()
            median = judge(runs, kind, target, closed)
        except Unmeasured as exc:
            unmeasured.append(f"{name} not checked: {exc}")
            continue
        if median is not None:
            budget = _clock(target * MARGIN)
            over.append(f"{name} takes {_clock(median)} (budget {budget})")
            paragraphs.append(
                f"{name[0].upper()}{name[1:]}: median {_clock(median)} over the last {WINDOW} {kind}, "
                f"budget {budget}. {explain(runs)}"
            )

    bead = open_bead(beads or [])
    if over:
        where = ""
        if beads is not None:
            description = "\n\n".join([INTRO, *paragraphs])
            try:
                if bead is None:
                    bead_id = create_bead(TITLE, description, LABEL)
                else:
                    bead_id = str(bead["id"])
                    if bead.get("description") != description:
                        update_bead(bead_id, TITLE, description)
                where = f": bd show {bead_id}  (close it when handled)"
            except BDFailure as exc:
                problems.append(f"bd failed: {exc}")
        print(f"Over the time budget: {', '.join(over)}{where}")
    elif bead is not None and not unmeasured:
        print(f"CI and the local gate are back within their time budgets: close {bead['id']}")
    if unmeasured or problems:
        print(f"gate-budget: {'; '.join(unmeasured + problems)}")


def main() -> int:
    try:
        _run()
    except Exception as exc:
        print(f"gate-budget: error: {exc!r}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
