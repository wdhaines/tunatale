<script lang="ts">
	import { onDestroy, onMount, untrack } from 'svelte';
	import { api } from '#lib/api.js';
	import type { LessonAudio } from '#lib/api.js';
	import { maybePrefetchLesson } from '#lib/sw/prefetch.js';
	import type { NetworkInformationLike } from '#lib/sw/prefetch.js';
	import type { CacheStorageLike } from '#lib/sw/audio-cache.js';
	import { prefetchPrefStore } from '#lib/stores/prefetchPref.svelte.js';
	import { lessonPlayerPref, pillsForSection } from '#lib/stores/lessonPlayerPref.svelte.js';
	import { dialoguePasses, handsFreePassesPref, handsFreePref, lessonPasses, PASS_SECTION } from '#lib/stores/handsFreePref.svelte.js';
	import type { HandsFreeMode, HandsFreePass } from '#lib/stores/handsFreePref.svelte.js';
	import { playerCollapsedPref } from '#lib/stores/playerCollapsedPref.svelte.js';
	import type { EnglishMode } from '#lib/stores/lessonPlayerPref.svelte.js';
	import { createPlaybackController } from '#lib/playback/playbackController.svelte.js';
	import type { PlaybackController } from '#lib/playback/playbackController.svelte.js';
	import { captionBlurPref } from '#lib/stores/captionBlurPref.svelte.js';
	import { takeRoleEnglishPref } from '#lib/stores/takeRoleEnglishPref.svelte.js';
	import { takeRoleNamesPref } from '#lib/stores/takeRoleNamesPref.svelte.js';
	import { listenedStore } from '#lib/stores/listened.svelte.js';
	import { splitCaption, activeChunkIndex } from '#lib/captionChunks.js';
	import { captionKind, captionText, sectionLineParts, shownText } from '#lib/playback/sectionLine.js';
	import type { SectionType } from '#lib/sectionTypes.js';
	import { createWakeLock } from '#lib/voice/wakeLock.js';
	import { t } from '#lib/i18n/i18n.svelte.js';
	import type { MessageKey } from '#lib/i18n/i18n.svelte.js';
	import { speakerLabel } from '#lib/i18n/speakerLabel.js';
	import SettingChip from './SettingChip.svelte';

	interface Props {
		audio: LessonAudio;
		compact?: boolean;
		// Read's tab bar picks the part instead (tunatale-cs3p slice 3), so the
		// reader drops this row on Read; Listen always keeps it.
		phaseRow?: boolean;
		lessonTitle?: string;
		controller?: PlaybackController | null;
		/**
		 * Called when a hands-free run finishes its last pass. The player knows
		 * the run ended; only the PAGE knows what comes after this lesson (the
		 * next day, the next review session), so the decision lives there. Left
		 * unset, the run simply stops — which is the correct behaviour on the
		 * last item and on any page with no successor.
		 */
		onSequenceEnd?: () => void | Promise<unknown>;
		/** Listen plays the dialogue passes alone (tunatale-h0q3.120). */
		inDialogueRun?: boolean;
	}

	let {
		audio,
		compact = false,
		phaseRow = true,
		lessonTitle = '',
		controller = $bindable(null),
		onSequenceEnd,
		inDialogueRun = false
	}: Props = $props();

	// audio/lessonTitle are fixed for the life of an instance — the page recreates
	// the player via {#key audio.audio_id} — so snapshot them once at init.
	// untrack marks the initial-value reads as intentional (state_referenced_locally).
	const init = untrack(() => ({ audio, lessonTitle }));

	const hasCues =
		init.audio.cues !== null && init.audio.cues !== undefined && init.audio.cues.length > 0;

	// Track mode: the phase/enunciation model switches between per-section
	// tracks, which is only meaningful when every section row carries its own
	// cue manifest. Legacy lessons (rendered before per-section cues existed)
	// have cues on the full track only — they must stay on the legacy
	// full-lesson track, where subtitle + sentence nav keep working off the
	// full manifest. Switching them would strand playback on one cue-less
	// section (dead subtitle, dead ▶/nav, other sections unreachable).
	const hasSectionCues =
		init.audio.sections.length > 0 && init.audio.sections.every((s) => (s.cues?.length ?? 0) > 0);
	const trackMode = hasCues && hasSectionCues;

	// Declared above the controller because the controller needs trackMode: a
	// lesson rendered since tunatale-guzo.3 has NO full-lesson file, so handing
	// the controller that URL would have it set a src that 404s. In track mode
	// the player passes null and `applyTrack` supplies a section instead —
	// before onMount, nothing plays. A legacy lesson still has its full file
	// and keeps it. All three read only `init.audio`, which is why the move is
	// free.
	const ctrl = createPlaybackController({
		lessonId: init.audio.lesson_id,
		lessonTitle: init.lessonTitle || init.audio.lesson_id,
		audioUrl: trackMode ? null : api.audioUrl(init.audio.audio_id),
		audio: init.audio,
		// Without this, selectTrack falls back to identity and sets audioEl.src to
		// a bare section id — a broken relative URL that never loads.
		sectionUrl: (id) => api.audioUrl(id),
		// Read through the closure rather than captured: `onSequenceEnd` is a
		// prop, and the controller is built once at init, so capturing the value
		// here would freeze whatever the first render passed.
		onHandsFreeEnd: () => onSequenceEnd?.()
	});

	controller = ctrl;

	const sectionTypes = new Set(init.audio.sections.map((s) => s.section_type));
	const hasAllSections =
		sectionTypes.has('key_phrases') &&
		sectionTypes.has('natural_speed') &&
		sectionTypes.has('translated') &&
		sectionTypes.has('slow_speed') &&
		sectionTypes.has('slow_translated');
	// English-first audio only exists on lessons re-rendered after it was added.
	// When absent, the English cycle skips the en_first state (off ↔ l2_first)
	// so the button never selects a missing track.
	const hasEnFirst =
		sectionTypes.has('en_translated') && sectionTypes.has('slow_en_translated');
	// The affix drill (bd tunatale-ve4p.5). A lesson that has one gets a third
	// phase; a lesson that is ONLY a drill (a grammar lesson) has nothing to
	// switch between, so the phase row is not drawn at all.
	const hasDrill = sectionTypes.has('affix_drill');
	const drillOnly = hasDrill && sectionTypes.size === 1;

	// --- Take a Role (tunatale-h0q3.88) ---
	// One take_role track per (character, cue form), in the backend's rotation
	// order: most lines first. Which character plays is the lesson's study count
	// mod the number of characters, so each study of the lesson takes the next
	// part (owner, 2026-12-06); a tap on the Role chip moves on for this sitting
	// and is not remembered. The English chip picks the cue form and is its own
	// preference (takeRoleEnglishPref).
	const roleOrder = [
		...new Set(
			init.audio.sections
				.filter((s) => s.section_type === 'take_role' && s.role)
				.sort((a, b) => a.section_index - b.section_index)
				.map((s) => s.role as string)
		)
	];
	const hasRole = roleOrder.length > 0;
	// A Take a Role lesson (tunatale-h0q3.110) is the learner's turns alone: it
	// always sits on the Role tab, and like a drill lesson draws no phase row.
	const roleOnly = hasRole && sectionTypes.size === 1;
	// The character a tap chose, for this sitting; null follows the rotation.
	let rolePicked: string | null = $state(null);
	let roleEnglishCue = $state(false);
	// The Names chip (tunatale-h0q3.92): on by default and remembered. It takes
	// effect only on a lesson rendered with names tracks; on one rendered before
	// them it would match no track, so the plain one plays and the chip is hidden.
	const hasNamesTracks = init.audio.sections.some((s) => s.section_type === 'take_role' && !!s.names);
	let roleNamesWanted = $state(true);
	const roleNames = $derived(hasNamesTracks && roleNamesWanted);
	// Studies since the lesson got its Role tracks: a lesson given them in place keeps
	// its id, and its earlier studies must not move the first play off the biggest
	// part (tunatale-h0q3.92). Never below 0: a count not hydrated yet reads 0.
	function roleStudies(): number {
		const offset = init.audio.role_rotation_offset ?? 0;
		return Math.max(0, listenedStore.count(init.audio.lesson_id) - offset);
	}

	const activeRole = $derived(
		rolePicked ??
			(hasRole ? roleOrder[roleStudies() % roleOrder.length] : null)
	);

	// What selectTrack('take_role') plays, the hands-free advance included. The
	// study count can arrive after mount (the layout hydrates it), so a change of
	// the default while a take-a-role track is loaded reselects it: the chip and
	// the track must not name two characters (review of PR #520, R3).
	$effect(() => {
		const role = activeRole;
		ctrl.setRoleTrack(
			role,
			untrack(() => roleEnglishCue),
			untrack(() => roleNames)
		);
		// A tap selects its own track (onRoleClick); only a moved default reselects here.
		if (untrack(() => rolePicked === null && ctrl.activeSectionType === 'take_role'))
			untrack(() => applyTrack());
	});

	function onRoleClick() {
		rolePicked = roleOrder[(roleOrder.indexOf(activeRole!) + 1) % roleOrder.length];
		ctrl.setRoleTrack(activeRole, roleEnglishCue, roleNames);
		applyTrack();
	}

	function onRoleEnglishClick() {
		roleEnglishCue = !roleEnglishCue;
		takeRoleEnglishPref.set(roleEnglishCue ? 'before' : 'off');
		ctrl.setRoleTrack(activeRole, roleEnglishCue, roleNames);
		applyTrack();
	}

	function onRoleNamesClick() {
		roleNamesWanted = !roleNamesWanted;
		takeRoleNamesPref.set(roleNamesWanted ? 'on' : 'off');
		ctrl.setRoleTrack(activeRole, roleEnglishCue, roleNames);
		applyTrack();
	}

	// --- Phase / Enunciation / English state ---

	const PHASES = ['key_phrases', 'dialogue', 'drill', 'role'] as const;
	type Phase = (typeof PHASES)[number];

	interface EnunciationOption {
		level: string;
		label?: string;
		labelKey?: MessageKey;
		titleKey: MessageKey;
		rate: number;
	}

	// `label` must fit a quarter of the settings row on a 375px phone (~55px of
	// text — see .controls-row), which "Enunciated" (75px) and "Enun 0.9×" (68px)
	// did not. The chip's "Speed" field label supplies the noun, so the slowed
	// levels read "Speed 0.9×"; `title` keeps the full name on hover.
	const ENUNCIATION_OPTIONS = [
		{
			level: 'natural',
			labelKey: 'lessonPlayer.speed.natural',
			titleKey: 'lessonPlayer.speed.naturalTitle',
			rate: 1.0
		},
		{
			level: 'enunciated',
			labelKey: 'lessonPlayer.speed.short',
			titleKey: 'lessonPlayer.speed.enunciatedTitle',
			rate: 1.0
		},
		{
			level: 'enunciated_0.9',
			label: '0.9×',
			titleKey: 'lessonPlayer.speed.x09Title',
			rate: 0.9
		},
		{
			level: 'enunciated_0.8',
			label: '0.8×',
			titleKey: 'lessonPlayer.speed.x08Title',
			rate: 0.8
		}
	] satisfies readonly EnunciationOption[];

	function resolveSectionType(phase: Phase, enunLevel: string, engMode: EnglishMode): SectionType {
		if (phase === 'key_phrases') return 'key_phrases';
		if (phase === 'drill') return 'affix_drill';
		// Read never plays a take-a-role track: it has no Role tab to say so
		// (review of PR #520, R4). The dialogue plays instead.
		if (phase === 'role') return compact ? 'natural_speed' : 'take_role';
		const natural = enunLevel === 'natural';
		if (engMode === 'off') return natural ? 'natural_speed' : 'slow_speed';
		if (engMode === 'l2_first') return natural ? 'translated' : 'slow_translated';
		return natural ? 'en_translated' : 'slow_en_translated'; // en_first
	}

	// Value shown in the English setting chip; the chip's "English" field label
	// supplies the noun, so these are just the mode.
	const ENGLISH_LABELS: Record<EnglishMode, MessageKey> = {
		off: 'lessonPlayer.off',
		l2_first: 'lessonPlayer.english.after',
		en_first: 'lessonPlayer.english.before'
	};

	function resolveRate(enunLevel: string): number {
		const opt = ENUNCIATION_OPTIONS.find((o) => o.level === enunLevel);
		return opt?.rate ?? 1.0;
	}

	let phase: Phase = $state(roleOnly ? 'role' : 'dialogue');
	let enunLevel: string = $state('natural');
	let englishMode: EnglishMode = $state('off');

	// --- Caption blur state ---
	// The reveal is scoped to the whole LINE (cue), not the currently-showing
	// chunk. Clicking unblurs every segment of the speaker's line and it stays
	// unblurred as the audio moves through the line's chunks (and its trailing
	// gap — currentCue holds the last-started cue until the next one begins).
	// It re-blurs only when a genuinely new line starts, so you get a fresh
	// listen-first attempt per line instead of the caption snapping back on
	// every ~2s chunk boundary.
	let revealedCueIndex: number | null = $state(null);

	// --- Wake lock while hands-free is running ---
	// Hands-free plays on with nobody touching the phone, so the screen must not
	// sleep mid-run — that is the whole condition: Read suspends hands-free, so
	// the lock goes with it. It used to follow the Mic setting, which had
	// nothing else wired to it. The helper feature-detects navigator.wakeLock,
	// so browsers (and jsdom) without it no-op silently, and a rejected request
	// (document not visible) is swallowed rather than breaking playback.
	// onDestroy releases whatever a disable/re-enable race left behind.
	const wakeLock = createWakeLock();
	$effect(() => {
		void wakeLock.sync(handsFreeMode !== 'off' && !compact);
	});
	onDestroy(() => {
		wakeLock.release();
	});

	// --- Chunked caption state ---
	const captionChunks = $derived(ctrl.currentCue ? splitCaption(captionText(ctrl.currentCue)) : []);
	// A take-a-role cue's kind styles its caption apart from spoken lines (h0q3.104).
	const captionCueClass = $derived.by(() => {
		const kind = captionKind(ctrl.currentCue);
		return kind ? `cue-${kind}` : '';
	});
	// The separator is a value, not template text: Svelte trims whitespace at a block's edge.
	const SECTION_LINE_SEP = ' · ';
	const sectionLineText = $derived(sectionLineParts(ctrl.activeCues, ctrl.currentCue, ctrl.currentSectionTitle));
	const captionIdx = $derived(
		ctrl.currentCue
			? activeChunkIndex(captionChunks, ctrl.currentCue.start_ms, ctrl.currentCue.end_ms, ctrl.currentTime * 1000)
			: 0
	);
	const captionRevealed = $derived(
		ctrl.currentCue != null && revealedCueIndex === ctrl.currentCue.index
	);

	// Collapse is a READ-mode affordance: on Read the transcript is the content
	// and this card's height comes straight out of it. In Listen the player IS
	// the content, so the preference is ignored there rather than gutting it.
	// Gating the effect (not just the button) is what keeps a collapse chosen on
	// Read from following you into Listen.
	let collapsed = $derived(compact && playerCollapsedPref.collapsed);

	// Read is always natural speed with no spoken English (the user, 2026-10-07,
	// bd tunatale-685k). The stored Listen choice is not touched: these are what
	// PLAYS, enunLevel / englishMode are what is REMEMBERED.
	const effectiveEnun = $derived(compact ? 'natural' : enunLevel);
	const effectiveEnglish: EnglishMode = $derived(compact ? 'off' : englishMode);
	let selectedSectionType = $derived(resolveSectionType(phase, effectiveEnun, effectiveEnglish));
	let enunIndex = $derived(ENUNCIATION_OPTIONS.findIndex((o) => o.level === enunLevel));
	const enunValue = $derived.by(() => {
		const opt = ENUNCIATION_OPTIONS[enunIndex];
		return opt.labelKey ? t(opt.labelKey) : (opt.label ?? '');
	});

	function cycleEnunciation() {
		const nextIdx = (enunIndex + 1) % ENUNCIATION_OPTIONS.length;
		enunLevel = ENUNCIATION_OPTIONS[nextIdx].level;
	}

	function cycleEnglish() {
		const order: EnglishMode[] = hasEnFirst ? ['off', 'l2_first', 'en_first'] : ['off', 'l2_first'];
		const idx = order.indexOf(englishMode);
		englishMode = order[(idx + 1) % order.length];
	}

	// The lesson's FIRST section, in `audio.sections` order (lowest
	// section_index) — used only when the selection resolves to a section this
	// lesson does not have.
	function firstSectionType(): SectionType | null {
		const first = init.audio.sections.reduce<(typeof init.audio.sections)[number] | null>(
			(acc, s) => (acc === null || s.section_index < acc.section_index ? s : acc),
			null
		);
		// The API types section_type as plain string; the controller wants the
		// union, and an unrecognised value would be a section the controller
		// cannot select anyway.
		return (first?.section_type as SectionType | undefined) ?? null;
	}

	function applyTrack() {
		// selectTrack no-ops on a section the lesson lacks, which used to be
		// survivable: the player was still sitting on the full concatenated
		// track. It no longer is — tunatale-guzo.3 removed that file, and track
		// mode is handed a null audioUrl — so a no-op here would leave the
		// element with whatever src it had, which for a fresh mount is none at
		// all. Falling back to the first section keeps the invariant the hands-
		// free hand-off and the transport both depend on: in track mode there is
		// a SECTION src before anything can call play().
		//
		// The fallback lives HERE, not in selectTrack, because it is specific to
		// the phase/enunciation selection: the hands-free advance, prev, and
		// playRef all reach selectTrack too, and each has already chosen a
		// section from the ones the lesson HAS (nextPassAfter / findLast /
		// findCueInSection). A fallback inside selectTrack would silently
		// re-point those at the first section, which is a different bug.
		const type = targetTrack();
		if (type) {
			ctrl.selectTrack(type);
			ctrl.setEnunciationRate(resolveRate(effectiveEnun));
		}
	}

	/** The section applyTrack selects: the chosen one, or the first the lesson has (null: none). */
	function targetTrack(): string | null {
		return init.audio.sections.some((s) => s.section_type === selectedSectionType)
			? selectedSectionType
			: firstSectionType();
	}

	// The drill and the Role tab are never REMEMBERED as where to open. Most
	// lessons have neither, so a stored one would open the next lesson on its
	// first section instead of where the learner listens; the phase already in
	// storage is kept.
	function persistSelection() {
		lessonPlayerPref.set({
			phase: phase === 'drill' || phase === 'role' ? lessonPlayerPref.selection.phase : phase,
			enunciation: enunLevel,
			english: englishMode
		});
	}

	// Off -> On -> Repeat lesson -> Off. Toggling is a real user choice, so it
	// persists — that is what carries the mode across the navigation hands-free
	// performs at the end of a run.
	const HANDS_FREE_NEXT: Record<HandsFreeMode, HandsFreeMode> = { off: 'on', on: 'repeat', repeat: 'off' };
	const HANDS_FREE_LABELS: Record<HandsFreeMode, MessageKey> = {
		off: 'lessonPlayer.off',
		on: 'lessonPlayer.on',
		repeat: 'lessonPlayer.handsFree.repeat'
	};
	let handsFreeMode: HandsFreeMode = $state('off');

	function applyHandsFreeMode(mode: HandsFreeMode) {
		handsFreeMode = mode;
		syncEffectiveHandsFree();
	}

	// ONE place decides what reaches the controller. handsFreeMode is the
	// REMEMBERED mode in both modes; Read suspends hands-free (the user,
	// 2026-10-07: "ignored while in Read, setting kept"), so the effective
	// value is gated on !compact. Called after every change to handsFreeMode or
	// compact — never persisted (the chip tap writes handsFreePref itself).
	function syncEffectiveHandsFree() {
		ctrl.setHandsFree(handsFreeMode !== 'off' && !compact);
		ctrl.setRepeatLesson(handsFreeMode === 'repeat' && !compact);
	}

	function onHandsFreeClick() {
		const next = HANDS_FREE_NEXT[handsFreeMode];
		applyHandsFreeMode(next);
		handsFreePref.set(next);
	}

	// --- Which passes hands-free plays (tunatale-i3ds) ---
	// Long-press the chip (or right-click / the ContextMenu key) opens a small
	// popover of three checkboxes; a tap still cycles the mode. The press
	// handling is Tooltip.svelte's: the same 450 ms, the click a long-press
	// would fire is swallowed, and Android's long-press contextmenu with it.
	const PASS_LABELS: Record<HandsFreePass, MessageKey> = {
		natural: 'lessonPlayer.speed.natural',
		enunciated: 'lessonPlayer.speed.enunciatedTitle',
		english: 'lessonPlayer.english.label',
		role: 'lessonPlayer.role.pass'
	};
	const LONG_PRESS_MS = 450;
	const MOVE_CANCEL_PX = 10;
	let passesOpen = $state(false);
	let handsFreeChip: HTMLButtonElement | undefined = $state();
	let passesPopover: HTMLElement | undefined = $state();
	let hfPressTimer: ReturnType<typeof setTimeout> | null = null;
	let hfLongPressed = false;
	let hfPressX = 0;
	let hfPressY = 0;

	// The device's choice as this lesson reads it: Take a Role is offered only
	// where the lesson has it, and "at least one on" counts this lesson's passes.
	// In a dialogues-only run they are the dialogue's alone: a device that kept only
	// Take a Role on would otherwise leave the run nothing to play.
	const inRun = $derived(inDialogueRun && !compact);
	const passList: readonly HandsFreePass[] = $derived(
		inRun ? dialoguePasses((p) => sectionTypes.has(PASS_SECTION[p])) : lessonPasses(hasRole, roleOnly)
	);
	const passes = $derived(handsFreePassesPref.forLesson(passList));

	// The controller reads the set only when it advances, so a change never
	// interrupts the pass that is playing.
	$effect(() => {
		ctrl.setSkippedPasses(passes.skippedSections);
	});
	$effect(() => {
		ctrl.setDialogueRun(inRun);
	});

	let handsFreeChipTitle = $derived(
		t('lessonPlayer.handsFree.title') +
			(passes.anyOff
				? '\n' +
					t('lessonPlayer.handsFree.passesOff', {
						passes: passes.off.map((p) => t(PASS_LABELS[p])).join(', ')
					})
				: '')
	);

	function onHandsFreePressStart(e: PointerEvent) {
		if (e.button !== 0) return;
		hfPressX = e.clientX;
		hfPressY = e.clientY;
		hfLongPressed = false;
		hfPressTimer = setTimeout(() => {
			hfPressTimer = null;
			hfLongPressed = true;
			passesOpen = true;
		}, LONG_PRESS_MS);
	}

	function onHandsFreePressEnd() {
		if (hfPressTimer !== null) {
			clearTimeout(hfPressTimer);
			hfPressTimer = null;
		}
	}

	function onHandsFreePressMove(e: PointerEvent) {
		if (hfPressTimer === null) return;
		if (Math.abs(e.clientX - hfPressX) + Math.abs(e.clientY - hfPressY) > MOVE_CANCEL_PX) {
			onHandsFreePressEnd();
		}
	}

	function onHandsFreeContextMenu(e: Event) {
		e.preventDefault();
		passesOpen = true;
	}

	function suppressClickAfterHandsFreeLongPress(e: MouseEvent) {
		if (hfLongPressed) {
			e.stopPropagation();
			e.preventDefault();
			hfLongPressed = false;
		}
	}

	function closePasses() {
		passesOpen = false;
		handsFreeChip?.focus();
	}

	function onPassToggle(pass: HandsFreePass, e: Event) {
		const box = e.currentTarget as HTMLInputElement;
		// Refused only for the last pass on, whose box is disabled anyway.
		if (!passes.setOn(pass, box.checked)) box.checked = true;
	}

	$effect(() => {
		if (!passesOpen) return;
		passesPopover?.querySelector<HTMLInputElement>('input:not(:disabled)')?.focus();
		function onKey(e: KeyboardEvent) {
			if (e.key === 'Escape') closePasses();
		}
		function onOutside(e: PointerEvent) {
			const target = e.target as Node;
			if (passesPopover?.contains(target) || handsFreeChip?.contains(target)) return;
			closePasses();
		}
		document.addEventListener('keydown', onKey);
		document.addEventListener('pointerdown', onOutside);
		return () => {
			document.removeEventListener('keydown', onKey);
			document.removeEventListener('pointerdown', onOutside);
		};
	});

	function onPhaseClick(p: Phase) {
		phase = p;
		applyTrack();
		persistSelection();
	}

	function onEnunClick() {
		if (phase !== 'dialogue') return;
		cycleEnunciation();
		applyTrack();
		persistSelection();
	}

	function onEnglishClick() {
		if (phase !== 'dialogue') return;
		cycleEnglish();
		applyTrack();
		persistSelection();
	}

	function revealCaption() {
		revealedCueIndex = ctrl.currentCue?.index ?? null;
	}

	function onCaptionKeydown(e: KeyboardEvent) {
		if (e.key === 'Enter' || e.key === ' ') {
			e.preventDefault();
			revealCaption();
		}
	}

	// Mirror the pills onto whatever track is actually playing. A transcript ▶ tap
	// can switch the track from outside the player (e.g. a key-phrase ▶ while
	// Dialogue is selected); this keeps the phase/enunciation/English controls
	// truthful. Idempotent for the player's own clicks (they set the pills first,
	// then select the matching track).
	//
	// It also PERSISTS what it mirrored (tunatale-zz58) — otherwise a track
	// chosen by a transcript tap is shown on the pills and then forgotten, and
	// since tunatale-9idn made the saved position section-aware, the next mount
	// restores the stale section and correctly discards the position. The user
	// reads that as "it forgot my place".
	//
	// ⚠️ untrack() is load-bearing. This effect WRITES phase/enunLevel/
	// englishMode, and persistSelection() READS all three, so persisting
	// without untrack makes the effect depend on its own output. That does not
	// run away — the writes are idempotent, so it settles on a second pass —
	// but it settles by luck rather than by construction, and any future change
	// that makes the mirror non-idempotent turns it into a real cycle
	// (effect_update_depth_exceeded). Measured 2026-08-28: 2 localStorage
	// writes per track change without untrack, 1 with. The write-count test
	// pins the 1.
	let mounted = false;
	$effect(() => {
		// enunLevel is read through untrack because this effect also WRITES it:
		// the slow_* mirror needs to know whether an enunciated rate is already
		// chosen (keep it) or the pill sits on Natural (promote it). Tracking it
		// would make the effect depend on its own output — the cycle the untrack
		// note below is about, reached from the read side instead of the write
		// side. Only activeSectionType drives this effect.
		const p = pillsForSection(
			ctrl.activeSectionType,
			untrack(() => enunLevel)
		);
		if (p.phase !== undefined) phase = p.phase;
		// In Read the playing track is natural_speed — a consequence of being in
		// Read, not a choice the learner made. Mirroring its Speed/English onto
		// the pills would overwrite the remembered Listen preference with
		// Natural / Off and then persist it; the guards "leaves Listen's choice
		// in storage exactly as it was" and "a track picked from the transcript
		// moves the phase, never the stored Speed or English" exist to catch
		// that. The phase, which Read still shows, is a real choice in both
		// modes, so it mirrors in both. compact is read through untrack: the
		// mode switch that flips it is the compact effect's job, and this
		// effect must not re-run mid-switch while the old natural_speed track
		// is still playing — with the gate open that would clobber the stored
		// Speed/English before applyTrack re-applies them.
		if (!untrack(() => compact)) {
			if (p.enunciation !== undefined) enunLevel = p.enunciation;
			if (p.english !== undefined) englishMode = p.english;
		}
		// Merging with the CURRENT pill values, not with p, is what preserves
		// the fields a section type cannot carry — pillsForSection omits the
		// enunciation LEVEL for the slow_* sections, and both level and English
		// for key_phrases.
		// ⚠️ NOT while hands-free is driving. The mirror exists to follow a track
		// the USER chose from outside the player; a hands-free advance is the
		// player moving itself, and persisting it saved "English: After" as a
		// preference nobody picked — which then opened the NEXT lesson in a mode
		// nobody picked. The pills still follow (the chip must stay truthful);
		// only the write is suppressed.
		// handsFree is read untracked, so turning hands-free OFF does not re-run
		// this and save the track the run reached: toggling stays put now
		// (2026-09-29), and only the user's own chip taps are a preference.
		if (mounted && !untrack(() => ctrl.handsFree)) untrack(() => persistSelection());
	});

	// Read ↔ Listen changes what PLAYS (the effective Speed/English), so a mode
	// switch on an already-mounted player re-applies the track. The first pass
	// is skipped: onMount applies the track for the starting mode, and this must
	// not race it. It never persists — switching modes is not a preference
	// change; only chip taps and the mirror above write. `mounted` is plain
	// state set in onMount, so `compact` is this effect's only dependency.
	let appliedCompact = untrack(() => compact);
	$effect(() => {
		const next = compact;
		if (next === appliedCompact) return;
		appliedCompact = next;
		if (!mounted || !trackMode) return;
		// A switch that keeps the same recording keeps the exact place in it: a
		// reselect reloads the file and lands on the current cue's START, and a
		// tap during that reload acts on a stale position. A drill-only lesson
		// plays one recording on both sides (tunatale-cs3p slice 3, L3). The
		// controller's Speed is still set as applyTrack would set it.
		untrack(() => {
			if (ctrl.activeSectionType === targetTrack()) ctrl.setEnunciationRate(resolveRate(effectiveEnun));
			else applyTrack();
		});
		untrack(() => syncEffectiveHandsFree());
	});

	// --- Prefetch section URLs ---

	function computePrefetchUrls(
		sections: {
			audio_id: string;
			section_type: string;
			role?: string | null;
			english_cue?: boolean | null;
			names?: boolean | null;
		}[],
		fullAudioId: string,
		trackMode: boolean,
		phase: Phase,
		enunLevel: string,
		englishMode: EnglishMode,
		currentEnunIndex: number,
	): string[] {
		if (!trackMode) {
			return [api.audioUrl(fullAudioId)];
		}
		const byType = new Map(
			sections
				.filter(
					(s) =>
						s.section_type !== 'take_role' ||
						(s.role === activeRole &&
							!!s.english_cue === roleEnglishCue &&
							!!s.names === roleNames)
				)
				.map((s) => [s.section_type, s.audio_id])
		);
		const currentType = resolveSectionType(phase, enunLevel, englishMode);
		const currentUrl = currentType ? byType.get(currentType) : undefined;
		// Resolved section missing. This used to prefetch the full track, because
		// the player was left sitting on it. It is not any more: a render no
		// longer produces a full-lesson file (tunatale-guzo.3), so that URL is a
		// 404 and prefetching it would warm nothing. applyTrack selects the
		// lesson's first section here, which is not prefetched either — the next
		// selection re-runs this.
		if (!currentUrl) return [];

		const nextIdx = (currentEnunIndex + 1) % ENUNCIATION_OPTIONS.length;
		const nextType = resolveSectionType(phase, ENUNCIATION_OPTIONS[nextIdx].level, englishMode);
		const nextUrl = nextType && nextType !== currentType ? byType.get(nextType) : undefined;

		const urls = [api.audioUrl(currentUrl)];
		if (nextUrl) urls.push(api.audioUrl(nextUrl));
		return urls;
	}

	function formatTime(s: number): string {
		const m = Math.floor(s / 60);
		const sec = Math.floor(s % 60);
		return `${m}:${sec.toString().padStart(2, '0')}`;
	}

	onMount(() => {
		captionBlurPref.init();
		playerCollapsedPref.init();

		// Seed the persisted phase/enunciation/English selection and make it
		// effective. Gated on trackMode: without per-section cues the phase
		// model doesn't apply, so we leave the legacy full-lesson track in
		// place. A persisted selection naming a section this lesson lacks
		// falls back to its first section inside applyTrack — it cannot fall
		// back to the full track any more, there being no full track
		// (tunatale-guzo.3).
		if (trackMode) {
			takeRoleEnglishPref.init();
			roleEnglishCue = takeRoleEnglishPref.englishCue;
			takeRoleNamesPref.init();
			roleNamesWanted = takeRoleNamesPref.names;
			ctrl.setRoleTrack(activeRole, roleEnglishCue, roleNames);
			lessonPlayerPref.init();
			const sel = lessonPlayerPref.selection;
			phase = roleOnly ? 'role' : sel.phase;
			enunLevel = sel.enunciation;
			englishMode = sel.english;
			applyTrack();

			handsFreePref.init();
			// Consumed unconditionally — a baton left lying around would fire on
			// some later, unrelated mount. What it STARTS, though, runs only in
			// Listen: Read suspends hands-free (the user, 2026-10-07), so a
			// hand-off arriving there is used up and starts nothing.
			const handedOff = handsFreePref.consumeHandoff();
			if (handsFreePref.enabled) applyHandsFreeMode(handsFreePref.mode);
			if (inRun && (handedOff || ctrl.resumeSection === null)) {
				// A run opens a dialogue at its first dialogue pass, never at the key
				// phrases or the saved selection. A reload keeps its place, below.
				ctrl.restartSequence(handedOff && handsFreePref.enabled);
			} else if (handsFreePref.enabled) {
				if (!compact) {
					if (handedOff) {
						// Arrived because the previous item's sequence finished: start
						// this one at the top of the sequence, not on the pass that
						// happened to end. Deliberately not persisted — see the mirror.
						phase = roleOnly ? 'role' : 'key_phrases';
						applyTrack();
						ctrl.play();
					} else if (ctrl.resumeSection !== null && ctrl.resumeSection !== ctrl.activeSectionType) {
						// A restart mid-run: resume the pass it was on. Hands-free never
						// persists the track it advances to, so the saved selection applied
						// above is the ENTRY track, and the resume's section disagrees with
						// it on every hands-free restart — which the controller reads as a
						// stale offset and discards, landing on Natural at 0 (tunatale-muff).
						// Selected AFTER hands-free is on, so the mirror does not persist it.
						// The resume's section is applied directly rather than through
						// applyTrack, so it is NOT covered by the first-section
						// fallback: a resume naming a section this lesson lacks
						// no-ops, and the track applyTrack already selected stands.
						ctrl.selectTrack(ctrl.resumeSection, null, true);
					}
				}
			}
		}

		// The mirror $effect above must not persist during its first run, which
		// happens before onMount seeds from storage — writing the defaults then
		// would clobber the user's persisted selection. From here on, the effect
		// may persist a mirrored selection the way a pill click would.
		mounted = true;

		const nav = navigator as Navigator & { connection?: NetworkInformationLike };
		const urls = computePrefetchUrls(
			init.audio.sections,
			init.audio.audio_id,
			trackMode,
			phase,
			enunLevel,
			englishMode,
			enunIndex,
		);
		void maybePrefetchLesson(urls, {
			enabled: prefetchPrefStore.enabled,
			connection: nav.connection,
			caches: (globalThis as { caches?: CacheStorageLike }).caches,
			fetch
		});

		return () => {
			ctrl.destroy();
			// The binding is NOT released here; LessonReader does that when there
			// is no player. On a lesson-to-lesson navigation its {#key} builds the
			// next player before this cleanup runs, so the binding already holds
			// THAT player's controller, and nulling it hid every transcript ▶
			// until a reload. Nor can this cleanup tell whose it is: a teardown
			// reads state as it was BEFORE the change that triggered it, and the
			// binding holds a state proxy, never `ctrl` itself.
		};
	});
