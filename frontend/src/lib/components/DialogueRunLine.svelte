<script lang="ts">
	/**
	 * Listen's line for a dialogues-only run (tunatale-h0q3.120): where in the
	 * round this dialogue is, what comes next, and the way back to playing
	 * everything.
	 */
	import { t } from '#lib/i18n/i18n.svelte.js';
	import { splitTitle, type RunPlace } from '#lib/playback/dialogueRun.js';
	import { dialogueRun } from '#lib/stores/dialogueRun.svelte.js';

	interface Props {
		curriculumId: string;
		place: RunPlace;
		onPlayEverything: () => void;
	}
	let { curriculumId, place, onPlayEverything }: Props = $props();

	const round = $derived(dialogueRun.round(curriculumId, place.round));
	// 0: a dialogue outside its round, such as a resting one started by hand.
	const n = $derived(round?.round === place.round ? round.days.indexOf(place.day) + 1 : 0);
	const next = $derived(dialogueRun.next(curriculumId, place));
	const nextTitle = $derived(
		next && splitTitle(dialogueRun.get(curriculumId).dialogues.find((d) => d.day === next.day)!.title).name
	);
</script>

<div class="run">
	<div>
		<b>{n > 0 ? t('dialogueRun.line', { n, total: round!.days.length }) : t('dialogueRun.lineOutside')}</b>
		{#if nextTitle}<small>{t('dialogueRun.next', { title: nextTitle })}</small>{/if}
	</div>
	<button type="button" onclick={onPlayEverything}>{t('dialogueRun.playEverything')}</button>
</div>

<style>
	.run {
		display: grid;
		grid-template-columns: minmax(0, 1fr) auto;
		align-items: center;
		gap: 0.5rem;
		padding: 0.55rem 0.75rem;
		border-radius: 12px;
		background: color-mix(in srgb, var(--color-primary) 12%, transparent);
		font-size: 0.88rem;
	}
	b {
		font-weight: 600;
	}
	small {
		display: block;
		color: var(--color-muted);
		font-size: 0.78rem;
		overflow-wrap: anywhere;
	}
	button {
		min-height: 36px;
		margin: 0;
		padding: 0.35rem 0.7rem;
		border: 1px solid var(--color-border);
		border-radius: var(--radius-pill);
		background: var(--color-surface);
		color: var(--color-text);
		font: inherit;
		font-size: 0.8rem;
		font-weight: 600;
		white-space: nowrap;
		cursor: pointer;
	}
</style>
