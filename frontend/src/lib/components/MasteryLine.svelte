<script lang="ts">
	import type { TranscriptData } from '#lib/api.js';
	import { lessonMastery } from '#lib/mastery.js';
	import type { MasteryResult, SideResult } from '#lib/mastery.js';
	import LoadError from './LoadError.svelte';
	import Skeleton from './Skeleton.svelte';
	import Tooltip from './Tooltip.svelte';
	import { t } from '#lib/i18n/i18n.svelte.js';

	/**
	 * How much of this content is known, from the transcript alone.
	 *
	 * ⚠️ NOTHING HERE IS CURRICULUM- OR DAY-SCOPED, and it never was. It is pure
	 * client-side arithmetic over the transcript — no API call, no lesson id. It
	 * lived inline on the lesson page and was wrongly described (by me) as
	 * day-scoped when the review-session reader was being built; extracting it
	 * makes the truth structural.
	 */
	/**
	 * *extra* appends one more segment to the same line — same separator, same
	 * type. It exists so a caller with its own one-number observation does not
	 * need a SECOND line for it: on a phone a standalone stat line costs ~17px,
	 * and stacked stat lines are the easiest vertical space in the card to give
	 * back. `tooltip` carries the full phrasing, because the terse form has to be
	 * short enough to keep the line from wrapping — a merge that wraps saves
	 * nothing.
	 */
	let {
		transcript,
		loading = false,
		onretry = null,
		extra = null
	}: {
		transcript: TranscriptData | null;
		/** With no transcript the line is held by a placeholder of the same
		 *  markup, so neither its arrival nor a failure moves the player below it
		 *  ~45px mid-tap (tunatale-9k7j: a tap aimed at Repeat landed on Play).
		 *  It shimmers while loading (tunatale-xnv9.12). */
		loading?: boolean;
		/** Set where nothing else on screen says the transcript failed (Listen,
		 *  the Outline tab): the line says it, with this retry. Else it is blank. */
		onretry?: (() => unknown) | null;
		/** `tooltip` is REQUIRED: the on-line text has to be terse enough not to
		 *  wrap, so the full phrasing has nowhere else to live. An optional one
		 *  produced a branch nothing ever took. */
		extra?: { text: string; tooltip: string } | null;
	} = $props();

	const mastery = $derived(transcript ? lessonMastery(transcript) : null);

	// Both lists are built only inside the `{:else if mastery ...}` guard below,
	// so they take a non-null result. As `$derived(mastery ? [...] : [])` their
	// null arms were unreachable — dead branches the coverage gate can see.
	function sideRowsOf(m: MasteryResult): Array<readonly [string, SideResult]> {
		return [
			[t('masteryLine.understand'), m.sides.understand],
			[t('masteryLine.produce'), m.sides.produce]
		];
	}

	// The placeholder renders the same two labels without a transcript.
	function placeholderSides(): string[] {
		return [t('masteryLine.understand'), t('masteryLine.produce')];
	}

	const BAND_ORDER = ['solid', 'months', 'weeks', 'days', 'learning', 'suspended', 'new', 'none'] as const;
	function total(bands: Record<string, number>): number {
		return Object.values(bands).reduce((a, b) => a + b, 0);
	}
	function pctText(p: number | null): string {
		return p == null ? '—' : `${Math.round(p * 100)}%`;
	}

	function segmentsOf(m: MasteryResult) {
		const message = {
			new: 'masteryLine.segment.new',
			learning: 'masteryLine.segment.learning',
			due: 'masteryLine.segment.due',
			review: 'masteryLine.segment.review',
			known: 'masteryLine.segment.known'
		} as const;
		return (
			[
				{ key: 'new', count: m.counts.new, lemmas: m.lemmas.new },
				{ key: 'learning', count: m.counts.learning, lemmas: m.lemmas.learning },
				{ key: 'due', count: m.counts.due, lemmas: m.lemmas.due },
				{ key: 'review', count: m.counts.review, lemmas: m.lemmas.review },
				{ key: 'known', count: m.counts.known, lemmas: m.lemmas.known }
			] as const
		)
			.filter((s) => s.count > 0 || s.key === 'known')
			.map((s) => ({ ...s, text: t(message[s.key], { count: s.count }) }));
	}

	const LEMMA_TOOLTIP_MAX = 15;
	function formatLemmaTooltip(lemmas: string[]): string {
		if (lemmas.length <= LEMMA_TOOLTIP_MAX) return lemmas.join(', ');
		return lemmas.slice(0, LEMMA_TOOLTIP_MAX).join(', ') + ` … +${lemmas.length - LEMMA_TOOLTIP_MAX} more`;
	}
</script>

