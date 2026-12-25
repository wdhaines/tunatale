<script lang="ts">
	import { onMount } from 'svelte';
	import { setClientLogEnabled, flushClientLog } from '#lib/clientLog.js';
	import { setMediaTraceEnabled, setMediaTraceSource } from '#lib/mediaTrace.js';
	import { startTouchTrace } from '#lib/touchTrace.js';
	import favicon from '#lib/assets/favicon.png';
	import logo from '#lib/assets/logo.png';
	import { page } from '$app/state';
	import { beforeNavigate } from '$app/navigation';
	import { noteNavigation, startTapLog } from '#lib/tapLog.js';
	import SyncButton from '#lib/components/SyncButton.svelte';
	import LanguageSelector from '#lib/components/LanguageSelector.svelte';
	import NavProgress from '#lib/components/NavProgress.svelte';
	import Skeleton from '#lib/components/Skeleton.svelte';
	import QueueStatsWidget from '#lib/components/QueueStatsWidget.svelte';
	import { languageStore } from '#lib/stores/language.svelte.js';
	import { syncStore } from '#lib/stores/sync.svelte.js';
	import { queueStatsStore } from '#lib/stores/queueStats.svelte.js';
	import { themeStore } from '#lib/stores/theme.svelte.js';
	import { prefetchPrefStore } from '#lib/stores/prefetchPref.svelte.js';
	import { llmHealthStore } from '#lib/stores/llmHealth.svelte.js';
	import { listenedStore } from '#lib/stores/listened.svelte.js';
	import { referenceStore } from '#lib/stores/reference.svelte.js';
	import { authStore } from '#lib/stores/auth.svelte.js';
	import { api, LANGUAGE_STORAGE_KEY, setParkedHandler, setUnauthorizedHandler } from '#lib/api.js';
	import { parkedStore } from '#lib/stores/parked.svelte.js';
	import LlmHealthBanner from '#lib/components/LlmHealthBanner.svelte';
	import PresetChangeBanner from '#lib/components/PresetChangeBanner.svelte';
	import VerbChartOverlay from '#lib/components/VerbChartOverlay.svelte';
	import UiPreviewBanner from '#lib/components/UiPreviewBanner.svelte';
	import { uiPreview } from '#lib/i18n/uiPreview.svelte.js';
	import { startSwitchRefresh } from '#lib/i18n/switchedLabels.svelte.js';
	import { startLabelReveal } from '#lib/i18n/labelReveal.js';
	import { t } from '#lib/i18n/i18n.svelte.js';

	let { children } = $props();

	// Taps and the waits after them, for the server's timing log (tunatale-xnv9.7).
	beforeNavigate(noteNavigation);
	onMount(() => startTapLog((taps) => api.sendTapLog(taps)));

	// Theme and auto-download are set-and-forget prefs — they live on /settings.
	// The header keeps critical CTAs (nav + Sync) plus the language pill, which
	// came back from /settings once switching languages became routine
	// (tunatale-hi5y). Their stores still init here so the boot-time preference
	// (theme, prefetch) applies app-wide.

	// The review counts live in the nav (Anki-style) so they're visible from every
	// page. They come from a shared store so a grade on /review updates the nav
	// badge live (not just on the next focus). /queue-stats reads Anki's collection
	// live, so we also refresh on focus and after a sync. Until they land the
	// badge's place is held, and with none to show after a failure it reads "?"
	// (tunatale-xnv9.12): a missing badge looked like nothing to review.
	let healthTimer: ReturnType<typeof setInterval> | undefined;

	let stopTouchTrace: (() => void) | null = null;

	// The nav is `position: sticky` at z-index 50 while a word popover is 30, so
	// the nav paints OVER a popover opened on a word near the top of the screen.
	// Publishing the nav's height lets Tooltip.svelte treat it as the ceiling and
	// flip the popover below the word instead of under the chrome. Measured, not
	// a constant: the nav wraps to a second row on narrow screens, and a
	// hard-coded height would be wrong by a whole row exactly where the screen is
	// smallest. Consumed as `--tt-safe-top`; an unset value parses to 0, which is
	// the correct answer for any page without this chrome.
	let navEl: HTMLElement | undefined = $state();
	function publishNavHeight() {
		if (!navEl) return;
		document.documentElement.style.setProperty('--tt-safe-top', `${navEl.offsetHeight}px`);
	}
	onMount(() => {
		publishNavHeight();
		const ro = new ResizeObserver(publishNavHeight);
		if (navEl) ro.observe(navEl);
		return () => ro.disconnect();
	});

	onMount(() => {
		// Local preferences first, unconditionally: they need no session, and the
		// login page should be themed like the rest of the app.
		themeStore.init();
		prefetchPrefStore.init();
		referenceStore.recall();
		// app.html's bar covers the wait before this layout first draws.
		document.getElementById('boot-bar')?.remove();

		// Touch/click tracing to the durable client log, off unless asked for.
		// ⚠️ The URL switch is the POINT, not a convenience: this exists to debug
		// bugs that only happen on a real phone, where there is no console to
		// set localStorage from and no way to attach a debugger. `?clientlog=on`
		// is the only affordance a phone actually has. It persists, so the flag
		// survives the navigations the bug may need.
		const flag = new URLSearchParams(window.location.search).get('clientlog');
		if (flag === 'on' || flag === 'off') setClientLogEnabled(flag === 'on');
		stopTouchTrace = startTouchTrace();

		// On-device Media Session button log, same shape as the clientlog switch
		// above: `?mediatrace=on` must be settable from a phone's address bar,
		// and it persists so the flag survives the navigations the drive needs.
		const params = new URLSearchParams(window.location.search);
		const mtFlag = params.get('mediatrace');
		if (mtFlag === 'on' || mtFlag === 'off') setMediaTraceEnabled(mtFlag === 'on');
		// `&src=car` declares WHAT was sending the buttons. A car head unit, a
		// Bluetooth headset and the phone's own notification shade all arrive
		// through the same Media Session API and are indistinguishable in the
		// log, so a log that does not say is ambiguous about the one thing it
		// measures. Read independently of `mediatrace` so the two can be set in
		// either order, or the source corrected without re-arming the trace.
		const mtSrc = params.get('src');
		if (mtSrc !== null) setMediaTraceSource(mtSrc);
		// `?ui-preview=all`: every label the language's catalog has, for the
		// owner's layout check on a phone (tunatale-xqqz.2). Lasts the session.
		uiPreview.init(window.location.search);
		// Switched labels (tunatale-xqqz.4): recompute after card changes and on
		// return to the page; a long-press on one shows its English.
		const stopSwitchRefresh = startSwitchRefresh();
		const stopLabelReveal = startLabelReveal();

		// Every data request in the app funnels through api.ts, so one handler
		// covers a session that dies mid-visit — including on pages whose only
		// fetch is a `+page.ts` load that ran before this layout ever mounted.
		setUnauthorizedHandler(() => void authStore.handleUnauthorized());
		// A parked instance (tunatale-qyw0) answers every data call with a 503
		// naming where TunaTale is live; the first one flips the whole app to
		// the parked page, however the visit started.
		setParkedHandler((url) => parkedStore.set(url));
		void boot();

		return () => {
			stopTouchTrace?.();
			stopSwitchRefresh();
			stopLabelReveal();
			void flushClientLog();
			setUnauthorizedHandler(null);
			setParkedHandler(null);
			clearInterval(healthTimer);
		};
	});

	/**
	 * Learn the session state, then start everything that needs one.
	 *
	 * The ordering is the guard: nothing here fires a request until
	 * `authStore.init()` has answered. A logged-out visitor gets a redirect and
	 * NO data requests, so the login page is not decorated with a row of
	 * failures caused by the very thing it exists to fix.
	 *
	 * This is belt to the interceptor's braces, and it covers a case the
	 * interceptor cannot: a route whose page makes no API call at all would
	 * otherwise render an empty shell to someone who is not logged in, with
	 * nothing to 401 and nothing to trigger the redirect.
	 */
	// Set once THIS mount has asked who is signed in. `authStore` is a module
	// singleton, so its `ready` can be left over from an earlier mount.
	let authChecked = $state(false);
	async function boot(): Promise<void> {
		await authStore.init();
		authChecked = true;
		if (authStore.requiresLogin) await authStore.redirectToLogin();
		// Otherwise the effect below starts the session.
	}

	/**
	 * Load everything that belongs to WHO is signed in. Idempotent per account.
	 *
	 * Not only from `boot`: the login page signs in and navigates client-side,
	 * so this layout never remounts, and before this ran on the effect below
	 * nothing after a login ever read /api/languages — a learner with no Anki
	 * sync kept the Sync button (the store's fail-open default) until a hard
	 * refresh. Keyed by the account, so a different person signing in on the
	 * same tab gets their own languages rather than the last person's.
	 */
	let sessionFor: string | null | undefined = undefined;
	function startSession(): void {
		if (sessionFor === authStore.email) return;
		sessionFor = authStore.email;
		languageStore.init();
		queueStatsStore.refresh();
		llmHealthStore.refresh();
		listensFor = localStorage.getItem(LANGUAGE_STORAGE_KEY) ?? '';
		listenedStore.hydrate();
		if (healthTimer === undefined) healthTimer = setInterval(() => llmHealthStore.refresh(), 60000);
	}

	$effect(() => {
		if (authChecked && !authStore.requiresLogin) startSession();
	});

	$effect(() => {
		const onFocus = () => {
			if (authStore.requiresLogin) return;
			queueStatsStore.refresh();
		};
		window.addEventListener('focus', onFocus);
		return () => window.removeEventListener('focus', onFocus);
	});

	$effect(() => {
		if (syncStore.lastResult) queueStatsStore.refresh();
	});

	// Re-hydrate the listened store when the active language changes so
	// has()/count() reflect the new language's server state.
	let prevLangCode = '';
	// The language the first hydrate asked under. The code landing a moment later
	// is usually that same one, and asking again would throw the page's known
	// listens back to "loading" just after they arrived (tunatale-xnv9.12).
	let listensFor = '';
	$effect(() => {
		const current = languageStore.code;
		if (current && current !== prevLangCode) {
			prevLangCode = current;
			if (current !== listensFor) listenedStore.refresh();
			listensFor = current;
			// The Reference tab shows only for a language that has pages.
			referenceStore.refresh(current);
		}
	});

	// The badge's width on this device last time, so the held place is the size of
	// the counts and the links beside it stay put when they land.
	const BADGE_WIDTH_KEY = 'tt-review-badge-width';
	let badgeEl: HTMLElement | undefined = $state();
	let badgeWidth = $state('4rem');
	onMount(() => {
		badgeWidth = localStorage.getItem(BADGE_WIDTH_KEY) ?? badgeWidth;
	});
	$effect(() => {
		void queueStatsStore.stats;
		if (badgeEl?.offsetWidth) {
			localStorage.setItem(BADGE_WIDTH_KEY, `${badgeEl.getBoundingClientRect().width}px`);
		}
	});

	const path = $derived(page.url.pathname);
	const onLessons = $derived(path === '/' || path.startsWith('/c/'));
	const onReview = $derived(path === '/review');
	const onCards = $derived(path.startsWith('/cards'));
	const onReference = $derived(path.startsWith('/reference'));
	const onSettings = $derived(path.startsWith('/settings'));
	// The public routes carry no chrome: every nav destination behind them needs
	// a session, and the health banner reports on a backend we have not been
	// allowed to ask about yet. `/invite` joins `/login` so an invitee sees the
	// redeem form alone rather than the app's shell.
	const onPublic = $derived(path === '/login' || path === '/invite');
