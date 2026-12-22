<script lang="ts">
	/**
	 * The Grade page's drill cards to add (tunatale-h0q3.116): each row titled by what its drill asks,
	 * with an example under it. A question drill makes a card per question, so its cards share a heading.
	 */
	import { t } from '#lib/i18n/i18n.svelte.js';
	import { drillOf, taskOf, waits, type DrillSuggestion } from '#lib/grading/newCards.js';
	import type { Snippet } from 'svelte';

	interface Props {
		drills: DrillSuggestion[];
		/** Something of the lesson fits today: only then may the ones that wait fold away. */
		someFit: boolean;
		toggle: Snippet<[DrillSuggestion]>;
	}
	let { drills, someFit, toggle }: Props = $props();

	const CHIPS = 6;
	// It only ever opens: a row never leaves from under a finger.
	let unfolded = $state(false);
	const waiting = $derived(drills.filter(waits).length);
	const folds = $derived(someFit && waiting > 3 && !unfolded);
	const shown = $derived(folds ? drills.filter((s) => !waits(s)) : drills);
	const cardsOf = (s: DrillSuggestion) => drills.filter((o) => drillOf(o) === drillOf(s)).length;
</script>

{#each shown as s, i (s.key)}
	{@const d = s.drill}
	{#if d.kind === 'question_answer' && (i === 0 || drillOf(shown[i - 1]) !== drillOf(s))}
		<h2>{taskOf(s)} <span class="n">{t('sentenceLine.cards', { count: cardsOf(s) })}</span></h2>
	{/if}
	<div class="drill-row" data-row-text={d.answer}>
		<div class="what">
			{#if d.kind === 'question_answer'}
				<span class="lead">{d.cue}</span>
				<span class="eg">→ {d.answer}</span>
				{#if d.english}<span class="en">{d.english}</span>{/if}
			{:else}
				<span class="lead">{taskOf(s)} <span class="n">{t('gradePage.steps', { count: d.of })}</span></span>
				{#if d.kind === 'choice'}
					<span class="choices"
						>{#each d.choices.slice(0, CHIPS) as c, k (k)}<span class="choice">{c}</span
							>{/each}{#if d.choices.length > CHIPS}<span class="n">+{d.choices.length - CHIPS}</span>{/if}</span
					>
					<span class="eg"
						>{#if d.cue}{`${d.cue} `}{/if}{#each d.parts as p, k (k)}{#if p.hidden}<b>{p.text}</b
								>{:else}{p.text}{/if}{/each}</span
					>
				{:else if d.kind === 'substitution'}
					<span class="eg">{d.before} <span class="cue">+ {d.cue}</span></span>
					<span class="eg">→ {d.answer}</span>
				{:else}
					<!-- Its own first pair: `before` is the worked pair, which at step 1 is the drill's last. -->
					<span class="eg">{d.cue}</span>
					<span class="eg">→ {d.answer}</span>
				{/if}
			{/if}
		</div>
		{@render toggle(s)}
	</div>
{/each}
{#if folds}
	<button class="disclose" onclick={() => (unfolded = true)}>{t('gradePage.showWaiting', { count: waiting })}</button>
{/if}

<style>
	h2 {
		font-size: 0.85rem;
		margin: 0.7rem 0 0;
	}
	.drill-row {
		display: grid;
		grid-template-columns: minmax(0, 1fr) auto;
		gap: 0.35rem 0.5rem;
		align-items: center;
		padding: 0.65rem 0;
	}
	.drill-row + .drill-row {
		border-top: 1px solid color-mix(in srgb, var(--color-border) 60%, transparent);
	}
	.what {
		display: flex;
		flex-direction: column;
		gap: 0.1rem;
		min-width: 0;
		overflow-wrap: anywhere;
	}
	.lead {
		font-size: 1rem;
		line-height: 1.35;
	}
	.n {
		font-size: 0.75rem;
		font-weight: 400;
		color: var(--color-muted);
		white-space: nowrap;
	}
	.eg {
		font-size: 0.95rem;
		line-height: 1.35;
		color: var(--color-muted);
	}
	.eg b {
		color: var(--color-text);
		font-weight: 650;
	}
	.en {
		font-size: 0.8rem;
		color: var(--color-muted);
	}
	.choices {
		display: flex;
		flex-wrap: wrap;
		align-items: center;
		gap: 0.3rem;
		margin: 0.2rem 0;
	}
	.choice {
		padding: 0.05rem 0.6rem;
		border-radius: 999px;
		background: var(--color-surface-2);
		border: 1px solid var(--color-border);
		font-size: 0.9rem;
	}
	.disclose {
		font: inherit;
		font-size: 0.85rem;
		font-weight: 600;
		color: var(--color-primary);
		background: none;
		border: 0;
		padding: 0.55rem 0;
		cursor: pointer;
		text-align: left;
	}
</style>
