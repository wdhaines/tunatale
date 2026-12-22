<script lang="ts">
	import ReaderChips from './ReaderChips.svelte';
	import { t } from '#lib/i18n/i18n.svelte.js';

	/**
	 * The action row at the foot of the sticky card: the Grade pill, and (when
	 * the player is collapsed in read mode) the Recall chip beside it at the
	 * same height. The only action left on the row is Grade.
	 */
	interface Props {
		/** Read mode with the player collapsed: the Recall chip joins this row,
		    at the button's height (LessonReader decides; the pages pass it on). */
		recallInline?: boolean;
		/** The Grade page for this content. */
		gradeHref?: string | null;
	}
	let { recallInline = false, gradeHref = null }: Props = $props();
</script>

<div class="listen-actions" class:with-recall={recallInline}>
	{#if gradeHref}<a class="grade-link tap" href={gradeHref}>{t('gradePage.open')}</a>{/if}
	<!-- The Recall chip sits right beside the Grade pill, at its height
	     (tests/reader-chips-layout.spec.ts). -->
	{#if recallInline}<ReaderChips inline />{/if}
</div>

<style>
	/* Single centered action row. Wraps on narrow viewports rather than
	   squeezing the link. */
	.listen-actions {
		display: flex;
		flex-wrap: wrap;
		align-items: center;
		justify-content: center;
		gap: 0.5rem 0.9rem;
	}
	.listen-actions.with-recall {
		align-items: stretch;
	}
	/* Filled pill. */
	.grade-link {
		display: inline-flex;
		align-items: center;
		align-self: stretch;
		padding: 0.5rem 1.25rem;
		background: var(--color-primary);
		color: var(--color-on-primary);
		border: none;
		border-radius: var(--radius-pill);
		font-weight: 600;
		text-decoration: none;
	}
	/* At 320px the pill must keep room on one line (owner, 2026-11-14). */
	@media (max-width: 359px) {
		.listen-actions {
			column-gap: 0.6rem;
		}
		.grade-link {
			padding-inline: 0.9rem;
		}
	}
</style>
