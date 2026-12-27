# AGENTS.md — TunaTale

AI-generated audio language curricula — Pimsleur-style listening with content adapted to the learner's vocabulary. The architecture is language-plugin based: Slovene, Norwegian and Cebuano are wired end-to-end (Cebuano now the deepest, with Wolff's dictionary on its cards and a rule-built affix drill), and Tagalog has a plugin beside them, all under `backend/app/plugins/languages/`. Integrates bidirectionally with the user's Anki deck rather than replacing it. See `README.md` for the product pitch and `docs/walkthrough.md` for the system tour.

## Developer Commands

Run `./test.sh` before every commit; the full suite must pass or you do not commit. A commit-gate hook enforces this.

```bash
# Full suite (root): lint + format + checkers + pytest + svelte-check + vitest + playwright + peer-sync
./test.sh

# Backend only (from repo root):
cd backend && uv run ruff check app tests      # lint
cd backend && uv run ruff format app tests     # format
cd backend && uv run pytest                     # test + coverage (target: 100%)

# Frontend only:
cd frontend && bun run check                    # svelte-check
cd frontend && bun run test:coverage            # vitest
cd frontend && bun run test:e2e                 # playwright

# Dev servers (backend :8000, frontend :5173):
./start-dev.sh
```

**How to run the gate.** Use the absolute path, make the gate the last statement of the command, and treat the log as the only evidence:

```bash
/Users/wdhaines/CascadeProjects/tunatale/test.sh > /tmp/gate.txt 2>&1
```

Anything after the gate — an `echo $?`, even on its own line — replaces its exit status, and a relative path silently misses when an earlier `cd` persisted; both have produced fictional greens here. In the log, require `=== All checks passed ===` (the failure form is `=== FAILED (backend=N frontend=N peer_sync=N) ===`), 100.00% backend coverage, and a ruff `N files already formatted` count no lower than in the previous run's log (a drop means discovery broke; `.git/tt-test-history.log` records exit codes and timings, not this count). Never pipe `./test.sh` (a hook denies it), and never `cd` away from the repo in a session that will run the gate.

## Architecture

Two main packages:

- **`backend/`** — FastAPI app (`app/main.py`), Python 3.14, `uv` for deps
  - `app/languages.py` — per-language plugin registry (`LanguageConfig`/`LanguageContext`)
  - `app/cards/` — vocab-card notetypes (`vocab_notetype`, `field_map`) + media-fetch pipeline (Forvo/Pixabay/TTS); no `anki` runtime dep
  - `app/plugins/anki_sync/` — optional Anki collection reading & USN sync (use `safety.safe_open`, never raw sqlite3); gated on `sync_enabled` + package presence
  - `app/plugins/languages/` — language plugins (each subfolder is self-contained: registration, preprocessor, syllabifier, audio breakdown, vocab notetype); core never imports these directly

- **`frontend/`** — SvelteKit + TypeScript, Vite, Vitest, Playwright
  - **Needs Node ≥ 22.19** (`engines` in `frontend/package.json`): bun runs vitest under the system `node`, and jsdom's undici dies on Node 20 with `TypeError: webidl.util.markAsUncloneable is not a function` before any test starts — a version problem that does not look like one. (jsdom 30.1 declares `^22.22.2`; 22.22.0 was measured working.)
- **`tests/`** (root) — shared prompts and test data (not a test package)
- **`micro-demo-*/`** — separate git repos, ignored by main repo

## Backend Setup

```bash
cd backend
uv sync --all-groups
cp .env.example .env      # set GROQ_API_KEY, LLM_MODE=mock for CI-safe
```

All commands use `uv run` (no manual venv activation). Never commit `.env`. Groq model: `openai/gpt-oss-120b` (free tier: 100 requests a day, measured 2026-12-20; `LLMClient` warns when few are left and refuses at zero). CI needs no API key (mock cassettes) but the backend job requires `ffmpeg`.

## Testing Quirks

