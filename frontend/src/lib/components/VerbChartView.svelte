<script lang="ts">
	/**
	 * The active language's verb chart, loaded and scrolled to the form it was opened at: the
	 * body of the chart page and of the overlay (tunatale-v7c4.4). `targetRow` highlights a
	 * row, opens its phone card, and is scrolled to in whichever of the two is on screen;
	 * `targetAffixes` marks those chips in it.
	 */
	import { tick } from 'svelte';
	import { api, type VerbChart as Chart } from '#lib/api.js';
	import LoadError from '#lib/components/LoadError.svelte';
	import Skeleton from '#lib/components/Skeleton.svelte';
	import VerbChart from '#lib/components/VerbChart.svelte';
	import { languageStore } from '#lib/stores/language.svelte.js';
	import { t } from '#lib/i18n/i18n.svelte.js';

	let {
		chart = $bindable(null),
		targetRow,
		targetAffixes,
		heading = false,
	}: {
		chart?: Chart | null;
		targetRow: string | null;
		targetAffixes: string[];
		/** Whether the chart's title stands over it here (the page), or its host shows it. */
		heading?: boolean;
	} = $props();

	/** `none`: this language has no chart (a 404), which is an answer and not a failure. */
	let missing = $state<'none' | 'failed' | null>(null);
	let root: HTMLElement;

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
		const shown = [...root.querySelectorAll(`[data-row="${CSS.escape(targetRow)}"]`)].find(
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

<div bind:this={root}>
	{#if chart}
		{#if heading}<h1>{chart.title}</h1>{/if}
		<VerbChart {chart} {targetRow} {targetAffixes} />
	{:else if missing === 'none'}
		<p class="empty">{t('reference.noChart')}</p>
	{:else if missing === 'failed'}
		<LoadError message={t('reference.chartFailed')} onretry={load} />
	{:else}
		{#if heading}<p class="title-place"><Skeleton width="12rem" /></p>{/if}
		<Skeleton width="100%" height="24rem" />
	{/if}
</div>

<style>
	.title-place {
		font-size: 2em;
		margin: 0.1em 0 0.5em;
	}
	h1 {
		margin: 0.2rem 0 1rem;
	}
	.empty {
		color: var(--color-muted);
	}
</style>
