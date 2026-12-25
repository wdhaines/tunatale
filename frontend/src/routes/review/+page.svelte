<script lang="ts">
	import { onMount } from 'svelte';
	import type { QueueStats } from '#lib/api.js';
	import { api } from '#lib/api.js';
	import QueueStatsWidget from '#lib/components/QueueStatsWidget.svelte';
	import type { ReviewQueueItem } from '#lib/api.js';
	import LoadError from '#lib/components/LoadError.svelte';
	import Skeleton from '#lib/components/Skeleton.svelte';
	import DrillCard from '#lib/components/DrillCard.svelte';
	import { queueStatsStore } from '#lib/stores/queueStats.svelte.js';
	import { syncStore } from '#lib/stores/sync.svelte.js';
	import { languageStore } from '#lib/stores/language.svelte.js';
	import { t } from '#lib/i18n/i18n.svelte.js';
	import { noteTap } from '#lib/tapLog.js';

	type QueueItem = { item: ReviewQueueItem; direction: 'recognition' | 'production' };

	let queue: QueueItem[] = $state([]);
	let loading = $state(true);
	// A grade that was not saved, in the server's words; `loadFailed` is the queue itself.
	let error = $state('');
	let loadFailed = $state(false);
	/** The queue has been read once: a retry before that is still the deck opening. */
	let opened = false;
	let reviewed = $state(0);
	let stats = $state<QueueStats | null>(null);

	// The server is the source of truth: every grade refetches /review-queue and
	// /queue-stats so the local view tracks the server's authoritative ordering
	// (cutoff-aware ready/pending split, sibling burying, newSpread). The user
	// always sees queue[0]; we never mutate the queue locally between fetches.
	let current = $derived(queue[0]);
	let done = $derived(!loading && !error && !loadFailed && queue.length === 0);

	async function refreshFromServer(sessionStart = false) {
		try {
			const [queueStats, queueData] = await Promise.all([
				api.fetchQueueStats(),
				api.fetchReviewQueue({ sessionStart }),
			]);
			stats = queueStats;
			// Share with the nav badge so it tracks every grade live, not just on focus.
			queueStatsStore.set(queueStats);
			queue = queueData.queue.map(item => ({ item, direction: item.direction }));
			error = '';
			loadFailed = false;
			opened = true;
		} catch {
			loadFailed = true;
		}
	}

	onMount(async () => {
		// Page mount = "deck open" in Anki terms — advance the server's learning
		// cutoff so any learning card past-due since the last grade lands in the
		// ready bucket. Per-grade refetches keep the cutoff frozen.
		await refreshFromServer(true);
		loading = false;
	});

	$effect(() => {
		// /queue-stats reads Anki's collection.anki2 live, so the badge stays
		// fresh as the user grades in Anki — but only if we actually refetch.
		// Mid-session tab refocus is not a "deck open" event, so leave the
		// learning cutoff frozen (sessionStart=false).
		const onVisibility = () => {
			if (document.visibilityState === 'visible') {
				refreshFromServer(false);
			}
		};
		document.addEventListener('visibilitychange', onVisibility);
		return () => document.removeEventListener('visibilitychange', onVisibility);
	});

	$effect(() => {
		// A peer-sync rebuilds the server's frozen queue at sync time (sync_pull
		// clears + rebuilds session_main_queue). The header badge already refetches
		// via the layout's syncStore subscription; the review *body* must too, or
		// the queue keeps showing pre-sync cards until the page is re-mounted.
		// sessionStart=false: sync already advanced the cutoff server-side, so just
		// pull the freshly-built queue without forcing a second rebuild.
		if (syncStore.lastResult) {
			refreshFromServer(false);
		}
	});

	async function rate(rating: 'again' | 'hard' | 'good' | 'easy', timeMs: number) {
		const { item, direction } = current;
		noteTap('grade', '/review');
		try {
			await api.submitDrill(item.id, direction, rating, timeMs);
		} catch (e) {
			error = e instanceof Error ? e.message : String(e);
			return;
		}
		// Refetch BEFORE re-keying the DrillCard. `reviewed` drives the {#key}, so
		// bumping it first would tear down and rebuild the card with the *old* item
		// in its unrevealed state (prompt image jumps back to full size) for the
		// whole network round-trip, then swap to the next card — a visible flash.
		// Refetching first means the just-graded card stays put until the next card
		// is ready, then a single clean swap.
		await refreshFromServer();
		reviewed += 1;
	}
