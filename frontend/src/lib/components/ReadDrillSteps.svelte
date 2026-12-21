<script lang="ts">
	import type { Cue } from '#lib/api.js';
	import type { PlaybackController } from '#lib/playback/playbackController.svelte.js';
	import { shownText, type StoryDrill } from '#lib/playback/sectionLine.js';
	import { captionBlurPref } from '#lib/stores/captionBlurPref.svelte.js';
	import { t } from '#lib/i18n/i18n.svelte.js';

	/**
	 * One story drill written out (tunatale-cs3p slice 3): the instruction, the
	 * model, and every step, each playable. The answers are what the audio asks
	 * for, so they follow the Captions setting like DrillForms' forms: blurred
	 * while captions are blurred, each shown by a tap. The steps the drill does for
	 * the learner come first, each marked as an example, its answer in plain sight:
	 * the audio says it too (tunatale-h0q3.109). Then the sentence the learner's first
	 * cue changes, said again after "Now you." (tunatale-3rhp).
	 */
	interface Props {
		drill: StoryDrill;
		controller: PlaybackController | null;
	}

	let { drill, controller }: Props = $props();

	// The answers shown, for the drill they were shown on. The lesson pager
	// reuses this component, and cue indices restart in every lesson, so a bare
	// set of indices showed practice 1's answers on practice 2 (tunatale-fyhu).
	let revealed = $state.raw<{ drill: StoryDrill; shown: Set<number> } | null>(null);
	const shown = $derived(revealed?.drill === drill ? revealed.shown : new Set<number>());

	// Its ▶ buttons are drawn only with a player. By the cue itself, not its ref:
	// the instruction and the model share one, and playRef lands on the first.
	function play(cue: Cue) {
		controller!.playCue('affix_drill', cue);
	}

	// The step playing now, by its prompt's ref: a prompt and its answer share one.
	const playing = $derived(
		controller?.currentCue?.section_type === 'affix_drill' ? (controller.currentCue.ref?.target_index ?? null) : null
	);
</script>

<p class="instruction">{shownText(drill.opener)}</p>
{#if drill.note}
	<p class="hint">{drill.note}</p>
{/if}
{#if drill.model}
	<div class="model">
		<span class="label">{t('readDrill.model')}</span>
		<span class="ceb">{shownText(drill.model)}</span>
		{#if controller}
			<button type="button" class="play" aria-label={t('readDrill.playModel')} onclick={() => play(drill.model!)}>▶</button>
		{/if}
	</div>
{/if}
<ol class="steps">
	{#each drill.examples as step (step.prompt.index)}
		<li class="example" class:current={playing !== null && step.prompt.ref?.target_index === playing}>
			<span class="cue"><span class="example-label">{t('readDrill.example')}</span> {shownText(step.prompt)}</span>
			{#if controller}
				<button type="button" class="play" aria-label={t('readDrill.play')} onclick={() => play(step.prompt)}>▶</button>
			{/if}
			{#if step.answer}
				<span class="answer ceb">{shownText(step.answer)}</span>
			{/if}
		</li>
	{/each}
	{#if drill.start}
		<li class="start" class:current={playing !== null && drill.start.ref?.target_index === playing}>
			<span class="cue"><span class="example-label">{t('readDrill.start')}</span></span>
			{#if controller}
				<button type="button" class="play" aria-label={t('readDrill.play')} onclick={() => play(drill.start!)}>▶</button>
			{/if}
			<span class="answer ceb">{shownText(drill.start)}</span>
		</li>
	{/if}
	{#each drill.steps as step (step.prompt.index)}
		{@const hidden = captionBlurPref.enabled && !shown.has(step.prompt.index)}
		<li class:current={playing !== null && step.prompt.ref?.target_index === playing}>
			<span class="cue">{shownText(step.prompt)}</span>
			{#if controller}
				<button type="button" class="play" aria-label={t('readDrill.play')} onclick={() => play(step.prompt)}>▶</button>
			{/if}
			{#if step.answer}
				{#if hidden}
					<button
						type="button"
						class="answer blurred"
						aria-label={t('readDrill.reveal')}
						onclick={() => (revealed = { drill, shown: new Set([...shown, step.prompt.index]) })}
					>{shownText(step.answer)}</button>
				{:else}
					<span class="answer ceb">{shownText(step.answer)}</span>
				{/if}
			{/if}
		</li>
	{/each}
</ol>

<style>
	.instruction {
		margin: 0 0 0.6rem;
		color: var(--color-muted);
	}
	.hint {
		margin: -0.35rem 0 0.6rem;
		font-size: 0.88rem;
		color: var(--color-muted);
	}
	.model {
		display: flex;
		align-items: baseline;
		gap: 0.6rem;
		margin-bottom: 0.6rem;
		flex-wrap: wrap;
	}
	.label {
		font-size: 0.75rem;
		font-weight: 600;
		letter-spacing: 0.05em;
		text-transform: uppercase;
		color: var(--color-muted);
	}
	.ceb {
		font-size: 1.05rem;
	}
	.steps {
		list-style: none;
		margin: 0;
		padding: 0;
		border: 1px solid var(--color-border);
		border-radius: var(--radius-md, 10px);
		overflow: hidden;
	}
	.steps li {
		display: grid;
		grid-template-columns: minmax(0, 1fr) auto;
		gap: 0.15rem 0.6rem;
		align-items: center;
		padding: 0.55rem 0.8rem;
		border-top: 1px solid var(--color-border);
	}
	.steps li:first-child {
		border-top: 0;
	}
	.steps li.current {
		background: var(--color-surface-2);
	}
	.example-label {
		margin-right: 0.35rem;
		font-size: 0.7rem;
		font-weight: 600;
		letter-spacing: 0.05em;
		text-transform: uppercase;
	}
	.cue {
		color: var(--color-muted);
		font-size: 0.9rem;
		min-width: 0;
	}
	.answer {
		grid-column: 1 / -1;
		min-width: 0;
	}
	.answer.blurred {
		filter: blur(5px);
		user-select: none;
		margin: 0;
		padding: 0;
		border: 0;
		background: none;
		color: var(--color-text);
		font: inherit;
		font-size: 1.05rem;
		text-align: left;
		cursor: pointer;
	}
	.play {
		margin: 0;
		padding: 0.15rem 0.45rem;
		border: 1px solid var(--color-border);
		border-radius: var(--radius-pill);
		background: transparent;
		color: var(--color-muted);
		cursor: pointer;
		font-size: 0.8rem;
	}
	.play:hover {
		color: var(--color-text);
	}
</style>
