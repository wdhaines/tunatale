<script lang="ts">
	import WordSpan from '#lib/WordSpan.svelte';
	import Tooltip from './Tooltip.svelte';
	import ReadClozeBar from './ReadClozeBar.svelte';
	import type { SentenceLine } from '#lib/grading/sentenceStage.js';
	import type { TooltipActions } from './Tooltip.svelte';
	import { api } from '#lib/api.js';
	import type { GradeRating, ReadableLesson, TranscriptData, WordToken } from '#lib/api.js';
	import { buildScenes, fallbackScenes, cueHighlight } from '#lib/transcriptScenes.js';
	import type { PlaybackController } from '#lib/playback/playbackController.svelte.js';
	import { isProduceOnly, railPropsFor } from '#lib/masteryBands.js';
	import { onMount } from 'svelte';
	import { readerProductionPref } from '#lib/stores/readerProductionPref.svelte.js';
	import { readerEnglishPref } from '#lib/stores/readerEnglishPref.svelte.js';

	// The legend's rail swatches are painted by the SAME function that paints
	// the words, so a swatch cannot drift from the rail it explains. (The old
	// legend showed a red→green word-colour ramp built from `masteryColor` —
	// paint WordSpan stopped applying when the twin rails landed, so it
	// described an interface that no longer existed.)
	const LEGEND_RAILS = [
		railPropsFor({ understand_band: 'none', produce_band: 'none' }),
		railPropsFor({ understand_band: 'new', produce_band: 'new' }),
		railPropsFor({ understand_band: 'learning', produce_band: 'learning' }),
		railPropsFor({ understand_band: 'solid', produce_band: 'solid' }),
		railPropsFor({ understand_band: 'none', produce_band: 'weeks' }) // drawn as one bar
	];
	import { t } from '#lib/i18n/i18n.svelte.js';
	import { speakerLabel } from '#lib/i18n/speakerLabel.js';

	interface CreatePhraseArgs {
		text: string;
		word_count: number;
		translation: string;
		lineIndex: number;
		startIdx: number;
		endIdx: number;
		source_sentence?: string;
		source_lesson_id?: string;
		source_line_index?: number;
	}

	interface Props {
		transcript: TranscriptData;
		lesson?: ReadableLesson;
		onWordClick?: (word: WordToken, lineIndex: number, rating?: GradeRating) => void;
		onCollocationStateChange?: (span_id: number, rating?: GradeRating) => unknown;
		// Undo cycle for phrase grades: when undoableItemId matches a span_id the
		// phrase popover shows "Undo ↩" (calling onCollocationUndo) instead of its
		// grade label. Word-level undo flows through tooltipActions instead.
		undoableItemId?: number | null;
		onCollocationUndo?: (span_id: number) => void | Promise<void>;
		onCreatePhrase?: (args: CreatePhraseArgs) => void | Promise<void>;
		tooltipActions?: TooltipActions;
		controller?: PlaybackController | null;
		// Read's Cloze… (tunatale-h0q3.69): the lesson or session id whose sentence lines the
		// popover's Cloze… edits, and what to refresh after a save. No id, no Cloze….
		contentId?: string | null;
		onLinesSaved?: () => void | Promise<void>;
		// One part only, for a Read tab (tunatale-cs3p slice 3); null shows both.
		part?: 'key_phrases' | 'dialogue' | null;
	}

	let {
		transcript,
		lesson,
		onWordClick,
		onCollocationStateChange,
		undoableItemId = null,
		onCollocationUndo,
		onCreatePhrase,
		tooltipActions,
		controller = null,
		contentId = null,
		onLinesSaved,
		part = null
	}: Props = $props();

	type WordSegment = { type: 'word'; word: WordToken } | { type: 'collocation'; words: WordToken[]; span_id: number };

	// --- Selection state ---
	let isDragging = $state(false);
	let selection = $state<{ lineIndex: number; startIdx: number; endIdx: number } | null>(null);
	let dragAnchor = $state<{ lineIndex: number; wordIdx: number } | null>(null);
	let pendingTranslation = $state('');

	// "Phrase…" (bd tunatale-1409): the popover's touch path to a phrase. The
	// popover button arms `picking` at its word; the next tap on the SAME line
	// (capture-swallowed, so it neither opens a popover nor starts a drag) ends
	// the phrase and drops into the same confirm bar the desktop drag uses.
	let picking = $state<{ lineIndex: number; startIdx: number } | null>(null);

	// Cloze… (tunatale-h0q3.69). The lesson's sentence lines are read once per content id; a line
	// is offered when the server matched it to a transcript line (`dialogue_index`). The editor
	// opens under that line with the tapped word on, when the transcript's words map to its tokens.
	let sentenceLines = $state<SentenceLine[]>([]);
	let cloze = $state<{ lineIndex: number; line: SentenceLine; tapped: number | null } | null>(null);
	let clozeNotice = $state<{ lineIndex: number; text: string } | null>(null);
	// A transcript line's sentence lines: one, or each part of a line the card list splits (tegj.28),
	// in part order.
	const linesAt = $derived(
		new Map(
			[...new Set(sentenceLines.flatMap((l) => (l.dialogue_index == null ? [] : [l.dialogue_index])))].map(
				(i) =>
					[
						i,
						sentenceLines.filter((l) => l.dialogue_index === i).sort((a, b) => a.line_part - b.line_part),
					] as const,
			),
		),
	);

	async function loadLines(id: string) {
		try {
			sentenceLines = (await api.getSentenceLines(id)).lines;
		} catch (e) {
			// Read still reads: only Cloze… is missing, and the console says why.
			console.error('sentence lines', e);
			sentenceLines = [];
		}
	}
	$effect(() => {
		if (contentId) void loadLines(contentId);
	});

	/** Cloze… is offered on a line the lesson's sentence lines cover, while nothing else is open on the page. */
	const canCloze = (lineIndex: number) =>
		linesAt.has(lineIndex) && cloze === null && picking === null && selection === null;

	/** The line (or the part of it) holding the tapped word, and that word's token there. A part's
	 * words follow its earlier parts' words; the word is on only when the maps cover the whole line. */
	function openCloze(lineIndex: number, wordIdx: number) {
		const parts = linesAt.get(lineIndex)!;
		const said = transcript.dialogue_lines[lineIndex].words.length;
		const lengths = parts.map((p) => p.spoken_map?.length ?? 0);
		const covered = parts.every((p) => p.spoken_map) && lengths.reduce((a, b) => a + b, 0) === said;
		let k = 0;
		let offset = 0;
		while (k < parts.length - 1 && wordIdx >= offset + lengths[k]) offset += lengths[k++];
		const line = parts[k];
		picking = null;
		selection = null;
		clozeNotice = null;
		cloze = { lineIndex, line, tapped: covered ? line.spoken_map![wordIdx - offset] : null };
	}

	async function clozeSaved(lineIndex: number, result: { created: number; not_made: { word: string }[] }) {
		cloze = null;
		const parts = [
			result.created > 0 ? t('readCloze.saved', { count: result.created }) : t('readCloze.savedNoNew')
		];
		if (result.not_made.length > 0) {
			parts.push(t('gradePage.notMade', { words: result.not_made.map((b) => b.word).join(', ') }));
		}
		clozeNotice = { lineIndex, text: parts.join(' ') };
		await loadLines(contentId!);
		await onLinesSaved?.();
	}

	let translateLoading = $state(false);
	let translateError = $state('');

	// What English the dialogue shows is the reader's English chip
	// (ReaderChips.svelte, bd tunatale-685k): Literal is the per-word gloss,
	// Idiomatic the whole-line L1 translation under each L2 line (BDT-style,
	// cover-one-side reading), Both is both.
	const showGloss = $derived(readerEnglishPref.showLiteral);
	const showInterlinear = $derived(readerEnglishPref.showIdiomatic);

	// Recall: the blur-as-cloze reader (bd tunatale-dvdm.3), the reader's other
	// chip. Both are persisted settings, read at mount because the stores touch
	// localStorage.
	onMount(() => {
		readerProductionPref.init();
		readerEnglishPref.init();
	});

	// "?" disclosure for the dialogue usage instructions + mastery-color legend.
	// Default closed, no persistence.
	let showHelp = $state(false);

	const SPEAKER_LETTERS = 'ABCDEFGHIJKLMNOPQRSTUVWXYZ';

	// Map each distinct line.role to a letter (A, B, C, ...) in order of first
	// appearance, so dialogue lines show a compact "speaker" chip instead of a
	// raw voice id like "female-1" / "male-1". Narration is the narrator's, not
	// a speaker's, so it takes no letter: A is always the first CHARACTER (the
	// user read "A" as the narrator when narration opened a lesson, 2026-09-30).
	//
	// A line whose lesson names its character (Wolff's dialogues, from the
	// lesson's story) shows the name instead, as the Role tab does, at the head
	// of each turn (tunatale-h0q3.97). Its speaker is the CHARACTER, not the
	// voice: one voice plays two characters (Kore is Loling and Lito on day 4).
	const NARRATION = 'narration';
	const speakerLetters = $derived.by(() => {
		const map: Record<string, string> = {};
		let count = 0;
		for (const line of transcript.dialogue_lines) {
			if (line.role !== NARRATION && !line.character && !(line.role in map)) {
				map[line.role] = SPEAKER_LETTERS[count % SPEAKER_LETTERS.length];
				count += 1;
			}
		}
		return map;
	});

	type Speaker = { role: string; character?: string | null };
	const speakerKey = (line: Speaker) => (line.character ? `character:${line.character}` : `role:${line.role}`);

	// Each speaker's position in order of first appearance, narration left out —
	// picks a distinct accent class per speaker. Every non-narration line's key
	// is in it (built from the same dialogue_lines), so the lookup never misses.
	const speakerOrder = $derived.by(() => {
		const order: Record<string, number> = {};
		let count = 0;
		for (const line of transcript.dialogue_lines) {
			const key = speakerKey(line);
			if (line.role !== NARRATION && !(key in order)) order[key] = count++;
		}
		return order;
	});

	function speakerIndex(line: Speaker): number {
		return speakerOrder[speakerKey(line)];
	}

	// A named line opens a turn when the line before it in its scene is someone
	// else's; a scene's first line always names its speaker, under the heading.
	function startsTurn(lines: Speaker[], i: number): boolean {
		return i === 0 || lines[i - 1].character !== lines[i].character;
	}

	function resetSelection() {
		selection = null;
		dragAnchor = null;
		isDragging = false;
		pendingTranslation = '';
	}

	function wordIsSelected(lineIndex: number, wordIdx: number): boolean {
		// While picking, the start word reads as selected — it is the phrase's
		// held first word, before any end has been picked.
		if (picking && picking.lineIndex === lineIndex && picking.startIdx === wordIdx) return true;
		if (!selection) return false;
		if (selection.lineIndex !== lineIndex) return false;
		return wordIdx >= selection.startIdx && wordIdx <= selection.endIdx;
	}

	// Arm picking at a word from its popover. Clears anything the bar or a drag
	// had already put on screen, so the picking bar is the only state showing.
	function startPhrase(lineIndex: number, wordIdx: number) {
		picking = { lineIndex, startIdx: wordIdx };
		selection = null;
		pendingTranslation = '';
		translateError = '';
	}

	// Capture-phase swallow while picking. A tap on a word must SELECT, not open
	// that word's popover (Tooltip.toggle) and not begin a drag (handlePointerDown
	// resets selection on pointerup). Both handlers are on EVERY line's
	// `.dialogue-words` but gated on `picking`, so with no picking active they do
	// nothing and normal taps/drags behave exactly as before.
	function handlePickingPointerDown(e: PointerEvent) {
		if (picking === null) return;
		e.stopPropagation();
	}

	function handlePickingClick(e: MouseEvent) {
		if (picking === null) return;
		e.stopPropagation();
		e.preventDefault();
		const resolved = resolveWordTarget(e);
		// A tap that names no word, another line's word, the start word itself, or
		// a word overlapping an existing phrase is swallowed but ignored — the
		// user stays in picking.
		if (!resolved || resolved.lineIndex !== picking.lineIndex) return;
		if (resolved.wordIdx === picking.startIdx) return;
		const min = Math.min(picking.startIdx, resolved.wordIdx);
		const max = Math.max(picking.startIdx, resolved.wordIdx);
		const lineIndex = picking.lineIndex;
		const words = transcript.dialogue_lines[lineIndex].words;
		if (hasOverlap(words, min, max)) return;
		selection = { lineIndex, startIdx: min, endIdx: max };
		picking = null;
		void fetchTranslation(lineIndex);
	}

	function hasOverlap(words: WordToken[], start: number, end: number): boolean {
		for (let i = start; i <= end; i++) {
			if (words[i]?.collocation_span_id !== null) return true;
		}
		return false;
	}

	function resolveWordTarget(e: PointerEvent | MouseEvent): { lineIndex: number; wordIdx: number } | null {
		const target = e.target as HTMLElement;
		const wordEl = target.closest('[data-word-index]') as HTMLElement | null;
		if (!wordEl) return null;
		const wordIdx = parseInt(wordEl.getAttribute('data-word-index') ?? '', 10);
		const lineIdx = parseInt(wordEl.getAttribute('data-line-index') ?? '', 10);
		if (isNaN(wordIdx) || isNaN(lineIdx)) return null;
		return { lineIndex: lineIdx, wordIdx };
	}

	function handlePointerDown(e: PointerEvent, lineIndex: number) {
		const resolved = resolveWordTarget(e);
		if (!resolved || resolved.lineIndex !== lineIndex) return;
		isDragging = true;
		dragAnchor = resolved;
		selection = null;
	}

	function handlePointerMove(e: PointerEvent, lineIndex: number, words: WordToken[]) {
		if (!isDragging || !dragAnchor) return;
		const resolved = resolveWordTarget(e);
		if (!resolved || resolved.lineIndex !== lineIndex || resolved.lineIndex !== dragAnchor.lineIndex) return;

		const start = Math.min(dragAnchor.wordIdx, resolved.wordIdx);
		const end = Math.max(dragAnchor.wordIdx, resolved.wordIdx);

		// A single-word "drag" is finger jitter during a tap, not a phrase —
		// without this the confirm bar flashed under the finger on every touch
		// tap (and stuck around when the gesture became a scroll).
		if (start === end) {
			selection = null;
			return;
		}

		if (hasOverlap(words, start, end)) return;

		selection = { lineIndex, startIdx: start, endIdx: end };
	}

	// The browser fires pointercancel (never pointerup) when it claims the
	// touch for scrolling — drop any half-built selection or it sticks open.
	function handlePointerCancel() {
		isDragging = false;
		dragAnchor = null;
		selection = null;
	}

	function handlePointerUp(e: PointerEvent, lineIndex: number, words: WordToken[]) {
		if (!isDragging || !dragAnchor) {
			isDragging = false;
			return;
		}

		const resolved = resolveWordTarget(e);
		isDragging = false;

		if (!resolved || resolved.lineIndex !== dragAnchor.lineIndex || resolved.lineIndex !== lineIndex) {
			dragAnchor = null;
			selection = null;
			return;
		}

		const start = Math.min(dragAnchor.wordIdx, resolved.wordIdx);
		const end = Math.max(dragAnchor.wordIdx, resolved.wordIdx);
		dragAnchor = null;

		if (start === end || hasOverlap(words, start, end)) {
			selection = null;
			return;
		}

		selection = { lineIndex, startIdx: start, endIdx: end };
	}

	function confirmPhrase(lineIndex: number, words: WordToken[]) {
		const { startIdx, endIdx } = selection!;
		const text = words.slice(startIdx, endIdx + 1).map((w) => w.surface).join(' ');
		// A word's `surface` carries no punctuation — the tokenizer keeps it in the
		// sibling `prefix_punct`/`suffix_punct` fields — so joining surfaces alone
		// drops the sentence's final "." ("… kemal tapo" instead of "… kemal tapo.").
		// Rebuild the sentence the way the backend's line `sentence` does.
		const sourceSentence = transcript?.dialogue_lines?.[lineIndex]?.words
			?.map((w: WordToken) => `${w.prefix_punct ?? ''}${w.surface}${w.suffix_punct ?? ''}`)
			.join(' ');
		onCreatePhrase?.({
			text,
			word_count: endIdx - startIdx + 1,
			translation: pendingTranslation,
			lineIndex,
			startIdx,
			endIdx,
			source_sentence: sourceSentence,
			source_lesson_id: lesson?.id,
			source_line_index: lineIndex
		});
		resetSelection();
	}

	function cancelPhrase() {
		picking = null;
		resetSelection();
	}

	async function fetchTranslation(lineIndex: number) {
		if (!selection || !lesson) return;
		const text = transcript.dialogue_lines[lineIndex].words
			.slice(selection.startIdx, selection.endIdx + 1)
			.map((w: WordToken) => w.surface)
			.join(' ');
		translateLoading = true;
		translateError = '';
		try {
			const { translation } = await api.translateTerm(text, lesson.language_code);
			pendingTranslation = translation;
		} catch {
			translateError = t('transcript.translationFailed');
		} finally {
			translateLoading = false;
		}
	}

	/* A collocation used to tint its background on the mastery ramp; since the
	twin rails (bd tunatale-yh47) the strength is carried by the span-level rail
	pair below instead. suspended/ignored keep the off-ramp gray + strikethrough,
	mirroring WordSpan's color logic. */
	function collocationOffRamp(state: string | null): boolean {
		return state === 'suspended' || state === 'ignored';
	}

	function handleCollocationClick(segment: { words: WordToken[]; span_id: number }) {
		onCollocationStateChange?.(segment.span_id);
	}

	function handleCollocationKeydown(
		e: KeyboardEvent,
		segment: { words: WordToken[]; span_id: number }
	) {
		if (e.key !== 'Enter' && e.key !== ' ') return;
		e.preventDefault();
		handleCollocationClick(segment);
	}

	function groupIntoSegments(words: WordToken[]): WordSegment[] {
		const segments: WordSegment[] = [];
		let i = 0;
		while (i < words.length) {
			const w = words[i];
			if (w.collocation_span_id !== null) {
				const id = w.collocation_span_id;
				const group: WordToken[] = [];
				while (i < words.length && words[i].collocation_span_id === id) {
					group.push(words[i]);
					i++;
				}
				segments.push({ type: 'collocation', words: group, span_id: id });
			} else {
				segments.push({ type: 'word', word: w });
				i++;
			}
		}
		return segments;
	}

	function wordIndexInLine(segments: WordSegment[], segIdx: number, innerIdx: number): number {
		let idx = 0;
		for (let s = 0; s < segIdx; s++) {
			const seg = segments[s];
			idx += seg.type === 'collocation' ? seg.words.length : 1;
		}
		return idx + innerIdx;
	}

	// --- Alt-key state: hold Alt while hovering a collocation to see per-word tooltips ---
	let altHeld = $state(false);

	function handleAltKeyDown(e: KeyboardEvent) {
		if (e.key === 'Alt') altHeld = true;
	}
	function handleAltKeyUp(e: KeyboardEvent) {
		altHeld = false;
	}

	// --- Phrase drill-in: the touch path to a phrase's individual words. The
	// "Words…" popover button sets this; the affected phrase then behaves like
	// Alt-held (group popover suppressed, per-word popovers live) until a tap
	// lands outside that phrase. ---
	let expandedSpanId = $state<number | null>(null);

	$effect(() => {
		if (expandedSpanId === null) return;
		const spanSelector = `[data-span-id="${expandedSpanId}"]`;
		function handleOutside(e: PointerEvent) {
			const el = e.target as HTMLElement;
			if (!el.closest(spanSelector)) expandedSpanId = null;
		}
		document.addEventListener('pointerdown', handleOutside);
		return () => document.removeEventListener('pointerdown', handleOutside);
	});

	const scenes = $derived.by(() => {
		if (lesson) {
			const result = buildScenes(lesson, transcript.dialogue_lines);
			if (result.length > 0) return result;
		}
		return fallbackScenes(transcript.dialogue_lines);
	});

	// --- Synced subtitle state (Phase 3) ---
	// The controller's getters are $state-backed, so plain deriveds track them.
	let currentCue = $derived(controller?.currentCue ?? null);

	let activeRef = $derived(cueHighlight(currentCue));

	// Plain (non-reactive) memo: writing it inside the effect must not re-run it.
	let prevScrollKey = '';
	let suppressNextScroll = false;
	$effect(() => {
		const ref = activeRef;
		const key = ref ? `${ref.kind}:${ref.target_index}` : '';
		if (suppressNextScroll) {
			suppressNextScroll = false;
			prevScrollKey = key;
		} else if (ref && key !== prevScrollKey) {
			prevScrollKey = key;
			// Capture `ref` — activeRef can flip to null before the frame fires.
			requestAnimationFrame(() => {
				const el = document.querySelector(
					ref.kind === 'line'
						? '.dialogue-line.active-line'
						: '.key-phrases-list li.active-kp'
				);
				if (!el) return;
				const rect = el.getBoundingClientRect();
				const vh = window.innerHeight;
				const navEl = document.querySelector('.global-nav');
				const navH = navEl?.getBoundingClientRect().height ?? 0;
				const playerEl = document.querySelector('.player-card');
				const playerH = playerEl?.getBoundingClientRect().height ?? 0;
				const stickyH = navH + playerH;
				// Position the element's top below the sticky headers, then shift
				// up to vertically center it in the visible scroll area.
				const target = rect.top - stickyH - (vh - stickyH - rect.height) / 2;
				window.scrollBy({ top: target, behavior: 'smooth' });
			});
		} else if (!key) {
			prevScrollKey = '';
		}
	});
