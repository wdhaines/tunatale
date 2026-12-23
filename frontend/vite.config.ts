import adapter from '@sveltejs/adapter-static';
import { sveltekit } from '@sveltejs/kit/vite';
import { relative, sep } from 'node:path';
import { defineConfig } from 'vitest/config';
import { readFileSync } from 'node:fs';

// SSL (HTTPS) is opt-in via VITE_SSL_ENABLED=true. The dev script (start-dev.sh)
// sets this; E2E tests and CI don't, so they keep plain HTTP which avoids cert
// dependency and proxy-protocol mismatch with the E2E backend (HTTP-only).
const USE_SSL = process.env.VITE_SSL_ENABLED === 'true';
const API_PROTO = USE_SSL ? 'https' : 'http';

// Expose the dev server beyond localhost so a Tailscale-connected phone can reach
// it. `host: true` binds all interfaces (incl. the Tailscale address).
// `allowedHosts: ['.ts.net']` lets Vite's host check accept the Mac's MagicDNS
// hostname (it otherwise rejects non-IP/non-localhost Host headers); the suffix
// match is scoped to Tailscale MagicDNS only.
// Shared by `server` (vite dev) and `preview` (vite preview, used by the
// `start-dev.sh --prod` build-serve path). The service worker only activates
// against a production build — HMR and SWs conflict — so the phone-facing
// offline mode runs `vite preview`, which needs the same host/HTTPS/proxy wiring.
const serverOptions = {
	host: true,
	...(USE_SSL && {
		https: {
			key: readFileSync('../certs/localhost-key.pem'),
			cert: readFileSync('../certs/localhost.pem'),
		}
	}),
	allowedHosts: ['.ts.net'],
	// The test scripts sync SvelteKit's generated tree into `.svelte-kit-test`
	// (see the `outDir` option of `sveltekit()` below) so they do not rewrite the one this dev
	// server is using. That is necessary but NOT sufficient: vite watches the
	// project root, so it saw the 32 files landing in the new directory and
	// reloaded the page anyway — verified 2026-08-18, the redirect alone left
	// the reload exactly as it was.
	//
	// `.svelte-kit-e2e` is the same treatment for Playwright's own dev server
	// (playwright.config.ts starts it with SVELTEKIT_OUT_DIR set), added
	// 2026-08-18 after `./test.sh` was still reloading the page even though
	// `check` and vitest no longer did — the e2e step was never covered.
	//
	// Measured A/B/C for the e2e step, warm dev server, oracle = the dev
	// server's own `page reload` / `forcing full-reload` lines:
	//   no fix                    -> 4 reloads (.svelte-kit/generated/*)
	//   outDir redirect only      -> 1 reload  (.svelte-kit-e2e/tsconfig.json,
	//                                via vite's "changed tsconfig file detected"
	//                                path, which does NOT print "page reload")
	//   redirect + ignored        -> 0 reloads, control fired immediately after
	//
	// ⚠️ Ignoring THESE paths is safe precisely because nothing the developer's
	// server reads ever lives there. Do NOT extend this to `.svelte-kit/generated`,
	// which is how a newly-added route reaches a running dev server — ignoring
	// that would trade a visible reload for a dev server that silently misses
	// new routes.
	// `build/` joined the list on 2026-09-01, when the e2e webServers became
	// `vite preview` over a real build: the e2e step now writes a bundle into the
	// project root mid-run, and without this the developer's dev server reloads
	// the page for output it never reads. Same reasoning, and the same limit, as
	// the two out-dirs — do NOT extend this to `.svelte-kit/generated`.
	watch: { ignored: ['**/.svelte-kit-test/**', '**/.svelte-kit-e2e/**', '**/build/**'] },
	proxy: USE_SSL
		? { '/api': { target: `${API_PROTO}://localhost:${process.env.API_PORT ?? 8000}`, secure: false } }
		: { '/api': `http://localhost:${process.env.API_PORT ?? 8000}` }
};

const TEST_FILES = ['src/**/*.{test,spec}.{js,ts}', 'tests/**/*.test.ts'];

// The test files that replace `window` or `location` themselves (vi.stubGlobal,
// Object.defineProperty). A VM context refuses that ("Cannot redefine property"),
// so these run in the `forks` project below, with a new jsdom each.
//
// A new test that fails with "Cannot redefine property: window" (or location):
// first try not to replace it (set `window.location.hash`, use history.pushState,
// spy on one method). If it must, add its file here.
const STUBS_WINDOW = [
	'src/lib/api.test.ts',
	'src/lib/components/LanguageSelector.test.ts',
	'src/lib/languageOwner.test.ts',
	'src/lib/stores/auth.svelte.test.ts',
	'src/lib/stores/lessonModePref.svelte.test.ts',
	'src/routes/**/load.languageHop.test.ts'
];

