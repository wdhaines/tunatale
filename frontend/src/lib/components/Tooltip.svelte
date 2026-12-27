<script lang="ts">
	import type { Snippet } from 'svelte';
	import type { GradeRating, WordToken } from '#lib/api.js';
	import { t } from '#lib/i18n/i18n.svelte.js';
	import { untrack } from 'svelte';
	import GradeButtons from './GradeButtons.svelte';
	import { chartHref } from '#lib/verbChartLink.js';

	export interface TooltipActions {
		onCreateInflection?: (word: WordToken, sentence: string) => Promise<void>;
		// The card means something else than the lesson's gloss: make a second
		// card for the gloss's meaning (bd tunatale-ceuc). Offered beside the
		// `cardTranslation` line, which is what says the two disagree.
		onCreateSense?: (word: WordToken, sentence: string) => Promise<void>;
		onSetState?: (id: number, state: string) => Promise<void>;
		onRestoreKnown?: (id: number) => Promise<void>;
		onUntrack?: (id: number) => Promise<void>;
		onUnignore?: (id: number) => Promise<void>;
		onIgnoreLemma?: (lemma: string) => Promise<void>;
		onUnignoreLemma?: (lemma: string) => Promise<void>;
		// Undo cycle for the grade button: when isGradeUndoable(word) is true the
		// word's popover shows "Undo ↩" (calling onUndoGrade) instead of its grade
		// label — the page tracks which item was graded last (single-level, mirrors
		// the backend's one snapshot).
		isGradeUndoable?: (word: WordToken) => boolean;
		onUndoGrade?: (word: WordToken) => Promise<void>;
		// Whether the word's first card is being made, or could not be (tunatale-v7c4.3).
		wordAddStatus?: (word: WordToken) => 'adding' | 'failed' | null;
		// Blur-as-cloze reader (bd tunatale-dvdm.3): grade the word's PRODUCTION
		// direction, through the review queue's own endpoint.
		onProductionGrade?: (word: WordToken, rating: GradeRating) => Promise<void>;
		// The dashed "no card" produce rail (bd tunatale-dvdm.4): ask for this
		// word's production card. A sync mints it and brings the word forward.
		onRequestProduction?: (word: WordToken) => Promise<void>;
	}

	interface Props {
		translation?: string | null;
		// The word's card translates it differently from the lesson's gloss shown
		// above (see wordGloss). Null hides the line.
		cardTranslation?: string | null;
		children: Snippet;
		word?: WordToken;
		sentence?: string;
		actions?: TooltipActions;
		// When true, render the child but never the popover. Lets callers keep a
		// stable DOM structure (no layout shift) while gating the popover on, e.g.,
		// an Alt-held state — see WordSpan's collocation inner words.
		suppressed?: boolean;
		// All grading lives in the popover: the grade button (label + callback) is
		// the ONLY way to advance a word/phrase from the transcript. Callers decide
		// the label ("Start learning" / "Undo ↩") and pass null to hide it.
		gradeLabel?: string | null;
		onGrade?: (() => void) | null;
		// The review queue's four ratings (Again/Hard/Good/Easy), rendered in their
		// own row above `.tt-actions`. A due/read-ahead word grades its own card; a
		// revealed blur-as-cloze word grades PRODUCTION (bd tunatale-dvdm.5). Present
		// replaces the single grade button; the rating row is not part of `.tt-actions`.
		ratings?: { onRate: (rating: GradeRating) => unknown } | null;
		// "Words…" — the touch path into a phrase's individual words (what
		// Alt+hover does on desktop). Only collocation popovers pass this.
		onDrillIn?: (() => void) | null;
		// "Phrase…" — start a phrase at THIS word (bd tunatale-1409). Only the
		// reader's free words pass it (the next word must be able to end the
		// phrase); null hides it.
		onStartPhrase?: (() => void) | null;
		// "Cloze…" — open the line editor under this word's line with the word on
		// (tunatale-h0q3.69). Only the reader passes it, on a line the lesson's
		// sentence lines cover; null hides it. A utility: it hides behind More….
		onCloze?: (() => void) | null;
		// Single-word mastery state shown beside the translation ("not tracked", "known", "ignored").
		// Caller computes the label; null hides the line.
		masteryLabel?: string | null;
		// Two-line "Understand: … / Produce: …" label for twin-rail popover.
		masterySides?: readonly string[] | null;
		// What the last tap on this word is doing ("Adding…") or failed to do; null hides the line.
		status?: { text: string; failed: boolean } | null;
	}

	let {
		translation,
		cardTranslation = null,
		children,
		word,
		sentence,
		actions,
		suppressed = false,
		gradeLabel = null,
		onGrade = null,
		ratings = null,
		onDrillIn = null,
		onStartPhrase = null,
		onCloze = null,
		masteryLabel = null,
		masterySides = null,
		status = null
	}: Props = $props();

	// The grade being saved: its button spins and the four wait, as on the Review
	// card (tunatale-xnv9.12). A slow save used to look like a tap that missed.
	let rating = $state<GradeRating | null>(null);
	async function rate(next: GradeRating) {
		rating = next;
		try {
			await ratings!.onRate(next);
		} finally {
			rating = null;
		}
	}

	let open = $state(false);
	let wrapEl = $state<HTMLElement | null>(null);
	let ttEl = $state<HTMLElement | null>(null);
	// Hover-reveal tracking (F-8). The `@media (hover: hover)` CSS reveals the
	// popover with `open` still false, so the edge-clamp gated on `open` alone
	// never ran for a hovered word near the margin — a popover displayed at
	// full opacity yet centred with no clamp. This mirrors the CSS `:hover`
	// trigger in JS so the clamp runs whenever the popover is DISPLAYED, not
	// only when it is click-opened. Touch devices fire pointerenter too, but
	// there the popover stays `display: none`, so a zero-width rect leaves the
	// clamp at no-op and the flag has no visible effect.
	let hovered = $state(false);
	// The keyboard's reveal, `:focus-within` in the CSS.
	let focused = $state(false);
	// Drawn only while the CSS could show it (tunatale-xnv9.18). A lesson has a few hundred words,
	// and their hidden popovers were half of its elements and most of the time it took to draw.
	const drawn = $derived(open || hovered || focused);

	// A *long-press* opens the popover (so a touch user can reach the per-word
	// actions); a plain *tap* falls through to the word's own grade handler. This
	// avoids the tap-to-grade-also-toggles-the-tooltip conflict: pressing a word
	// grades it, holding it reveals its actions without grading.
	const LONG_PRESS_MS = 450;
	// Cancel only when the pointer travels beyond finger jitter. Cancelling on
	// ANY pointermove made long-press unreachable on real touchscreens — touch
	// pointermove fires for sub-pixel tremor on every hold.
	const MOVE_CANCEL_PX = 10;
	let pressTimer: ReturnType<typeof setTimeout> | null = null;
	let longPressed = false;
	let pressX = 0;
	let pressY = 0;

	function startPress(e: PointerEvent) {
		// Right/middle button never long-presses (keeps desktop right-click
		// reaching the browser context menu — see handleContextMenu).
		if (e.button !== 0) return;
		pressX = e.clientX;
		pressY = e.clientY;
		longPressed = false;
		pressTimer = setTimeout(() => {
			open = true;
			longPressed = true;
			pressTimer = null;
		}, LONG_PRESS_MS);
	}

	function cancelPress() {
		if (pressTimer !== null) {
			clearTimeout(pressTimer);
			pressTimer = null;
		}
	}

	// Hover-reveal enters/exits. pointerleave also clears any pending long-press
	// (the old inline `onpointerleave={cancelPress}` behaviour, folded in here).
	function handlePointerEnter() {
		hovered = true;
	}

	function handlePointerLeave() {
		cancelPress();
		hovered = false;
		// Only collapse the expanded action set on the HOVER path. When the
		// popover is click-opened (`open`), a touch pointer fires pointerleave
		// right after pointerup — before the synthesized click — so resetting
		// here re-rendered the collapsed row and the tap landed on "More…"
		// instead of the button the user actually pressed (bd tunatale-1409:
		// "Phrase…" → More… re-appeared under the finger, the tap missed). The
		// `!open` guard leaves that reset to the close paths (the `!open` effect
		// and handleOutside), which run when the popover actually closes.
		if (!open) moreOpen = false;
	}

	// Tab goes from the word into its popover: the popover must still be there to take the focus.
	function handleFocusOut(e: FocusEvent) {
		focused = wrapEl!.contains(e.relatedTarget as Node | null);
	}

	function handlePressMove(e: PointerEvent) {
		if (pressTimer === null) return;
		if (Math.abs(e.clientX - pressX) + Math.abs(e.clientY - pressY) > MOVE_CANCEL_PX) {
			cancelPress();
		}
	}

	// Android fires contextmenu on long-press; swallow it while a press is
	// pending or just completed so the OS menu never covers the popover. A
	// desktop right-click never starts a press (button !== 0 above), so its
	// context menu is unaffected.
	function handleContextMenu(e: Event) {
		if (pressTimer !== null || longPressed) e.preventDefault();
	}

	// Swallow the click a long-press would otherwise fire (capture phase), so
	// releasing a long-press doesn't immediately toggle the popover back closed.
	function suppressClickAfterLongPress(e: MouseEvent) {
		if (longPressed) {
			e.stopPropagation();
			e.preventDefault();
			longPressed = false;
		}
	}

	// Click/tap toggles the popover — the same affordance on desktop and touch
	// (desktop hover remains a preview). Clicks never grade; grading is the
	// explicit grade button inside the popover. Popover-body clicks don't reach
	// this (the .tt onclick stops propagation).
	function handleWrapClick() {
		open = !open;
	}

	// Tap-outside: close when the pointer goes down outside THIS wrapper.
	// Scoped to wrapEl (not closest('.tt-wrap'), which matched ANY wrapper and
	// left stale popovers open when tapping the next word); pointerdown so it
	// fires immediately on touch instead of waiting for the synthesized click.
	$effect(() => {
		if (!open) {
			moreOpen = false;
			return;
		}
		function handleOutside(e: PointerEvent) {
			if (!wrapEl!.contains(e.target as Node)) {
				open = false;
				moreOpen = false;
			}
		}
		document.addEventListener('pointerdown', handleOutside);
		return () => document.removeEventListener('pointerdown', handleOutside);
	});

	// The width of the AREA THE USER CAN SEE, not the layout viewport. On a
	// coarse pointer (real phones, `@media (pointer: coarse)`), Chromium answers
	// a popover that overflows the glass with shrink-to-fit: it inflates the
	// layout viewport to fit the overflowing content, and `window.innerWidth`
	// reports that INFLATED width (measured 486 on a 412px phone — the 74px
	// overhang, verbatim). A clamp computed against 486 "contains" the popover
	// at 470 while the page still scrolls 74px sideways (F-12). The visual
	// viewport (`window.visualViewport.width`) and `documentElement.clientWidth`
	// both stay at the true 412, so either measures what the user actually sees.
	// jsdom has no layout: `visualViewport` is absent and `clientWidth` is 0,
	// so the chain falls back to `innerWidth` (1024), keeping the unit tests'
	// mocked-rect math identical.
	const viewportWidth = () =>
		window.visualViewport?.width ?? (document.documentElement.clientWidth || window.innerWidth);
	// Keep the popover on-screen: when the centered position would clip at a
	// viewport edge (narrow phone screens), nudge it horizontally. Runs whenever
	// the popover is DISPLAYED — click-opened (`open`) OR hover-revealed
	// (`hovered`) — because the hover-revealed state is shown by CSS with `open`
	// still false, and an un-clamped hovered popover is exactly the F-8 bug.
	const EDGE_MARGIN_PX = 8;
	let shiftX = $state(0);
	// The paint boundary is not always the viewport. An ancestor can clip its
	// contents — Transcript.svelte's `.transcript-wrapper` sets
	// `overflow-x: clip` — so a popover parked 8px from the VIEWPORT edge can
	// still sit outside that ancestor's clip edge and be painted off
	// (tunatale-s8d, measured: popover left 8 vs wrapper content box 37 at a
	// 390px viewport — "nudged as far as it can, still cut off"). Clamp against
	// the nearest horizontally-clipping ancestor when there is one; otherwise
	// fall back to the viewport, which is what jsdom sees (no layout, no
	// clipping ancestors), keeping the unit tests' mocked-rect math identical.
	function clampBounds(): { minLeft: number; maxRight: number } {
		let el = wrapEl?.parentElement ?? null;
		while (el) {
			const ox = getComputedStyle(el).overflowX;
			if (ox !== '' && ox !== 'visible') {
				const r = el.getBoundingClientRect();
				return { minLeft: r.left + EDGE_MARGIN_PX, maxRight: r.right - EDGE_MARGIN_PX };
			}
			el = el.parentElement;
		}
		const vw = viewportWidth();
		return { minLeft: EDGE_MARGIN_PX, maxRight: vw - EDGE_MARGIN_PX };
	}
	// Two things the measurement has to allow for (bd tunatale-nvbm), because
	// this effect runs once per reveal CHANGE, not once per popover:
	//
	// - The popover may not be displayed. At a coarse pointer the hover reveal
	//   is `display: none`, so `hovered` flips with no box to measure; the rect
	//   is all zeros and "clamping" it invents a shift for a popover nobody sees.
	// - The rect already includes the shift this effect applied last time. A
	//   finger held for a long-press keeps `hovered` true while `open` flips, and
	//   a desktop click flips `open` on a popover the hover already clamped.
	//   Clamping the shifted rect as if it were unshifted cancelled the first
	//   shift (touch: popover left at x=0, 37px past the transcript's clip edge)
	//   or dropped it (desktop: a clamped popover sprang back off-screen on click).
	//
	// So clamp from the popover's NATURAL position: the measured rect minus the
	// shift currently applied. `untrack` keeps `shiftX` out of the dependencies;
	// the effect writes it and must not re-run on its own write.
	$effect(() => {
		// Expanding More… resizes the popover, so it re-places (tunatale-dmw4).
		void moreOpen;
		if ((!open && !hovered) || !ttEl) {
			shiftX = 0;
			return;
		}
		const rect = ttEl.getBoundingClientRect();
		if (rect.width === 0 && rect.height === 0) {
			shiftX = 0;
			return;
		}
		const applied = untrack(() => shiftX);
		const naturalLeft = rect.left - applied;
		const naturalRight = rect.right - applied;
		const { minLeft, maxRight } = clampBounds();
		if (naturalLeft < minLeft) {
			shiftX = minLeft - naturalLeft;
		} else if (naturalRight > maxRight) {
			shiftX = maxRight - naturalRight;
		} else {
			shiftX = 0;
		}
	});

	// Vertical flip. `.tt` is `bottom: 100%` — always ABOVE the word — so a word
	// near the top of the visible area pushed its popover off-screen. Measured on
	// the real page: a word at y=8 put a 91px popover at y=-83, i.e. 91% of it
	// invisible.
	//
	// The ceiling is NOT the viewport top. `nav.global-nav` is sticky at z-index
	// 50 while this is 30, so a popover that technically fits on screen can still
	// be painted underneath it. The layout owns that chrome and publishes its
	// height as `--tt-safe-top`; this reads it rather than hunting the DOM for
	// sticky ancestors (the nav is not an ancestor, so a walk like
	// `clampBounds()` cannot find it). An unset variable parses to 0, which is
	// what jsdom sees and what a page with no chrome should get.
	//
	// The condition reads the ANCHOR's top, never the popover's own, so flipping
	// cannot change the input that caused the flip — no oscillation.
	let flipBelow = $state(false);
	function safeTopPx(): number {
		const raw = getComputedStyle(document.documentElement).getPropertyValue('--tt-safe-top');
		return parseFloat(raw) || 0;
	}
	$effect(() => {
		// A taller popover after More… may no longer fit above (tunatale-dmw4).
		void moreOpen;
		if ((!open && !hovered) || !ttEl || !wrapEl) {
			flipBelow = false;
			return;
		}
		const roomAbove = wrapEl.getBoundingClientRect().top - (safeTopPx() + EDGE_MARGIN_PX);
		flipBelow = roomAbove < ttEl.getBoundingClientRect().height;
	});

	const dueLabel = $derived.by(() => {
		// A use no card holds has nothing that could be due (tunatale-iiwm.19).
		if (word == null || word.active_state === 'card_free') return null;
		if (word.is_due) return t('tooltip.due');
		const when = word.due_in_days;
		return when == null
			? t('tooltip.notDue')
			: `${t('tooltip.notDue')} · ${t('grade.dueIn', { count: when })}`;
	});

	const showCreateInflection = $derived(Boolean(word?.inflectable && actions?.onCreateInflection));

	const showCreateSense = $derived(Boolean(cardTranslation && word && actions?.onCreateSense));

	const showRequestProduction = $derived(
		Boolean(word?.production_request === 'offer' && actions?.onRequestProduction)
	);

	const hasSrsItem = $derived(word != null && word.srs_item_id != null);

	const showIgnore = $derived(
		Boolean(
			hasSrsItem &&
				word!.active_state !== 'unknown' &&
				word!.active_state !== 'suspended'
		)
	);

	const showIgnoreCardless = $derived(
		Boolean(word && !hasSrsItem && word.active_state === 'unknown' && actions?.onIgnoreLemma)
	);

	const showUnignore = $derived(
		Boolean(hasSrsItem && word!.active_state === 'suspended')
	);

	const showUnignoreCardless = $derived(
		Boolean(word && !hasSrsItem && word.active_state === 'ignored' && actions?.onUnignoreLemma)
	);

	const showMarkKnown = $derived(
		Boolean(
			hasSrsItem &&
				!word!.known_marked &&
				word!.active_state !== 'unknown' &&
				word!.active_state !== 'known' &&
				word!.active_state !== 'suspended'
		)
	);

	const showUnmarkKnown = $derived(
		Boolean(
			hasSrsItem &&
				word!.known_marked &&
				actions?.onRestoreKnown
		)
	);

	const showResetNew = $derived(
		Boolean(
			hasSrsItem &&
				word!.active_state !== 'unknown' &&
				word!.active_state !== 'new' &&
				word!.active_state !== 'suspended'
		)
	);

	// "More…" disclosure (bd tunatale-8jgb): when a primary action shares the
	// popover with two or more utilities, the utilities hide behind one "More…"
	// button to keep the popover short. Reset to false whenever the popover
	// closes, so reopening never shows the expanded set.
	let moreOpen = $state(false);

	const showGrade = $derived(Boolean(gradeLabel && onGrade) && ratings == null);
	const showDrillIn = $derived(Boolean(onDrillIn));
	const showStartPhrase = $derived(Boolean(onStartPhrase));
	const showCloze = $derived(Boolean(onCloze));

	const utilityCount = $derived(
		[
			showStartPhrase,
			showCloze,
			showCreateInflection,
			showCreateSense,
			showUnignore,
			showUnignoreCardless,
			showIgnore,
			showIgnoreCardless,
			showMarkKnown,
			showUnmarkKnown,
			showResetNew
		].filter(Boolean).length
	);

	const hasPrimary = $derived(showGrade || ratings != null || showDrillIn || showRequestProduction);
	const collapsed = $derived(hasPrimary && utilityCount >= 2 && !moreOpen);

	// Counted, not just OR-ed, because the action row's LAYOUT depends on how many
	// buttons it holds: four or more never fit one line at the coarse-pointer
	// button size (F-17), so they lay out as a two-column grid instead of a
	// wrapping row. Only buttons actually rendered in `.tt-actions` count — the
	// rating row above it is not in the action row, and the "More…" button stands
	// in for the utilities it hides.
	const actionCount = $derived(
		(showGrade ? 1 : 0) +
			(showDrillIn ? 1 : 0) +
			(showRequestProduction ? 1 : 0) +
			(collapsed ? 1 : utilityCount)
	);

	// True when the popover has anything at all to show — including the rating
	// row on its own, which no longer lives inside `.tt-actions`.
	const hasContent = $derived(
		!suppressed &&
			Boolean(
				translation ||
					word?.parts ||
					masteryLabel ||
					masterySides ||
					dueLabel ||
					status ||
					showGrade ||
					ratings != null ||
					showDrillIn ||
					utilityCount > 0 ||
					moreOpen
			)
	);
