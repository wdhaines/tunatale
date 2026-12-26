---
paths:
  - "test.sh"
  - ".github/**"
  - ".claude/hooks/**"
  - ".claude/settings.json"
---

# The gate, the hooks, and CI

AGENTS.md carries the operating rules; this is the mechanism behind them. The
local/CI asymmetries are in `testing.md` § "What a green gate means".

## Running the gate

```bash
/Users/wdhaines/CascadeProjects/tunatale/test.sh > /tmp/gate.txt 2>&1
```

Nothing may follow the gate in the same command — not an `echo $?`, and not one
on its own line either. Any later command supplies the exit status the harness
reports, so a failed gate can read as success. A relative `./test.sh` silently
misses when an earlier `cd` has persisted across tool calls. Both mistakes have
reported success on runs whose log ended in `=== FAILED ... ===`, so the log tail
is the only evidence.

In the log, require `=== All checks passed ===` (the failure form is
`=== FAILED (backend=N frontend=N peer_sync=N) ===`), 100.00% backend coverage,
and a sane ruff count: the `N files already formatted` line only grows, so
compare it with the previous run's log — a drop, or a two-digit N, means
discovery broke. (`.git/tt-test-history.log` records each step's exit code and
timing, not this count.) Never `cd` away from the repo in a session that will run
the gate. The commit gate is the backstop: it prompts when no recorded
fingerprint matches the tree, and you should not click past it.

## CI job layout

CI is authoritative and runs every check `./test.sh` runs, so green locally is
necessary but not sufficient. One sample point is local-only: the backend suite at
UTC (CI runs it at `Etc/GMT-3`; see `testing.md` § "The asymmetries"). Adding a check to `test.sh` obliges you to add it to
`ci.yml` in the same commit; the reverse is not required.