</script>

<svelte:window onkeydown={handleAltKeyDown} onkeyup={handleAltKeyUp} />

<div class="transcript-wrapper" class:single={part !== null}>
	{#if transcript.key_phrases.length > 0 && part !== 'dialogue'}
		<div class="transcript-section">
			<h3>{t('transcript.keyPhrases')}</h3>
			<ul class="key-phrases-list">
				{#each transcript.key_phrases as kp, kpIdx (kp.phrase)}
					{@const seekCue = controller?.findPlayableCue({ kind: 'key_phrase', target_index: kpIdx }) ?? null}
					<li class:active-kp={activeRef?.kind === 'key_phrase' && activeRef.target_index === kpIdx}>
						<div class="kp-text">
							<span class="kp-phrase">{kp.phrase}</span>
							<span class="kp-translation">{kp.translation}</span>
						</div>
						{#if seekCue}
							<button class="seek-btn" onclick={() => { suppressNextScroll = true; controller!.playRef({ kind: 'key_phrase', target_index: kpIdx }); }}>▶</button>
						{/if}
					</li>
				{/each}
			</ul>
		</div>
	{/if}

	{#if transcript.dialogue_lines.length > 0 && part !== 'key_phrases'}
		<div class="transcript-section">
			<div class="dialogue-head">
				<h3>
					{t('transcript.dialogue')}
					<button
						type="button"
						class="help-toggle"
						aria-label={t('transcript.howToUse')}
						aria-expanded={showHelp}
						onclick={() => (showHelp = !showHelp)}
					>?</button>
				</h3>
			</div>

			{#if showHelp}
				<div class="help-panel">
					<p class="help-instructions">
						{t('transcript.helpInstructions')}
					</p>
					<div class="help-legend">
						<div class="legend-group">
						<span class="legend-label">{t('transcript.legend.wordsLabel')}</span>
						<span class="legend-row">
							<span class="legend-word is-unstarted">{t('transcript.legend.sample')}</span>
							{t('transcript.legend.new')}
						</span>
						<span class="legend-row">
							<span class="legend-word is-due">{t('transcript.legend.sample')}</span>
							{t('transcript.legend.due')}
						</span>
						<span class="legend-row">
							<span class="legend-word is-skipped">{t('transcript.legend.sample')}</span>
							{t('transcript.legend.skipped')}
						</span>
						</div>
						<div class="legend-group">
						<span class="legend-label">{t('transcript.legend.railsLabel')}</span>
						<span class="legend-row">
							<span class="legend-rail paint-rails" style={LEGEND_RAILS[0]}></span>
							{t('transcript.legend.noCard')}
						</span>
						<span class="legend-row">
							<span class="legend-rail paint-rails" style={LEGEND_RAILS[1]}></span>
							{t('transcript.legend.newCard')}
						</span>
						<span class="legend-arrow">→</span>
						<span class="legend-row">
							<span class="legend-rail paint-rails" style={LEGEND_RAILS[2]}></span>
							{t('transcript.legend.learning')}
						</span>
						<span class="legend-arrow">→</span>
						<span class="legend-row">
							<span class="legend-rail paint-rails" style={LEGEND_RAILS[3]}></span>
							{t('transcript.legend.known')}
						</span>
						<span class="legend-row">
							<span class="legend-rail paint-rails produce-only" style={LEGEND_RAILS[4]}></span>
							{t('masteryLine.produce')}
						</span>
						</div>
					</div>
				</div>
			{/if}

			{#each scenes as scene, sceneIdx (sceneIdx)}
				{#if scene.title}
					<h4 class="scene-header">{scene.title}</h4>
				{/if}
				{#each scene.lines as line, lineInScene (line.transcriptIndex)}
					{@const lineIndex = line.transcriptIndex}
					{@const segments = groupIntoSegments(line.words)}
					{@const lineSentence = transcript.dialogue_lines[lineIndex]?.sentence ?? ''}
					{@const isActiveLine = activeRef?.kind === 'line' && activeRef.target_index === lineIndex}
					{@const isActiveTranslated = isActiveLine && (currentCue?.section_type === 'translated' || currentCue?.section_type === 'slow_translated')}
					{@const seekCue = controller?.findPlayableCue({ kind: 'line', target_index: lineIndex }) ?? null}
					<div class="dialogue-line" class:active-line={isActiveLine}>
						{#if !line.character}
						<span class="dialogue-role">
							{#if line.role === NARRATION}
								<span
									class="dialogue-role-chip narration"
									title={t('transcript.narrator')}
									aria-label={t('transcript.narrator')}
								>{t('transcript.narratorChip')}</span>
							{:else}
								<span
									class="dialogue-role-chip speaker-{speakerIndex(line) % 4}"
									title={line.role}
								>{speakerLetters[line.role]}</span>
							{/if}
						</span>
						{/if}
						<div class="dialogue-line-body">
							{#if line.character && startsTurn(scene.lines, lineInScene)}
								<span class="dialogue-speaker-name speaker-{speakerIndex(line) % 4}"
									>{speakerLabel(line.character)}</span
								>
							{/if}
							<!-- svelte-ignore a11y_no_static_element_interactions -->
							<span
								class="dialogue-words"
								class:picking={picking?.lineIndex === lineIndex}
								onpointerdowncapture={handlePickingPointerDown}
								onclickcapture={handlePickingClick}
								onpointerdown={(e) => handlePointerDown(e, lineIndex)}
								onpointermove={(e) => handlePointerMove(e, lineIndex, line.words)}
								onpointerup={(e) => handlePointerUp(e, lineIndex, line.words)}
								onpointercancel={handlePointerCancel}
							>
								{#each segments as segment, segIdx (segIdx)}
								{#if segIdx > 0}{@html ' '}{/if}
								{#if segment.type === 'collocation'}
										{@const collOffRamp = collocationOffRamp(segment.words[0].collocation_srs_state)}
										{@const drilledIn = altHeld || expandedSpanId === segment.span_id}
										{@const collUndoable = undoableItemId === segment.span_id && onCollocationUndo != null}
										<!-- A span always resolves to a collocation card, so both bands
										     are real band strings and the rails always paint. -->
										{@const collRailProps = railPropsFor({
												understand_band: segment.words[0].collocation_understand_band,
												produce_band: segment.words[0].collocation_produce_band,
											})}
										<Tooltip
											translation={segment.words[0].collocation_translation}
											suppressed={drilledIn}
											word={segment.words[0]}
											gradeLabel={collUndoable ? t('transcript.gradeUndo') : null}
											onGrade={collUndoable ? () => void onCollocationUndo!(segment.span_id) : null}
											ratings={
												!collUndoable && onCollocationStateChange && segment.words[0].collocation_is_due
													? {
															onRate: (rating: GradeRating) =>
																onCollocationStateChange!(segment.span_id, rating)
														}
													: null
											}
											onDrillIn={() => (expandedSpanId = segment.span_id)}
										>
											<span
												class="collocation-span paint-rails"
												class:produce-only={isProduceOnly({
													// A span always has a card, so one with no Understand side is a cloze.
													card_type: 'cloze',
													understand_band: segment.words[0].collocation_understand_band
												})}
												class:coll-bg-ignored={collOffRamp}
												style={collRailProps}
												role="button"
												tabindex="0"
												data-span-id={segment.span_id}
												onkeydown={(e) => handleCollocationKeydown(e, segment)}
											>
												<span class="collocation-words">
													{#each segment.words as cw, innerIdx (innerIdx)}
														{@const wIdx = wordIndexInLine(segments, segIdx, innerIdx)}
														{#if innerIdx > 0}{@html ' '}{/if}
														<WordSpan
															word={cw}
															onWordClick={onWordClick}
															requireModifier={true}
															altHover={drilledIn}
															lineIndex={lineIndex}
															wordIndex={wIdx}
															selected={wordIsSelected(lineIndex, wIdx)}
															sentence={lineSentence}
															tooltipActions={tooltipActions}
															hideRails={true}
															onCloze={canCloze(lineIndex) ? () => openCloze(lineIndex, wIdx) : null}
														/>
													{/each}
												</span>
											</span>
										</Tooltip>
									{:else}
										{@const wIdx = wordIndexInLine(segments, segIdx, 0)}
										{@const nextWord = line.words[wIdx + 1]}
										<!-- "Phrase…" is offered only where a tap on the NEXT word can
										     end the phrase: a next word exists and is free (not inside a
										     collocation), nothing is already being picked or selected, and
										     the reader can create phrases at all (bd tunatale-1409). -->
										{@const canStartPhrase =
											onCreatePhrase != null &&
											picking === null &&
											cloze === null &&
											selection === null &&
											nextWord != null &&
											nextWord.collocation_span_id === null}
										<span>
											<WordSpan
												word={segment.word}
												onWordClick={onWordClick}
												lineIndex={lineIndex}
												wordIndex={wIdx}
												selected={wordIsSelected(lineIndex, wIdx)}
												sentence={lineSentence}
												tooltipActions={tooltipActions}
												{showGloss}
												blurProduction={readerProductionPref.enabled}
												onStartPhrase={canStartPhrase ? () => startPhrase(lineIndex, wIdx) : null}
												onCloze={canCloze(lineIndex) ? () => openCloze(lineIndex, wIdx) : null}
											/>
										</span>
									{/if}
								{/each}
							</span>
							{#if (showInterlinear || isActiveTranslated) && line.translatedText}
								<div class="line-interlinear">{line.translatedText}</div>
							{/if}
						</div>
						{#if seekCue}
							<button class="seek-btn" onclick={() => { suppressNextScroll = true; controller!.playRef({ kind: 'line', target_index: lineIndex }); }}>▶</button>
						{/if}
					</div>

					{#if cloze && cloze.lineIndex === lineIndex}
						<ReadClozeBar
							contentId={contentId!}
							line={cloze.line}
							tapped={cloze.tapped}
							onsaved={(result) => clozeSaved(lineIndex, result)}
							oncancel={() => (cloze = null)}
						/>
					{:else if picking && picking.lineIndex === lineIndex}
						<div class="phrase-confirm-bar">
							<span class="phrase-preview">{line.words[picking.startIdx].surface}…</span>
							<span class="phrase-picking-hint">{t('transcript.tapLastWord')}</span>
							{#if line.words.some((w) => w.collocation_span_id !== null)}
								<span class="phrase-picking-greyed">{t('transcript.greyedWordsTaken')}</span>
							{/if}
							<button class="confirm-create" disabled>{t('transcript.create')}</button>
							<button class="confirm-cancel" onclick={cancelPhrase}>{t('transcript.cancel')}</button>
						</div>
					{:else if selection && selection.lineIndex === lineIndex}
						<div class="phrase-confirm-bar">
							<span class="phrase-preview">
								{line.words.slice(selection.startIdx, selection.endIdx + 1).map((w) => w.surface).join(' ')}
							</span>
							<input
								class="phrase-translation-input"
								type="text"
								placeholder={t('transcript.translationOptional')}
								bind:value={pendingTranslation}
							/>
							<button
								class="phrase-translate-btn"
								onclick={() => fetchTranslation(lineIndex)}
								disabled={translateLoading}
								title={t('transcript.translateWithAi')}
							>{translateLoading ? '…' : '✨'}</button>
							<button class="confirm-create" onclick={() => confirmPhrase(lineIndex, line.words)}>{t('transcript.create')}</button>
							<button class="confirm-cancel" onclick={cancelPhrase}>{t('transcript.cancel')}</button>
							{#if translateError}
								<span class="phrase-error">{translateError}</span>
							{/if}
						</div>
					{/if}
					{#if clozeNotice && clozeNotice.lineIndex === lineIndex}
						<p class="cloze-notice" role="status">{clozeNotice.text}</p>
					{/if}
				{/each}
			{/each}
		</div>
	{/if}

</div>

<style>
	.transcript-wrapper {
		margin-top: 1.25rem;
		position: relative;
		overflow-x: clip;
	}
	.transcript-section {
		margin-bottom: 1.25rem;
	}
	/* One part on its own Read tab (tunatale-cs3p slice 3) opens its panel: the
	   space that separated it from the part above has nothing to separate. */
	.transcript-wrapper.single {
		margin-top: 0;
	}
	.transcript-wrapper.single .transcript-section:first-child h3 {
		margin-top: 0;
	}
	.transcript-section h3 {
		font-size: 0.8rem;
		text-transform: uppercase;
		color: var(--color-muted);
		margin-bottom: 0.5rem;
	}
	.dialogue-head {
		display: flex;
		align-items: flex-start;
		justify-content: space-between;
		flex-wrap: wrap;
		gap: 0.5rem;
	}
	.help-toggle {
		display: inline-flex;
		align-items: center;
		justify-content: center;
		width: 1.1rem;
		height: 1.1rem;
		margin-left: 0.35rem;
		padding: 0;
		font-size: 0.7rem;
		font-style: normal;
		line-height: 1;
		color: var(--color-muted, #6b7280);
		background: transparent;
		border: 1px solid var(--color-border, #e5e7eb);
		border-radius: 50%;
		cursor: pointer;
		vertical-align: middle;
	}
	.help-toggle:hover,
	.help-toggle[aria-expanded='true'] {
		color: var(--color-primary, #2563eb);
		border-color: var(--color-primary, #2563eb);
	}
	.help-panel {
		margin: 0.4rem 0 0.6rem;
		padding: 0.5rem 0.75rem;
		background: var(--color-surface-2);
		border: 1px solid var(--color-border, #e5e7eb);
		border-radius: 4px;
		font-size: 0.8rem;
	}
	.help-instructions {
		margin: 0 0 0.5rem;
		font-style: italic;
		color: var(--color-muted, #6b7280);
	}
	.help-legend {
		display: flex;
		flex-direction: column;
		gap: 0.3rem;
	}
	/* One row per group (word cues, rail ramp). They ran together on one
	   wrapped line before, which read as a single seven-item list. */
	.legend-group {
		display: flex;
		align-items: center;
		flex-wrap: wrap;
		gap: 0.4rem;
	}
	.legend-row {
		display: inline-flex;
		align-items: center;
		gap: 0.3rem;
	}
	.legend-arrow {
		color: var(--color-muted, #6b7280);
	}
	.legend-label {
		color: var(--color-muted, #6b7280);
	}
	/* Word cues, carrying the reader's own three: blue = not started, bold =
	   due, struck grey = skipped. WordSpan's classes are component-scoped, so
	   the values are restated here from the same custom properties. */
	.legend-word.is-unstarted {
		color: var(--word-untracked, var(--color-primary));
	}
	.legend-word.is-due {
		font-weight: bold;
	}
	.legend-word.is-skipped {
		color: #9ca3af;
		text-decoration: line-through;
	}
	/* A rail swatch is a zero-height box whose 7px bottom padding IS the rail
	   stack — the same painted padding a word carries, so the swatch and the
	   thing it explains come out of one rule. */
	.legend-rail {
		display: inline-block;
		width: 1.6rem;
		height: 0;
		vertical-align: middle;
	}
	.key-phrases-list {
		list-style: none;
		padding: 0;
		margin-top: 0.5rem;
	}
	.key-phrases-list li {
		display: flex;
		/* Row on EVERY viewport, same inversion the dialogue line had: this was
		   `column` with a min-width:641px override flipping it to `row`, so the
		   phone paid a full-width play button per phrase while the desktop got the
		   compact one. Measured at 390x844 — 7 phrases 691.3px -> 435.4px (-37%),
		   and an 8-phrase review session 787.5px -> 447.2px (-43%). The button
		   alone was 308px of that 691px block, 45% of it. */
		flex-direction: row;
		align-items: center;
		gap: 0.5rem;
		padding: 0.25rem 0;
		border-bottom: 1px solid var(--color-border);
	}
	.kp-text {
		display: flex;
		/* Phrase over translation, NOT side by side. Measured both: side-by-side
		   wins 14px on a lesson and LOSES 25px on a review session, whose phrases
		   are longer ("det var en nydelig stemning i salen") and wrap once they
		   only get half the width. The stacked pair is the one that holds on both. */
		flex-direction: column;
		gap: 0.1rem;
		/* Takes the slack so the button keeps its slot at the right edge, and
		   min-width:0 lets a long phrase shrink instead of pushing the row wide. */
		flex: 1;
		min-width: 0;
	}
	.kp-phrase {
		font-weight: 500;
	}
	.kp-translation {
		color: var(--color-muted);
		font-style: italic;
	}
	/* ⚠️ 44x44 is the POINT, not the full width. The button used to span the row
	   for an easy tap target; inline it keeps the same 44px height and takes a
	   44px floor on width, so the target survives the compaction intact — only
	   the 316px of empty button either side of the glyph is given back. Shrinking
	   below 44 in either axis is what would actually cost something. */
	.key-phrases-list .seek-btn {
		width: auto;
		min-width: 44px;
		margin-top: 0;
		min-height: 44px;
	}
	.scene-header {
		margin: 1.25rem 0 0.5rem;
		padding: 0.45rem 0.75rem;
		font-size: 0.82rem;
		font-weight: 600;
		letter-spacing: 0.02em;
		color: var(--color-primary, #2563eb);
		background: rgba(37, 99, 235, 0.08);
		border-left: 3px solid var(--color-primary, #2563eb);
		border-radius: 0 4px 4px 0;
		text-transform: uppercase;
	}
	.scene-header:first-of-type {
		margin-top: 0.5rem;
	}
	.dialogue-line.active-line {
		background: rgba(37, 99, 235, 0.06);
		padding-left: 0.5rem;
		border-radius: 0 4px 4px 0;
		position: relative;
	}
	.dialogue-line.active-line::before {
		content: '';
		position: absolute;
		left: 0;
		top: 0;
		bottom: 0;
		width: 3px;
		background: var(--color-primary, #2563eb);
		border-radius: 0 4px 4px 0;
	}
	.key-phrases-list li.active-kp {
		background: rgba(37, 99, 235, 0.06);
		padding-left: 0.5rem;
		position: relative;
	}
	.key-phrases-list li.active-kp::before {
		content: '';
		position: absolute;
		left: 0;
		top: 0;
		bottom: 0;
		width: 3px;
		background: var(--color-primary, #2563eb);
	}
	.seek-btn {
		background: transparent;
		border: 1px solid var(--color-border);
		border-radius: 4px;
		cursor: pointer;
		font-size: 0.75rem;
		padding: 0.1rem 0.35rem;
		line-height: 1;
		color: var(--color-muted);
		transition: color 0.1s, border-color 0.1s;
		min-height: 28px;
	}
	.seek-btn:hover {
		color: var(--color-primary);
		border-color: var(--color-primary);
	}
	.dialogue-line {
		display: flex;
		/* Row on EVERY viewport, phones most of all. This used to be `column` with
		   a min-width:641px override flipping it to `row`, which had it backwards:
		   the wide screen got the compact layout and the narrow one spent a whole
		   row on a 1.4rem letter before the text started. Measured at 390x844 over
		   44 lines: 4495.5px of dialogue stacked, 2337.5px beside (-48%), document
		   6410px -> 4252px. */
		flex-direction: row;
		/* 0.35rem, not the 0.15rem the stack used: beside the chip that gap is the
		   only thing separating a pill from the first word, and 2.4px reads as
		   jammed. Costs 41px of the 2,199px the flip saves. `align-items` is free
		   either way — measured identical for stretch and baseline. */
		gap: 0.35rem;
		padding: 0.3rem 0;
		border-bottom: 1px solid var(--color-border);
		font-size: 0.95rem;
		line-height: 1.5;
	}
	.dialogue-line-body {
		flex: 1;
		min-width: 0;
	}
	.dialogue-role {
		color: var(--color-primary);
		min-width: unset;
		font-weight: 600;
		font-size: 0.85rem;
		padding-top: 0.1rem;
		flex-shrink: 0;
	}
	.dialogue-role-chip {
		display: inline-flex;
		align-items: center;
		justify-content: center;
		width: 1.4rem;
		height: 1.4rem;
		border-radius: var(--radius-pill);
		font-size: 0.75rem;
		font-weight: 700;
		line-height: 1;
		cursor: default;
	}
	.dialogue-role-chip.speaker-0 {
		background: color-mix(in srgb, var(--color-primary) 18%, transparent);
		color: var(--color-primary);
	}
	.dialogue-role-chip.speaker-1 {
		background: color-mix(in srgb, var(--color-brand) 18%, transparent);
		color: var(--color-brand);
	}
	.dialogue-role-chip.speaker-2 {
		background: color-mix(in srgb, var(--color-accent) 18%, transparent);
		color: var(--color-accent);
	}
	.dialogue-role-chip.speaker-3 {
		background: color-mix(in srgb, var(--color-secondary) 18%, transparent);
		color: var(--color-secondary);
	}
	/* A named character heads its turn, above the words (tunatale-h0q3.97): on
	   a phone a name beside every line would take a quarter of its width, where
	   the letter chip took 1.4rem. Same accent as the chips, as text. */
	.dialogue-speaker-name {
		display: block;
		font-size: 0.75rem;
		font-weight: 700;
		line-height: 1.3;
	}
	.dialogue-speaker-name.speaker-0 {
		color: var(--color-primary);
	}
	.dialogue-speaker-name.speaker-1 {
		color: var(--color-brand);
	}
	.dialogue-speaker-name.speaker-2 {
		color: var(--color-accent);
	}
	.dialogue-speaker-name.speaker-3 {
		color: var(--color-secondary);
	}
	/* The narrator is not a speaker: an outline in the muted text colour, so it
	   never reads as a fifth accent. */
	.dialogue-role-chip.narration {
		background: transparent;
		border: 1px solid color-mix(in srgb, var(--color-muted) 60%, transparent);
		color: var(--color-muted);
		font-style: italic;
	}
	.dialogue-words {
		display: block;
		/* 1.7, the density value (bd tunatale-yh47): the rails no longer occupy
		   the slot in the flex box — they are painted in each word's own
		   padding-bottom — so this leading is the ONLY space between a line of
		   text and the next. It must leave room for the 7px of padding the
		   painted word carries without letting a rail touch the next row's
		   text; the rails spec measures that clearance. */
		line-height: 1.7;
		user-select: text;
	}
	/* Interlinear L1 reads as a deliberate pair under the L2 line: indented and
	   accented so the eye groups it with the sentence above (cover-one-side). */
	.line-interlinear {
		margin-top: 0.2rem;
		padding-left: 0.6rem;
		border-left: 2px solid var(--color-border);
		color: var(--color-secondary, #5c6672);
		font-size: 0.9rem;
	}
	.collocation-span {
		/* Inline again (bd tunatale-yh47 density), so a phrase wraps like text:
		   the column-flex + child-rails stack of the element era is gone. The
		   rails live under the span as painted background layers — see
		   `.paint-rails` below — instead of as a second child row. */
		display: inline;
		cursor: pointer;
		border-radius: 4px;
		/* The faint NEUTRAL tint that marks a phrase in the text (bd
		   tunatale-yh47.5). `--phrase-tint` is theme-aware; it carries no band
		   colour, so it never reads as mastery. The 3px padding and its negative
		   margin cancel, so no word moves and no line wraps differently. */
		background-color: var(--phrase-tint);
		padding-left: 3px;
		padding-right: 3px;
		margin-left: -3px;
		margin-right: -3px;
		transition: background-color 0.1s;
	}
	/* The inner words flow inline and wrap like normal text inside the inline
	   span (which carries the phrase's painted rails). */
	.collocation-words {
		display: inline;
	}
	.collocation-span:hover {
		filter: brightness(0.95);
	}
	.collocation-span:focus-visible {
		outline: 2px solid var(--color-primary, #2563eb);
		outline-offset: 2px;
	}
	.coll-bg-ignored {
		background-color: rgba(156, 163, 175, 0.15);
		text-decoration: line-through;
	}
	/* While picking (bd tunatale-1409), the phrases on the line are greyed — they
	   are already taken, so they refuse the tap — and every word that can end the
	   phrase is outlined. `.word` is WordSpan's scoped class, hence :global. The
	   outline does not change layout, and the start word (word-selected) and the
	   words inside a phrase are excluded. */
	.dialogue-words.picking .collocation-span {
		opacity: 0.45;
	}
	.dialogue-words.picking :global(.word:not(.word-selected)) {
		outline: 1px dashed var(--color-muted);
		outline-offset: 1px;
	}
	.dialogue-words.picking :global(.collocation-words .word) {
		outline: none;
	}
	/* Twin rails — painted exactly like WordSpan's `.word` (same four layers,
	   same custom props), re-declared because Svelte scoping gives each
	   component its own hashed selectors. `box-decoration-break: clone` makes
	   a phrase that wraps across rows paint full rails at the end of one row
	   AND the start of the next. The neutral grey of a suspended/ignored span
	   is background-color, so it sits under these image layers and still shows. */
	.collocation-span.paint-rails,
	.legend-rail.paint-rails {
		padding-bottom: 7px;
		-webkit-box-decoration-break: clone;
		box-decoration-break: clone;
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
	/* A produce-only card (tunatale-v7c4.1): one bar in the place of both rails, so
	   it reads as whole and the line does not move. */
	.collocation-span.paint-rails.produce-only,
	.legend-rail.paint-rails.produce-only {
		background-image:
			linear-gradient(var(--rail-p-fill, transparent), var(--rail-p-fill, transparent)),
			var(--rail-p-track, var(--band-track, #e4e9e6));
		background-size:
			var(--rail-p-pct, 0%) 7px,
			100% 7px;
		background-position: left bottom 0;
	}
	.phrase-confirm-bar {
		display: flex;
		/* Wrap on narrow screens — preview + input + 3 buttons overflowed phones. */
		flex-wrap: wrap;
		align-items: center;
		gap: 0.5rem;
		padding: 0.4rem 0.75rem;
		margin: 0.25rem 0 0.5rem;
		background: rgba(99, 102, 241, 0.08);
		border: 1px solid rgba(99, 102, 241, 0.3);
		border-radius: 4px;
		font-size: 0.875rem;
	}
	.phrase-preview {
		font-weight: 500;
		color: var(--color-primary, #4f46e5);
		overflow-wrap: anywhere;
	}
	.phrase-picking-hint {
		color: var(--color-muted, #6b7280);
	}
	.phrase-picking-greyed {
		color: var(--color-muted, #6b7280);
		font-style: italic;
	}
	.phrase-translation-input {
		flex: 1 1 8rem;
		min-width: 0;
		border: 1px solid var(--color-border, #e5e7eb);
		border-radius: 3px;
		padding: 0.15rem 0.4rem;
		font-size: 0.85rem;
	}
	.phrase-translate-btn {
		padding: 0.2rem 0.4rem;
		background: transparent;
		border: 1px solid var(--color-border, #e5e7eb);
		border-radius: 3px;
		cursor: pointer;
		font-size: 0.85rem;
		line-height: 1;
	}
	.phrase-translate-btn:disabled {
		opacity: 0.5;
		cursor: not-allowed;
	}
	.confirm-create {
		padding: 0.2rem 0.6rem;
		background: var(--color-primary, #2563eb);
		color: var(--color-on-primary, #fff);
		border: none;
		border-radius: var(--radius-pill);
		cursor: pointer;
		font-size: 0.8rem;
	}
	.confirm-cancel {
		padding: 0.2rem 0.6rem;
		background: transparent;
		border: 1px solid var(--color-muted, #9ca3af);
		border-radius: var(--radius-pill);
		cursor: pointer;
		font-size: 0.8rem;
	}

	.cloze-notice {
		margin: 0.25rem 0 0.5rem;
		font-size: 0.85rem;
		color: var(--color-muted, #6b7280);
	}
	.phrase-error {
		color: var(--color-danger, #dc2626);
		font-size: 0.75rem;
		flex-basis: 100%;
	}

	@media (min-width: 641px) {
		.dialogue-line {
			/* Direction is no longer set here — row is the default now. Desktop only
			   widens the gutter, which it can afford. */
			gap: 0.75rem;
		}
		.dialogue-role {
			/* NO min-width. It was 6rem, sized for the raw voice id this column used
			   to show ("female-1", "male-1") — see 0999a35. The speaker CHIP replaced
			   that text in 3bc1250 and the column was never revisited, so a 1.4rem
			   chip sat in a 6rem slot and every line began ~5rem from its speaker.
			   Alignment does not need the min-width: every chip is exactly 1.4rem, so
			   the column is uniform on its own. */
			font-weight: 400;
		}
		.key-phrases-list li {
			/* Direction is no longer set here — row is the default now. Desktop
			   keeps its tighter gutter and the smaller pointer-sized target. */
			gap: 0;
			/* ⚠️ Explicitly restated, and it is load-bearing. The mobile rule now
			   sets `align-items: center`, which would inherit here and shrink the
			   desktop button from the row height to its declared `min-height`.
			   MEASURED: 23x38 -> 23x28 at 1280px, i.e. a 10px smaller click target
			   on a surface this change was not about. Row height is identical
			   either way, so the regression would have been invisible in a
			   height-only check — a stretch-vs-center control is what found it. */
			align-items: stretch;
		}
		.key-phrases-list .seek-btn {
			width: auto;
			min-width: 0;
			margin-top: 0;
			min-height: 28px;
		}
	}
</style>