</script>

<section class="player" class:compact>

	<!-- NOT gated on `collapsed`: this row is the only way to move between Key
	     Phrases and Dialogue, so collapsing it would strand the reader in
	     whichever half they were already in. Space is never worth removing the
	     only route somewhere. -->
	{#if trackMode && !drillOnly && !roleOnly && (phaseRow || !compact)}
		<div class="phase-row">
			<button
				class="phase-btn tap"
				class:active={phase === 'key_phrases'}
				onclick={() => onPhaseClick('key_phrases')}
			>{t('lessonPlayer.keyPhrases')}</button>
			<button
				class="phase-btn tap"
				class:active={phase === 'dialogue'}
				onclick={() => onPhaseClick('dialogue')}
			>{t('lessonPlayer.dialogue')}</button>
			{#if hasDrill}
				<button
					class="phase-btn tap"
					class:active={phase === 'drill'}
					onclick={() => onPhaseClick('drill')}
				>{t('lessonPlayer.drill')}</button>
			{/if}
			{#if hasRole}
				<button
					class="phase-btn tap"
					class:active={phase === 'role'}
					onclick={() => onPhaseClick('role')}
				>{t('lessonPlayer.role')}</button>
			{/if}
		</div>
	{/if}

	<!-- What is playing, by name: "Drill 1 of 2 · Nia siya dinhi." (tunatale-cs3p
	     slice 4, the owner's one approved change to Listen). Text only, never a
	     control. Read omits it: the transcript says where you are there. -->
	{#if hasCues && !compact && sectionLineText}
		<!-- A drill's model sentence is its answer pattern: blurred with the
		     captions, never in a title (a tooltip would read it out). -->
		<div class="section-line">{sectionLineText.head}{#if sectionLineText.label}{SECTION_LINE_SEP}<span
					class="drill-label"
					class:blurred={sectionLineText.sentence && captionBlurPref.enabled}
				>{sectionLineText.label}</span>{/if}</div>
	{/if}

	{#if collapsed}
		<!-- Collapsed: ONE row instead of two. transport (44px) + scrubber (38px)
		     was the largest remaining block in the card, and a collapsed player
		     does not need the ±10s pair — the scrubber seeks, and the sentence
		     row that does the fine navigation is hidden here anyway. Play/pause
		     and seeking both stay reachable, which is the contract. -->
		<div class="compact-bar">
			<button class="ctrl-btn play-btn compact-play" onclick={() => ctrl.togglePlay()} title={ctrl.playing ? t('lessonPlayer.pause') : t('lessonPlayer.play')}>
				{#if ctrl.playing}
					<svg viewBox="0 0 16 16" width="1em" height="1em" style="vertical-align:middle"><rect x="3" y="2" width="4" height="12" rx="1" fill="currentColor"/><rect x="9" y="2" width="4" height="12" rx="1" fill="currentColor"/></svg>
				{:else}
					<svg viewBox="0 0 16 16" width="1em" height="1em" style="vertical-align:middle"><polygon points="4,2 14,8 4,14" fill="currentColor"/></svg>
				{/if}
			</button>
			<input
				type="range"
				min={0}
				max={ctrl.duration || 1}
				step={0.1}
				value={ctrl.currentTime}
				oninput={(e) => ctrl.seekTo(parseFloat((e.target as HTMLInputElement).value))}
				class="scrubber"
				aria-label={t('lessonPlayer.seek')}
			/>
			<span class="compact-time">{formatTime(ctrl.currentTime)} / {formatTime(ctrl.duration)}</span>
		</div>
	{:else}
	<div class="transport-row">
		<button class="ctrl-btn" onclick={() => ctrl.seekBy(-10)} title={t('lessonPlayer.rewind10s')}>
			<svg viewBox="0 0 16 16" width="1em" height="1em" style="vertical-align:middle"><polygon points="12,2 4,8 12,14" fill="currentColor"/></svg>10s
		</button>
		<button class="ctrl-btn play-btn" onclick={() => ctrl.togglePlay()} title={ctrl.playing ? t('lessonPlayer.pause') : t('lessonPlayer.play')}>
			{#if ctrl.playing}
				<svg viewBox="0 0 16 16" width="1.1em" height="1.1em" style="vertical-align:middle"><rect x="3" y="2" width="4" height="12" rx="1" fill="currentColor"/><rect x="9" y="2" width="4" height="12" rx="1" fill="currentColor"/></svg>
			{:else}
				<svg viewBox="0 0 16 16" width="1.1em" height="1.1em" style="vertical-align:middle"><polygon points="4,2 14,8 4,14" fill="currentColor"/></svg>
			{/if}
		</button>
		<button class="ctrl-btn" onclick={() => ctrl.seekBy(10)} title={t('lessonPlayer.forward10s')}>
			10s<svg viewBox="0 0 16 16" width="1em" height="1em" style="vertical-align:middle"><polygon points="4,2 12,8 4,14" fill="currentColor"/></svg>
		</button>
	</div>

	{#if hasCues && !collapsed}
		<div class="sentence-row">
			<!-- Icon-only step buttons, Repeat keeps its word: five labelled buttons
			     overflow a 412px Android screen (measured, tunatale-0w2w). The
			     aria-label carries the name the text used to. -->
			<button class="ctrl-btn small icon-only tap" onclick={() => ctrl.restartSection()} title={t('lessonPlayer.restartSection')} aria-label={t('lessonPlayer.restartSection')}>
				<svg viewBox="0 0 16 16" width="1em" height="1em" style="vertical-align:middle" aria-hidden="true"><rect x="2" y="2" width="2" height="12" rx="1" fill="currentColor"/><polygon points="14,2 6,8 14,14" fill="currentColor"/></svg>
			</button>
			<button class="ctrl-btn small icon-only tap" onclick={() => ctrl.prevCue()} title={t('lessonPlayer.previousSentence')} aria-label={t('lessonPlayer.previousSentence')}>
				<svg viewBox="0 0 16 16" width="1em" height="1em" style="vertical-align:middle" aria-hidden="true"><polygon points="12,2 4,8 12,14" fill="currentColor"/></svg>
			</button>
			<button
				class="ctrl-btn small tap"
				class:active={ctrl.repeatLatched}
				aria-pressed={ctrl.repeatLatched}
				onclick={() => ctrl.toggleRepeatLatch()}
				title={t('lessonPlayer.repeatCurrent')}
			>
				{t('lessonPlayer.repeat')}
				<svg viewBox="0 0 16 16" width="1em" height="1em" style="vertical-align:middle"><path d="M4 8a4 4 0 0 1 7.5-2L10 8h3V4l-1 1a5 5 0 0 0-9 3h1zm8 0a4 4 0 0 1-7.5 2L6 8H3v4l1-1a5 5 0 0 0 9-3h-1z" fill="currentColor"/></svg>
			</button>
			<button class="ctrl-btn small icon-only tap" onclick={() => ctrl.nextCue()} title={t('lessonPlayer.nextSentence')} aria-label={t('lessonPlayer.nextSentence')}>
				<svg viewBox="0 0 16 16" width="1em" height="1em" style="vertical-align:middle" aria-hidden="true"><polygon points="4,2 12,8 4,14" fill="currentColor"/></svg>
			</button>
			<button
				class="ctrl-btn small icon-only tap"
				onclick={() => ctrl.nextSectionAction()}
				title={t('lessonPlayer.nextSection')}
				aria-label={t('lessonPlayer.nextSection')}
				disabled={!ctrl.hasNextSection}
			>
				<svg viewBox="0 0 16 16" width="1em" height="1em" style="vertical-align:middle" aria-hidden="true"><polygon points="2,2 10,8 2,14" fill="currentColor"/><rect x="12" y="2" width="2" height="12" rx="1" fill="currentColor"/></svg>
			</button>
		</div>
	{/if}

	<div class="scrubber-row">
		<input
			type="range"
			min={0}
			max={ctrl.duration || 1}
			step={0.1}
			value={ctrl.currentTime}
			oninput={(e) => ctrl.seekTo(parseFloat((e.target as HTMLInputElement).value))}
			class="scrubber"
		/>
		<div class="time-labels">
			<span>{formatTime(ctrl.currentTime)}</span>
			<span>{formatTime(ctrl.duration)}</span>
		</div>
	</div>
	{/if}

	{#if hasCues && !compact}
		<!-- Independent setting chips (field:value), NOT a segmented pick-one:
		     the phase row above owns the segmented look. Each chip toggles on its
		     own; the accent (.active) marks a non-default value. -->
		<div class="controls-row">
			{#if trackMode && phase === 'role'}
				<SettingChip
					class="role-btn"
					active={false}
					onclick={onRoleClick}
					title={t('lessonPlayer.role.title')}
					label={t('lessonPlayer.role')}
					value={activeRole ? speakerLabel(activeRole) : ''}
				/>
				<SettingChip
					class="role-english-btn"
					active={roleEnglishCue}
					onclick={onRoleEnglishClick}
					title={t('lessonPlayer.role.englishTitle')}
					label={t('lessonPlayer.english.label')}
					value={t(roleEnglishCue ? 'lessonPlayer.english.before' : 'lessonPlayer.off')}
				/>
				{#if hasNamesTracks}
					<SettingChip
						class="role-names-btn"
						active={!roleNames}
						onclick={onRoleNamesClick}
						title={t('lessonPlayer.role.namesTitle')}
						label={t('lessonPlayer.role.names')}
						value={t(roleNames ? 'lessonPlayer.on' : 'lessonPlayer.off')}
					/>
				{/if}
			{:else if trackMode && hasAllSections}
				<SettingChip
					class="enunciation-btn"
					active={enunLevel !== 'natural'}
					onclick={onEnunClick}
					disabled={phase !== 'dialogue'}
					title={t(ENUNCIATION_OPTIONS[enunIndex].titleKey)}
					label={t('lessonPlayer.speed.label')}
					value={enunValue}
				/>
				<SettingChip
					class="english-btn"
					active={englishMode !== 'off'}
					onclick={onEnglishClick}
					disabled={phase !== 'dialogue'}
					label={t('lessonPlayer.english.label')}
					value={t(ENGLISH_LABELS[englishMode])}
				/>
			{/if}
			<SettingChip
				class="caption-blur-btn"
				active={!captionBlurPref.enabled}
				aria-pressed={captionBlurPref.enabled}
				onclick={() => captionBlurPref.set(!captionBlurPref.enabled)}
				label={t('lessonPlayer.captions.label')}
				value={captionBlurPref.enabled ? t('lessonPlayer.captions.blurred') : t('lessonPlayer.captions.visible')}
			/>
			<!-- Hands-free: whether the lesson plays on by itself when a track
			     ends (Off / On / Repeat lesson). Reading while listening was the
			     user's call (2026-09-29), but the 2026-10-07 decision pulled the
			     chip from Read with the rest of the controls row: hands-free is
			     suspended there, not shown. The headphone marker + dashed
			     treatment set it apart from the track chips. -->
			<button
				class="hands-free-toggle"
				aria-pressed={handsFreeMode !== 'off'}
				aria-haspopup="dialog"
				aria-expanded={passesOpen}
				title={handsFreeChipTitle}
				bind:this={handsFreeChip}
				data-own-long-press
				onclick={onHandsFreeClick}
				onclickcapture={suppressClickAfterHandsFreeLongPress}
				onpointerdown={onHandsFreePressStart}
				onpointerup={onHandsFreePressEnd}
				onpointercancel={onHandsFreePressEnd}
				onpointerleave={onHandsFreePressEnd}
				onpointermove={onHandsFreePressMove}
				oncontextmenu={onHandsFreeContextMenu}
			>
				{#if passes.anyOff}
					<span class="passes-dot" aria-hidden="true"></span>
				{/if}
				<span class="chip-label">
					<svg viewBox="0 0 16 16" width="0.85em" height="0.85em" style="vertical-align:-1px"><path d="M8 1.5a5.5 5.5 0 0 0-5.5 5.5v3.5a1.5 1.5 0 0 0 1.5 1.5h1v-4h-2V7a5 5 0 0 1 10 0v2h-2v4h1a1.5 1.5 0 0 0 1.5-1.5V7A5.5 5.5 0 0 0 8 1.5z" fill="currentColor"/></svg>
					{t('lessonPlayer.handsFree.label')}
				</span>
				<span class="chip-value">{t(HANDS_FREE_LABELS[handsFreeMode])}</span>
			</button>
			{#if passesOpen}
				<div
					class="hands-free-passes"
					role="dialog"
					aria-label={t('lessonPlayer.handsFree.passesTitle')}
					bind:this={passesPopover}
				>
					<div class="passes-title">{t('lessonPlayer.handsFree.passesTitle')}</div>
					{#each passList as pass (pass)}
						<label class="passes-row">
							<input
								type="checkbox"
								checked={passes.isOn(pass)}
								disabled={passes.onlyOneOn && passes.isOn(pass)}
								onchange={(e) => onPassToggle(pass, e)}
							/>
							{t(PASS_LABELS[pass])}
						</label>
					{/each}
					{#if !inRun}
						<p class="passes-note">{t('lessonPlayer.handsFree.passesAlways')}</p>
					{/if}
					{#if passes.onlyOneOn}
						<p class="passes-note">{t('lessonPlayer.handsFree.passesOneOn')}</p>
					{/if}
				</div>
			{/if}
		</div>
	{/if}

	{#if hasCues && !compact}
		<!-- Subtitle sits BELOW the controls: the player is a sticky header, so the
		     line reads nearest the content. Compact (Read mode) omits it — the
		     synced transcript is the subtitle there. -->
		{#if captionBlurPref.enabled}
			<button
				class="current-line blurred {captionCueClass}"
				class:revealed={captionRevealed}
				title={shownText(ctrl.currentCue)}
				onclick={revealCaption}
				onkeydown={onCaptionKeydown}
			>
				{captionChunks[captionIdx] ?? ''}
			</button>
		{:else}
			<div class="current-line {captionCueClass}" title={shownText(ctrl.currentCue)}>
				{captionChunks[captionIdx] ?? ''}
			</div>
		{/if}
	{/if}

</section>

<style>
	.player {
		display: flex;
		flex-direction: column;
		gap: 0.75rem;
	}
	/* Five stacked rows at 0.75rem spend 48px on gaps alone. On a phone that is
	   the difference between the transcript starting on-screen and not. */
	@media (max-width: 430px) {
		.player {
			gap: 0.5rem;
		}
	}

	.section-line {
		font-size: 0.85rem;
		color: var(--color-muted);
		overflow-wrap: anywhere;
	}
	.drill-label.blurred {
		filter: blur(5px);
		user-select: none;
	}

	.current-line {
		font-size: 1.3rem;
		font-weight: 700;
		line-height: 1.4;
		padding: 0.5rem 0;
		border: none;
		background: none;
		text-align: left;
		width: 100%;
		cursor: default;
		/* Movie-caption line breaks: when a chunk needs two lines, split them
		   evenly instead of filling line 1 and orphaning the last word. */
		text-wrap: balance;
	}
	/* Take-a-role cue kinds (h0q3.104, owner's option B): a name and the
	   narrator's directions sit smaller and muted under the spoken line's size;
	   your turn's name in the primary colour. */
	.current-line.cue-name,
	.current-line.cue-your-turn,
	.current-line.cue-direction {
		font-size: 1rem;
	}
	.current-line.cue-name {
		color: var(--color-muted);
		font-weight: 600;
	}
	.current-line.cue-your-turn {
		color: var(--color-primary);
	}
	.current-line.cue-direction {
		color: var(--color-muted);
		font-weight: 500;
		font-style: italic;
	}
	.current-line.blurred {
		filter: blur(8px);
		cursor: pointer;
		user-select: none;
	}
	.current-line.revealed {
		filter: none;
		cursor: default;
	}
	.transport-row {
		display: flex;
		justify-content: center;
		gap: 0.5rem;
	}
	/* One row: play, scrubber, and a single time readout. The scrubber flexes so
	   the bar fills the card at any width. */
	.compact-bar {
		display: flex;
		align-items: center;
		gap: 0.6rem;
	}
	.compact-bar .scrubber {
		flex: 1;
		min-width: 0;
	}
	/* .play-btn is `flex: 1` in the full transport row, where it SHOULD dominate.
	   In the compact bar the scrubber is the thing that wants the width, so the
	   growth is switched off here — otherwise the button takes a third of the bar
	   and the scrubber ends up too short to seek accurately. */
	.compact-play {
		flex: 0 0 auto;
		min-width: 3.25rem;
		padding: 0.5rem 0.9rem;
	}
	.compact-time {
		flex: 0 0 auto;
		font-size: 0.78rem;
		color: var(--color-muted);
		font-variant-numeric: tabular-nums;
		white-space: nowrap;
	}
	.ctrl-btn {
		min-width: 48px;
		min-height: 44px;
		white-space: nowrap;
		padding: 0.5rem 0.75rem;
		background: var(--color-surface-2);
		color: var(--color-text);
		border: none;
		border-radius: var(--radius-pill, 999px);
		font-size: 0.85rem;
		font-weight: 600;
		cursor: pointer;
		transition: background 0.15s ease;
	}
	/* Real hover devices only. A tap leaves :hover stuck on Android, and this
	   paints exactly what .active paints, so a RELEASED Repeat kept looking
	   engaged and the user's "turn it off" tap re-engaged it (tunatale-b2mn). */
	@media (hover: hover) {
		.ctrl-btn:hover {
			background: var(--color-primary);
			color: var(--color-on-primary);
		}
	}
	/* Disabled Section ▶ at the last section: read-only surface, no pointer —
	   beats the :hover rule above on the specificity tie (0,2,0 vs 0,1,1). */
	.ctrl-btn:disabled {
		opacity: 0.4;
		cursor: default;
		background: var(--color-surface-2);
		color: var(--color-text);
	}
	/* Engaged Repeat latch: held in the primary colour so the loop state stays
	   visible when not hovering, mirroring the phase pills' .active treatment. */
	.ctrl-btn.active {
		background: var(--color-primary);
		color: var(--color-on-primary);
	}
	/* Play/pause is the primary control: let it grow to fill whatever the two
	   fixed-width 10s buttons leave, so it's the biggest tap target in the row. */
	.play-btn {
		flex: 1;
		min-width: 56px;
		font-size: 1.2rem;
		background: var(--color-primary);
		color: var(--color-on-primary);
	}
	.small {
		min-width: 0;
		min-height: 36px;
		padding: 0.35rem 0.65rem;
		font-size: 0.8rem;
	}
	/* Icon-only step buttons keep a finger-sized target: the glyph alone would
	   shrink them to ~29px, small for a tap while driving. */
	.sentence-row .icon-only {
		min-width: 2.5rem;
	}
	.sentence-row {
		display: flex;
		justify-content: center;
		align-items: center;
		gap: 0.4rem;
		flex-wrap: wrap;
	}
	/* The hardware-key skip control: a dashed chip so it reads as "settings for
	   the physical ⏮⏭ buttons", distinct from both the filled transport pills
	   and the solid-outline audio setting chips beside it. Sized like the other
	   setting chips it now sits among. */
	.hands-free-toggle {
		display: flex;
		flex-direction: column;
		align-items: flex-start;
		gap: 0.05rem;
		flex: 0 1 calc((100% - (var(--chip-cols) - 1) * var(--chip-gap)) / var(--chip-cols));
		min-width: 0;
		max-width: 9rem;
		min-height: 44px;
		padding: 0.3rem 0.5rem;
		background: transparent;
		color: var(--color-text);
		border: 1px dashed var(--color-border, #ddd);
		border-radius: 10px;
		cursor: pointer;
		transition: border-color 0.15s ease, background 0.15s ease;
	}
	.hands-free-toggle {
		position: relative;
	}
	/* A pass is off (i3ds). A dot, not text: "Repeat · 2/3" truncated to
	   "Repe…" at 360 px, the dot keeps the chip row on one line. */
	.passes-dot {
		position: absolute;
		top: 4px;
		right: 4px;
		width: 7px;
		height: 7px;
		border-radius: 50%;
		background: var(--color-primary);
	}
	.hands-free-passes {
		position: absolute;
		top: calc(100% + 4px);
		right: 0;
		z-index: 20;
		min-width: 13rem;
		max-width: calc(100vw - 1rem);
		padding: 0.6rem 0.75rem;
		background: var(--color-surface, var(--color-bg, #fff));
		color: var(--color-text);
		border: 1px solid var(--color-border, #ddd);
		border-radius: 10px;
		box-shadow: 0 6px 20px rgb(0 0 0 / 0.18);
		text-align: left;
	}
	.passes-title {
		font-weight: 600;
		margin-bottom: 0.2rem;
	}
	.passes-row {
		display: flex;
		align-items: center;
		gap: 0.6rem;
		min-height: 40px;
		cursor: pointer;
	}
	.passes-row input {
		width: 1.15rem;
		height: 1.15rem;
		accent-color: var(--color-primary);
	}
	.passes-row:has(input:disabled) {
		cursor: default;
		opacity: 0.7;
	}
	.passes-note {
		margin: 0.3rem 0 0;
		font-size: 0.8rem;
		color: var(--color-muted);
	}
	.hands-free-toggle .chip-label {
		display: inline-flex;
		align-items: center;
		gap: 0.25rem;
		/* A button centres its text; the label's second line would sit off to
		   the right of the first. */
		text-align: left;
	}
	.hands-free-toggle:hover {
		border-color: var(--color-muted);
	}
	.hands-free-toggle[aria-pressed="true"] {
		border-color: var(--color-primary);
		border-style: solid;
		background: color-mix(in srgb, var(--color-primary) 10%, transparent);
	}
	.hands-free-toggle[aria-pressed="true"] .chip-value {
		color: var(--color-primary);
	}
	.scrubber-row {
		display: flex;
		flex-direction: column;
		gap: 0.2rem;
	}
	.scrubber {
		width: 100%;
		cursor: pointer;
	}
	/* A taller thing to grab on a phone, in the place the thin one had (tunatale-kmln). */
	@media (pointer: coarse) {
		.scrubber {
			position: relative; /* over the time labels it now reaches */
			height: 2.25rem;
			margin-block: calc((1rem - 2.25rem) / 2 + 2px); /* 2px: the browser's own */
		}
	}
	.time-labels {
		display: flex;
		justify-content: space-between;
		font-size: 0.75rem;
		color: var(--color-muted);
	}
	.phase-row {
		display: flex;
		justify-content: center;
		background: var(--color-surface-2);
		border-radius: var(--radius-pill, 999px);
		padding: 3px;
		gap: 2px;
	}
	.phase-btn {
		flex: 1;
		padding: 0.4rem 0.8rem;
		border: none;
		border-radius: var(--radius-pill, 999px);
		background: transparent;
		color: var(--color-muted);
		font-size: 0.85rem;
		font-weight: 600;
		cursor: pointer;
		transition: background 0.15s ease, color 0.15s ease;
	}
	.phase-btn.active {
		background: var(--color-primary);
		color: var(--color-on-primary);
	}
	.phase-btn:hover:not(.active) {
		color: var(--color-text);
	}
	/* Independent setting chips — deliberately NOT the segmented-pill look of
	   .phase-row (that's a pick-one). Each is its own outlined field:value tile
	   so three unrelated settings don't read as one control. */
	/* Every setting chip gets an equal share of the row, whatever its value
	   says. Sized by content (the old `flex: 1` with the default min-width:auto),
	   a chip widened when its value did: on a 375px phone "Enunciated" pushed
	   Mic onto the second row, and "Enun 0.9×" wrapped inside its own chip —
	   every tap on Speed reflowed the header. Values must therefore fit the
	   share, not the other way round; the ellipsis is a backstop, not a layout. */
	.controls-row {
		position: relative;
		--chip-cols: 4;
		--chip-gap: 0.4rem;
		--setting-chip-flex: 0 1 calc((100% - (var(--chip-cols) - 1) * var(--chip-gap)) / var(--chip-cols));
		--setting-chip-justify: space-between;
		display: flex;
		justify-content: center;
		flex-wrap: wrap;
		gap: 0.5rem var(--chip-gap);
	}
	/* "Hands-free" needs two label lines in a quarter of a phone's width, so the
	   row's values sit on the chips' bottom edge: one baseline across all four
	   whatever a label takes. */
	.controls-row > button {
		justify-content: space-between;
	}
	/* The Role chip names a character, and Wolff's run long (Doktor Fernandez,
	   The woman at the door): the name takes up to two lines in its quarter,
	   and the chip is always two lines tall, so tapping through the cast never
	   moves the row (owner 2026-12-10, option A of tunatale-h0q3.101's follow-up).
	   A one-line name stays on the row's baseline: the value sits at the bottom. */
	.controls-row > :global(.role-btn) {
		/* "Fernandez" is 71px bold on macOS; the quarter's content box at 412px is 66px
		   with the shared 0.5rem padding and 74px with this. A narrower phone,
		   or a longer word, still ends in an ellipsis: the owner's accepted cost. */
		--setting-chip-pad-inline: 0.25rem;
		min-height: calc(0.6rem * 1.25 + 0.05rem + 2 * 1.1 * 0.85rem + 0.6rem + 2px);
	}
	.controls-row > :global(.role-btn .chip-value) {
		white-space: normal;
		text-align: start;
		display: -webkit-box;
		-webkit-box-orient: vertical;
		-webkit-line-clamp: 2;
		line-clamp: 2;
	}
	/* Below ~360px four shares are too narrow for "Natural": stack 2×2 rather
	   than cut a value off. */
	@media (max-width: 359px) {
		.controls-row {
			--chip-cols: 2;
		}
	}
	.chip-label {
		font-size: 0.6rem;
		font-weight: 700;
		text-transform: uppercase;
		letter-spacing: 0.05em;
		color: var(--color-muted);
	}
	.chip-value {
		font-size: 0.85rem;
		font-weight: 700;
		line-height: 1.1;
		max-width: 100%;
		white-space: nowrap;
		overflow: hidden;
		text-overflow: ellipsis;
	}
	/* Keep the transport pills on one tidy line down to small phones:
	   never let a label wrap inside its pill, and tighten spacing instead. */
	@media (max-width: 430px) {
		.transport-row {
			gap: 0.35rem;
		}
		.controls-row {
			--chip-gap: 0.3rem;
			/* A quarter of a 360px phone's row leaves ~51px for text at desktop
			   padding — less than "CAPTIONS" needs. Buy it back from the gutters. */
			--setting-chip-pad-inline: 0.4rem;
			--setting-chip-label-spacing: 0.02em;
		}
		.ctrl-btn {
			padding: 0.5rem 0.6rem;
			font-size: 0.8rem;
		}
		/* The sentence row (four icon buttons around Repeat) must fit one line;
		   tests/lesson-header-layout.spec.ts measures it down to 320px. */
		.sentence-row {
			gap: 0.3rem;
			flex-wrap: nowrap;
		}
		.sentence-row .small {
			padding: 0.35rem 0.4rem;
			font-size: 0.75rem;
			white-space: nowrap;
		}
	}
</style>