</script>

<svelte:head><title>{t('review.pageTitle')} · TunaTale</title></svelte:head>

<main>
	<h1>{t('review.pageTitle')}</h1>

	{#if loading && !stats}
		<p class="stats"><Skeleton width="5rem" /></p>
	{/if}
	{#if stats}
		<p class="stats">
			<QueueStatsWidget {stats} currentState={current?.item?.state} />
			{#if stats.cap_source !== 'cache'}
				<span class="source"> ({stats.cap_source})</span>
			{/if}
			<!-- A deck with no Anki sync runs on FSRS defaults by design (a second
			     learner's, tunatale-98zf.1): the marker is only news on a synced deck. -->
			{#if stats.fsrs_source !== 'cache' && languageStore.syncAvailable}
				<span class="source">{t('review.fsrsDefaults')}</span>
			{/if}
		</p>
	{/if}


	{#if loading}
		<!-- The card's place: badges, picture, word, Show. -->
		<div class="card-meta">
			<p class="badge"><Skeleton width="3rem" /></p>
			<p class="badge"><Skeleton width="3rem" /></p>
			<span class="cards-link"><Skeleton width="7rem" /></span>
		</div>
		<section class="card-section place" aria-busy="true">
			<Skeleton width="100%" height="min(32dvh, 16rem)" />
			<p class="place-word"><Skeleton width="9rem" /></p>
			<Skeleton width="100%" height="44px" />
		</section>
	{:else if loadFailed || error}
		<LoadError message={error || t('review.failed')} onretry={() => refreshFromServer(!opened)} />
	{:else if done}
		<section class="done">
			<h2>{t('review.doneForToday')}</h2>
			<p>{t('review.reviewedCount', { count: reviewed })}</p>
			<a href="/">← {t('review.home')}</a>
		</section>
	{:else if current}
		<div class="card-meta">
			<p class="badge">{current.direction === 'recognition' ? t('review.recognition') : t('review.production')}</p>
			<p class="badge state-{current.item.state}">{current.item.state}</p>
			<!-- Deep-link to this card's row in the Cards viewer: the id highlights the
			     exact row; the text seeds the search box so the row lands on page 1. -->
			<a
				class="cards-link tap"
				href="/cards?focus={current.item.id}&q={encodeURIComponent(current.item.text)}"
				target="_blank"
				rel="noopener"
				title={t('review.openInCardsTitle')}>{t('review.cardDetails')}</a
			>
		</div>
		<section class="card-section">
			{#key reviewed}
				<DrillCard
					item={current.item}
					direction={current.direction}
					onRate={rate}
				/>
			{/key}
		</section>
	{/if}

</main>

<style>
	main {
		max-width: 700px;
		margin: 0.5rem auto;
		padding: 0 1rem;
	}
	h1 {
		font-size: 1.3rem;
		font-weight: 800;
		letter-spacing: -0.01em;
		margin: 0.3rem 0 0.5rem;
	}
	.card-section {
		background: var(--color-surface);
		border: 1px solid var(--color-border);
		border-radius: var(--radius-lg);
		box-shadow: var(--shadow-sm);
	}
	.card-section.place {
		padding: 0.75rem;
	}
	.place-word {
		margin: 1rem 0;
		text-align: center;
		font-size: 1.5rem;
	}
	/* DrillCard docks its action bar (Show, or the four grades) to the bottom of
	   the viewport below 640px, taking it out of flow — see the matching block in
	   DrillCard.svelte. Something has to reserve the height it vacated or the bar
	   permanently covers the card's last line, and that something is THIS margin.
	   MARGIN, not the card's padding: margin is outside the border box, so the
	   page scrolls clear while the white card keeps its natural height. Putting it
	   on `.drill-card` inflated the visible card instead, which is what the
	   2026-08-18 "weird padding" reports were.
	   Sized for the taller of the two bars (the 2-up grade grid): two 44px rows +
	   the 0.5rem row gap + the bar's own 1rem vertical padding. The one-row Show
	   bar over-reserves by ~52px of page background, which costs nothing visible
	   and keeps the page free of the card's flip state. */
	@media (max-width: 640px) {
		.card-section {
			margin-bottom: calc((2 * 44px) + 0.5rem + 1rem + env(safe-area-inset-bottom, 0px));
		}
	}
	.done {
		background: var(--color-surface);
		border: 1px solid var(--color-border);
		border-radius: var(--radius-lg);
		box-shadow: var(--shadow-sm);
		padding: 2rem;
		text-align: center;
	}
	.card-meta {
		display: flex;
		align-items: center;
		gap: 0.4rem;
		margin-bottom: 0.35rem;
	}
	.badge {
		display: inline-block;
		font-size: 0.75rem;
		font-weight: 600;
		text-transform: uppercase;
		letter-spacing: 0.05em;
		padding: 0.2rem 0.6rem;
		border-radius: 4px;
		background: var(--color-border);
		color: var(--color-muted);
	}
	/* Unobtrusive: muted, pushed to the far edge, only gains emphasis on hover. */
	.cards-link {
		margin-left: auto;
		font-size: 0.8rem;
		color: var(--color-muted);
		text-decoration: none;
		white-space: nowrap;
	}
	.cards-link:hover {
		color: var(--color-primary);
		text-decoration: underline;
	}
	.stats {
		color: var(--color-muted);
		font-size: 0.9rem;
		margin-bottom: 0.35rem;
	}
	.source {
		color: var(--color-muted);
		font-size: 0.8rem;
	}
	.sync-banner {
		display: flex;
		align-items: center;
		justify-content: space-between;
		padding: 0.6rem 0.8rem;
		margin-bottom: 0.35rem;
		border-radius: var(--radius-lg);
		background: color-mix(in srgb, var(--color-primary) 10%, transparent);
		border: 1px solid color-mix(in srgb, var(--color-primary) 25%, transparent);
	}
	/* State chips: tinted with the palette tokens so they cohere and adapt to
	   light/dark (was a set of fixed pastels). */
	.badge.state-new { background: color-mix(in srgb, var(--color-info) 16%, transparent); color: var(--color-info); }
	.badge.state-learning { background: color-mix(in srgb, var(--color-warning) 18%, transparent); color: var(--color-warning); }
	.badge.state-review { background: color-mix(in srgb, var(--color-success) 16%, transparent); color: var(--color-success); }
	.badge.state-relearning { background: color-mix(in srgb, var(--color-danger) 16%, transparent); color: var(--color-danger); }
	.badge.state-suspended { background: var(--color-surface-2); color: var(--color-muted); }
	.badge.state-buried { background: var(--color-surface-2); color: var(--color-muted); }
	.badge.state-known { background: color-mix(in srgb, var(--color-accent) 22%, transparent); color: var(--color-accent); }

	/* Mobile keeps the card compact so Good/Easy fit without scrolling; desktop
	   has room to breathe. */
	@media (min-width: 641px) {
		main { margin: 2rem auto; }
		h1 { font-size: 1.9rem; margin: 0.5rem 0 0.75rem; }
		.stats { margin-bottom: 0.5rem; }
		.card-meta { margin-bottom: 0.5rem; }
	}
</style>
