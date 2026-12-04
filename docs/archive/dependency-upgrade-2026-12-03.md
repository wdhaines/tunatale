# Dependency upgrade — 2026-12-03

Sixth upgrade pass (after `-2026-07`, `-2026-07-25`, `-2026-08-31`, `-2026-10-01`,
`-2026-11-02`). It was triggered by desktop Anki 26.09.5. Each batch is its own
commit, green on `./test.sh` before the next one started.

| batch | what |
|---|---|
| 1 | Anki 26.9.4 → 26.9.5 (`anki_pkg_version`, CI warm step, lock) |
| 2 | backend `uv lock --upgrade`, floors raised |
| 3 | frontend in-range bumps, plus the Vite 8.4 preview-lock fix |
| 4 | jsdom 30 → 31, oxfmt 0.75 → 0.81 |
| 5 | `astral-sh/setup-uv` v10.3.3 → v10.4.2; local toolchain |

## Anki 26.09.5

This is a security-only release. Shared-deck popups could embed links with
dangerous URL schemes, and Anki showed no warning when they were clicked
(GHSA-3rcg-pf7w-gcx9). Nothing moved in the scheduler, FSRS, sync protocol,
schema or revlog.

The parity suite passed 138/138 under `ANKI_PKG_VERSION=26.9.5` with no change on
TT's side. The control under 26.5 failed exactly the 4 SInc(Hard) tests, which
proves the override reached the oracle. Peer-sync passed 10 tests against a
26.9.5 sync server.

## Two breaks, both in the test harness and neither in the product

- **Vite 8.4's per-project command lock.** A second `vite preview` in the same
  project dies with `Found another Vite preview process for this project … Pass
  --bypass-lock`. `playwright.config.ts` deliberately runs one preview per
  worker, so worker 2's webServer never started and the whole E2E step failed
  before any spec ran. The PID it names is already gone by the time you look.
  The fix is `--bypass-lock` on the E2E preview command. `--strictPort` still
  catches a real port collision.
- **jsdom 31 serializes `calc()` the way browsers do.** `calc(-50% + -4px)` now
  reads back as `calc(-50% - 4px)`. Five Tooltip assertions compared the old
  string. Worse, the test's `mockLiveRect` parsed the applied shift with
  `/\+ (-?[\d.]+)px/`, which reads 0 from the new form. The component therefore
  looked unshifted and clamped a second time, giving -8px instead of -4px. A
  doubled shift, not a formatting diff, is the signature to look for.

## Smaller things

- FastAPI 0.165 adds `"format": "binary"` to `UploadFile` fields. The OpenAPI
  snapshot was regenerated, and in `api-types.d.ts` only a doc comment changed.
- transformers 5.25 brings in `kernels` and `tomlkit`, in the alignment group only.
- Playwright 1.65 needs `chromium-headless-shell` v1255
  (`bunx playwright install chromium`).
- Coverage-gate drift: 222 phantom drops before and after. Three drops changed
  their text from `""` to a `…{` boundary, and both are already phantom shapes.
- ruff 0.17.6 and oxfmt 0.81 were both no-ops (983 files already formatted).

## Local toolchain

uv 0.13.6 → **0.13.12**, bun 1.4.4 → **1.4.5**, Node → **26.14.0**,
ffmpeg → **9.1**, gh → **2.106.0**, bd → **1.3.4** (dolt 2.7.9), and the rest of
the Homebrew formulae. The casks (iTerm2, Calibre) were left for the owner.
CPython 3.14.10 is still the latest 3.14, and CI floats uv and bun.

## Holds

1. **TypeScript `^6.0.3`.** Re-probed for this pass. npm `latest` is 7.0.2, and
   7.1 is still `beta`. svelte-check 4.7.9 still declares `typescript: ^5 || ^6`.
   With `@typescript/native@7.0.2` installed alongside, `svelte-check --tsgo`
   checked **71 of 704 files** (plain svelte-check checks 704), and it still
   reports 0 errors. That is a green gate covering about 10% of the project.
   Re-probe by file count when 7.1 is stable *and* svelte-check accepts it.
2. **protobuf / torch overrides.** These are unchanged (classla 2.2.3 is still the
   latest).
