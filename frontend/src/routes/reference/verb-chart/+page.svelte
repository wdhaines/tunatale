<script lang="ts">
	/**
	 * The verb chart page. `?row=<row id>` (e.g. `patient-on`) highlights that row, opens
	 * its phone card, and scrolls to whichever of the two is on screen; each `&affix=` marks
	 * that affix's chips in the row. The way a card's verb forms or a reader word opens the
	 * chart at a form (tunatale-h0q3.47).
	 */
	import { tick } from 'svelte';
	import { page } from '$app/state';
	import { api, type VerbChart as Chart } from '#lib/api.js';
	import LoadError from '#lib/components/LoadError.svelte';
	import Skeleton from '#lib/components/Skeleton.svelte';
	import VerbChart from '#lib/components/VerbChart.svelte';
	import { languageStore } from '#lib/stores/language.svelte.js';
	import { t } from '#lib/i18n/i18n.svelte.js';

	let chart = $state<Chart | null>(null);
	/** `none`: this language has no chart (a 404), which is an answer and not a failure. */
	let missing = $state<'none' | 'failed' | null>(null);
	const targetRow = $derived(page.url.searchParams.get('row'));
	// The affixes to mark in that row: the form a card or a reader word opened it at.
	const targetAffixes = $derived(page.url.searchParams.getAll('affix'));

	async function load(): Promise<void> {
		missing = null;
		try {
			chart = await api.getVerbChart();
		} catch (e) {
			chart = null;
			missing = (e as { status?: number }).status === 404 ? 'none' : 'failed';
			return;
		}
		await tick();
		if (targetRow === null) return;
		// Both layouts carry the row; scroll to the one that is laid out.
		const shown = [...document.querySelectorAll(`[data-row="${CSS.escape(targetRow)}"]`)].find(
			(el) => el.getClientRects().length > 0,
		);
		shown?.scrollIntoView({ block: 'center' });
	}

	// Reload on a language switch: another language may have no chart.
	$effect(() => {
		void languageStore.code;
		load();
	});
</script>

<svelte:head><title>{chart?.title ?? t('reference.title')} · TunaTale</title></svelte:head>

<main class="chart-page">
	<div class="crumbs"><a href="/reference">{t('reference.title')}</a> ›</div>
	{#if chart}
		<h1>{chart.title}</h1>
		<VerbChart {chart} {targetRow} {targetAffixes} />
	{:else if missing === 'none'}
		<p class="empty">{t('reference.noChart')}</p>
	{:else if missing === 'failed'}
		<LoadError message={t('reference.chartFailed')} onretry={load} />
	{:else}
		<p class="title-place"><Skeleton width="12rem" /></p>
		<Skeleton width="100%" height="24rem" />
	{/if}
</main>

<style>
	.title-place {
		font-size: 2em;
		margin: 0.1em 0 0.5em;
	}
	.chart-page {
		max-width: 84rem;
		margin: 0 auto;
		padding: 1.5rem 1rem 4rem;
	}
	.crumbs {
		font-size: 0.85rem;
		color: var(--color-muted);
	}
	.crumbs a {
		text-decoration: none;
	}
	h1 {
		margin: 0.2rem 0 1rem;
	}
	.empty {
		color: var(--color-muted);
	}
</style>