</script>

<svelte:head>
	<link rel="icon" href={favicon} />
</svelte:head>

{#if parkedStore.at}
<main class="parked">
	<img class="brand-mark" src={logo} alt="" />
	<h1>{t('parked.title')}</h1>
	<p>{t('parked.body')}</p>
	<!-- Linked only when it is http(s): the value comes from the server, and an
	     href is the one place a string turns into something executable. -->
	{#if /^https?:\/\//.test(parkedStore.at)}
		<a class="parked-link" href={parkedStore.at}>{parkedStore.at}</a>
	{:else}
		<p class="parked-link">{parkedStore.at}</p>
	{/if}
</main>
{:else}
{#if !onPublic}
<LlmHealthBanner />
<PresetChangeBanner syncAvailable={languageStore.syncAvailable} />
<UiPreviewBanner />

<nav class="global-nav" bind:this={navEl}>
	<a href="/" class="brand tap"><img class="brand-mark" src={logo} alt="" />TunaTale</a>
	<div class="nav-links tap-row">
		<span class="review-group">
			<a href="/review" class="nav-link tap" class:active={onReview}>{t('layout.navReview')}</a>
			{#if languageStore.syncAvailable}
				{#if queueStatsStore.stats}
					<span class="review-badge" bind:this={badgeEl}><QueueStatsWidget stats={queueStatsStore.stats} /></span>
				{:else if queueStatsStore.failed}
					<span
						class="review-badge failed"
						style:width={badgeWidth}
						role="img"
						aria-label={t('layout.countsFailed')}
						title={t('layout.countsFailed')}>?</span
					>
				{:else}
					<span class="review-badge pending" style:width={badgeWidth}><Skeleton width="100%" /></span>
				{/if}
			{/if}
		</span>
		<a href="/" class="nav-link tap" class:active={onLessons}>{t('layout.navLessons')}</a>
		<a href="/cards" class="nav-link tap" class:active={onCards}>{t('layout.navCards')}</a>
		{#if referenceStore.pages.length > 0}
			<a href="/reference" class="nav-link tap" class:active={onReference}>{t('layout.navReference')}</a>
		{/if}
	</div>
	<div class="nav-actions">
		<a
			href="/settings"
			class="settings-link tap"
			class:active={onSettings}
			aria-label={t('layout.navSettings')}
			title={t('layout.navSettings')}
		>⚙️</a>
		<!-- After the gear, beside Sync: the user's call on the phone (hi5y). -->
		<LanguageSelector />
		<SyncButton syncAvailable={languageStore.syncAvailable} />
	</div>
	<NavProgress />
</nav>
{/if}

{@render children()}
<VerbChartOverlay />
{/if}

<style>
	.parked {
		max-width: 28rem;
		margin: 4rem auto;
		padding: 0 1rem;
		text-align: center;
	}
	.parked .brand-mark {
		width: 3rem;
		height: 3rem;
	}
	.parked-link {
		display: inline-block;
		margin-top: 0.5rem;
		overflow-wrap: anywhere;
		font-weight: 600;
	}
	/* Mobile-first: base targets small screens; min-width layers on desktop. */
	.global-nav {
		position: sticky;
		top: 0;
		z-index: 50;
		display: flex;
		flex-wrap: wrap;
		align-items: center;
		gap: 0.5rem;
		padding: 0.55rem 0.75rem;
		background: color-mix(in srgb, var(--color-surface) 88%, transparent);
		backdrop-filter: saturate(140%) blur(10px);
		border-bottom: 1px solid var(--color-border);
	}
	.brand {
		display: inline-flex;
		align-items: center;
		gap: 0.45rem;
		font-weight: 800;
		font-size: 1.05rem;
		letter-spacing: -0.01em;
		color: var(--color-brand);
		text-decoration: none;
	}
	.brand-mark {
		width: 28px;
		height: 28px;
		display: block;
	}
	.nav-actions {
		margin-left: auto;
		display: flex;
		align-items: center;
		gap: 0.5rem;
	}
	.settings-link {
		display: inline-flex;
		align-items: center;
		justify-content: center;
		width: 34px;
		height: 34px;
		padding: 0;
		border: 1px solid var(--color-border);
		border-radius: var(--radius-pill);
		background: var(--color-surface);
		cursor: pointer;
		font-size: 0.95rem;
		line-height: 1;
		text-decoration: none;
		transition: border-color 0.15s ease, background 0.15s ease;
	}
	.settings-link:hover {
		border-color: var(--color-primary);
		background: var(--color-surface-2);
	}
	.settings-link.active {
		border-color: var(--color-primary);
		background: color-mix(in srgb, var(--color-primary) 14%, transparent);
	}
	/* On mobile the links drop to their own full-width row so the review badge
	   has room instead of being squeezed beside the brand and Sync. */
	.nav-links {
		order: 3;
		width: 100%;
		display: flex;
		align-items: center;
		justify-content: space-between;
		gap: 0;
		/* ONE ROW, scrolling sideways inside itself when it cannot fit (tunatale-f37j).
		   Every dimension in this row is in `rem` (link padding, gap, the 0.88rem
		   label), so it scales with the root font while the row's width does not.
		   Left to overflow, the links took the whole PAGE sideways at Android's
		   larger font settings (2px at a 20px root on a 320px viewport, 62px at 24px;
		   found by putting Playwright in CI, tunatale-as5 — Linux renders this stack
		   slightly wider than macOS). The fix then was flex-wrap, which on the
		   owner's phone at the DEFAULT font pushed Reperensiya onto a second row of
		   its own (Cebuano labels plus a three-number badge, 2026-12-14). Tighter
		   link padding and a 0.8rem label fit all four in view at 412px/16px on macOS
		   (CI Linux fonts are ~50px wider; the phone is the instrument) even
		   with every label switched to Cebuano; past that (360px, a larger font), the row
		   scrolls and the page never widens. Pinned by global-nav-layout.spec.ts. */
		flex-wrap: nowrap;
		overflow-x: auto;
		scrollbar-width: none;
	}
	.review-group {
		display: inline-flex;
		align-items: center;
		gap: 0.15rem;
	}
	.nav-link {
		display: inline-flex;
		align-items: center;
		gap: 0.4rem;
		padding: 0.35rem 0.4rem;
		border-radius: var(--radius-pill);
		color: var(--color-secondary);
		white-space: nowrap;
		text-decoration: none;
		font-size: 0.8rem;
		font-weight: 600;
		transition: background 0.15s ease, color 0.15s ease;
	}
	.nav-link:hover {
		background: var(--color-surface-2);
		color: var(--color-text);
	}
	.nav-link.active {
		background: color-mix(in srgb, var(--color-primary) 14%, transparent);
		color: var(--color-primary);
	}
	.review-badge {
		font-size: 0.75rem;
		padding: 0.05rem 0.35rem;
		border-radius: var(--radius-pill);
		background: var(--color-surface-2);
		white-space: nowrap;
		/* The widget's spaced "5 + 11 + 55" reads well on /review; in the nav every
		   pixel of this row counts (tunatale-f37j). */
		word-spacing: -0.15em;
	}
	.review-badge.failed,
	.review-badge.pending {
		box-sizing: border-box;
		display: inline-block;
		text-align: center;
	}
	.review-badge.failed {
		color: var(--color-danger);
		font-weight: 700;
	}
	.review-badge.pending {
		padding: 0;
		background: none;
	}
	.review-badge :global(.separator) {
		margin: 0;
	}

	@media (min-width: 641px) {
		.global-nav {
			flex-wrap: nowrap;
			gap: 1rem;
			padding: 0.6rem 1.5rem;
		}
		.brand {
			font-size: 1.15rem;
		}
		.nav-links {
			order: 0;
			width: auto;
			margin-left: auto;
			justify-content: flex-end;
		}
		.nav-actions {
			margin-left: 0;
		}
		.nav-link {
			padding: 0.35rem 0.75rem;
			font-size: 0.9rem;
		}
	}

	/* ─────────────────────────  Design tokens  ───────────────────────── */
	:global(:root) {
		color-scheme: light dark;

		/* Jet Age — mid-century travel poster (light) */
		--color-primary: #1e5e86;
		--color-primary-hover: #184e70;
		--color-on-primary: #ffffff;
		--color-accent: #e0a12c;
		--color-brand: #c8472e;
		--color-success: #2e8775;
		--color-warning: #b5762a;
		--color-danger: #be4730;
		--color-info: #1e5e86;
		--color-secondary: #5c6672;

		/* Surfaces & text */
		--color-bg: #f2ebdb;
		--color-surface: #ffffff;
		--color-surface-2: #eae0cc;
		--color-text: #1b2a3a;
		--color-muted: #6e7682;
		--color-border: #e1d6c0;
		--color-highlight: #fbeac6;

		/* Placeholder shimmer (Skeleton.svelte) */
		--skeleton: #e3dac7;
		--skeleton-glint: #f0e9da;

		/* Shape & depth */
		--radius-sm: 8px;
		--radius: 12px;
		--radius-lg: 18px;
		--radius-pill: 999px;
		--shadow-sm: 0 1px 2px rgba(60, 40, 20, 0.06), 0 1px 3px rgba(60, 40, 20, 0.05);
		--shadow: 0 6px 22px rgba(60, 40, 20, 0.1);

		--font-sans: ui-rounded, -apple-system, BlinkMacSystemFont, 'Segoe UI', system-ui,
			'Helvetica Neue', sans-serif;

		/* Twin-rail mastery bands (bd tunatale-yh47): one colour per strength band;
		   --band-track is the empty rail behind every fill. Dark red to bright green,
		   as in the dark theme (the owner, 2026-12-25): neighbours stay apart for a
		   red-blind eye too, so there is no colour-vision setting. */
		--band-learning: #7a1b22;
		--band-days: #a5440f;
		--band-weeks: #a8780f;
		--band-months: #849440;
		--band-solid: #3ea678;
		--band-track: #e4e9e6;
		/* The faint neutral tint that marks a phrase in the reader text (bd
		   tunatale-yh47.5) — theme-aware, no band colour. */
		--phrase-tint: rgba(0, 0, 0, 0.06);
		/* An untracked word (not in the deck): the app's own link blue, 7.0:1 on
		   white. Replaced the old indigo #818cf8, which was 2.98:1 in light. */
		--word-untracked: var(--color-primary);
	}

	/* Dark theme is opt-in via [data-theme='dark'] (set by the boot script /
	   theme store), defaulting to the OS preference. */
	:global(:root[data-theme='dark']) {
		/* Detective Noir (dark) */
		--color-primary: #3a82bd;
		--color-primary-hover: #4a90c9;
		--color-on-primary: #ffffff;
		--color-accent: #e0b04a;
		--color-brand: #e0675c;
		--color-success: #2f9d88;
		--color-warning: #c08a3a;
		--color-danger: #cf5a52;
		--color-info: #5c9bd1;
		--color-secondary: #9faaa9;

		--color-bg: #11212e;
		--color-surface: #182f3c;
		--color-surface-2: #21404d;
		--color-text: #efe6d2;
		--color-muted: #9faaa9;
		--color-border: #2b4856;
		--color-highlight: #43391e;
		--skeleton: #2c4b59;
		--skeleton-glint: #3a5d6c;

		--shadow-sm: 0 1px 2px rgba(0, 0, 0, 0.3), 0 1px 3px rgba(0, 0, 0, 0.25);
		--shadow: 0 6px 22px rgba(0, 0, 0, 0.45);

		/* Twin-rail mastery bands — dark equivalents (see light block above). */
		--band-learning: #a03f40;
		--band-days: #bb5e1f;
		--band-weeks: #bd8c1d;
		--band-months: #abb77c;
		--band-solid: #acd9a2;
		/* Translucent, so the empty track shows on any dark surface. The first
		   value (#2b302e) was 1.04:1 on the #182f3c card: invisible. */
		--band-track: rgba(255, 255, 255, 0.18);
		--phrase-tint: rgba(255, 255, 255, 0.09);
		/* The dark primary is 3.38:1 on the card, too faint for body text; the
		   info blue from the same family is 4.68:1. */
		--word-untracked: var(--color-info);
	}

	/* ─────────────────────────  Global base  ───────────────────────── */
	/* The `overflow-x: clip` that guarded against the tooltip-popover layout
	   viewport inflation (F-12) no longer lives on the root — it moved to the
	   transcript container (`.transcript-wrapper` in Transcript.svelte), where
	   the overflow actually occurs. App-wide clipping would silently clip any
	   horizontal overflow anywhere, so it's scoped instead. `clip`, deliberately
	   NOT `hidden`: `hidden` would make the element a scroll container, which
	   breaks the sticky `.global-nav` (and swallows programmatic scroll). `clip`
	   clips without establishing a scrollport, so vertical page scroll and
	   sticky positioning are unaffected. */
	/* Long-press reveal of a switched label's English (i18n/labelReveal.ts). */
	:global(.label-reveal) {
		position: fixed;
		transform: translate(-50%, calc(-100% - 6px));
		background: #111827;
		color: #f9fafb;
		/* A word's popover is the same dark: without an edge the bubble is lost on it. */
		border: 1px solid #9ca3af;
		padding: 4px 8px;
		border-radius: 4px;
		font-size: 13px;
		width: max-content;
		max-width: min(280px, calc(100vw - 16px));
		pointer-events: none;
		z-index: 60;
	}
	/* On a touch screen a small control answers a thumb-sized area around it, and
	   looks the same (tunatale-kmln). The area is painted over what is beside it,
	   so a neighbour closer than the overlap can lose its edge: tap-targets.spec.ts
	   checks that none does. */
	@media (pointer: coarse) {
		:global(.tap) {
			position: relative;
		}
		:global(.tap:not(summary))::after {
			content: '';
			position: absolute;
			top: 50%;
			left: 50%;
			width: max(100%, 2.75rem);
			height: max(100%, 2.75rem);
			transform: translate(-50%, -50%);
		}
		/* A page title keeps its own taps (tunatale-v7c4.7): the link back sits right above it.
		   Positioned, it is painted over that link's area. And Chrome moves a tap up to 10px to
		   the nearest thing that answers one, unless what is under the finger answers too: a rule
		   for :active makes the title count, and changes nothing you can see. */
		:global(h1) {
			position: relative;
		}
		:global(h1:active) {
			--own-tap: 1;
		}
		/* A fold opens onto controls of its own, so it grows instead of reaching over them. */
		:global(summary.tap.tap.tap) {
			padding-block: 0.875rem;
		}
		/* A row that scrolls sideways clips what reaches out of it (and would scroll up
		   and down to show it): give it the room, at no cost to the page's layout. */
		:global(.tap-row) {
			padding-block: 0.6rem;
			margin-block: -0.6rem;
		}
		:global(.tap-field) {
			min-height: 2.75rem;
		}
	}
	:global(html) {
		background: var(--color-bg);
	}
	:global(body) {
		margin: 0;
		font-family: var(--font-sans);
		background: var(--color-bg);
		color: var(--color-text);
		-webkit-font-smoothing: antialiased;
	}
	:global(button),
	:global(input),
	:global(select),
	:global(textarea) {
		font-family: inherit;
	}
	:global(:focus-visible) {
		outline: 2px solid var(--color-primary);
		outline-offset: 2px;
	}
	/* Shared surface card — used by the library, review, lessons, etc. */
	:global(.card) {
		background: var(--color-surface);
		border: 1px solid var(--color-border);
		border-radius: var(--radius-lg);
		box-shadow: var(--shadow-sm);
		padding: 1.25rem;
	}
	/* Shared primary action button — the pill the lesson page's Render Audio has
	   always been, promoted here so a second page cannot silently miss it.
	   Svelte scopes a page's `button {}` rule to that page, so the review-session
	   page's Prepare audio fell through to the UA default (bd tunatale-kfcg).

	   ⚠️ NOT applied by a sweep over every bare `button {}` rule in the app: the
	   four that exist are not the same rule. `cards/+page.svelte` is a NEUTRAL
	   surface button (`--radius`, a border, surface background) and would be
	   redesigned, not deduplicated; `login` (weight 700, .95rem) and `DrillCard`
	   (no hover, no disabled) carry deliberate deltas. Migrating those is
	   follow-up work with its own visual review. */
	:global(.btn-primary) {
		margin-top: 0.75rem;
		padding: 0.55rem 1.4rem;
		background: var(--color-primary);
		color: var(--color-on-primary);
		border: none;
		border-radius: var(--radius-pill);
		font-weight: 600;
		cursor: pointer;
		transition: background 0.15s ease;
	}
	:global(.btn-primary:not(:disabled):hover) {
		background: var(--color-primary-hover);
	}
	:global(.btn-primary:disabled) {
		opacity: 0.5;
		cursor: not-allowed;
	}
	:global(.pulse) {
		animation: pulse 1.2s ease-in-out infinite;
	}
	@keyframes -global-pulse {
		0%,
		100% {
			opacity: 1;
		}
		50% {
			opacity: 0.4;
		}
	}
</style>
