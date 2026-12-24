<script lang="ts">
	import { untrack, type Snippet } from 'svelte';
	import type { LessonAudio, ReadableLesson, TranscriptData } from '#lib/api.js';
	import type { PlaybackController } from '#lib/playback/playbackController.svelte.js';
	import type { createReadingActions } from '#lib/reading/readingActions.svelte.js';
	import { isDrillOnly, isRoleOnly } from '#lib/lessonKind.js';
	import {
		lessonDrills,
		readTabs,
		seekForTab,
		tabForTrack,
		tabOrOutline,
		trackMode,
		type ReadTab
	} from '#lib/reading/readTabs.js';
	import { handsFreePref } from '#lib/stores/handsFreePref.svelte.js';
	import { lessonModePref, type LessonMode } from '#lib/stores/lessonModePref.svelte.js';
	import { lessonSidePref } from '#lib/stores/lessonSidePref.svelte.js';
	import { playerCollapsedPref } from '#lib/stores/playerCollapsedPref.svelte.js';
	import { t } from '#lib/i18n/i18n.svelte.js';
	import DrillForms from './DrillForms.svelte';
	import LessonPlayer from './LessonPlayer.svelte';
	import ReadDrillSteps from './ReadDrillSteps.svelte';
	import ReadOutline from './ReadOutline.svelte';
	import ReadListenToggle from './ReadListenToggle.svelte';
	import ReaderChips from './ReaderChips.svelte';
	import Transcript from './Transcript.svelte';
	import TranscriptPlaceholder from './TranscriptPlaceholder.svelte';

	/**
	 * The reading surface: sticky player card, Read/Listen toggle, player, and
	 * the transcript below it. Shared by the lesson page and the review-session
	 * reader (bd tunatale-9p9d).
	 *
	 * ⚠️ IT EXISTS TO MAKE DIVERGENCE IMPOSSIBLE, not merely unlikely. The two
	 * surfaces had already drifted twice — a hand-rolled transcript, then a
	 * missing Read/Listen toggle — each time because the shell was written out
	 * per page and nothing forced them to agree. Now the shell is one component;
	 * a change to the sticky card, the mode gate or the transcript block reaches
	 * both by construction.
	 *
	 * What legitimately differs goes in through SNIPPETS, and the list is short
	 * and principled: a lesson has a curriculum breadcrumb, a day pager, a
	 * mastery line, a render button and listen actions; a session has none of
	 * those because it has no curriculum and no day. Anything that is NOT about
	 * that distinction belongs in here, not in a snippet.
	 */
	interface Props {
		title: string;
		/** The lesson or session being read — only what the reading UI needs. */
		content: ReadableLesson;
		audio: LessonAudio | null;
		transcript: TranscriptData | null;
		transcriptLoading: boolean;
		/** Asks for the transcript again. With none and nothing loading, it failed. */
		onRetryTranscript: () => unknown;
		reading: ReturnType<typeof createReadingActions>;
		/** Sticky offset, so the card sits directly below the global nav. */
		navHeight?: number;
		controller?: PlaybackController | null;
		/**
		 * Forwarded to the player: called when a hands-free run finishes its last
		 * pass. What comes next differs per surface — the next day for a lesson,
		 * the next session for a review — so the shell carries it without
		 * deciding it.
		 */
		onSequenceEnd?: () => void;
		onHandOffOff?: () => void;
		/** Full-width band ABOVE the title row: breadcrumb, day pager. */
		headerAbove?: Snippet;
		/** Column one of the title row; the toggle takes column two. */
		header: Snippet;
		/** Full-width band BELOW the title row: mastery, coverage, status. */
		headerBelow?: Snippet<[{ saysFailure: boolean }]>;
		/** This lesson is playing in a dialogues-only run (tunatale-h0q3.120). */
		inDialogueRun?: boolean;
		/** Listen's line above the player, saying so. */
		runLine?: Snippet;
		/** Shown in place of the player when there is no audio yet. */
		noAudio?: Snippet;
		/** The action row at the foot of the sticky card. */
		actions?: Snippet<[{ recallInline: boolean }]>;
		/**
		 * A lesson's id, which turns on the Read tab bar and the lesson's own
		 * remembered side (tunatale-cs3p slice 3). The review-session reader
		 * passes none: it keeps the global Read/Listen preference and one text.
		 */
		sideKey?: string | null;
	}

	let {
		title,
		content,
		audio,
		transcript,
		transcriptLoading,
		onRetryTranscript,
		reading,
		navHeight = 0,
		controller = $bindable(null),
		onSequenceEnd,
		onHandOffOff,
		headerAbove,
		header,
		headerBelow,
		inDialogueRun = false,
		runLine,
		noAudio,
		actions,
		sideKey = null
	}: Props = $props();

	// A word action that finishes now re-reads THIS page, whichever page it was
	// tapped on (tunatale-v7c4.3).
	$effect(() => reading.attach());

	// A lesson that is only an affix drill (a grammar lesson) has nothing to
	// read: no story, so no transcript. It is always in Listen, the Read/Listen
	// toggle is not offered, and the table of what it drills stands where the
	// transcript would. The stored mode is left alone for the next lesson.
	const drillOnly = $derived(isDrillOnly(content));
	// A Take a Role lesson (tunatale-h0q3.110) is Listen only: Read never plays a
	// take-a-role track (review R4 of PR #520), and its lines are the dialogue
	// lesson's, so there is nothing of its own to read. No switch, and the stored
	// side is left alone.
	const roleOnly = $derived(isRoleOnly(content));

	// --- A lesson's own side and Read tab (tunatale-cs3p slice 3) ---
	// The first open of a lesson is Read on the Outline tab; afterwards the side
	// and tab last used on it (R1). A hands-free hand-off always lands on
	// Listen: Read suspends hands-free, so an Outline there would end a drive.
	// So an arrival with the baton armed makes Listen that lesson's side, before
	// the player consumes the baton. Once per ARRIVAL: this component outlives
	// the pager, and a lesson it has already shown can be handed to later. Stored,
	// so a restart mid-drive reopens on Listen and keeps its place (tunatale-dstl).
	$effect.pre(() => {
		const key = sideKey;
		if (!key || !handsFreePref.handoffArmed()) return;
		untrack(() => lessonSidePref.set(key, { ...lessonSidePref.get(key), mode: 'listen' }));
	});
	const side = $derived(sideKey ? lessonSidePref.get(sideKey) : null);
	const lessonMode = $derived<LessonMode | null>(side ? side.mode : null);
	// Both choosers are reachable only from controls drawn when there is a
	// lesson key, and so a side.
	function chooseMode(next: LessonMode) {
		lessonSidePref.set(sideKey!, { ...side!, mode: next });
	}

	// Lazy: only read once there is a side to show tabs for.
	// The drills on their own: the tabs re-derive whenever a t() label they read
	// changes (a /switched refresh after a grade or a sync), and a drill tab keeps
	// its shown answers per drill object, so new objects would blur them again
	// (tunatale-bcfk). Only a new recording makes new drills.
	const drills = $derived(lessonDrills(audio));
	const tabs = $derived(readTabs(content, drills));
	const tab = $derived<ReadTab | null>(side ? tabOrOutline(tabs, side.tab) : null);
	function chooseTab(next: ReadTab) {
		lessonSidePref.set(sideKey!, { ...side!, tab: next.id });
		seekForTab(next, controller, audio);
	}

	// The tab is remembered per lesson, the recording is one global choice: a
	// lesson reopened on Key phrases showed them while ▶ played the dialogue
	// (tunatale-fyhu item 2). So a new player (one per lesson) is pointed at the
	// part its tab shows, and afterwards the tab follows the player wherever
	// something else moves it (Section ▶). Not a $state: only the effects read it.
	let aligned: PlaybackController | null = null;
	$effect(() => {
		const ctrl = controller;
		if (!ctrl || ctrl === aligned) return;
		aligned = ctrl;
		untrack(() => {
			if (tabbed) seekForTab(tab!, ctrl, audio, true);
		});
	});
	$effect(() => {
		const active = controller?.activeSectionType ?? null;
		untrack(() => {
			if (!tabbed || !controller || controller !== aligned || !trackMode(audio!)) return;
			const next = tabForTrack(tabs, tab!, active);
			if (next !== tab) lessonSidePref.set(sideKey!, { ...side!, tab: next.id });
		});
	});

	// The active tab in view: on a phone the bar scrolls, its scrollbar hidden,
	// and a remembered last tab could open off its edge (item 5).
	let tabBar: HTMLElement | undefined = $state();
	$effect(() => {
		// Read for its own sake: the effect runs again whenever the tab changes,
		// by a tap, Section ▶ or the next lesson (review of PR #528, F3).
		void tab?.id;
		tabBar?.querySelector('.read-tab.active')?.scrollIntoView?.({ block: 'nearest', inline: 'nearest' });
	});

	// Without a lesson key, a drill-only lesson is Listen with no switch, as
	// before; with one, it has a Read side of its own (R3).
	const mode = $derived(roleOnly ? 'listen' : (lessonMode ?? (drillOnly ? 'listen' : lessonModePref.mode)));
	const tabbed = $derived(tab !== null && mode === 'read');
	const recallInline = $derived(mode === 'read' && audio != null && playerCollapsedPref.collapsed);
	// English and Recall act on text: not on Outline or a drill's tab (item 5).
	const chipsHere = $derived(!tabbed || tab!.kind === 'key_phrases' || tab!.kind === 'dialogue');

	// The player claims `controller` as it is built and cannot safely release
	// it (see its cleanup), so the release is here: no audio means no player,
	// and the transcript must not offer ▶ against a destroyed controller.
	$effect.pre(() => {
		if (!audio) controller = null;
	});