- **Cassette system** (`backend/tests/cassettes/`): LLM responses recorded as JSON by prompt hash. `--llm-mode=` `mock` (default: replay, skip if missing) / `record` (call Groq, save) / `patch` (replay known, record new) / `live`. LLM tests must use cassettes — never hit the live API in tests.
- **Coverage fails at <100%** (`pyproject.toml: fail_under = 100`)
- **SRS tests**: `sqlite:///:memory:` via `srs_db` fixture
- **Anki tests**: use the `fake_anki_db*` fixtures from `conftest.py` — never a real `collection.anki2`
- **Mock-boundary check**: `./test.sh` + CI fail any `patch("app.…")` not in `backend/tests/mock_allowlist.txt`. There is no grandfather ledger; the allowlist is the only escape hatch and additions need the user's sign-off. See `.claude/rules/testing.md`.
- **Peer-sync tests** (`--run-peer-sync`) auto-start a throwaway `anki.syncserver` and run as a third parallel group in `./test.sh`.
- **CI is authoritative and runs every check `./test.sh` runs.** Green locally is necessary, not sufficient. Its two backend jobs run on arm64 like the laptop; the box's processor (x64) gets the suite only in `deploy.yml`, before an image is built. The one local-only sample point is the backend suite at UTC (CI runs it at `Etc/GMT-3`). If you add a check to `test.sh`, add it to `.github/workflows/ci.yml` in the same commit (the reverse is not required). The clock/offset checks — `backend` at `Etc/GMT-3` in CI, `backend-hostile-hour` at the 04:00 rollover (where it also re-runs every test that reads the rollover 30 s before it), and `anki-gates` at the 04:00/01:00 rollover — are the only CI-only checks. If `anki-gates` is red at the boundary while `backend` is green, suspect product code first; if CI's `backend` is red while the local gate is green, suspect a fixture with an offset assumption.
- **CI installs lean** (`uv sync --no-default-groups --group dev`), so a test may import only what the `dev` group declares. Anything that arrives transitively through the language groups (e.g. `yaml` via transformers) passes locally and fails all three backend jobs with `ModuleNotFoundError`. Declare it in `dev`; never widen CI's groups.

CI job layout and its rationale: `.claude/rules/gate-and-ci.md`. The local/CI asymmetries: `.claude/rules/testing.md` § "What a green gate means".

## Paid vendors — price a render before running it

