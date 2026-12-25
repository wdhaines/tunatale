<script lang="ts">
	import type { GradeRating, WordToken } from './api';
	import Tooltip from '#lib/components/Tooltip.svelte';
	import type { TooltipActions } from '#lib/components/Tooltip.svelte';
	import { railPropsFor, isProduceOnly, isUnstarted, masterySides as masterySidesFn } from '#lib/masteryBands.js';
	import { t } from '#lib/i18n/i18n.svelte.js';
	import { wordGloss } from '#lib/wordGloss.js';

	interface Props {
		word: WordToken;
		onWordClick?: (word: WordToken, lineIndex: number, rating?: GradeRating) => void;
		requireModifier?: boolean;
		altHover?: boolean;
		lineIndex?: number;
		wordIndex?: number;
		selected?: boolean;
		sentence?: string;
		tooltipActions?: TooltipActions;
		showGloss?: boolean;
		hideRails?: boolean;
		// "Practise production" is on (bd tunatale-dvdm.3). Off by default, and
		// with it off nothing below changes a byte of the render.
		blurProduction?: boolean;
		// "Phrase…" — start a phrase at this word (bd tunatale-1409). Passed
		// straight through to Tooltip; null hides the utility.
		onStartPhrase?: (() => void) | null;
		// "Cloze…" — open the line editor with this word on (tunatale-h0q3.69). Passed through.
		onCloze?: (() => void) | null;
	}

	let {
		word,
		onWordClick,
		requireModifier = false,
		altHover = false,
		lineIndex,
		wordIndex,
		selected = false,
		sentence,
		tooltipActions,
		showGloss = false,
		hideRails = false,
		blurProduction = false,
		onStartPhrase = null,
		onCloze = null
	}: Props = $props();

	// Blur-as-cloze (bd tunatale-dvdm.3). A word whose PRODUCTION direction is a
	// due review is blurred instead of bolded: recall it from the sentence and
	// the gloss, then tap to check. The reveal is local and grades nothing; only
	// the four ratings in the popover write, and they grade PRODUCTION through
	// the review queue's own endpoint. A blur never touched grades nothing.
	// `productionCloze` stays true after the reveal, until the refetch that
	// follows a grade clears `production_due` — so a revealed word neither
	// bolds nor offers the recognition grade in the meantime.
	let revealed = $state(false);
	const productionCloze = $derived(
		blurProduction && Boolean(word.production_due) && word.srs_item_id != null
	);
	const blurred = $derived(productionCloze && !revealed);

	function reveal() {
		if (blurred) revealed = true;
	}

	function fire() {
		onWordClick?.(word, lineIndex ?? 0);
	}

	// Clicking/tapping a word never grades — it toggles the popover (Tooltip
	// handles that). Grading is the popover's grade button below, the same
	// deliberate two-step on desktop and mobile. Keyboard Enter/Space still
	// grades directly: focusing the word already shows the popover, and a key
	// press can't happen by accident the way a touch tap can.
	function handleKeydown(e: KeyboardEvent) {
		if (e.key !== 'Enter' && e.key !== ' ') return;
		if (blurred) {
			e.preventDefault();
			reveal();
			return;
		}
		if (requireModifier && !(e.altKey || e.shiftKey)) return;
		e.preventDefault();
		if (requireModifier) e.stopPropagation();
		fire();
	}

	// Twin rails (bd tunatale-yh47, density): a word's rails are painted as
	// background-image layers in the word's own padding-bottom — no child
	// elements, so an inline word's padding cannot change the line box and a
	// wrapped row stays exactly one line-height tall. `paintsRails` gates the
	// paint, `railProps` carries the per-word colour/width/track custom props.
	//
	// An untracked word paints through this SAME path: `railPropsFor` reads an
	// absent band as "no card" and hands back two dashed tracks, which is what
	// the old `.paint-untracked` rule drew by hand. An ignored word is the one
	// that paints nothing — it is already struck through in grey, and rails
	// under it would describe a card the user has said they do not want.
	// A use no card holds (Cebuano ka in "at ___'s place") has nothing to rate, start or draw a rail for.
	const cardFree = $derived(word.active_state === 'card_free');
	const paintsRails = $derived(!hideRails && word.active_state !== 'ignored' && !cardFree);
	// One to three letters are narrower than a rail anyone can read (tunatale-yh47.4).
	const shortWord = $derived([...word.surface].length <= 3);
	const railProps = $derived.by(
		() => (paintsRails ? railPropsFor(word) : null),
	);

	// Blue means "you have not started this word", NOT "there is no card row".
	// A card that exists but has never been studied is the same state to the
	// learner, so it reads the same blue; the rails carry the difference. Read
	// from BOTH sides, because a production-only cloze has no recognition card
	// (understand_band "none") and must not read blue once it is learned.
	const unstarted = $derived(
		isUnstarted(word.understand_band) && isUnstarted(word.produce_band)
	);

	const colorClass = $derived(
		word.active_state === 'suspended' || word.active_state === 'ignored'
			? 'word-ignored'
			: unstarted && !cardFree
				? 'word-unstarted'
				: ''
	);

	// Overdue extends the due bold (bd tunatale-yh47.3, the user's rule): past due
	// by at least the memory's own stability reads heavier, by 3x heaviest.
	// Relative to stability because a 2-day memory a week overdue is lost while a
	// 6-month one is fine; the backend supplies the ratio (`_DueClock.overdue_ratio`).
	const overdueRatio = $derived(word.overdue_ratio ?? 0);

	// Show the popover when: not inside a collocation, OR alt-hover mode is active.
	// The Tooltip wrapper is ALWAYS rendered (suppressed otherwise) so the DOM
	// structure stays stable — toggling Alt over a collocation must not reflow the
	// line (the prior if/else swap caused a visible spacing jump).
	const showTooltip = $derived(!requireModifier || altHover);

	// Per-word mastery label for the tooltip popover. An untracked word used to
	// get "not tracked" here and NO twin-rail sides — a single line naming no
	// direction, beside two dashed rails that do name directions. It now falls
	// through to `masterySides` like every other word.
	const masteryLabel = $derived.by((): string | null => {
		if (word.active_state === 'known') return 'known';
		if (word.active_state === 'ignored') return 'ignored';
		return null;
	});

	// Twin-rail "Understand: … / Produce: …" label for tracked words.
	const masterySides = $derived(masteryLabel != null || cardFree ? null : masterySidesFn(word));

	// Undo cycle: when the page says THIS word holds the last (still-local)
	// grade, the grade button flips to "Undo ↩" — even though the word is no
	// longer due post-grade. Single-level, mirrors the backend snapshot.
	const undoable = $derived(Boolean(tooltipActions?.isGradeUndoable?.(word)));

	// The tap that starts a word answers in its own time; the word says so
	// meanwhile, and says when it failed (tunatale-v7c4.3). No buttons while it
	// waits: the second half of a double tap would land on whichever took the
	// place of "Start learning".
	const addStatus = $derived(tooltipActions?.wordAddStatus?.(word) ?? null);

	// The normal due-grade path: the active direction is due and tracked.
	const gotItApplies = $derived(
		word.is_due && word.active_direction != null && word.srs_item_id != null
	);

	// Read-ahead: a not-due word whose RECOGNITION direction is on the review ramp.
	// Reading it in the interface is a valid recognition review even though the SRS
	// wouldn't have surfaced it yet. Suppressed when the due path already applies
	// (the active direction — recognition OR production — is graded there instead;
	// reconciling a due-production graduated word is deferred).
	const readAheadApplies = $derived(
		!gotItApplies && Boolean(word.recognition_reviewable) && word.srs_item_id != null
	);

	// A card that exists but was never started (e.g. a sync-minted cloze) is not
	// due, so without this it gets no button and cannot be started from here.
	// Mirrors the branch in readingActions.onWordClick.
	const startsCardedWord = $derived(
		word.active_state === 'new' && word.active_direction != null && word.srs_item_id != null
	);

	// Grade-button label
	const ratable = $derived(gotItApplies || readAheadApplies);
	const gradeLabel = $derived(
		addStatus === 'adding' || (productionCloze && !undoable)
			? null
			: undoable
			? t('wordSpan.undo')
			: onWordClick == null
				? null
				: word.active_state === 'unknown'
					? t('wordSpan.startLearning')
					: startsCardedWord && !ratable
						? t('wordSpan.startLearning')
						: null
	);

	// The four ratings for a REVEALED production cloze; nothing while it is
	// still blurred (the reveal comes first).
	const ratings = $derived(
		productionCloze
			? revealed && tooltipActions?.onProductionGrade
				? {
						onRate: (rating: GradeRating) =>
							tooltipActions.onProductionGrade!(word, rating)
					}
				: null
			: !undoable && onWordClick && ratable
				? { onRate: (rating: GradeRating) => onWordClick(word, lineIndex ?? 0, rating) }
				: null
	);

	const gloss = $derived(wordGloss(word));

	const onGrade = $derived(
		undoable
			? () => void tooltipActions!.onUndoGrade!(word)
			: onWordClick
				? fire
				: null
	);