</script>

<!-- The sticky card owns everything reached for mid-lesson: the title, the
     Read/Listen toggle, and (once rendered) the player. It sticks below the
     global nav so nothing needed scrolls away. -->
<section class="card player-card" style="top: {navHeight}px">
	<!-- Two-column grid, not a flex row: the title and toggle share row 1, but a
	     stats line below spans BOTH columns. As a flex child of the title column
	     it inherited that column's width and wrapped to two lines on a phone. -->
	<div class="player-header">
		<!-- Three explicit slots rather than letting callers style across the
		     component boundary. The full-width bands are their own grid children
		     here, so a page never needs a :global() rule to span this grid — which
		     Svelte cannot statically verify and therefore reports as dead CSS. -->
		{#if headerAbove}
			<div class="header-band">{@render headerAbove()}</div>
		{/if}
		{@render header()}
		{#if roleOnly}
			<!-- Listen only: no switch. -->
		{:else if lessonMode}
			<ReadListenToggle collapsible={audio != null} mode={lessonMode} onselect={chooseMode} />
		{:else if !drillOnly}
			<ReadListenToggle collapsible={audio != null} />
		{/if}
		<!-- On Read with tabs, what the header measured moves into the Outline tab. -->
		{#if headerBelow && !tabbed}
			<div class="header-band">{@render headerBelow({ saysFailure: mode !== 'read' })}</div>
		{/if}
	</div>
	{#if tabbed && tab}
		<div class="read-tabs" role="tablist" aria-label={t('readTabs.aria')} bind:this={tabBar}>
			{#each tabs as item (item.id)}
				<button
					type="button"
					role="tab"
					class="read-tab tap"
					class:active={item.id === tab.id}
					aria-selected={item.id === tab.id}
					onclick={() => chooseTab(item)}
				>{item.label}</button>
			{/each}
		</div>
	{/if}
	{#if runLine && mode === 'listen'}
		{@render runLine()}
	{/if}
	{#if audio}
		{#key audio.audio_id}
			<!-- ONE persistent player across modes: only `compact` flips on
			     Listen↔Read, so the controller (and playback) survives the switch. -->
			<LessonPlayer
				{audio}
				compact={mode !== 'listen'}
				phaseRow={!tabbed}
				lessonTitle={title}
				bind:controller
				{inDialogueRun}
				{onSequenceEnd}
				{onHandOffOff}
			/>
		{/key}
	{:else if noAudio}
		{@render noAudio()}
	{/if}
	{#if mode === 'read' && !recallInline && chipsHere}
		<ReaderChips />
	{/if}
	{#if actions}
		{@render actions({ recallInline: recallInline && chipsHere })}
	{/if}
</section>

{#if tabbed && tab}
	<div class="card" role="tabpanel" aria-label={tab.label}>
		{#if tab.kind === 'outline'}
			<ReadOutline
				{tabs}
				{transcriptLoading}
				keyPhraseCount={transcript ? transcript.key_phrases.length : null}
				dialogueLineCount={transcript ? transcript.dialogue_lines.length : null}
				ruleDrill={content.drill ?? null}
				onopen={chooseTab}
				below={headerBelow}
			/>
		{:else if tab.kind === 'story_drill'}
			<ReadDrillSteps drill={tab.drill!} {controller} />
			{#if content.drill && tab.id === tabs[tabs.length - 1].id}
				<!-- A pattern's time-word drill is the lesson's last (tunatale-frl5.3): what its
				     forms are and how far the learner is, under its steps. -->
				<div class="drill-table"><DrillForms drill={content.drill} /></div>
			{/if}
		{:else if tab.kind === 'drill' && content.drill}
			<DrillForms drill={content.drill} />
		{:else if transcript}
			<Transcript
				{transcript}
				lesson={content}
				{controller}
				part={tab.kind === 'key_phrases' ? 'key_phrases' : 'dialogue'}
				{...reading.transcriptProps}
			/>
		{:else}
			<TranscriptPlaceholder lesson={content} failed={!transcriptLoading} onretry={onRetryTranscript} />
		{/if}
	</div>
{:else if drillOnly && content.drill}
	<section class="card">
		<DrillForms drill={content.drill} />
	</section>
{:else if mode === 'read'}
	<section class="card">
		{#if transcript}
			<Transcript {transcript} lesson={content} {controller} {...reading.transcriptProps} />
		{:else}
			<TranscriptPlaceholder lesson={content} failed={!transcriptLoading} onretry={onRetryTranscript} />
		{/if}
	</section>
	{#if content.drill}
		<!-- What the lesson's closing drill covers, under the story it closes
		     (bd tunatale-ve4p.25). Read mode only: Listen has nothing to read. -->
		<section class="card">
			<DrillForms drill={content.drill} />
		</section>
	{/if}
{/if}

<style>
	.drill-table {
		margin-top: 1.1rem;
	}
	.player-card {
		position: sticky;
		/* Above transcript content, below word tooltips (z 30) and the global nav
		   (z 50). The tooltips used to sit UNDER this card at z 10 — deliberately,
		   per an earlier version of this comment — and that was wrong: a popover the
		   user long-pressed a specific word to summon is useless occluded, while this
		   card is persistent and always reachable (F-21). */
		z-index: 20;
		display: flex;
		flex-direction: column;
		gap: 0.6rem;
		padding: 0.9rem 1.1rem;
	}
	.player-header {
		display: grid;
		grid-template-columns: minmax(0, 1fr) auto;
		align-items: start;
		column-gap: 1rem;
		row-gap: 0.2rem;
	}
	.header-band {
		grid-column: 1 / -1;
		min-width: 0;
	}
	/* Measured on a 390px phone: 96px of a 402px card was padding and gaps —
	   nearly a quarter of it, and more than any single control. Tightened only
	   where the screen is actually short of room; the desktop card is unchanged. */
	@media (max-width: 430px) {
		.player-card {
			gap: 0.45rem;
			padding: 0.7rem 0.9rem;
		}
		/* Column two holds the Read/Listen pill AND the collapse button, and every
		   pixel it takes comes out of the title's column — which is what decides
		   whether a long title is two lines or three. */
		.player-header {
			column-gap: 0.5rem;
		}
		/* ⚠️ TRIED AND REVERTED: giving the title the full width by moving the
		   controls up beside the breadcrumb. It works (title 3 lines -> 2) but it
		   is worth SIX pixels — the control cluster is taller than the crumb row
		   it joins, so most of the title's saving is spent moving it. It also
		   contradicts a pinned invariant: page.interactions.test.ts requires the
		   toggle to sit immediately after the title area as a direct child of this
		   grid, from a 2026-07-31 incident where it got orphaned onto its own row.
		   Six pixels does not buy a shared-layout rewrite. */
	}
	/* One row of tabs; on a phone a long lesson's tabs scroll inside the row
	   rather than widen the page. */
	.read-tabs {
		display: flex;
		gap: 0.25rem;
		padding: 0.2rem;
		border-radius: var(--radius-md, 10px);
		background: var(--color-surface-2);
		overflow-x: auto;
		scrollbar-width: none;
	}
	.read-tab {
		flex: 1 0 auto;
		margin: 0;
		padding: 0.4rem 0.7rem;
		border: 0;
		border-radius: calc(var(--radius-md, 10px) - 2px);
		background: transparent;
		color: var(--color-muted);
		font: inherit;
		font-size: 0.85rem;
		font-weight: 600;
		text-align: center;
		text-decoration: none;
		white-space: nowrap;
		cursor: pointer;
	}
	.read-tab.active {
		background: var(--color-primary);
		color: #fff;
	}
	.read-tab:focus-visible {
		outline: 2px solid var(--color-primary);
		outline-offset: 1px;
	}
</style>