- The Azure Speech resource is **F0 (free tier)**, read from `sku.name`. Standard and Multilingual Neural characters draw on a 500K/month allowance; exceeding it throttles rather than bills.
- **Azure Neural HD (Dragon) voices are ruled out** (the user's call). HD bills from the first character even on F0. Enforced by `test_languages.py::test_no_voice_map_names_a_paid_hd_voice`.
- **Before any TTS render, price it in billable characters** with `backend/scripts/report_render_cost.py` and put the number in your report. Quote the incremental figure for "what will this run cost" and say which figure you quote; cold and incremental have differed ~7x. There is no usable Azure-side character meter, so this local estimate is the only instrument.
- Never print a key; compare keys by hash.
- **Gemini model split** (tegj.3, owner 2026-12-17): `gemini-3.8-flash-tts` is the configured model. The owner's 2.5 lessons (Wolff 1-2, Jimenez 1-5) were re-pinned to it and re-rendered on 2026-12-27 (`tunatale-lkm5`). `gemini-2.5-flash-tts` lives on in card audio made before that, superseded lesson versions, and any lesson still pinned to it (`Lesson.gemini_model`); Google retires it on 2027-06-15, after which a 2.5 cache miss fails loudly and nothing re-renders on 2.5. A lesson's model is its pin, and a card's is its lesson's. Detail: `paid-vendors.md` § Gemini.

Measurements, commands, and the wrong claims these replaced: `.claude/rules/paid-vendors.md`.

## Key Conventions

- **No hardcoded language logic** — resolve every per-language facet through the registry `app/languages.py` (`get_language` / `get_preprocessor` / … / `resolve_language_context(code, settings)`). `scripts/check_language_literals.py` (`./test.sh` + CI) fails on language literals (`"sl"`/`"no"`, `Slovene`/`Norwegian`, `classla`/`stanza`, `*-Neural` voices) in `backend/app/**` outside the plugin modules allowlisted in `tests/language_literals_allowlist.txt`. There is no grandfather ledger. Rationale: `docs/language-plugin-hardening.md`.
- **One list of exercise types** — what a drill kind means (cue, voices, cards, opening line) is said once, in `app/exercises/types.py`; ask the type or compare with its key, never spell the name. `scripts/check_exercise_kinds.py` (`./test.sh` + CI) fails on a kind's name elsewhere in `backend/app/**`; no allowlist.
- **API contract drift** — backend→frontend type safety via a committed OpenAPI schema. `scripts/dump_openapi.py` writes `frontend/src/lib/api-schema.json`; `scripts/check_openapi_snapshot.py` enforces snapshot freshness and that every 2xx JSON response declares a `response_model=` (no escape hatch). The frontend derives types via `openapi-typescript`; `bun run check:api` catches stale types. Fix commands: `uv run python scripts/dump_openapi.py` (backend), `bun run gen:api` (frontend).
- **No module-level side effects** — config via Pydantic Settings in `app/config.py`
- **Anki safety**: hard invariants in `.claude/rules/anki-safety-core.md` (always loaded for Claude Code; other agents read it before any Anki/SRS work); full protocol in `.claude/rules/anki-sync.md`
- **Cloze items**: set `card_type="cloze"` on the `SyntacticUnit`; PRODUCTION direction only; sync via `OfflineWriter.create_cloze_note()` against Anki's built-in Cloze notetype
- **Speech models hear the learner's language** (owner, 2026-12-04): every model that listens to a language's audio (aligner, take checks) is trained on that language. A related language is allowed only where the learner's language is under-resourced *and* a side-by-side measurement on owner labels shows the relative does better; an unrelated language never. Norwegian for Cebuano was a priori wrong. The one exception on record: Cebuano is checked with MMS's Tagalog adapter, because MMS's Cebuano adapter was trained on Spanish-era spelling (12-01 labels: Tagalog 13/22, Cebuano 5/22). Enforced by `test_speech_model_languages.py`: an exception needs its measurement written beside it.
- **Doc citations**: cite code as `module.py::symbol` (symbol-anchored), not bare `file:line` — line numbers rot in weeks; symbols survive refactors.

## Instruction Files (path-scoped, lazy-loaded)

Most `.claude/rules/*.md` carry `paths:` frontmatter, so Claude Code loads a rule only when it reads a file the rule covers. A rule missing at session start is by design; don't "fix" it by removing the frontmatter. Non-Claude agents: read the relevant rule before working in its domain.

- `anki-safety-core.md`, `tdd.md` — always loaded (no `paths`)
- `testing.md` — mock boundaries (enforced), cassettes, where tests run, pragma discipline → `backend/tests/**`, `test.sh`
- `test-tiers.md` — what a test is ABOUT: the seam discriminator (is the value engine-computed or app-computed?), no fourth tier, and the sabotage-drill retirement criterion → `frontend/tests/**`, `frontend/src/**`, `backend/tests/**`
- `frontend-coverage-gate.md` — Svelte 5 phantom-branch filter → `frontend/**`
- `gate-and-ci.md` — CI job layout, hook mechanics, and the incidents behind the gate rules → `test.sh`, `.github/**`, `.claude/hooks/**`
- `paid-vendors.md` — Azure Speech tier, HD-voice ban, render pricing → TTS/audio code and render scripts
- `anki-sync.md` — USN protocol, safety envelope, graves, migrations, card-adding-UI contract → `backend/app/plugins/anki_sync/**`, `backend/app/api/anki.py`, Anki tests
- `anki-queue-parity.md` — REQUIRED before changing SRS/queue/sync behavior or debugging any TT↔Anki divergence → `backend/app/srs/**`, `backend/app/api/srs.py`, `backend/app/plugins/anki_sync/**`, SRS/parity tests
- `anki-oracle-harness.md` — parity harness guide → `backend/tests/test_parity_*.py`, `backend/tests/anki_oracle/**`
- Skill `beads` (`.claude/skills/beads/`) — bd conventions and traps; load it before bd work (see below)

## Hooks (`.claude/settings.json`)

- **Commit gate** (PreToolUse): `git commit` asks for confirmation unless `./test.sh` passed on the exact current tree; a failing run deletes the recorded fingerprint. Do not click past that prompt.
- **Pipe guard** (PreToolUse): denies piping `./test.sh`. Every run is teed to `.git/tt-test-last.log`, and each step appends a line to `.git/tt-test-history.log` (TSV; its tree-id column separates a flake from a fix).
- **Submodule-pointer auto-stage** (PreToolUse): stages the `.beads-tasks` pointer onto any commit that already carries other content. Nothing to remember; it never blocks and does not change the gate fingerprint.
- **Agent mail and claims** (SessionStart): lists the newest unread mail and the beads in progress with their claimants. **Gave-up words** (SessionStart): `take_gave_up_bead.py` keeps one rolling bead (label `take-gave-up`) of the words the Cebuano voice gave up on, read from the live warnings log; close it when handled. **Time budgets** (SessionStart): `gate_budget_bead.py` keeps one rolling bead (label `gate-slow`) while the median of the last 20 green CI runs or full local gates is over its budget. **Cloud setup** (SessionStart, `cloud_session_setup.py`): only when `CLAUDE_CODE_REMOTE=true`, installs the Chromium build the repo's Playwright pins into its own folder (never the image's wrapper), and sets `PLAYWRIGHT_BROWSERS_PATH`, `UV_SYSTEM_CERTS=1` and unsets `UV_NATIVE_TLS` via `CLAUDE_ENV_FILE`; the download needs `cdn.playwright.dev` allowed in the environment's network settings. **Coverage-artifact cleanup** (SessionEnd).