{#if !transcript}
	{#if !loading && onretry}
		<div class="mastery-line failed"><LoadError message={t('lessonReader.transcriptFailed')} {onretry} /></div>
	{/if}
	<div class="mastery-placeholder" class:blank={!loading} aria-hidden="true">
		{#if loading || !onretry}
			<p class="mastery-line"><Skeleton width="12rem" /></p>
		{/if}
		<div class="mastery-sides">
			{#each placeholderSides() as label (label)}
				<span class="side-label">{label}</span>
				<span class="side-bar"></span>
				<span class="side-pct">—</span>
			{/each}
		</div>
	</div>
{:else if mastery && mastery.pct !== null}
	<p class="mastery-line">
		{#each segmentsOf(mastery) as seg, i (seg.key)}{#if i > 0}<span class="mastery-sep">·</span>{/if}{#if seg.lemmas.length > 0}<Tooltip translation={formatLemmaTooltip(seg.lemmas)}><span class="mastery-segment" role="button" tabindex="0" onkeydown={(e: KeyboardEvent) => { if (e.key === 'Enter') (e.currentTarget as HTMLElement).click(); }}>{seg.text}</span></Tooltip>{:else}<span class="mastery-segment">{seg.text}</span>{/if}{/each}{#if extra}<span class="mastery-sep">·</span><Tooltip translation={extra.tooltip}><span class="mastery-segment mastery-extra" role="button" tabindex="0" onkeydown={(e: KeyboardEvent) => { if (e.key === 'Enter') (e.currentTarget as HTMLElement).click(); }}>{extra.text}</span></Tooltip>{/if}
	</p>
	<div class="mastery-sides">
		{#each sideRowsOf(mastery) as [label, side] (label)}
			<span class="side-label">{label}</span>
			<span class="side-bar" role="img" aria-label="{label}: {pctText(side.pct)}">
				{#each BAND_ORDER as band (band)}{#if (side.bands[band] ?? 0) > 0}<i class="seg seg-{band}" style:width="{(100 * side.bands[band]) / total(side.bands)}%"></i>{/if}{/each}
			</span>
			<span class="side-pct">{pctText(side.pct)}</span>
		{/each}
	</div>
{/if}

<style>
	/* display: contents keeps the p and the grid as the PARENT's direct
	   children, exactly as the real line has them, so a flex/grid gap between
	   them is the same too. visibility (not display:none) is what keeps the
	   space; it also keeps the placeholder out of the accessibility tree. */
	.mastery-placeholder {
		display: contents;
	}
	.mastery-placeholder.blank {
		visibility: hidden;
	}
	.mastery-line {
		color: var(--color-muted);
		font-size: 0.82rem;
		margin: 0;
	}
	/* One line tall whatever is in it: the retry's tap area overhangs. */
	.mastery-line.failed {
		display: flex;
		align-items: center;
		height: 1lh;
	}
	.mastery-segment {
		cursor: default;
	}
	.mastery-sep {
		margin: 0 0.3em;
	}
	.mastery-sides {
		display: grid;
		grid-template-columns: auto minmax(0, 1fr) auto;
		gap: 3px 8px;
		align-items: center;
		margin-top: 4px;
		font-size: 0.72rem;
		color: var(--color-muted);
		font-variant-numeric: tabular-nums;
	}
	.side-bar {
		display: flex;
		height: 5px;
		background: var(--band-track);
		overflow: hidden;
	}
	.seg { display: block; height: 100%; }
	.seg-solid { background: var(--band-solid); }
	.seg-months { background: var(--band-months); }
	.seg-weeks { background: var(--band-weeks); }
	.seg-days { background: var(--band-days); }
	.seg-learning { background: var(--band-learning); }
	.seg-new, .seg-suspended { background: transparent; }
	.seg-none { background: repeating-linear-gradient(90deg, var(--color-muted) 0 3px, transparent 3px 6px); }
	.side-pct { text-align: right; min-width: 2.6em; }
	/* On a phone this line is the width budget for every segment on it, and the
	   separators alone were ~39px of it — five gaps at 0.6em. Tightening them,
	   plus a slightly smaller face, buys back enough room for the trailing
	   segment to carry a WORD instead of a bare number. Desktop keeps the roomier
	   spacing.

	   It was measured at 323px of 327 available on a 390px screen (~4px of
	   slack) while the line still led with the blended percent. That percent
	   moved to the Understand / Produce row below (bd tunatale-yh47.7), so the
	   line has more room now — but a wider figure (a four-digit review count, a
	   longer locale) still WRAPS it, costing ~15px. Re-measure with the
	   whitespace:nowrap clone probe before adding anything to this line. */
	@media (max-width: 430px) {
		.mastery-line {
			font-size: 0.78rem;
		}
		.mastery-sep {
			margin: 0 0.12em;
		}
	}
</style>
