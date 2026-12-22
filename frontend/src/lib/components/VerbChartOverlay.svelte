<script lang="ts">
	/**
	 * Opens the verb chart over the page it was asked for on (tunatale-v7c4.4). Mounted once, in
	 * the root layout: the links into the chart come from the reader's popover and from card HTML
	 * the backend writes (`ceb/chart_links.py::href`), so they are met here, by their address.
	 *
	 * The open chart is a history entry of the same page (SvelteKit's shallow routing): the page
	 * and its audio stay as they are, and the phone's Back closes the chart.
	 */
	import { pushState } from '$app/navigation';
	import { page } from '$app/state';
	import { chartPlace } from '#lib/verbChartLink.js';
	import VerbChartModal from './VerbChartModal.svelte';

	const place = $derived(page.state.chart);

	function onClick(e: MouseEvent) {
		// A modified click asks for a tab or a window, and gets the page.
		if (e.button !== 0 || e.ctrlKey || e.metaKey || e.shiftKey || e.altKey) return;
		const link = e.target instanceof Element ? e.target.closest('a[href]') : null;
		const chart = link && chartPlace(link.getAttribute('href')!);
		if (!chart) return;
		e.preventDefault();
		pushState('', { chart });
	}

	// Capture: the word popover stops its clicks from reaching the document.
	$effect(() => {
		document.addEventListener('click', onClick, true);
		return () => document.removeEventListener('click', onClick, true);
	});
</script>

{#if place}
	<VerbChartModal {place} />
{/if}