Mechanics and history: `.claude/rules/gate-and-ci.md`.

## Critical Rules

1. **Strict TDD**: red-green-refactor (`.claude/rules/tdd.md`). Run `./test.sh` BEFORE declaring victory — never commit with failing tests or coverage failures.
2. **Ask for help when stuck**: 3+ failed attempts on the same problem → stop spinning, report what you tried, and ask the user for guidance (or escalation to an Opus xhigh window, § Models and review).

## Delivering

When completing a phase or fix, the definition of done includes pasting the verification output into the report:

1. **`./test.sh` output tail** — the actual log lines showing backend/frontend/E2E all pass.
2. **CI Actions run URL** — after push, confirm all parallel jobs are green and provide the link.
3. **Commit message** — states what was verified (and how), plus any non-obvious mechanism or diagnostic signature that would help the next person debugging this class of bug.
4. **A screenshot of each screen the work changes**, taken from the running app with a real row behind it (see below).

## Work the learner sees is done at the screen

Drill cards shipped "in TT" (#421) with a `drill` field that no component read. The Review card showed a bare `[...]` for two days while Anki was right; the design's 22 oracle rows all stopped at a payload, a row or a note, and the audit passed the diff against that oracle (fixed in #427).

- **Design.** Each screen a design changes gets its own build step and a bead that names the screen. "Part of another bead" counts only when that bead's description names it too. The oracle table carries at least one row that reads the screen: the real backend payload rendered by the real component, or a Playwright journey.
- **Bead scope.** A bead whose title names a surface ("in TT", "on the Review card") closes on that surface, never on the route that feeds it.
- **Audit.** For every field a diff adds to a response model, name the frontend source file that reads it (`git grep -n '\.<field>\b' -- frontend/src ':!*api-types*' ':!*.test.ts'`). A field with no reader is a finding even when every oracle row is green, because the missing row may be the defect. A diff for a learner-facing bead with no frontend source in it is a finding for the same reason.
- **Gate.** `scripts/check_response_fields_read.py` fails a schema field no frontend code names; comments, CSS and type declarations do not count (allowlist with a reason in `backend/tests/response_fields_unread_allowlist.txt`). It matches by name, so it misses a field read for another schema. A new card kind adds its card to `frontend/tests/review-drill-card.spec.ts`, the Review page journey.
- **Report.** The screenshot in item 4 comes from the app running against a real row of the new kind. A component test built from a hand-written object does not stand in for it: the Grade page's test pinned "step 2 of 16" on step 1.

## Models and review — Opus medium builds, Opus xhigh reviews

The owner's split (2026-11-20; Fable 5.2 held the reviewer's seat until then): **the most recent Opus at medium effort is the daily driver** (no version number here, so it never needs updating; owner, 2026-12-25). It builds, Anki/SRS/sync included, writes the BP briefs, runs the gate, and opens the PRs. **The most recent Opus at xhigh is the reviewer.** BP and the other executors take mechanical work under § Delegation.

- **Reviews are the owner's call** (token cost, owner 2026-11-20). An agent never starts a review, and never spawns a reviewer subagent; it **asks**. When a PR is ready (CI green, not only the local gate), the builder asks the owner whether it gets an Opus xhigh review and says why. Anki/SRS/sync or a wide blast radius argues for one. The owner approves or declines, then merges. A batch review of direct-to-`main` commits, starting where the last reviewed range ended, also happens only when the owner asks.
- **Who reviews:** a window that neither built nor corrected the change, at xhigh (`/model opus`, `/effort xhigh`). A medium builder reading its own diff is not a review. Code the highest model wrote (Fable until 2026-11-20, Opus xhigh now) counts as reviewed, unless the owner asks for a separate adversarial review.
- **What a review is:** adversarial. For each change, name what would break it, then try it. A defect is reported only after a probe and a control (`tdd.md` § Run a control), and is labelled confirmed (probed) or plausible (read only). Read the Anki rule files before an Anki/SRS/sync diff. Learner-facing work gets § Work the learner sees.
- **Where the review lands:** findings go in `.beads-tasks/briefs/findings-review-<date>.md`, headed by the range reviewed (`<from>..<to>`). A finding worth building becomes a bead, or a comment on the nearest one. The window's handoff mail is titled `REVIEW` and names the range's end, which is where the next batch starts.
- **The reviewer also does:** oracle design, Anki/SRS semantics questions, designs and briefs that need judgment, and the escalation in Critical Rule 2. It does not build; "Continue." in a review window reviews and never runs a builder's handoff list.