`.github/workflows/ci.yml` runs six parallel jobs: `backend` (ruff → checkers →
pytest with the CPU budget, at `Etc/GMT-3` in CI), `backend-hostile-hour`
(the full suite in a computed 04:xx zone, then the rollover band), `frontend`
(format, lint, `check:api`, svelte-check, vitest and the coverage gate, plus the
Cebuano lemma table check in the background), `e2e` twice, and `anki-gates` (oracle
parity and peer-sync, then the walkthrough's Showboat blocks). Job count, not job
speed, drives CI's tail latency — which is why the two Anki gates share a job,
why only `e2e` is a matrix, why the walkthrough check moved into `anki-gates`
rather than a job of its own (`backend` is the longest job, and the check's ~31 s
at its end set CI's wall-clock, tunatale-1l26.14), and why the offset and lemma
jobs were folded into `backend` and `frontend` (tunatale-1l26.16).

`e2e` is the exception: a two-way matrix, `e2e (1)` and `e2e (2)`, each running half the
spec files with Playwright's `--shard` (tunatale-9i5k.6). It is short of CPU, so only a
second machine makes it faster. There is room for a sixth job: over 106 runs between
2026-12-19 and 12-23 the last job to start waited 8.5 s at the median and 24 s at most.
Measure that again before adding a seventh. The `E2E shard check` step fails if a spec is
in neither half or in both.

**Processors** (tunatale-9i5k.7, owner 2026-12-23). `backend` and `backend-hostile-hour` run
on GitHub's arm64 machines, which are free for a public repo; `frontend`, `e2e` and
`anki-gates` run on x64. The gain is in the slow runs: over five runs a side `backend` went
from a median of 178 s (154 to 226) to 169 s (160 to 184), and `backend-hostile-hour` did not
move (150 and 154 s). Both kinds of machine come in a fast and a slow version. The laptop is arm64 and the box is x64, so the suite's only run
on the box's processor is the `suite` job in `deploy.yml`. The image build needs it, and
builds the commit it tested. If that job is red while CI is green, suspect a difference
between the processors, and do not loosen a tolerance to get past it.
`tests/test_ci_processors.py` holds the arrangement. The CPU budget's scale belongs to one
processor: re-measure it if `backend` moves again (`tests/_helpers/cpu_budget.py`).

- `backend` runs its pytest at `Etc/GMT-3` (UTC+3) in CI only; the local gate
  stays UTC, so every change is still tested at both offsets. That band is where
  the only offset bug this repo has found reproduces; a matrix at the extremes
  (UTC+14, UTC−12) passes it. The measurement is in the comment on the job's
  Test step. A red here while the local gate is green means a fixture encodes an
  offset assumption.
- `backend-hostile-hour`'s full run sits at 04:xx, and after it a band step
  re-runs every test that read the rollover, each placed 30 s before 04:00
  (`tests/_helpers/rollover_band.py`); see `.claude/rules/testing.md`.
- Three jobs override the workflow's `TZ: UTC`: `backend` (offset),
  `backend-hostile-hour` (clock), and `anki-gates`, which runs both Anki gates at
  the 04:00 rollover via `.github/actions/hostile-hour-tz`, then the oracle gate
  again at 01:00 (`hour: "1"`), the side of the rollover where the local date and
  Anki's day disagree (Layer 91: nothing sampled it, and a day-ahead "today"
  reached main). The Anki gates need
  the rollover specifically: `backend-hostile-hour` is in the band on every run
  but passes no `--run-oracle`, so it cannot catch a parity bug there, and a
  parity job left at `TZ: UTC` would reach the band about once in 600 runs.
- If `anki-gates` is red at the boundary while `backend` is green, suspect
  product code first. That is the opposite of the guidance for
  `backend`, because only `anki-gates` has an oracle that can tell "TT
  and Anki disagree about the day" from "a fixture encodes a wall-clock
  assumption".
- The clock/offset checks are the only CI-only checks. The one local-only sample
  point is the backend suite at UTC, given up when `backend-hostile-tz` folded into
  `backend` (PR #572, owner 2026-12-13).
- `backend`, `backend-hostile-hour` and `anki-gates` start from the Python files main's
  last run compiled (`.github/actions/compiled-python`, tunatale-9i5k.4). A stale one
  app file would pass a test on old code; what prevents it is
  `backend/scripts/stamp_source_times.py`, which makes each source's modified time from
  its bytes, not the cache key. (pytest checks its rewritten test files by a hash of the
  source, so those are safe either way.) Never restore that cache without the stamp step.
  Its key leaves the processor out: `backend` saves on arm64, `anki-gates` restores on x64.
- CI installs lean: every backend job runs `uv sync --no-default-groups --group
  dev` with `UV_NO_SYNC: "1"` at job level, so classla, stanza, torch and
  transformers are absent. A test may import only what the `dev` group declares;
  anything transitive through the language groups (e.g. `yaml` via transformers)
  passes locally and fails all three backend jobs with `ModuleNotFoundError`.
  Declare it in `dev` and never widen CI's groups.

## Hooks (`.claude/settings.json`)

- **Commit gate** (PreToolUse). `git commit` asks for confirmation unless
  `./test.sh` has passed on the exact current tree. On success `test.sh` records a
  tree fingerprint via `.claude/hooks/commit_gate.py --record`; a failing run
  deletes it, so a flaky green cannot outlive a red on the same tree. The
  fingerprint covers every path that differs from HEAD or is untracked, with its
  content, so staging does not change it. The hook matches `git commit` only in
  command position and ignores quoted arguments (`opencode run ... "Run: git
  commit"` commits nothing and is not gated); a shell `-c` argument is exempt from
  that narrowing, because there the quoted string is a command line.
- **Pipe guard** (PreToolUse). `.claude/hooks/gate_pipe_guard.py` denies any
  command that pipes `./test.sh` (`| tail`, `| tee`, `| grep`). A pipeline's `$?`
  is the last command's, so a failed gate reads as 0, and `tail -n` discards the
  failure detail you piped in order to see. Searching for the string (`grep
  test.sh …`, `cat test.sh | head`) is unaffected. `test.sh` tees every run to
  `.git/tt-test-last.log` and names it in the FAILED banner.
- **Per-step history** (`.git/tt-test-history.log`). Every `./test.sh` step runs
  through a `log_step` wrapper that appends one TSV line per step on every local
  run: `timestamp  group  step-name  exit-code  elapsed-seconds  1min-load
  tree-id`. The tree id is `commit_gate.py::tree_id` (HEAD plus the dirty-tree
  fingerprint) and separates a flake (same tree, red then green) from a fix; older
  lines have six columns. The log is append-only, so a local flake rate can be
  read back the way CI's can, e.g.
  `awk -F'\t' '$3=="E2E smoke tests"' .git/tt-test-history.log`.
- **Submodule-pointer auto-stage** (PreToolUse).
  `.claude/hooks/stage_submodule_pointer.py` stages `.beads-tasks` onto any
  `git commit` that already carries other content. Its guards all fail open, so
  it can never block a commit: initialised submodule, actually drifted, HEAD
  contained in a remote-tracking branch, not `--dry-run`, and something else
  already going in. It is order-independent with the commit gate, because
  `ignore = all` keeps the gitlink out of `git diff HEAD --name-only`, so staging
  it cannot invalidate a green `./test.sh`.
- **Agent mail and claims** (SessionStart). Lists the count and the newest three
  unread messages from `./.beads-tasks/mail.sh unread`, then every bead in
  progress with its claimant (see the `beads` skill § "Claiming work"). Prints
  nothing when bd is not installed.
- **Gave-up words** (SessionStart). `.claude/hooks/take_gave_up_bead.py` reads the live
  `warnings.log` (and its rotated files) for `TAKE_CHECK_GAVE_UP`, `WORD_TAKE_GAVE_UP` and
  `TAKE_UNRESOLVED`, and keeps ONE rolling bead (label `take-gave-up`) grouped by word.
  A word said as another word (check `word`: kiri said as kini) changes the meaning, so its rows
  lead and read **BLOCKING**.
  Closing that bead is the "handled" mark: only lines after its `closed_at` count, and a
  later line opens a new bead. It prints one line while a bead is open, nothing when
  there is nothing, and one line for a missing log or a failing `bd`; it always exits 0.
  It runs under the machine's `python3`, not the backend's 3.14, so never `ruff format`
  it (ruff rewrites `except (A, B):` into 3.14-only syntax).
- **Time budgets** (SessionStart). `.claude/hooks/gate_budget_bead.py` compares the median of
  the last 20 green CI runs on `main`, and of the last 20 full passing local gates (from
  `.git/tt-test-history.log`), with the owner's targets plus 10 % (constants at its top). While
  one is over, it keeps ONE rolling bead (label `gate-slow`) that names the job that ends last
  and the step that grew most against the 20 runs before. Medians, because one commit takes up
  to 1.4x longer on GitHub's slower machines. Silence means measured and within budget; a check
  that could not run (no `gh`, no network, too few runs) prints a line. GitHub is asked at most
  once a day; the answers are cached in `.git/tt-ci-times.json`. Closing the bead means handled:
  another opens only on 20 newer runs. It imports its bd helpers from `take_gave_up_bead.py`,
  and like it runs under the machine's `python3`: never `ruff format` it.
- **Coverage-artifact cleanup** (SessionEnd). Deletes `backend/**/*.py,cover`
  and `backend/coverage.json` (pytest `--cov` leftovers, also gitignored).
