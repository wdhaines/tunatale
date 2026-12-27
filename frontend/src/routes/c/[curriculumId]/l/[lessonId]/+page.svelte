<script lang="ts">
	import { gradeHref } from '#lib/grading/grade.js';
	import Banner from '#lib/components/Banner.svelte';
	import { onDestroy, onMount, untrack } from 'svelte';
	import { goto, refreshAll } from '$app/navigation';
	import { api } from '#lib/api.js';
	import type { LessonAudio, TranscriptData, PeerSyncResult, DayProgress } from '#lib/api.js';
	import { listenedStore } from '#lib/stores/listened.svelte.js';
	import { handsFreePref } from '#lib/stores/handsFreePref.svelte.js';
	import { mediaTrace } from '#lib/mediaTrace.js';
	import { courseDays, downloadAhead, lessonWhenReady, networkBack, openWith } from '#lib/lessonKeep.js';
	import type { RunPlace } from '#lib/playback/dialogueRun.js';
	import { dialogueRun } from '#lib/stores/dialogueRun.svelte.js';
	import { lessonSidePref } from '#lib/stores/lessonSidePref.svelte.js';
	import DialogueRunLine from '#lib/components/DialogueRunLine.svelte';
	import LessonPlayer from '#lib/components/LessonPlayer.svelte';
	import type { PlaybackController } from '#lib/playback/playbackController.svelte.js';
	import Transcript from '#lib/components/Transcript.svelte';
	import { syncStore } from '#lib/stores/sync.svelte.js';
	import { queueStatsStore } from '#lib/stores/queueStats.svelte.js';
	import { createReadingActions } from '#lib/reading/readingActions.svelte.js';
	import LessonReader from '#lib/components/LessonReader.svelte';
	import PagerBand from '#lib/components/PagerBand.svelte';
	import MasteryLine from '#lib/components/MasteryLine.svelte';
	import ListenActions from '#lib/components/ListenActions.svelte';
	import { pipelineStore } from '#lib/stores/pipeline.svelte.js';
	import { rateLimitStore } from '#lib/stores/rateLimit.svelte.js';
	import RateLimitWidget from '#lib/components/RateLimitWidget.svelte';
	import AudioDownloads from '#lib/components/AudioDownloads.svelte';
	import RerenderAudio from '#lib/components/RerenderAudio.svelte';
	import LessonSourcePanel from '#lib/components/LessonSourcePanel.svelte';
	import { lessonMastery, masteryColor } from '#lib/mastery.js';
	import Tooltip from '#lib/components/Tooltip.svelte';
	import { confirmDialog } from '#lib/components/ConfirmDialog.svelte';
	import { t } from '#lib/i18n/i18n.svelte.js';
	import Skeleton from '#lib/components/Skeleton.svelte';
	import { isDrillOnly, isRoleOnly } from '#lib/lessonKind.js';
	import type { PageData } from './$types';

	let { data }: { data: PageData } = $props();


	// untrack: intentionally snapshot load data as mutable local state
	let audio: LessonAudio | null = $state(untrack(() => data.audio));
	// The lesson opened before its audio list had answered (tunatale-xnv9.16).
	let audioPending = $state(untrack(() => data.audioLate !== undefined));
	let transcript: TranscriptData | null = $state(untrack(() => data.transcript));
	// Starts true when load didn't supply a transcript (production: we fetch it
	// client-side below) so the section shows the spinner from first paint.
	let transcriptLoading = $state(untrack(() => data.transcript === null));

	// ONE binding for the reading actions. The accessors are created once — which
	// also means the reading tests exercise the very same closures the page uses,
	// rather than each page carrying its own copy.
	const contentBinding = {
		get contentId() {
			return data.lesson.id;
		},
		get languageCode() {
			return data.lesson.language_code;
		},
		getTranscript: () => transcript,
		setTranscript: (t: TranscriptData) => {
			transcript = t;
		},
		setError: (m: string) => {
			error = m;
		}
	};

	const reading = createReadingActions(contentBinding);
	let audioLoading = $state(false);
	// Stays true from the Regenerate click until the pipeline lands the new lesson
	// (navigate) or fails — NOT just for the brief regenerateDay request, so the
	// button stays disabled while the background job runs.
	let regenerating = $state(false);
	// No confirm dialog: unlike a rewrite, regloss keeps the story (handleRegloss).
	let reglossing = $state(false);
	let syncStatus = $state('');
	let error = $state('');
	let confirmingDeleteDay = $state(false);
	let deletingDay = $state(false);
	let showRegenHelp = $state(false);

	let playbackController = $state<PlaybackController | null>(null);

	// The player card sticks below the layout's sticky nav; measure the nav so
	// the offset tracks its real (wrap-dependent) height.
	let navHeight = $state(0);
	function measureNav() {
		navHeight = document.querySelector('.global-nav')?.clientHeight ?? 0;
	}
	onMount(measureNav);

	// What the Lesson tools fold shows is asked for once it opens on this lesson, and kept
	// when it closes again. Asked for with the lesson, it made the transcript wait five
	// times as long, for a fold that is hardly ever opened (tunatale-xnv9.19).
	let toolsOpen = $state(false);
	let toolsOpenedOn = $state('');
	const toolsWanted = $derived(toolsOpen || toolsOpenedOn === data.lesson.id);
	function noteTools(e: Event) {
		toolsOpen = (e.currentTarget as HTMLDetailsElement).open;
		toolsOpenedOn = data.lesson.id;
	}

	// Seed the LLM quota chip so it isn't empty when the user comes to regenerate; the
	// pipeline poll (pipelineStore) keeps it fresh during the run.
	$effect(() => {
		if (toolsWanted) void rateLimitStore.ensureFresh();
	});


	// `lesson.day` is the stable key and goes gappy as days are deleted; the plan's
	// position is what the day picker shows, so label with that. Falls back to the
	// key for a lesson whose day is no longer in the plan (deleted in another tab).
	let dayPosition = $derived(
		data.curriculum.days.find((d) => d.day === data.lesson.day)?.position ?? data.lesson.day
	);

	// Prev/next links need the day→lesson map, which `data.curriculum.days`
	// (day + position) does not carry — it comes from the progress endpoint
	// (DayProgress: day + position + lesson_id). onMount, not $effect, is
	// deliberate: prev/next navigation stays inside one curriculum, so the map
	// does not need to refetch per lesson.
	let dayLessons: DayProgress[] = $state([]);
	let pagerState = $state<'loading' | 'loaded' | 'failed'>('loading');
	let listLanded!: () => void;
	const listLands = new Promise<void>((resolve) => (listLanded = resolve));
	// The list, whenever it lands: one that took longer than anybody waited is as good.
	function takeDays(days: DayProgress[]) {
		dayLessons = days;
		pagerState = 'loaded';
		listLanded();
	}
	const haveList = () => pagerState === 'loaded';
	const askDays = () => courseDays(data.curriculum.id, takeDays);
	async function loadPager() {
		try {
			const days = await askDays();
			if (days) return takeDays(days);
		} catch {
			// Said below, as for no answer.
		}
		// A failed side fetch must never blank the lesson over the nav links, so
		// it says so in the pager's own band and does NOT set `error`. A list that
		// the end of a run found meanwhile stands.
		if (!haveList()) pagerState = 'failed';
	}
	onMount(loadPager);

	// Order by position (the plan's display order), not array order and not by
	// `day` — day is the stable key and goes gappy when days are deleted.
	const orderedLessons = $derived([...dayLessons].sort((a, b) => a.position - b.position));
	const currentIndex = $derived(orderedLessons.findIndex((d) => d.day === data.lesson.day));
	const prevLesson = $derived(currentIndex > 0 ? orderedLessons[currentIndex - 1] : null);
	const nextLesson = $derived(
		currentIndex >= 0 && currentIndex < orderedLessons.length - 1
			? orderedLessons[currentIndex + 1]
			: null
	);

	// --- A dialogues-only run (tunatale-h0q3.120) ---
	// This lesson's place in the run, when the run is what opened it; any other
	// lesson ends the run. Asked once per lesson and before the player mounts,
	// which opens differently in a run. Held here rather than read off the store:
	// the store moves on to the next dialogue while this page is still up.
	let runPlace = $state<RunPlace | null>(null);
	$effect.pre(() => {
		const course = data.curriculum.id;
		const day = data.lesson.day;
		void data.lesson.id;
		untrack(() => {
			runPlace = dialogueRun.arrive(course, day);
		});
	});

	// A hand-off waits for the server before it navigates. Ask for this before the
	// wait and call it after: false when the learner has gone somewhere else, or
	// plays this lesson again, meanwhile, which the hand-off must not undo.
	let destroyed = false;
	onDestroy(() => (destroyed = true));
	let waitingForNetwork = $state(false);
	let handOff = 0;
	$effect(() => {
		if (!playbackController?.playing) return;
		callOff();
	});
	function callOff() {
		handOff++;
		waitingForNetwork = false;
	}
	function stayedHere(): () => boolean {
		const lessonId = data.lesson.id;
		const mine = ++handOff;
		return () => !destroyed && data.lesson.id === lessonId && mine === handOff;
	}

	// A lesson that cannot open and play yet, for want of a network, is waited for
	// here: opened, it would be an error page in silence (tunatale-h0q3.124). The
	// player's silent sound goes on meanwhile, so the phone keeps the session.
	function waitsFor(what: string) {
		if (!waitingForNetwork) mediaTrace(`handoff:no-network to=${what}`);
		waitingForNetwork = true;
	}
	const untilItOpens = (lessonId: string, inRun: boolean, here: () => boolean) =>
		lessonWhenReady(data.curriculum.id, lessonId, inRun, here, () => waitsFor(lessonId));

	async function onDialogueEnd(from: RunPlace) {
		const here = stayedHere();
		const course = data.curriculum.id;
		await dialogueRun.refresh(course);
		// Play everything, tapped during the wait, has taken this lesson out of the run.
		if (!here() || runPlace !== from) {
			mediaTrace(`handoff:left run round=${from.round} day=${from.day}`);
			return;
		}
		const next = dialogueRun.next(course, from);
		if (!next) {
			waitingForNetwork = false;
			mediaTrace(`handoff:none run round=${from.round} day=${from.day}`);
			return;
		}
		const to = dialogueRun.lessonOf(course, next);
		const answers = to === data.lesson.id ? null : await untilItOpens(to, true, here);
		if (!here() || runPlace !== from) {
			mediaTrace(`handoff:left run round=${from.round} day=${from.day}`);
			return;
		}
		// Only now: until it opens, this is still the dialogue the run is on.
		dialogueRun.moveTo(course, next);
		mediaTrace(`handoff:goto to=${to} run round=${next.round} day=${next.day}`);
		waitingForNetwork = false;
		if (to === data.lesson.id) {
			// The only dialogue there is: going to the page you are on remounts nothing.
			runPlace = next;
			playbackController?.restartSequence();
			return;
		}
		openWith(to, answers!);
		handsFreePref.armHandoff();
		await goto(`/c/${course}/l/${to}`);
	}

	// While hands-free plays, fetch what it will play next: the rest of this lesson and
	// the next one, so a signal lost on the way stops neither (tunatale-h0q3.125).
	$effect(() => {
		if (!audio || !playbackController?.playing || !playbackController.handsFree) return;
		const pass = playbackController.activeSectionType; // each pass tries again what the last could not fetch
		const course = data.curriculum.id;
		let next = nextLesson?.lesson_id ?? null;
		if (runPlace) {
			const place = dialogueRun.next(course, runPlace);
			next = place && dialogueRun.lessonOf(course, place);
		}
		if (handsFreePref.repeat || next === data.lesson.id) next = null;
		void downloadAhead(course, audio, runPlace !== null, next, pass);
	});

	function playEverything() {
		dialogueRun.stop();
		runPlace = null;
		callOff(); // one still waiting for the network must not open the run's next dialogue
	}

	// A hands-free run that has played all of its passes carries on into the
	// next day, so a drive does not end at a lesson boundary. The baton is what
	// tells the arriving page to open at Key Phrases and start playing; without
	// it, that page would just sit there.
	//
	// No next day means the run stops here, which is the right end of a
	// curriculum — never a wrap back to day one.
	//
	// The map is re-read here rather than trusted from mount (tunatale-yoj4): a
	// mount fetch that failed left it empty, and a day generated since mount was
	// missing from it — both ended the run as if this were the last day, and said
	// nothing. A failed re-read keeps whatever mount had. Every outcome is written
	// to the on-device trace, because on a drive nobody sees the screen.
	async function onSequenceEnd() {
		// Read is not part of a run: its Section ▶ goes on to the next lesson, as ever.
		if (runPlace && lessonSidePref.get(data.lesson.id).mode === 'listen') return onDialogueEnd(runPlace);
		const here = stayedHere();
		const day = data.lesson.day;
		try {
			let days = await askDays();
			// With no list at all there is no next lesson to know of yet: that is waited for too.
			while (!days && !haveList() && here()) {
				waitsFor('the list of lessons');
				await Promise.race([listLands, networkBack()]);
				if (here() && !haveList()) days = await askDays();
			}
			if (days && here()) takeDays(days);
		} catch (err) {
			mediaTrace(`handoff:map-failed err=${String(err)}`);
		}
		if (!here()) {
			mediaTrace(`handoff:left day=${day}`);
			return;
		}
		const next = nextLesson;
		if (!next) {
			waitingForNetwork = false;
			mediaTrace(`handoff:none day=${data.lesson.day} known=${dayLessons.length}`);
			return;
		}
		const answers = await untilItOpens(next.lesson_id, false, here);
		if (!answers || !here()) {
			mediaTrace(`handoff:left day=${day}`);
			return;
		}
		waitingForNetwork = false;
		mediaTrace(`handoff:goto to=${next.lesson_id}`);
		openWith(next.lesson_id, answers);
		handsFreePref.armHandoff();
		// Awaited: the player keeps its keep-alive playing until this settles
		// (tunatale-74yt).
		await goto(`/c/${data.curriculum.id}/l/${next.lesson_id}`);
	}

	// SvelteKit reuses this component on same-route param changes (e.g. the
	// Regenerate button's goto, or lesson→lesson nav). The untracked local
	// copies above must follow `data` instead of staying frozen on the prior
	// lesson — otherwise audio/transcript show stale content after navigation.
	$effect(() => {
		audio = data.audio;
		const late = data.audioLate;
		audioPending = late !== undefined;
		void late?.then((landed) => {
			if (data.audioLate !== late) return; // another lesson by now
			audioPending = false;
			audio ??= landed;
		});
		// A hand-off to a lesson with no audio mounts no player to use the baton
		// up: left armed, it would start the next lesson opened by hand (tunatale-dstl).
		if (!data.audio) handsFreePref.consumeHandoff();
		// A render started on the previous lesson must not leave the new lesson's
		// Render button stuck on "Rendering…".
		audioLoading = false;
		waitingForNetwork = false;
		const provided = data.transcript;
		if (provided !== null) {
			// Supplied by load (or passed directly in a test) — render it as-is.
			transcript = provided;
			return;
		}
		// Not preloaded: fetch client-side so the lesson shell renders immediately
		// instead of blocking on the (classla-backed) transcript endpoint, which can
		// take many seconds on a cold backend. That latency means a lesson→lesson
		// navigation can outrun the fetch — drop responses for a lesson we've left,
		// or lesson A's late transcript would clobber lesson B's.
		transcript = null;
		error = '';
		void loadTranscript();
	});

	// A failure leaves no transcript, which the reader says where the words would
	// have been, with a retry (tunatale-xnv9.12).
	async function loadTranscript() {
		const lessonId = data.lesson.id;
		transcriptLoading = true;
		const lands = reading.beginRead();
		const t = await api.getTranscript(lessonId).catch(() => null);
		if (data.lesson.id !== lessonId) return;
		if (t && lands()) transcript = t;
		transcriptLoading = false;
	}

	async function handleRenderAudio() {
		// Rendering takes tens of seconds (full-lesson TTS); the user may navigate
		// to another lesson meanwhile. Everything after an await re-checks that
		// this lesson is still the one on screen before touching page state.
		const lessonId = data.lesson.id;
		audioLoading = true;
		error = '';
		try {
			const rendered = await api.renderAudio(lessonId);
			if (data.lesson.id !== lessonId) return;
			audio = rendered;
			const t = await api.getTranscript(lessonId);
			if (data.lesson.id !== lessonId) return;
			transcript = t;
		} catch (e) {
			if (data.lesson.id === lessonId) error = e instanceof Error ? e.message : String(e);
		} finally {
			if (data.lesson.id === lessonId) audioLoading = false;
		}
	}

	// A tools-menu re-render (tunatale-9paa) replaces the audio rows and moves
	// the re-rendered sections' cue timings, so the transcript is re-read too.
	// Same stale-lesson guard as handleRenderAudio: the render takes seconds.
	async function handleRerendered(rendered: LessonAudio, lessonId: string) {
		if (data.lesson.id !== lessonId) return;
		audio = rendered;
		const fresh = await api.getTranscript(lessonId).catch(() => null);
		if (fresh && data.lesson.id === lessonId) transcript = fresh;
	}

	// What the generating prompt asked this lesson to reuse, and what it actually
	// did. Hidden entirely when nothing was requested: most early lessons request
	// nothing, and an imported lesson with no recorded request is unmeasurable
	// rather than bad — a permanent "0 of 0" would read as a standing failure.
	const reviewRequested = $derived(data.lesson.review_requested ?? []);
	const reviewUsed = $derived(data.lesson.review_used ?? []);

	/**
	 * Re-run the gloss pass over this lesson's stored story.
	 *
	 * ⚠️ NOT Regenerate (`regenerateDay`). A rewrite replaces the dialogue (and
	 * mints a NEW lesson id via the greedy pipeline), which is not what a reader
	 * missing hover translations is asking for — they want the text they have,
	 * glossed. The route keeps the story and replaces only `dialogue_glosses`,
	 * keeping the id and the URL.
	 *
	 * No confirm dialog: unlike a rewrite this destroys nothing. The story, the
	 * cards and any rendered audio all survive.
	 */
	async function handleRegloss() {
		const lessonId = data.lesson.id;
		reglossing = true;
		error = '';
		try {
			await api.reglossLesson(lessonId);
			transcriptLoading = true;
			await refreshAll();
			const t = await api.getTranscript(lessonId).catch(() => null);
			if (data.lesson.id === lessonId) transcript = t;
		} catch (e) {
			if (data.lesson.id === lessonId) error = e instanceof Error ? e.message : String(e);
		} finally {
			if (data.lesson.id === lessonId) reglossing = false;
			if (data.lesson.id === lessonId) transcriptLoading = false;
		}
	}

	async function handleRegenerate() {
		const confirmed = await confirmDialog(t('lessonPage.confirmRegenerate', { position: dayPosition }));
		if (!confirmed) return;
		regenerating = true;
		error = '';
		try {
			// Route through the greedy pipeline (429 wait-and-retry, sticky-failed +
			// Retry, activity-log visibility) rather than the synchronous generate
			// endpoint, which escapes an unhandled LLMError on a 429. The pipeline mints
			// a NEW lesson id for this day; the follow-effect below navigates once ready.
			await api.regenerateDay(data.curriculum.id, data.lesson.day, 'WIDER');
		} catch (e) {
			error = e instanceof Error ? e.message : String(e);
			regenerating = false;
		}
	}

	// Two-click confirm (same pattern as the plan page's Reset chat button):
	// first click arms it, second click deletes. Deletes the day's lessons and
	// audio server-side; existing SRS/Anki cards are untouched. No renumbering.
	async function handleDeleteDay() {
		confirmingDeleteDay = false;
		deletingDay = true;
		error = '';
		try {
			await api.deleteCurriculumDay(data.curriculum.id, data.lesson.day);
			goto(`/c/${data.curriculum.id}`);
		} catch (e) {
			error = e instanceof Error ? e.message : String(e);
			deletingDay = false;
		}
	}

	function handleDeleteDayClick() {
		if (confirmingDeleteDay) {
			handleDeleteDay();
		} else {
			confirmingDeleteDay = true;
		}
	}

	function handleDeleteDayBlur() {
		confirmingDeleteDay = false;
	}

	// A sync changes per-word due/known states in the backend, but nothing else on
	// this page tracks that. Re-fetch the transcript so the rendered states reflect
	// the sync, and surface a short summary (SyncButton hides its own once a
	// callback is supplied).
	async function handleSyncResult() {
		syncStatus = t('lessonPage.synced');
		error = '';
		const lessonId = data.lesson.id;
		try {
			const t = await api.getTranscript(lessonId);
			if (data.lesson.id === lessonId) transcript = t;
		} catch (e) {
			if (data.lesson.id === lessonId) error = e instanceof Error ? e.message : String(e);
		}
	}

	// syncStore.lastResult is a session-lifetime singleton, so its PRESENCE is not
	// an event — it stays set for the rest of the session after one sync. Treating
	// it as an event meant every lesson opened afterwards re-announced "Synced
	// with AnkiWeb" under its title and fired a redundant transcript refetch.
	// Seed from the current value so a result that predates this mount counts as
	// already handled; plain `let`, not $state, or writing it would re-run us.
	let handledSyncResult: PeerSyncResult | null = syncStore.lastResult;
	$effect(() => {
		const result = syncStore.lastResult;
		if (result !== null && result !== handledSyncResult) {
			handledSyncResult = result;
			handleSyncResult();
		}
	});

	// Pipeline lifecycle: poll the render status while something here shows it or waits for
	// it: a lesson with no audio yet, the tools fold, a regeneration. Both are derived so
	// that the same course handed over again does not start the poll again.
	const courseId = $derived(data.curriculum.id);
	const followsPipeline = $derived(!audio || toolsWanted || regenerating);
	$effect(() => {
		if (!followsPipeline) return;
		pipelineStore.start(courseId);
		return () => pipelineStore.stop();
	});

	let thisDayPipeline = $derived.by(() => {
		if (!pipelineStore.status?.active) return null;
		return pipelineStore.status.days.find((d) => d.day === data.lesson.day) ?? null;
	});

	// Track this lesson's day record WITHOUT the active gate so we can detect
	// transitions (e.g. rendering→ready) even after the pipeline goes inactive.
	let pipelineDayRecord = $derived.by(() => {
		if (!pipelineStore.status) return null;
		return pipelineStore.status.days.find((d) => d.day === data.lesson.day) ?? null;
	});

	// Follow the regenerated day to its NEW lesson: navigate once the pipeline day
	// record reaches ready with a different lesson id. Gated on `regenerating` so
	// merely viewing an older version (whose latest lesson differs) never navigates.
	// A failed regen just drops the flag — the failure stays visible via regenStatus
	// and the curriculum page's sticky Retry.
	$effect(() => {
		if (!regenerating) return;
		const record = pipelineDayRecord;
		if (record === null) return;
		if (record.state === 'failed') {
			regenerating = false;
			return;
		}
		const newId = record.lesson_id;
		if (record.state === 'ready' && newId !== null && newId !== data.lesson.id) {
			regenerating = false;
			goto(`/c/${data.curriculum.id}/l/${newId}`);
		}
	});

	// The render-row pipeline badge only shows when audio is absent, but a regen
	// keeps the old audio on screen — so surface progress here as a colored state
	// pill + message: the live detail (e.g. the 429 "waiting Ns for rate-limit
	// window") while running, and the sticky error once the day fails.
	let regenStatus = $derived.by((): { state: string; message: string | null } | null => {
		const record = pipelineDayRecord;
		if (record === null) return null;
		if (record.state === 'failed') return { state: 'failed', message: record.error ?? t('lessonPage.regenerationFailed') };
		if (regenerating) return { state: record.state, message: record.detail };
		return null;
	});

	// Plain let (not $state): we only need to remember across effect runs, not
	// trigger a re-run when it changes.
	let prevPipelineDayState: string | null = null;

	$effect(() => {
		const record = pipelineDayRecord;
		const lessonId = data.lesson.id;

		if (record) {
			const prev = prevPipelineDayState;
			prevPipelineDayState = record.state;

			if (
				// Transition from a non-ready state to ready (pipeline just finished)
				(prev != null && prev !== 'ready' && record.state === 'ready') ||
				// Page loaded after pipeline already finished — audio still missing
				(prev == null && record.state === 'ready' && record.has_audio && !audio)
			) {
				api.getLessonAudio(lessonId)
					.then((a) => {
						if (data.lesson.id === lessonId) audio = a;
					})
					.catch((e) => {
						if (data.lesson.id === lessonId) error = e instanceof Error ? e.message : String(e);
					});
			}
		} else {
			prevPipelineDayState = null;
		}
	});



	// Fully acquired: no remaining candidates AND no words in the review queue
	// No "fully acquired" terminal state any more (dropped 2026-07-27). It was
	// `remaining_candidates === 0 && queueCount === 0` and swapped the listen
	// button for a DISABLED "✓ Listened (n×)". Once queueCount came to mean
	// "pending autogrades" rather than "the lesson's study queue", it hit 0
	// whenever a listen staged nothing — skipping every row, say — so the page
	// declared the lesson finished and locked the one control that re-listening
	// needs. The mastery line below already reports how well the lesson is
	// known; that is the honest signal, and the Grade pill stays a link.


	// ⚠️ ONE IMPLEMENTATION, SHARED WITH THE REVIEW-SESSION READER. These ~200
	// lines used to live here and were nearly copied into that page when its
	// transcript endpoint missed on a session id. Only the SOURCE differs
	// between the two — see #lib/reading/readingActions.svelte.ts.

