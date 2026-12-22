<script lang="ts">
	/** The open chart: VerbChartOverlay mounts it while the page's history entry names a chart place. */
	import { onMount } from 'svelte';
	import type { VerbChart as Chart } from '#lib/api.js';
	import { t } from '#lib/i18n/i18n.svelte.js';
	import type { ChartPlace } from '#lib/verbChartLink.js';
	import VerbChartView from './VerbChartView.svelte';

	let { place }: { place: ChartPlace } = $props();

	let chart = $state<Chart | null>(null);
	let modal: HTMLElement;
	let closeButton: HTMLButtonElement;

	// Closing is one step back. The chart goes a moment later, so a second tap must not take
	// another step, which would leave the lesson.
	let closing = false;
	function close() {
		if (closing) return;
		closing = true;
		history.back();
	}

	onMount(() => {
		const opener = document.activeElement as HTMLElement | null;
		closeButton.focus();
		// Capture on the window, so no key reaches the page below, wherever the focus is: Space and
		// 1-4 grade a Review card, and the player has keys too.
		window.addEventListener('keydown', onKeydown, true);
		return () => {
			window.removeEventListener('keydown', onKeydown, true);
			opener?.focus({ preventScroll: true });
		};
	});

	function onKeydown(e: KeyboardEvent) {
		e.stopPropagation();
		if (e.key === 'Escape') close();
		if (e.key !== 'Tab') return;
		// The chart carries both its layouts, one of them hidden, and a hidden element takes no focus.
		const stops = [...modal.querySelectorAll<HTMLElement>('button, a[href], input, summary')].filter(
			(el) => el.checkVisibility?.() ?? true,
		);
		const inside = modal.contains(document.activeElement);
		const end = e.shiftKey ? stops[0] : stops[stops.length - 1];
		if (inside && document.activeElement !== end) return;
		e.preventDefault();
		(e.shiftKey ? stops[stops.length - 1] : stops[0]).focus();
	}

	/** The chart's own jumps (#group-…): a new address would be a new history entry, without the chart. */
	function onJump(e: MouseEvent) {
		const link = (e.target as Element).closest('a[href^="#"]');
		if (!link) return;
		e.preventDefault();
		modal.querySelector(`#${CSS.escape(link.getAttribute('href')!.slice(1))}`)!.scrollIntoView();
	}
</script>

<!-- svelte-ignore a11y_click_events_have_key_events, a11y_no_static_element_interactions -->
<div class="backdrop" onclick={(e) => e.target === e.currentTarget && close()}>
	<div
		class="modal"
		role="dialog"
		aria-modal="true"
		aria-label={chart?.title ?? t('reference.title')}
		tabindex="-1"
		bind:this={modal}
		onclick={onJump}
	>
		<div class="modal-header">
			<h2>{chart?.title ?? ''}</h2>
			<button class="close-btn" type="button" bind:this={closeButton} onclick={close} aria-label={t('clozeModal.close')}
				>&times;</button
			>
		</div>
		<div class="body">
			<VerbChartView bind:chart targetRow={place.row} targetAffixes={place.affixes} />
		</div>
	</div>
</div>

<style>
	.backdrop {
		position: fixed;
		inset: 0;
		z-index: 100;
		display: flex;
		align-items: center;
		justify-content: center;
		background: rgba(0, 0, 0, 0.5);
	}
	.modal {
		/* The nav is under the overlay: a jump inside it lands at its top. */
		--tt-safe-top: 0px;
		box-sizing: border-box;
		display: flex;
		flex-direction: column;
		width: min(84rem, 96vw);
		max-height: 92vh;
		max-height: 92dvh;
		background: var(--color-surface);
		border-radius: var(--radius-lg);
		box-shadow: var(--shadow);
	}
	.modal-header {
		display: flex;
		justify-content: space-between;
		align-items: center;
		padding: 0.25rem 0.25rem 0.25rem 1rem;
		border-bottom: 1px solid var(--color-border);
	}
	h2 {
		margin: 0;
		font-size: 1.2rem;
	}
	.close-btn {
		min-width: 44px;
		min-height: 44px;
		background: none;
		border: none;
		font-size: 1.5rem;
		line-height: 1;
		cursor: pointer;
		color: var(--color-muted);
	}
	.close-btn:hover {
		color: var(--color-text);
	}
	.body {
		overflow: auto;
		overscroll-behavior: contain;
		padding: 0.5rem 1rem 1.5rem;
	}
</style>