## Delegation — BP is the default executor

Orchestrator tokens are the scarce resource; Big Pickle's (the free executor, via the `bp-delegate` skill) are not. Delegating mechanical work is the default, and doing a multi-file mechanical edit inline should have a reason you could state.

- **Delegate** work whose hard part is typing rather than deciding: multi-file mechanical edits, test additions against a pinned oracle, doc sweeps, ledger burn-downs, renames and refactors with a mechanical rule. New artifacts qualify too when they have ≥2 in-repo siblings to pattern-match and the oracle is a measured literal table you produced (reference shape: a `scripts/check_*.py` plus its test and its `test.sh`/`ci.yml` wiring, `tunatale-7330`). Widening the work tightens the audit: surviving defects cluster between the cases a brief enumerates.
- **Never delegate:** anything touching Anki/SRS/sync semantics; oracle design (deciding what would falsify a claim — executing a supplied oracle is fine); the final `./test.sh` gate, the audit of the returned diff, and the merge decision.
- **Threshold:** if writing the brief costs more than doing the work, do the work. The brief is the expensive artifact and the executor is swappable (haiku, sonnet, or SWE via `swe-delegate` when BP's quota is out), so the question is whether the work is brief-able, not whether BP is available.
- Check `git status` before briefing, so you never delegate finished work. Batch related tasks into one brief, since every dispatch costs a brief plus an audit.

## Committing, Pushing, and Merging

Committing and pushing are standing-authorized; merging into `main` is the checkpoint the user watches. The repo is public, so the merge is the irreversible, world-visible step.

- **Small and self-contained** (docs, a settings field, a one-module fix, a test addition): commit to `main` and push without asking.
- **Substantial** (anything touching Anki/SRS/sync, spanning several modules, or whose blast radius you would have to think about): branch and open a PR, then stop and ask the owner whether it gets an Opus xhigh review (§ Models and review). The user approves the merge. A run of direct-to-`main` commits on work that should have been branched means this checkpoint has silently stopped existing.
- **If it feels risky for any reason you can name, ask**, even when it is small.
- **Don't stack a PR on another open PR's branch.** Merging the parent deletes the base branch, and GitHub closes the child PR for good (#103 → #104). Base the second PR on `main` and state the merge order in its body, or keep going on the same branch.
- **Deploying means the laptop** (owner, 2026-12-19): `./switch.sh update` puts merged `main` on the laptop instance in seconds and needs no image build. The box is deployed (`deploy.yml`, then `./deploy.sh <sha>`) only before a switch to it. Detail: `docs/deployment.md` § Switching where you learn.
- Executors (BP et al.) leave their work uncommitted by default (`.beads-tasks/DISPATCH-PREAMBLE.md`). The orchestrator may let one commit on its own branch for mechanical work — never for Anki/SRS/sync.
- Always: `./test.sh` green on the exact tree before every commit, never amend an audited commit, and beads sync stays standing-authorized.

## Issue Tracking — bd (beads)

The backlog and its dependency ordering live in bd; `bd ready --exclude-type=epic` lists unblocked work. **Load the `beads` skill before any bd write, sync, mail, or brief** — it holds this repo's conventions and these traps in full:

- Plain `bd show` mangles code; always `bd show <id> --json | jq -r '.[0].description'`.
- `bd dep add <child> <parent>` and `bd create --deps blocks:<id>` point in opposite directions. Verify every edge right after wiring it.
- A wrong JSON field name returns a clean negative, not an error (the field is `parent`, not `parent_id`).
- **Claim a bead when you start it, as your location:** `bd update <id> --claim --actor "$(basename "$PWD")@$(git branch --show-current)"`. Every session shares one git identity, so a bare `--claim` can't tell sessions apart; the `worktree@branch` actor says who holds the bead and where the work lives. A claim held by another actor is refused, and that refusal is the coordination. Check `bd list --status in_progress` before starting work, and close what you claimed when it merges.
- After a `bd create` / `close` / `dep add` batch, run `./.beads-tasks/sync.sh` without asking. It commits and pushes only inside `.beads-tasks`, so another agent's uncommitted parent work is safe.
- Keep the backlog small and true: file less, record status in the session it changes, close parked work with the `parked` label, and batch `owner-decision` beads onto one page (skill § Keeping the backlog small and true).
- Closing a bead is not authorization to commit.