</script>

<!-- svelte-ignore a11y_no_noninteractive_element_interactions, a11y_click_events_have_key_events, a11y_no_static_element_interactions -->
<span
	class="tt-wrap"
	data-own-long-press
	class:open
	bind:this={wrapEl}
	onpointerdown={startPress}
	onpointerup={cancelPress}
	onpointerenter={handlePointerEnter}
	onpointerleave={handlePointerLeave}
	onpointercancel={cancelPress}
	onfocusin={() => (focused = true)}
	onfocusout={handleFocusOut}
	onpointermove={handlePressMove}
	oncontextmenu={handleContextMenu}
	onclickcapture={suppressClickAfterLongPress}
	onclick={handleWrapClick}
>
	{@render children()}{#if drawn && hasContent}
		<span
			class="tt"
			role="tooltip"
			aria-hidden="false"
			data-reveal-labels
			bind:this={ttEl}
			class:tt-below={flipBelow}
			style:transform={`translateX(calc(-50% + ${shiftX}px))`}
			onclick={(e) => e.stopPropagation()}
		>
			{#if translation}<span class="tt-translation">{translation}</span>{/if}
			{#if masteryLabel}<span class="tt-mastery">{masteryLabel}</span>{/if}
			{#if dueLabel}<span class="tt-state tt-state-{word?.is_due ? 'due' : 'not-due'}">{dueLabel}</span>{/if}
			{#if cardTranslation}<span class="tt-card-translation">{t('tooltip.cardTranslation', { translation: cardTranslation })}</span>{/if}
			{#if word?.parts}<span class="tt-parts">{word.parts}</span>{/if}
			{#if word?.chart}<span class="tt-chart"
					><span class="tt-chart-place">{word.chart.label}</span><a
						class="tt-chart-link"
						href={chartHref(word.chart)}>{t('tooltip.verbChart')}</a
					></span
				>{/if}
			{#if masterySides}<span class="tt-sides">{#each masterySides as line (line)}<span class="tt-side">{line}</span>{/each}</span>{/if}
			{#if word?.production_request === 'asked' && actions?.onRequestProduction}<span class="tt-production-asked">{t('tooltip.productionAsked')}</span>{/if}
			{#if status}<span class="tt-status" class:tt-status-failed={status.failed} role="status">{status.text}</span>{/if}
			{#if ratings}
				<GradeButtons variant="popover" onRate={rate} busy={rating} />
			{/if}
			{#if showGrade || showDrillIn || showRequestProduction || (!collapsed && (showStartPhrase || showCloze || showCreateInflection || showCreateSense || showUnignore || showUnignoreCardless || showIgnore || showIgnoreCardless || showMarkKnown || showUnmarkKnown || showResetNew)) || collapsed}
				<span class="tt-actions" class:tt-actions-grid={actionCount > 3}>
					{#if showGrade}
						<button type="button" class="tt-btn tt-btn-grade" onclick={() => onGrade!()}
							>{gradeLabel}</button
						>
					{/if}
					{#if showDrillIn}
						<button type="button" class="tt-btn" onclick={() => onDrillIn!()}
							>{t('tooltip.words')}</button
						>
					{/if}
					{#if showRequestProduction}
						<!-- Primary, never behind More…: tapping the dashed produce rail is
						     what offers the card (tunatale-dvdm.4). -->
						<button
							type="button"
							class="tt-btn"
							onclick={() => actions!.onRequestProduction!(word!)}
							>{t('tooltip.makeProductionCard')}</button
						>
					{/if}
					{#if collapsed}
						<button
							type="button"
							class="tt-btn tt-btn-more"
							aria-expanded="false"
							onclick={() => {
								moreOpen = true;
							}}>{t('tooltip.more')}</button
						>
					{/if}
					{#if !collapsed}
						{#if showStartPhrase}
							<button
								type="button"
								class="tt-btn"
								onclick={() => {
									onStartPhrase!();
									open = false;
									moreOpen = false;
								}}>{t('tooltip.phrase')}</button
							>
						{/if}
						{#if showCloze}
							<button
								type="button"
								class="tt-btn"
								onclick={() => {
									onCloze!();
									open = false;
									moreOpen = false;
								}}>{t('tooltip.cloze')}</button
							>
						{/if}
						{#if showCreateInflection}
							<button
								type="button"
								class="tt-btn"
								onclick={() => actions!.onCreateInflection!(word!, sentence ?? '')}
								>{t('tooltip.createInflectionCard')}</button
							>
						{/if}
						{#if showCreateSense}
							<button
								type="button"
								class="tt-btn"
								onclick={() => actions!.onCreateSense!(word!, sentence ?? '')}
								>{t('tooltip.differentMeaning')}</button
							>
						{/if}
						{#if showUnignore}
							<button
								type="button"
								class="tt-btn"
								onclick={() => actions!.onUnignore!(word!.srs_item_id!)}
								>{t('tooltip.unignore')}</button
							>
						{/if}
						{#if showUnignoreCardless}
							<button
								type="button"
								class="tt-btn"
								onclick={() => actions!.onUnignoreLemma!(word!.lemma)}
								>{t('tooltip.unignore')}</button
							>
						{/if}
						{#if showIgnore}
							<button
								type="button"
								class="tt-btn"
								onclick={() => actions!.onUntrack!(word!.srs_item_id!)}
								>{t('tooltip.ignore')}</button
							>
						{/if}
						{#if showIgnoreCardless}
							<button
								type="button"
								class="tt-btn"
								onclick={() => actions!.onIgnoreLemma!(word!.lemma)}
								>{t('tooltip.ignore')}</button
							>
						{/if}
						{#if showMarkKnown}
							<button
								type="button"
								class="tt-btn"
								onclick={() => actions!.onSetState!(word!.srs_item_id!, 'known')}
								>{t('tooltip.known')}</button
							>
						{/if}
						{#if showUnmarkKnown}
							<button
								type="button"
								class="tt-btn"
								onclick={() => actions!.onRestoreKnown!(word!.srs_item_id!)}
								>{t('tooltip.unmarkKnown')}</button
							>
						{/if}
						{#if showResetNew}
							<button
								type="button"
								class="tt-btn"
								onclick={() => actions!.onSetState!(word!.srs_item_id!, 'new')}
								>{t('tooltip.reset')}</button
							>
						{/if}
					{/if}
				</span>
			{/if}
		</span>
	{/if}
</span>

<style>
	.tt-status {
		display: block;
		font-weight: 600;
	}
	.tt-status-failed {
		color: #fca5a5;
	}
	.tt-wrap {
		position: relative;
		display: inline;
	}
	.tt {
		position: absolute;
		bottom: 100%;
		left: 50%;
		/* transform is set inline: translateX(-50%) plus the viewport-edge shift */
		background: #111827;
		color: #f9fafb;
		padding: 4px 8px;
		border-radius: 4px;
		font-size: 12px;
		/* Shrink-wrap to one line when short, wrap within the viewport when long
		   (the containing block is the inline word, so max-content is required
		   to avoid wrapping at the word's own width). */
		width: max-content;
		max-width: min(280px, calc(100vw - 16px));
		white-space: normal;
		/* Above the sticky player card (z 20), below the global nav (z 50). F-21:
		   this was 10, so the player occluded a popover opened on any word scrolled
		   under it. A tooltip is a transient overlay the user summoned by pointing at
		   one specific word, and it is worthless if the thing it explains is hidden;
		   the player is persistent chrome and is always reachable. Pinned by
		   tests/tooltip-popover.spec.ts, which asserts elementFromPoint inside the
		   overlap rather than this number — a stacking context on any ancestor would
		   make the number correct and inert. */
		z-index: 30;
		opacity: 0;
		pointer-events: none;
		transition: opacity 0.1s;
		/* `display: none`, not merely `opacity: 0`, and this is load-bearing. A
		   transparent popover is still LAID OUT: up to 280px wide, centred on its
		   word, and the viewport edge-clamp above only runs while one is open. So
		   every closed popover on a word near the right margin overhung the
		   viewport and pinned document.scrollWidth near 495px however narrow the
		   screen was. Chromium on Android answers that overflow with shrink-to-fit
		   — it zooms the page out to fit, the layout viewport becomes ~19% wider
		   than the glass, and in a SPA that scale never resets. One Read view then
		   made every later width (modals included) too wide for the screen.
		   Guarded by tests/transcript-overflow.spec.ts. */
		display: none;
	}
	/* Hover/focus reveal is a fine-pointer affordance only. On touch, a tap
	   synthesizes hover AND focuses the tabindex word, which sticky-opened the
	   popover on every grade-tap; there, long-press (.open) is the only opener. */
	@media (hover: hover) {
		.tt-wrap:hover > .tt,
		.tt-wrap:focus-within > .tt {
			display: block;
			opacity: 1;
			pointer-events: auto;
		}
	}
	.tt-wrap.open > .tt {
		display: block;
		opacity: 1;
		pointer-events: auto;
	}
	/* The invisible hover-bridge (see `.tt.tt-below::before` below for what it
	   is). Fine pointers only: nothing hovers on a touch screen, and there the
	   strip sat over the top of the word row across the popover's whole width,
	   so a tap on the word beside an open popover was delivered to the popover
	   and did nothing. Guarded by tests/real-tap.spec.ts (drill-in, step 4b). */
	@media (hover: hover) {
		.tt::before {
			content: '';
			position: absolute;
			top: 100%;
			left: 0;
			right: 0;
			height: 8px;
		}
	}
	/* Flipped below the word when there is no room above (see `flipBelow`).
	   `::before` is not an arrow — it is the invisible hover-bridge that keeps
	   the popover open while the pointer travels between word and popover — so
	   it has to move to the popover's TOP edge, where the gap now is. */
	.tt.tt-below {
		bottom: auto;
		top: 100%;
	}
	.tt.tt-below::before {
		top: auto;
		bottom: 100%;
	}
	.tt-translation {
		font-weight: 500;
	}
	.tt-state {
		white-space: nowrap;
		margin-left: 6px;
		opacity: 0.75;
		font-size: 11px;
	}
	.tt-mastery {
		margin-left: 6px;
		opacity: 0.8;
		font-size: 11px;
	}
	/* A word glossed by its parts (tunatale-h0q3.26): "mo- will + ádto there · go". */
	.tt-parts {
		display: block;
		margin-top: 2px;
		font-size: 11px;
		opacity: 0.85;
	}
	/* Where the word stands in the verb chart, and the way there (tunatale-h0q3.47). */
	.tt-chart {
		display: flex;
		flex-direction: column;
		align-items: flex-start;
		gap: 6px;
		margin-top: 6px;
		padding-top: 6px;
		border-top: 1px solid rgba(255, 255, 255, 0.2);
		font-size: 12.5px;
	}
	.tt-chart-place {
		font-weight: 600;
	}
	.tt-chart-link {
		font-size: 14px;
		padding: 8px 12px;
		background: #e0a12c;
		color: #111827;
		border-radius: 3px;
		text-decoration: none;
		font-weight: 700;
	}
	.tt-card-translation {
		display: block;
		margin-top: 2px;
		font-size: 11px;
		opacity: 0.8;
	}
	.tt-sides {
		display: block;
		margin-top: 2px;
	}
	.tt-side {
		display: block;
		font-size: 11px;
		opacity: 0.8;
	}
	/* Asked for, not yet minted (tunatale-dvdm.4): a sync makes the card. */
	.tt-production-asked {
		display: block;
		margin-top: 2px;
		font-size: 11px;
		opacity: 0.8;
	}
	.tt-actions {
		display: flex;
		flex-wrap: wrap;
		gap: 4px;
		margin-top: 4px;
	}
	/* F-17. Four actions do not fit one line: measured on a 412px Pixel 7, the
	   `learning`-state set (the grade button / Ignore / Known / Reset) needs 301px against
	   this popover's 280px content box. flex-wrap fills greedily, so it packed
	   three across and orphaned `Reset` alone on a 63px second line — a quarter of
	   the width above it, which is what the phone report was about.

	   A two-column grid lays the same buttons out evenly (2x2) at no extra height.
	   Note this makes the popover NARROWER, not wider: `.tt` is `width: max-content`,
	   and the grid's max-content is two columns rather than four. Widening the cap
	   instead was rejected — it re-enters the shrink-to-fit incident's neighbourhood
	   (see the `display: none` comment above), and it cannot hold anyway, since the
	   row's width follows label text that changes with the word's state. */
	.tt-actions-grid {
		display: grid;
		grid-template-columns: 1fr 1fr;
	}
	/* An odd last button spans both columns rather than sitting in a half-width
	   cell with a hole beside it — the 5-action case (an inflectable word adds
	   "Inflect") would otherwise reproduce F-17 one row lower. */
	.tt-actions-grid > :last-child:nth-child(odd) {
		grid-column: 1 / -1;
	}
	/* Cells are equal fractions, so a label wider than half the popover (the
	   inflect button's old "Create inflection card") has to wrap inside its cell
	   instead of overflowing it. */
	.tt-actions-grid > .tt-btn {
		white-space: normal;
	}
	.tt-btn {
		font-size: 11px;
		padding: 2px 6px;
		background: rgba(255, 255, 255, 0.15);
		color: #f9fafb;
		border: 1px solid rgba(255, 255, 255, 0.3);
		border-radius: 3px;
		cursor: pointer;
		white-space: nowrap;
	}
	.tt-btn:hover {
		background: rgba(255, 255, 255, 0.25);
	}
	/* The grade button is the primary action — give it the accent so it reads
	   as "this is what advances the word," distinct from the utility actions. */
	.tt-btn-grade {
		background: var(--color-primary, #2563eb);
		border-color: var(--color-primary, #2563eb);
	}
	.tt-btn-grade:hover {
		background: var(--color-primary-hover, #1d4ed8);
	}
	/* More button for utility actions */
	.tt-btn-more {
		background: rgba(255, 255, 255, 0.15);
		border-color: rgba(255, 255, 255, 0.3);
	}
	@media (pointer: coarse) {
		/* Long-press must win over the OS gestures it collides with: iOS text
		   selection + callout, magnifier. Scoped to coarse pointers so desktop
		   drag-to-select-and-copy on words keeps working. */
		.tt-wrap {
			-webkit-touch-callout: none;
			-webkit-user-select: none;
			user-select: none;
		}
		/* Finger-sized targets — 11px/2px buttons are untappable. */
		.tt {
			font-size: 14px;
			padding: 8px 10px;
		}
		.tt-btn {
			font-size: 14px;
			padding: 8px 12px;
		}
		.tt-actions {
			gap: 8px;
			margin-top: 8px;
		}
	}
</style>
