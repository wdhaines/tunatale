<script lang="ts">
	/**
	 * The verb chart page. `?row=<row id>` (e.g. `patient-on`) and each `&affix=` open the chart
	 * at a form (tunatale-h0q3.47). A tap on such a link inside the app opens the same chart over
	 * the page instead (VerbChartOverlay); this address is what a new tab gets.
	 */
	import { page } from '$app/state';
	import type { VerbChart as Chart } from '#lib/api.js';
	import VerbChartView from '#lib/components/VerbChartView.svelte';
	import { t } from '#lib/i18n/i18n.svelte.js';

	let chart = $state<Chart | null>(null);
	const targetRow = $derived(page.url.searchParams.get('row'));
	// The affixes to mark in that row: the form a card or a reader word opened it at.
	const targetAffixes = $derived(page.url.searchParams.getAll('affix'));
</script>

<svelte:head><title>{chart?.title ?? t('reference.title')} · TunaTale</title></svelte:head>

<main class="chart-page">
	<div class="crumbs"><a href="/reference">{t('reference.title')}</a> ›</div>
	<VerbChartView bind:chart {targetRow} {targetAffixes} heading />
</main>

<style>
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
</style>