</script>

<svelte:head><title>{data.lesson.title || t('lesson.pageTitle')} · TunaTale</title></svelte:head>

<svelte:window onresize={measureNav} />

<main>
	<!-- A lesson whose gloss pass came back empty. The pass degrades silently on
	     purpose (it keeps a story already paid for rather than 502ing), so this
	     banner is the only trace of a total loss, and it carries the repair.

	     ⚠️ `=== 0` and NOT a falsy check: null means a lesson stored before the
	     count existed; claiming its glosses are missing, or offering an LLM call
	     to "restore" them, would be a fabrication about every such lesson.

	     Was a muted line under the title plus a button in the collapsed tools
	     card, easy to miss for weeks (2026-09-29); now the shared Banner, like
	     the LLM-failure and preset-change banners.

	     A drill-only lesson stores 0 too, and there it means "no dialogue to
	     gloss" (ensure_dialogue_glosses returns before any call), not a loss: on
	     2026-11-24 all 19 banners on the live Cebuano instance were practice
	     lessons, with a Restore button offering an LLM call on nothing. -->
	{#if data.lesson.gloss_entry_count === 0 && !isDrillOnly(data.lesson) && !isRoleOnly(data.lesson)}
		<Banner
			tone="warning"
			actionLabel={t('lessonPage.restoreGlosses')}
			busyLabel={t('lessonPage.restoring')}
			busy={reglossing}
			onaction={handleRegloss}
		>
			<span>{t('lessonPage.glossNotice')}</span>
			<span>{t('lessonPage.keepsDialogue')}</span>
		</Banner>
	{/if}
	{#if waitingForNetwork || playbackController?.waiting}
		<Banner tone="warning">{t('lessonPage.waitingForNetwork')}</Banner>
	{/if}
	<LessonReader
		title={data.lesson.title}
		content={data.lesson}
		{audio}
		{transcript}
		{transcriptLoading}
		{reading}
		{navHeight}
		bind:controller={playbackController}
		{onSequenceEnd}
		onHandOffOff={callOff}
		onRetryTranscript={loadTranscript}
		inDialogueRun={runPlace !== null}
		sideKey={data.lesson.id}
	>
		{#snippet headerAbove()}
				<a class="breadcrumb tap" href="/c/{data.curriculum.id}">← {data.curriculum.topic}</a>
				<!-- Day pager: its own full-width band directly under the curriculum link,
				     prev hard left and next hard right, so it reads as one axis of travel
				     rather than two links fighting the breadcrumb for the same corner. -->
				<PagerBand
					prev={prevLesson ? { href: `/c/${data.curriculum.id}/l/${prevLesson.lesson_id}`, label: t('lessonPager.day', { position: prevLesson.position }) } : null}
					next={nextLesson ? { href: `/c/${data.curriculum.id}/l/${nextLesson.lesson_id}`, label: t('lessonPager.day', { position: nextLesson.position }) } : null}
					ariaLabel={t('lessonPage.lessonNavAria')}
					pending={pagerState === 'loading' && data.curriculum.days.length > 1}
					failed={pagerState === 'failed'
						? { message: t('lessonPager.failed'), onretry: loadPager }
						: null}
				/>
		{/snippet}
		{#snippet header()}
				<div class="player-title-area">
					<h1>{data.lesson.title}</h1>
					{#if syncStatus}
						<p class="sync-status">{syncStatus}</p>
					{/if}
					{#if error}
						<p class="error">{error}</p>
					{/if}
				</div>
		{/snippet}
		{#snippet headerBelow({ saysFailure })}
				<!-- Stats read as lesson metadata under the title rather than a third
				     stacked line in the action row — same information, no extra row. -->
				<!-- Counted from the transcript's words, and a grammar lesson has
				     no transcript: the line would report on nothing. -->
				{#if !isDrillOnly(data.lesson) && !isRoleOnly(data.lesson)}
					<MasteryLine {transcript} loading={transcriptLoading} onretry={saysFailure ? loadTranscript : null} />
				{/if}
		{/snippet}
		{#snippet runLine()}
			{#if runPlace}
				<DialogueRunLine
					curriculumId={data.curriculum.id}
					place={runPlace}
					onPlayEverything={playEverything}
				/>
			{/if}
		{/snippet}
		{#snippet noAudio()}
				<div class="render-row">
					{#if audioPending}
						<!-- Not known yet: a render costs money, so it is offered only once there is none. -->
						<Skeleton width="100%" height="2.5rem" />
					{:else}
					<button class="btn-primary" onclick={handleRenderAudio} disabled={audioLoading}>
						{audioLoading ? t('lessonPage.rendering') : t('lessonPage.renderAudio')}
					</button>
					{/if}
					{#if thisDayPipeline && !audioLoading}
						<span class="pipeline-state state-{thisDayPipeline.state}">{thisDayPipeline.state}</span>
					{/if}
				</div>
		{/snippet}
		{#snippet actions({ recallInline })}
			<ListenActions
				gradeHref={gradeHref(data.lesson.id, `/c/${data.curriculum.id}/l/${data.lesson.id}`, data.lesson.title)}
				{recallInline}
			/>
		{/snippet}
	</LessonReader>

	<!-- Rare actions live folded away: downloads for offline use, regeneration
	     as the destructive-ish last resort. -->
	<details class="card tools-card" ontoggle={noteTools}>
		<summary class="tap">{t('lessonPage.lessonTools')}</summary>
		<AudioDownloads {audio} />
		{#if audio && toolsWanted}
			<!-- Keyed on the lesson: in-page navigation must not carry this
			     lesson's ticked sections over to the next one. -->
			{#key data.lesson.id}
				{@const lessonId = data.lesson.id}
				<hr />
				<RerenderAudio
					sections={audio.sections}
					estimate={(types) => api.estimateLessonRerender(lessonId, types)}
					rerender={(types) => api.rerenderLesson(lessonId, types)}
					onRendered={(a) => handleRerendered(a, lessonId)}
				/>
				<hr />
			{/key}
		{/if}
		{#if reviewRequested.length > 0}
			<!-- Deliberately neutral: at the default pressure the prompt tells the
			     model that using none of these is a correct answer, so a low number
			     is an observation, not a score with a bad end. -->
			<p class="review-coverage" data-testid="review-coverage">
				{t('lessonPage.reusedCoverage', { used: reviewUsed.length, total: reviewRequested.length })}{#if reviewUsed.length > 0}: <span class="review-words">{reviewUsed.join(', ')}</span>{/if}
			</p>
		{/if}
		<div class="regen-row">
			<button class="regen-btn" onclick={handleRegenerate} disabled={regenerating}>
				{regenerating ? t('lessonPage.regenerating') : t('lessonPage.regenerateDay', { position: dayPosition })}
			</button>
			<!-- Regeneration hits the LLM, so surface the quota chip here to track usage. -->
			{#if toolsWanted}<RateLimitWidget />{/if}
			<button type="button" class="help-toggle"
				aria-label={t('lessonPage.regenHelpAria')}
				aria-expanded={showRegenHelp}
				onclick={() => (showRegenHelp = !showRegenHelp)}>?</button>
		</div>
		{#if showRegenHelp}
			<p class="help-panel">{t('lessonPage.regenHelp')}</p>
		{/if}
		{#if regenStatus}
			<p class="regen-status" data-testid="regen-status">
				<span class="pipeline-state state-{regenStatus.state}">{regenStatus.state}</span>
				{#if regenStatus.message}
					<span class="regen-detail" data-testid="regen-detail">{regenStatus.state === 'failed' ? t('lessonPage.lastRegenFailed') : ''}{regenStatus.message}</span>
				{/if}
			</p>
		{/if}
		<hr />
		<LessonSourcePanel
			lessonId={data.lesson.id}
			curriculumId={data.curriculum.id}
			day={data.lesson.day}
			onImported={(newLessonId) => goto(`/c/${data.curriculum.id}/l/${newLessonId}`)}
		/>
		<hr />
		<div class="delete-day-row">
			<button
				type="button"
				class="delete-day-btn"
				class:confirming={confirmingDeleteDay}
				onclick={handleDeleteDayClick}
				onblur={handleDeleteDayBlur}
				disabled={deletingDay}
			>
				{confirmingDeleteDay ? t('lessonPage.confirmDelete') : t('lessonPage.deleteDay', { position: dayPosition })}
			</button>
		</div>
	</details>
</main>


<style>
	main {
		max-width: 700px;
		margin: 1.5rem auto;
		padding: 0 1rem;
		display: flex;
		flex-direction: column;
		gap: 1.25rem;
	}
	/* Four stacked bands, narrowing from context to content: curriculum link,
	   day pager, then the title sharing ONE row with the mode toggle (they are
	   the two things the eye lands on), then the stats. Only that third band is
	   two-column; the rest span the full width so the pager's arrows can sit at
	   the card's outer edges. */
	/* Level with the title, not the top of its column: `align-items: start` would
	   hang the pill off the band's top edge and the h1 is the taller box. */
	.player-title-area {
		display: flex;
		flex-direction: column;
		gap: 0.2rem;
		min-width: 0;
	}
	.breadcrumb {
		display: inline-block;
		color: var(--color-muted);
		font-size: 0.9rem;
		font-weight: 600;
		text-decoration: none;
	}
	.breadcrumb:hover {
		color: var(--color-primary);
	}
	h1 {
		margin: 0;
		font-size: 1.4rem;
		font-weight: 800;
		letter-spacing: -0.01em;
	}
	.error {
		color: var(--color-danger);
		margin: 0;
	}
	/* Muted, not danger-red: the lesson plays and reads fine, it is one
	   enrichment that is missing. Styling it as an error would teach the reader
	   to dismiss the row, which is the opposite of what it is for. */
	.sync-status {
		color: var(--color-muted);
		font-size: 0.85rem;
		margin: 0;
	}
	.muted {
		color: var(--color-muted);
		font-size: 0.9rem;
	}
	.regen-row {
		display: flex;
		align-items: center;
		gap: 0.6rem;
		flex-wrap: wrap;
		margin-top: 0.75rem;
	}
	.regen-row button {
		margin-top: 0;
	}
	.help-toggle {
		display: inline-flex;
		align-items: center;
		justify-content: center;
		width: 1.4rem;
		height: 1.4rem;
		padding: 0;
		margin: 0;
		border: 1px solid var(--color-border);
		border-radius: 50%;
		background: transparent;
		color: var(--color-muted);
		font-size: 0.8rem;
		font-weight: 700;
		cursor: pointer;
		line-height: 1;
	}
	.help-toggle:hover {
		color: var(--color-text);
		border-color: var(--color-text);
	}
	.help-panel {
		margin: 0.5rem 0 0;
		font-size: 0.85rem;
		color: var(--color-muted);
	}
	.review-coverage {
		margin: 0 0 0.6rem;
		font-size: 0.8rem;
		color: var(--color-muted);
	}
	.review-words {
		color: var(--color-text);
	}
	/* Padding, pill radius, weight and cursor were inherited from the page's bare
	   `button {}` rule until it moved to :global(.btn-primary) (bd tunatale-kfcg).
	   Restated here verbatim rather than left to inheritance: this button only ever
	   meant to override the three colour properties above. */
	.regen-btn {
		background: transparent;
		color: var(--color-danger);
		border: 1px solid var(--color-danger);
		padding: 0.55rem 1.4rem;
		border-radius: var(--radius-pill);
		font-weight: 600;
		cursor: pointer;
	}
	.regen-btn:not(:disabled):hover {
		background: color-mix(in srgb, var(--color-danger) 12%, transparent);
	}
	.regen-status {
		display: flex;
		align-items: center;
		gap: 0.5rem;
		margin: 0.6rem 0 0;
		font-size: 0.82rem;
	}
	.regen-detail {
		color: var(--color-muted);
	}
	.delete-day-row {
		display: flex;
		justify-content: flex-end;
	}
	.delete-day-btn {
		margin-top: 0;
		padding: 0.5rem 1.1rem;
		border: 1px solid var(--color-border);
		border-radius: var(--radius-pill);
		background: var(--color-surface);
		color: var(--color-text);
		font-size: 0.85rem;
		font-weight: 600;
		cursor: pointer;
	}
	.delete-day-btn:disabled {
		opacity: 0.5;
		cursor: not-allowed;
	}
	.delete-day-btn.confirming {
		border-color: var(--color-danger);
		color: var(--color-danger);
	}
	.render-row {
		display: flex;
		justify-content: center;
		align-items: center;
		gap: 0.5rem;
	}
	.render-row button {
		margin-top: 0;
	}
	.pipeline-state {
		font-size: 0.75rem;
		font-weight: 600;
		padding: 0.15rem 0.5rem;
		border-radius: var(--radius-pill);
		text-transform: capitalize;
	}
	.state-queued {
		background: var(--color-surface-2);
		color: var(--color-muted);
	}
	.state-generating {
		background: color-mix(in srgb, var(--color-info) 14%, transparent);
		color: var(--color-info);
	}
	.state-rendering {
		background: color-mix(in srgb, var(--color-accent) 14%, transparent);
		color: var(--color-accent);
	}
	.state-ready {
		background: color-mix(in srgb, var(--color-success) 14%, transparent);
		color: var(--color-success);
	}
	.state-failed {
		background: color-mix(in srgb, var(--color-danger) 14%, transparent);
		color: var(--color-danger);
	}
	.tools-card summary {
		cursor: pointer;
		font-size: 0.9rem;
		font-weight: 600;
		color: var(--color-muted);
		padding: 0.25rem 0;
		border-radius: 4px;
		user-select: none;
	}
	.tools-card summary:hover {
		color: var(--color-text);
	}
	.tools-card[open] summary {
		margin-bottom: 0.75rem;
	}
	.tools-card .muted {
		margin: 0.75rem 0 0;
	}
	.tools-card hr {
		border: none;
		border-top: 1px solid var(--color-border);
		margin: 1rem 0;
		opacity: 0.5;
	}
</style>