export default defineConfig({
	plugins: [
		// SvelteKit 3 reads no svelte.config.js: both the Svelte compiler options and
		// the former `kit.*` options are arguments of the plugin.
		sveltekit({
			compilerOptions: {
				// defaults to rune mode for the project, execept for `node_modules`. Can be removed in svelte 6.
				runes: ({ filename }) => {
					const relativePath = relative(import.meta.dirname, filename);
					const pathSegments = relativePath.toLowerCase().split(sep);
					const isExternalLibrary = pathSegments.includes('node_modules');

					return isExternalLibrary ? undefined : true;
				}
			},

			// Where `svelte-kit sync` writes its generated tree. Defaults to
			// `.svelte-kit`; the TEST scripts in package.json point it at
			// `.svelte-kit-test` instead.
			//
			// Why: `sync` runs at the start of BOTH `bun run check` and vitest, and
			// rewriting the dev server's `.svelte-kit` makes vite reload the page a
			// developer is looking at. Measured 2026-08-18 with a Playwright probe
			// (a `window` marker survives HMR, dies on a reload):
			//   touch src/routes/+page.svelte -> no reload (HMR swapped the module)
			//   touch vite.config.ts          -> RELOADED  (positive control)
			//   bunx svelte-kit sync          -> RELOADED
			// ⚠️ Redirecting the output is NECESSARY BUT NOT SUFFICIENT — this comment
			// claimed the opposite until 2026-08-18 and was measurably wrong. vite
			// watches the project root, so it sees the 32 files land in the sibling
			// directory and reloads anyway. The `server.watch.ignored` entry in
			// `serverOptions` above is the half that actually stops it; see the A/B/C table
			// there. Do NOT ignore `.svelte-kit/generated` — that tree is how a
			// newly-added route reaches the running server.
			outDir: process.env.SVELTEKIT_OUT_DIR || '.svelte-kit',

			// adapter-static: production is a plain static bundle served by any file
			// server — no Node SSR process to run, supervise, or keep patched. See
			// `.beads-tasks/briefs/design-production-deployment-2026-08.md` § Phase 0.
			//
			// `fallback: 'index.html'` makes this an SPA rather than a prerendered
			// site: nothing is prerendered (SvelteKit's `prerender` default is false
			// and no route opts in), so every path is served the same shell and the
			// client router takes over. That is already how the app behaves — the
			// three data routes declare `export const ssr = false` and `#lib/api.ts`
			// speaks to relative `/api/...` paths — so no route needed rewriting.
			//
			// The host must serve `index.html` for unknown paths or deep links 404.
			adapter: adapter({ fallback: 'index.html' })
		})
	],
	server: serverOptions,
	preview: serverOptions,
	resolve: {
		conditions: ['browser']
	},
	test: {
		// Two projects, because starting a jsdom per file was about 40% of the run
		// (tunatale-9i5k.5). `vmForks` keeps the worker process and gives each file its
		// own VM context, so files stay isolated from each other, which `isolate: false`
		// does not do. Not `vmThreads`: a timezone a test sets does not take effect there.
		//
		// `include` belongs in the projects. At this level it is merged into both, and
		// every file runs twice.
		projects: [
			{
				extends: true,
				test: {
					name: 'vm',
					pool: 'vmForks',
					// Plain jsdom: the Node Storage problem below does not reach a VM context.
					environment: 'jsdom',
					include: TEST_FILES,
					exclude: ['**/node_modules/**', ...STUBS_WINDOW]
				}
			},
			{ extends: true, test: { name: 'forks', include: STUBS_WINDOW } }
		],
		// The `forks` project's environment. NOT plain 'jsdom' — see tests/jsdom-storage-env.ts, which is jsdom with
		// Node's built-in Storage globals removed first.
		//
		// Node 26 (arrived here via brew, 2026-09-01) defines `localStorage` and
		// `sessionStorage` on globalThis. Vitest's jsdom environment copies a jsdom
		// window property onto the worker's globalThis only when the runtime does
		// not already define it, so from Node 26 on those two names keep resolving
		// to Node's stubs — which are `undefined` unless the process was started
		// with `--localstorage-file`. Every `localStorage.setItem(...)` in a test
		// then throws, and 522 of 1726 tests failed on a tree nobody had touched.
		//
		// Two repairs that do NOT work, both measured 2026-09-01 — do not retry them:
		//   - a setupFile: those run AFTER the environment, and by then
		//     `document.defaultView === globalThis`, so jsdom's real window (the
		//     only holder of the working Storage objects) is unreachable.
		//   - `poolOptions.forks.execArgv: ['--import', ...]`: vitest's fork pool
		//     silently ignores execArgv. A preload that does nothing but `throw`
		//     produced zero errors, which is how it was caught — a config that is
		//     dropped on the floor looks exactly like a fix that did not help.
		// A custom environment is the only hook that runs early enough.
		//
		// Diagnostic signature if this regresses: hundreds of
		// `TypeError: Cannot read properties of undefined (reading 'setItem')`
		// beside `ExperimentalWarning: localStorage is not available because
		// --localstorage-file was not provided`, with no source change — only a
		// different Node on PATH. Drop this once vitest ships its own fix
		// (4.1.11 is latest and does not have one).
		environment: './tests/jsdom-storage-env.ts',
		setupFiles: ['./tests/ui-strings/setup.ts', '@testing-library/svelte/vitest', './tests/vitest-setup.ts'],
		// The UI rot guard's source inventory, built once per run (tunatale-xqqz.5).
		globalSetup: ['./tests/ui-strings/global-setup.ts'],
		coverage: {
			provider: 'v8',
			// `json` writes `coverage/coverage-final.json` which
			// `scripts/coverage-gate.ts` consumes for the 100% gate (filters
			// Svelte 5 phantom branches). No `'text'` reporter — its per-file
			// table reports raw, unfiltered v8 numbers that disagree with the
			// gate's filtered verdict. For ad-hoc debugging, add it on the CLI:
			//   bun run test:coverage --coverage.reporter=text
			reporter: ['json'],
			include: ['src/lib/**/*.ts', 'src/lib/**/*.svelte', 'src/routes/**/*.svelte'],
			exclude: [
				'src/**/*.d.ts',
				'src/lib/index.ts',
				'src/lib/stores/DerivedTest.svelte',
				'src/routes/+layout.svelte',
				'src/test/**'
			]
			// No `thresholds:` block — the gate moved to scripts/coverage-gate.ts.
			// Vitest's built-in gate can't distinguish Svelte 5 phantom branches
			// from real user branches; the custom script does.
		}
	}
});