</script>

<Tooltip
	translation={gloss.shown}
	cardTranslation={gloss.card}
	{word}
	{sentence}
	actions={addStatus === 'adding' ? undefined : tooltipActions}
	status={addStatus && {
		text: t(addStatus === 'adding' ? 'wordSpan.adding' : 'wordSpan.addFailed'),
		failed: addStatus === 'failed'
	}}
	suppressed={!showTooltip}
	{gradeLabel}
	{onGrade}
	{ratings}
	{masteryLabel}
	{masterySides}
	onStartPhrase={addStatus === 'adding' ? null : onStartPhrase}
	onCloze={addStatus === 'adding' ? null : onCloze}
>
	<span
		class="word-wrapper"
		class:word-wrapper-gloss={showGloss && gloss.shown}
	>
		<span
			class="word {colorClass}"
			class:paint-rails={paintsRails}
			class:produce-only={isProduceOnly(word)}
			class:short-word={shortWord}
			class:word-selected={selected}
			class:word-due={word.is_due && !productionCloze}
			class:word-overdue={!productionCloze && overdueRatio >= 1 && overdueRatio < 3}
			class:word-overdue-far={!productionCloze && overdueRatio >= 3}
			class:word-blurred={blurred}
			class:word-adding={addStatus === 'adding'}
			class:word-add-failed={addStatus === 'failed'}
			style={railProps ?? undefined}
			role="button"
			tabindex="0"
			data-line-index={lineIndex}
			data-word-index={wordIndex}
			aria-busy={addStatus === 'adding' ? 'true' : undefined}
			aria-label={blurred ? t('wordSpan.hiddenWord') : undefined}
			onclick={blurred ? reveal : undefined}
			onkeydown={handleKeydown}
		><span class="punct">{word.prefix_punct ?? ''}</span>{word.surface}<span class="punct">{word.suffix_punct ?? ''}</span></span>
		{#if showGloss && gloss.shown}
			<span class="word-gloss">{gloss.shown}</span>
		{/if}
	</span>
</Tooltip>

<style>
	.word {
		cursor: pointer;
		border-radius: 2px;
		/* The 1px side padding widens the hover/tap highlight box, but it also
		   pushed adjacent glyphs ~1.5 space-widths apart (measured 6px vs a
		   4px font space, 2026-07-18 report). The negative margin refunds the
		   padding in layout: highlight keeps its box, text keeps true
		   one-space rhythm. */
		padding: 0 1px;
		margin: 0 -1px;
		transition: background-color 0.1s;
		/* Column flex: `align-self: flex-start` keeps the word at its own
		   content width rather than stretching to the wrapper; the rails below
		   stretch instead. Without it the word's box would be the wrapper
		   width and its content crushed between the 1px paddings. */
		align-self: flex-start;
	}
	.word:hover {
		opacity: 0.8;
	}
	.word-unstarted {
		color: var(--word-untracked, #1e5e86);
	}
	.word-ignored {
		color: #9ca3af;
		text-decoration: line-through;
	}
	.word-due {
		font-weight: bold;
	}
	.word-overdue {
		font-weight: 800;
	}
	.word-overdue-far {
		font-weight: 900;
	}
	.word-blurred {
		/* Enough to hide the letters, not the word's length: the gap in the
		   sentence is part of the cue. user-select keeps a long-press from
		   copying out the answer. */
		filter: blur(5px);
		user-select: none;
	}
	.word-adding {
		background-color: rgba(99, 102, 241, 0.28);
		animation: word-adding 1s ease-in-out infinite alternate;
	}
	@keyframes word-adding {
		to {
			background-color: rgba(99, 102, 241, 0.08);
		}
	}
	@media (prefers-reduced-motion: reduce) {
		.word-adding {
			animation: none;
		}
	}
	.word-add-failed {
		outline: 2px solid var(--color-danger, #dc2626);
		outline-offset: 1px;
	}
	.word-selected {
		background-color: rgba(99, 102, 241, 0.2);
	}
	.word-wrapper {
		/* Inline, not the inline-flex of the element-rails era (bd tunatale-yh47
		   density): the rails are background layers painted in the word's own
		   padding-bottom, so nothing outside the word needs a slot, and a
		   wrapped row is exactly one line-height tall. */
		display: inline;
	}
	.word-gloss {
		align-self: center;
		font-size: 0.7rem;
		color: var(--color-muted, #6b7280);
		line-height: 1.1;
		white-space: nowrap;
	}
	.word-wrapper-gloss {
		/* Gloss mode keeps its column stack (word over gloss) — only the
		   non-gloss wrapper went inline. */
		display: inline-flex;
		flex-direction: column;
		align-items: stretch;
		vertical-align: top;
		margin-bottom: 1.1rem;
	}
	.punct {
		/* Neutral foreground so punctuation stays uncolored — even when the
		   word would have carried a mastery-ramp color — and legible in dark
		   mode (was #000). */
		color: var(--color-text);
		font-weight: normal;
	}
	/* Twin rails (bd tunatale-yh47, density) — painted, not laid out. A tracked
	   word paints 3px rails in the bottom 7px of its own padding: understand on
	   top (layers at bottom 4px), produce below (bottom 0), each a 3px fill over
	   a 3px track. Inline padding never changes the line box, so the rows stay
	   exactly one `line-height` apart and the rails cannot push the next row.
	   The four layer rules live here; the per-word colour/width/track arrive as
	   `--rail-*` custom properties set inline by the component. `background-
	   color` (the selected tint) sits UNDER these image layers untouched. */
	.word.paint-rails {
		padding-bottom: 7px;
		background-repeat: no-repeat;
		background-image:
			linear-gradient(var(--rail-u-fill, transparent), var(--rail-u-fill, transparent)),
			var(--rail-u-track, var(--band-track, #e4e9e6)),
			linear-gradient(var(--rail-p-fill, transparent), var(--rail-p-fill, transparent)),
			var(--rail-p-track, var(--band-track, #e4e9e6));
		background-size:
			var(--rail-u-pct, 0%) 3px,
			100% 3px,
			var(--rail-p-pct, 0%) 3px,
			100% 3px;
		background-position:
			left bottom 4px,
			left bottom 4px,
			left bottom 0,
			left bottom 0;
	}
	/* A short word's rails are at least 24px long, or their fill cannot be read
	   (tunatale-yh47.4). Only a block takes a minimum width. `line-height: normal`
	   makes it as tall as the inline box it replaces, so the rails stay level with
	   the neighbours', and the margin takes the 7px of rails back out of the row. */
	.word.paint-rails.short-word {
		display: inline-block;
		box-sizing: border-box;
		min-width: 24px;
		text-align: center;
		line-height: normal;
	}
	.word-wrapper:not(.word-wrapper-gloss) > .word.paint-rails.short-word {
		margin-bottom: -7px;
	}
	/* A produce-only card (tunatale-v7c4.1): one bar in the place of both rails, so
	   it reads as whole and the line does not move. */
	.word.paint-rails.produce-only {
		background-image:
			linear-gradient(var(--rail-p-fill, transparent), var(--rail-p-fill, transparent)),
			var(--rail-p-track, var(--band-track, #e4e9e6));
		background-size:
			var(--rail-p-pct, 0%) 7px,
			100% 7px;
		background-position: left bottom 0;
	}
</style>
