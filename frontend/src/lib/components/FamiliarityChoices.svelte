<script lang="ts" module>
	import { t, type MessageKey } from '#lib/i18n/i18n.svelte.js';
	import type { Familiarity } from '#lib/playback/dialogueRun.js';

	const ANSWERS: { value: Familiarity; label: MessageKey; often: MessageKey }[] = [
		{ value: 'learning', label: 'dialogueRun.learning', often: 'dialogueRun.learningOften' },
		{ value: 'well', label: 'dialogueRun.well', often: 'dialogueRun.wellOften' },
		{ value: 'by_heart', label: 'dialogueRun.byHeart', often: 'dialogueRun.byHeartOften' }
	];
	export const answerLabel = (f: Familiarity) => t(ANSWERS.find((a) => a.value === f)!.label);
</script>

<script lang="ts">
	/** The three answers to "How well do you know this dialogue?": the course card's and the Grade page's. */
	interface Props {
		value: Familiarity;
		onanswer: (answer: Familiarity) => void;
	}
	let { value, onanswer }: Props = $props();
</script>

<div class="choices" role="group" aria-label={t('dialogueRun.question')}>
	{#each ANSWERS as a (a.value)}
		<button type="button" class:on={value === a.value} aria-pressed={value === a.value} onclick={() => onanswer(a.value)}
			>{t(a.label)}<small>{t(a.often)}</small></button>
	{/each}
</div>

<style>
	.choices {
		display: grid;
		grid-template-columns: repeat(3, 1fr);
		border: 1px solid var(--color-border);
		border-radius: 12px;
		overflow: hidden;
	}
	button {
		margin: 0;
		font: inherit;
		cursor: pointer;
		min-height: 44px;
		padding: 0.5rem 0.2rem;
		border: 0;
		border-left: 1px solid var(--color-border);
		border-radius: 0;
		background: var(--color-surface);
		color: var(--color-text);
		font-size: 0.86rem;
		font-weight: 600;
		line-height: 1.2;
	}
	button:first-child {
		border-left: 0;
	}
	small {
		display: block;
		font-weight: 400;
		color: var(--color-muted);
		font-size: 0.72rem;
	}
	.on {
		background: color-mix(in srgb, var(--color-primary) 14%, var(--color-surface));
		color: var(--color-primary);
	}
</style>
