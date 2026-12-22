<script lang="ts">
	/**
	 * "How well do you know this dialogue?" on the Grade page (tunatale-h0q3.121).
	 * Saved on tap, never with Save: Save records a study, and changing an answer must not.
	 */
	import type { GradePlan } from '#lib/api.js';
	import { t } from '#lib/i18n/i18n.svelte.js';
	import type { Familiarity } from '#lib/playback/dialogueRun.js';
	import { dialogueRun } from '#lib/stores/dialogueRun.svelte.js';
	import FamiliarityChoices from './FamiliarityChoices.svelte';

	interface Props {
		dialogue: NonNullable<GradePlan['dialogue']>;
	}
	let { dialogue }: Props = $props();

	/** What was tapped here: it outlives a plan that was asked for before the tap. */
	let answered = $state<Familiarity | null>(null);
	let failed = $state(false);
	const value = $derived(answered ?? dialogue.familiarity);

	async function answer(next: Familiarity) {
		const before = value;
		answered = next;
		failed = false;
		const saved = await dialogueRun.answer(dialogue.curriculum_id, dialogue.day, next);
		// A later tap has replaced this one: its own result counts.
		if (saved || answered !== next) return;
		answered = before;
		failed = true;
	}
</script>

<section class="question">
	<h2>{t('dialogueRun.question')}</h2>
	<FamiliarityChoices {value} onanswer={answer} />
	{#if failed}<p role="alert">{t('dialogueRun.saveFailed')}</p>{/if}
</section>

<style>
	.question {
		padding: 0.75rem;
		border: 1px solid var(--color-border);
		border-radius: var(--radius-lg);
		background: var(--color-surface);
	}
	h2 {
		margin: 0 0 0.5rem;
		font-size: 0.95rem;
	}
	p {
		margin: 0.5rem 0 0;
		color: var(--color-danger);
		font-size: 0.85rem;
		font-weight: 600;
	}
</style>
