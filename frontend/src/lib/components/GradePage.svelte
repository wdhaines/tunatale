<script lang="ts">
	/**
	 * The Grade page (tunatale-5i1p.3): one lesson's cards due within a range,
	 * graded ahead of schedule, the same night, to bring the review load down.
	 *
	 * Nothing is pre-graded: a row is graded only when tapped, and Save sends
	 * only those rows (`POST .../grade`, where an absent row is untouched).
	 * Design: .beads-tasks/briefs/design-grade-page-2026-11.md § The page.
	 */
	import { onMount, untrack } from 'svelte';
	import { api } from '#lib/api.js';
	import type { GradePlan, GradePlanCard, GradeRating, GradeResponse, PeerSyncResult, TranscriptData } from '#lib/api.js';
	import { formatLocale, messageLocale, t } from '#lib/i18n/i18n.svelte.js';
	import { listenedStore } from '#lib/stores/listened.svelte.js';
	import { queueStatsStore } from '#lib/stores/queueStats.svelte.js';
	import { syncStore } from '#lib/stores/sync.svelte.js';
	import { languageStore } from '#lib/stores/language.svelte.js';
	import { gradeRangePref } from '#lib/stores/gradeRangePref.svelte.js';
	import {
		dueTag,
		englishIsTheCue,
		gradeKey,
		RANGE_PRESETS,
		sayLine,
		oneRowPerSentence,
		stepRange,
		type GradeRange
	} from '#lib/grading/grade.js';
	import { budgetNote, isDrill, suggestionsOf, waitLabel, waits, type Suggestion } from '#lib/grading/newCards.js';
	import DialogueQuestion from './DialogueQuestion.svelte';
	import DrillOffers from './DrillOffers.svelte';
	import GradeButtons from './GradeButtons.svelte';
	import SentenceLineEditor from './SentenceLineEditor.svelte';
	import LoadError from './LoadError.svelte';
	import Skeleton from './Skeleton.svelte';
	import BackLink from './BackLink.svelte';
	import {
		countOn,
		initStage,
		offeredSuggestions,
		lineEdit,
		newCards,
		sentenceRefusal,
		turnedOff as lineTurnedOff,
		type LineStage
	} from '#lib/grading/sentenceStage.js';

	interface Props {
		contentId: string;
		/** The lesson's (or review session's) name, under the heading. */
		title: string;
		/** Where Back goes: the page the Grade button was pressed on. */
		backHref: string;
	}
	let { contentId, title, backHref }: Props = $props();

	type Tab = 'understand' | 'say' | 'new';
	let tab = $state<Tab>('understand');
	let range = $state<GradeRange>(gradeRangePref.value);
	let plan = $state<GradePlan | null>(null);
	let transcript = $state<TranscriptData | null>(null);
	let error = $state('');
	/** The plan for the range on screen: a chip's new range is `loading` over the old rows. */
	let planState = $state<'loading' | 'loaded' | 'failed'>('loading');
	let notice = $state('');
	let saving = $state(false);

	/** Chosen grades, by `item_id:direction`. Kept across a range change. */
	let grades = $state<Record<string, GradeRating>>({});
	/** Meanings (Understand) and hidden words (Say it) the learner has tapped open. */
	let opened = $state<Record<string, boolean>>({});
	/** Suggestions flipped from their default, by `kind:key`. */
	let flipped = $state<Record<string, boolean>>({});
	/** Each lesson line's cards as the learner has staged them, by line key; kept across a range change. */
	let stages = $state<Record<string, LineStage>>({});
	let showAllLines = $state(false);
	/** Blanks the last Save could not make: named loudly (the owner wants loud failures). */
	let notMade = $state('');

	const now = new Date();

	async function load(r: GradeRange) {
		planState = 'loading';
		try {
			const next = await api.getGradePlan(contentId, r);
			// A slower response for a range since replaced must not win.
			if (r !== range) return;
			// What the learner chose stays chosen, though a sync can move a card across the budget.
			const chosen = suggestions.filter((s) => flipped[sugKey(s)]).map((s) => [sugKey(s), isOn(s)] as const);
			plan = next;
			for (const [key, on] of chosen) {
				const s = suggestions.find((x) => sugKey(x) === key);
				flipped[key] = s !== undefined && s.fits !== on;
			}
			// The day's pattern forms the budget reaches start on (design § 8, owner 2026-11-22).
			const offers = offeredSuggestions(next.suggestions.sentences, next.suggestions.sentence_budget);
			for (const line of next.suggestions.sentences) {
				stages[line.line_key] ??= initStage(line, offers.get(line.line_key));
			}
			planState = 'loaded';
		} catch {
			if (r === range) planState = 'failed';
		}
	}
	// A tab's count, once there is a plan to count: "0" before that is a claim.
	const known = $derived(plan !== null && planState !== 'failed');
	const tabCount = (n: number) => (known ? n : '…');

	onMount(() => {
		void load(range);
		// Say it places a word in its line; without the transcript it still
		// works, from the card's own text, so a failure here is not an error.
		api.getTranscript(contentId).then(
			(tr) => (transcript = tr),
			() => {}
		);
	});

	// A sync adds waiting drill cards and spends the day's budget (tunatale-h0q3.117): the plan on
	// screen is stale. Only a result that lands while the page is open; the store outlives it.
	let handledSync: PeerSyncResult | null = syncStore.lastResult;
	$effect(() => {
		const result = syncStore.lastResult;
		if (result === null || result === handledSync) return;
		handledSync = result;
		untrack(() => void load(range));
	});

	function setRange(r: GradeRange) {
		range = r;
		gradeRangePref.set(r);
		void load(r);
	}

	const cards = $derived(plan?.cards ?? []);
	const understandRows = $derived(cards.filter((c) => c.direction === 'recognition'));
	// One row per sentence and its cue (tunatale-o1ta): the rest wait for another day.
	const say = $derived(
		oneRowPerSentence(
			cards.filter((c) => c.direction === 'production'),
			transcript,
			plan?.line_spellings
		)
	);
	const sayRows = $derived(say.shown);

	function rate(card: GradePlanCard, rating: GradeRating) {
		const key = gradeKey(card);
		if (grades[key] === rating) delete grades[key];
		else grades[key] = rating;
		notice = '';
	}

	/** What a hidden answer blurs: one fixed stand-in for every answer, so the blur shows
	 * neither its length nor its letters (owner, 2026-11-21: a blur of the real text kept both;
	 * the blur itself stays). */
	const VEIL = 'xxxxx xxxx';

	function open(key: string) {
		opened[key] = true;
	}

	// ── New cards ──
	const suggestions = $derived(plan ? suggestionsOf(plan.suggestions) : []);
	const drills = $derived(suggestions.filter(isDrill));
	const budget = $derived(plan ? budgetNote(suggestions, plan.suggestions.budget, languageStore.syncAvailable) : null);
	const sugKey = (s: Suggestion) => `${s.kind}:${s.key}`;
	// On by default when it fits the day's budget, off past it (owner: new cards on by default).
	const isOn = (s: Suggestion) => s.fits !== Boolean(flipped[sugKey(s)]);
	function toggle(s: Suggestion) {
		flipped[sugKey(s)] = !flipped[sugKey(s)];
		notice = '';
	}
	// ── Sentences ──
	const sentences = $derived(plan?.suggestions.sentences ?? []);
	const stageOf = (line: (typeof sentences)[number]) => stages[line.line_key] ?? initStage(line);
	// A line with cards is open; the rest fold behind one button (owner, 2026-11-20).
	const openLines = $derived(sentences.filter((l) => showAllLines || countOn(initStage(l)) > 0 || countOn(stageOf(l)) > 0));
	const foldedLines = $derived(sentences.length - openLines.length);
	const sentenceEdits = $derived(sentences.flatMap((l) => lineEdit(l, stageOf(l)) ?? []));
	const sentencesNew = $derived(sentences.reduce((n, l) => n + newCards(l, stageOf(l), plan?.studied ?? false), 0));
	const sentencesOff = $derived(sentences.reduce((n, l) => n + lineTurnedOff(l, stageOf(l)), 0));
	const sentenceCards = $derived(sentences.reduce((n, l) => n + countOn(stageOf(l)), 0));

	const newOn = $derived(suggestions.filter(isOn).length + sentencesNew);
	const declined = $derived(suggestions.filter((s) => s.fits && !isOn(s)).map((s) => ({ kind: s.kind, key: s.key })));
	const overCap = $derived(suggestions.filter((s) => !s.fits && isOn(s)).map((s) => ({ kind: s.kind, key: s.key })));

	// ── Save ──
	const cardGrades = $derived(
		cards.flatMap((c) => {
			const rating = grades[gradeKey(c)];
			return rating ? [{ item_id: c.item_id, direction: c.direction, rating }] : [];
		})
	);
	// Nothing of this lesson can be graded, in any range: no tabs and no range, only what Save adds
	// (owner, 2026-12-21, tunatale-h0q3.116).
	const nothingToGrade = $derived(
		plan !== null && plan.cards.length === 0 && plan.later.recognition + plan.later.production === 0
	);
	const nothingToAdd = $derived(suggestions.length === 0 && sentences.length === 0);
	const firstLine = $derived.by(() => {
		if (!nothingToAdd) return plan?.studied ? t('gradePage.nothingAddMore') : t('gradePage.nothingNewCards');
		const count = plan?.waiting_new ?? 0;
		return count > 0 ? t('gradePage.nothingWaiting', { count }) : t('gradePage.nothingAtAll');
	});
	const marksStudied = $derived(nothingToGrade && newOn === 0 && !plan?.studied);
	const saveLabel = $derived.by(() => {
		const cardsOn = t('gradePage.newCards', { count: newOn });
		if (marksStudied) return t('gradePage.markStudied');
		if (nothingToGrade) return newOn > 0 ? t('gradePage.saveCards', { cards: cardsOn }) : t('gradePage.saveUnknown');
		return t('gradePage.save', { grades: t('gradePage.grades', { count: cardGrades.length }), cards: cardsOn });
	});
	// Every Save is a study pass (owner, 2026-12-06, tunatale-h0q3.72), so one with nothing
	// graded still counts the lesson studied, once a day (tunatale-u3th).
	const canSave = $derived(known && !saving);
	// Today's study already counted: a Save today records no more (tunatale-u3th), so the line
	// stops promising one (review 12-10 F1, tunatale-zkgh). The day is the backend's learner day.
	const studiedKey = $derived(plan?.studied_today ? 'gradePage.studiedToday' : 'gradePage.studiedAgain');
	// Each sentence's date is in that sentence's own language (G6 names the key it formats for).
	const dateShape = { month: 'short', day: 'numeric' } as const;
	const lastStudied = $derived(
		!plan?.last_studied_at
			? ''
			: plan.studied_today
				? new Date(plan.last_studied_at).toLocaleDateString(formatLocale(messageLocale('gradePage.studiedToday')), dateShape)
				: new Date(plan.last_studied_at).toLocaleDateString(formatLocale(messageLocale('gradePage.studiedAgain')), dateShape)
	);

	function savedText(r: GradeResponse, turnedOff: number): string {
		const parts: string[] = [];
		if (r.applied > 0) parts.push(t('gradePage.savedGraded', { count: r.applied }));
		if (r.created > 0) parts.push(t('gradePage.newCards', { count: r.created }));
		// A turned-off word went on the ignore list: say so, or it vanishes silently.
		if (turnedOff > 0) parts.push(t('gradePage.savedTurnedOff', { count: turnedOff }));
		if (r.study_counted) parts.push(t('gradePage.savedStudied'));
		return parts.length > 0 ? `${t('gradePage.saved')}: ${parts.join(' · ')}` : t('gradePage.saved');
	}

	async function saveAll() {
		saving = true;
		notice = '';
		error = '';
		notMade = '';
		const turnedOff = declined.length + sentencesOff;
		try {
			const result = await api.saveGrades(contentId, {
				card_grades: cardGrades,
				declined,
				over_cap: overCap,
				sentence_edits: sentenceEdits
			});
			grades = {};
			opened = {};
			flipped = {};
			stages = {};
			notice = savedText(result, turnedOff);
			if (result.not_made.length > 0) {
				notMade = t('gradePage.notMade', { words: result.not_made.map((b) => b.word).join(', ') });
			}
			await load(range);
			void listenedStore.refresh();
			queueStatsStore.refresh();
		} catch (e) {
			const refusal = sentenceRefusal(e);
			if (refusal !== null) {
				// A sentence edit the server refused: not a stale plan, so a refetch would not help (review F4).
				error = t('gradePage.sentenceRefused', { reason: refusal });
			} else if ((e as { status?: number }).status === 409) {
				notice = t('gradePage.stale');
				await load(range);
			} else {
				error = e instanceof Error ? e.message : String(e);
			}
		} finally {
			saving = false;
		}
	}

	function rangeChipLabel(r: GradeRange): string {
		if (r === null) return t('gradePage.rangeAll');
		return r === 0 ? t('gradePage.rangeNow') : t('gradePage.rangeDays', { count: r });
	}
	const laterCount = $derived(
		plan ? (tab === 'understand' ? plan.later.recognition : plan.later.production) : 0
	);
	const rows = $derived(tab === 'understand' ? understandRows : sayRows);
</script>

{#snippet addToggle(s: Suggestion)}
	<button class="toggle" aria-pressed={isOn(s)} onclick={() => toggle(s)}
		>{isOn(s) ? t('gradePage.add') : waits(s) ? waitLabel(s, languageStore.syncAvailable) : t('gradePage.off')}</button
	>
{/snippet}

<div class="grade-page">
	<header class="top">
		<BackLink href={backHref} label={t('gradePage.back')} />
		{#if title}
			<p class="eyebrow">{t('gradePage.title')}</p>
			<h1>{title}</h1>
		{:else}
			<h1 class="solo">{t('gradePage.title')}</h1>
		{/if}
	</header>

	{#if nothingToGrade}
		<p class="first">{firstLine}</p>
	{:else}
	<div class="tabs" role="tablist">
		<button role="tab" aria-selected={tab === 'understand'} data-widest={t('gradePage.tabUnderstand', { count: '00' })} onclick={() => (tab = 'understand')}
			><span>{t('gradePage.tabUnderstand', { count: tabCount(understandRows.length) })}</span></button
		>
		<button role="tab" aria-selected={tab === 'say'} data-widest={t('gradePage.tabSay', { count: '00' })} onclick={() => (tab = 'say')}
			><span>{t('gradePage.tabSay', { count: tabCount(sayRows.length) })}</span></button
		>
		<button role="tab" aria-selected={tab === 'new'} data-widest={t('gradePage.tabNew', { count: '00' })} onclick={() => (tab = 'new')}
			><span>{t('gradePage.tabNew', { count: tabCount(newOn) })}</span></button
		>
	</div>
	{/if}

	{#if tab !== 'new' && !nothingToGrade}
		<div class="range" role="group" aria-label={t('gradePage.rangeLabel')}>
			<span class="range-label">{t('gradePage.due')}</span>
			{#each RANGE_PRESETS as preset (preset)}
				<button
					class="chip tap"
					data-range={preset ?? 'all'}
					aria-pressed={range === preset}
					onclick={() => setRange(preset)}>{rangeChipLabel(preset)}</button
				>
			{/each}
			<span class="stepper">
				<button class="chip tap" aria-label={t('gradePage.rangeLess')} onclick={() => setRange(stepRange(range, -1))}
					>−</button
				>
				<span data-testid="range-value"
					>{range === null ? t('gradePage.rangeAll') : t('gradePage.rangeValue', { count: range })}</span
				>
				<button class="chip tap" aria-label={t('gradePage.rangeMore')} onclick={() => setRange(stepRange(range, 1))}
					>+</button
				>
			</span>
		</div>
	{/if}

	{#if error}<p class="error" role="alert">{error}</p>{/if}

	{#if budget && (nothingToGrade || tab === 'new')}
		<div class="budget" role="note">
			<strong>{budget.lead}</strong>
			{#if budget.used}<span>{budget.used}</span>{/if}
			<span>{budget.more}</span>
		</div>
	{/if}

	{#if !(nothingToGrade && nothingToAdd && planState !== 'failed')}
	<div class="body" class:updating={planState === 'loading' && plan !== null} aria-busy={planState === 'loading'}>
		{#if planState === 'failed'}
			<LoadError message={t('gradePage.failed')} onretry={() => load(range)} />
		{:else if plan === null}
			{#each { length: 4 } as _, i (i)}
				<div class="row">
					<div class="row-main">
						<span class="word"><Skeleton width="7rem" /></span>
						<span class="gloss"><Skeleton width="5rem" /></span>
					</div>
					<span class="due"><Skeleton width="3.5rem" /></span>
					<div class="row-grades"><Skeleton width="100%" height="40px" /></div>
				</div>
			{/each}
		{:else if nothingToGrade || tab === 'new'}
			{#if nothingToAdd}
				<p class="muted">{t('gradePage.newNone')}</p>
			{/if}
			{#each [['word', 'gradePage.newWords'], ['contrast', 'gradePage.newContrast']] as const as [kind, heading] (kind)}
				{@const group = suggestions.filter((s) => !isDrill(s)).filter((s) => s.kind === kind)}
				{#if group.length > 0}
					<section class="group">
						<h2>{t(heading)}</h2>
						{#each group as s (sugKey(s))}
							<div class="row add-row" data-row-text={s.text}>
								<div>
									<span class="word">{s.text}</span>
									<span class="gloss">{s.gloss}</span>
								</div>
								{@render addToggle(s)}
							</div>
						{/each}
					</section>
				{/if}
			{/each}
			{#if drills.length > 0}
				<section class="group">
					<!-- Alone on the simple screen, the first line is their heading. -->
					{#if !nothingToGrade || suggestions.length > drills.length}<h2>{t('gradePage.newDrills')}</h2>{/if}
					<DrillOffers {drills} someFit={suggestions.some((s) => s.fits)} toggle={addToggle} />
				</section>
			{/if}
			{#if sentences.length > 0}
				<section class="group sentences">
					<div class="group-head">
						<h2>{t('gradePage.newSentences')}</h2>
						<span class="group-count"
							>{t('gradePage.sentencesCount', {
								count: sentences.length,
								cards: t('sentenceLine.cards', { count: sentenceCards })
							})}</span
						>
					</div>
					<p class="hint">{t('gradePage.sentencesHint')}</p>
					{#each openLines as line (line.line_key)}
						<SentenceLineEditor
							{line}
							stage={stageOf(line)}
							onchange={() => {
								stages[line.line_key] ??= stageOf(line);
								notice = '';
							}}
						/>
					{/each}
					{#if foldedLines > 0}
						<button class="disclose" onclick={() => (showAllLines = true)}
							>{foldedLines === sentences.length
								? t('gradePage.showLines', { count: foldedLines })
								: t('gradePage.showMoreLines', { count: foldedLines })}</button
						>
					{/if}
				</section>
			{/if}
			{#if plan.waiting_new > 0 && !nothingToGrade}
				<p class="muted">{t('gradePage.waitingNew', { count: plan.waiting_new })}</p>
			{/if}
		{:else}
			{#if rows.length === 0}
				<p class="muted">{t('gradePage.empty')}</p>
			{/if}
			{#each rows as card (gradeKey(card))}
				{@const key = gradeKey(card)}
				{@const due = dueTag(card, now)}
				{#if tab === 'understand'}
					<div class="row" data-row-text={card.text}>
						<div class="row-main">
							<span class="word">{card.text}</span>
							<button
								class="gloss"
								class:veiled={!opened[key]}
								aria-label={opened[key] ? card.gloss : t('gradePage.showMeaning')}
								onclick={() => open(key)}>{opened[key] ? card.gloss : VEIL}</button
							>
						</div>
						<span class="due" class:over={due.over}>{due.label}</span>
						<div class="row-grades">
							<GradeButtons variant="row" selected={grades[key] ?? null} onRate={(r) => rate(card, r)} />
						</div>
					</div>
				{:else}
					{@const line = sayLine(card, transcript, plan.line_spellings)}
					{@const englishShown = opened[key] || opened[`${key}:en`] || englishIsTheCue(line)}
					<div class="row say-row" data-row-text={card.text}>
						<div class="row-main">
							{#if card.drill}
								<span class="step">{t('gradePage.step', { step: card.drill.step, of: card.drill.of })}</span>
							{/if}
							{#if line.choice?.picture_url}
								<img src={line.choice.picture_url} alt="" class="lineart" />
							{/if}
							{#if line.choice?.who}
								<span class="who">{line.choice.who}</span>
							{/if}
							{#each line.prompt as p, i (i)}
								<span class="prompt">{p}</span>
							{/each}
							{#if line.choice}
								<!-- An exercise step (h0q3.83, mocked as tt-grade): Wolff's list, then
								     the sentence with a gap element per blank; any gap opens them all. -->
								<span class="choices">
									{#each line.choice.choices as c, i (i)}<span class="choice">{c}</span>{/each}
								</span>
								<span class="say"
									>{#each line.choice.parts as p, i (i)}{#if !p.hidden}{p.text}{:else if opened[key]}<mark
												class="cloze-answer">{p.text}</mark
											>{:else}<button
												class="gap hidden-word"
												aria-label={t('gradePage.showHidden')}
												onclick={() => open(key)}
											>{VEIL}</button>{/if}{/each}</span
								>
								{#if opened[key] && line.choice.also}
									<span class="also">{t('drillCard.also', { word: line.choice.also })}</span>
								{/if}
							{:else}
							<span class="say"
								>{line.before}<button
									class="hidden-word"
									class:shown={opened[key]}
									aria-label={opened[key] ? line.hidden : t('gradePage.showHidden')}
									onclick={() => open(key)}>{opened[key] ? line.hidden : VEIL}</button
								>{line.after}</span
							>
							{/if}
							{#if line.english}
								<button
									class="english"
									class:veiled={!englishShown}
									aria-label={englishShown ? line.english : t('gradePage.showEnglish')}
									onclick={() => open(`${key}:en`)}>{englishShown ? line.english : VEIL}</button
								>
							{/if}
							{#if englishShown && line.promptEnglish.length > 0}
								<!-- A drill's prompt in English (tunatale-h0q3.79), as the note's back lists it. -->
								<span class="prompt-english"
									>{#each line.promptEnglish as p, i (i)}<span class="w">{p.text}</span><span
											class="g">{p.english}</span
										>{/each}</span
								>
							{/if}
						</div>
						<span class="due" class:over={due.over}>{due.label}</span>
						{#if opened[key]}
							<div class="row-grades">
								<GradeButtons variant="row" selected={grades[key] ?? null} onRate={(r) => rate(card, r)} />
							</div>
						{/if}
					</div>
				{/if}
			{/each}
			{#if tab === 'say' && say.held > 0}
				<p class="muted held">{t('gradePage.held', { count: say.held })}</p>
			{/if}
			{#if laterCount > 0}
				<p class="muted later">{t('gradePage.later', { count: laterCount })}</p>
			{/if}
		{/if}
	</div>
	{/if}

	<footer class="foot">
		{#if plan?.dialogue}<DialogueQuestion dialogue={plan.dialogue} />{/if}
		{#if notice}<p class="notice" role="status">{notice}</p>{/if}
		{#if notMade}<p class="not-made" role="alert">{notMade}</p>{/if}
		{#if plan && !plan.studied && !marksStudied}
			<p class="hint">{t('gradePage.firstSaveStudies')}</p>
		{/if}
		{#if plan?.studied}
			<p class="hint">{t(studiedKey, { count: plan.listen_count, date: lastStudied })}</p>
		{/if}
		{#if !plan}
			<p class="hint">{#if planState === 'loading'}<Skeleton width="12rem" />{:else}&nbsp;{/if}</p>
		{/if}
		<button class="save" disabled={!canSave} onclick={saveAll}>{saving ? t('gradePage.saving') : known ? saveLabel : t('gradePage.saveUnknown')}</button>
	</footer>
</div>

<style>
	.grade-page {
		display: flex;
		flex-direction: column;
		gap: 0.75rem;
		max-width: 40rem;
		margin: 0 auto;
		padding: 0 0.75rem 1rem;
	}
	/* On a phone Save stays at the bottom of the screen however short the list,
	   so it does not jump as the rows land (tunatale-xnv9.12). */
	@media (max-width: 640px) {
		.grade-page {
			box-sizing: border-box;
			min-height: calc(100dvh - var(--tt-safe-top, 0px));
			padding-bottom: 0;
		}
		.foot {
			margin-top: auto;
		}
	}
	/* Layout A (owner, 2026-11-21): the way back on its own line, then the lesson
	   as the heading with "Grade" a small label above it. */
	.top {
		display: flex;
		flex-direction: column;
		align-items: flex-start;
		min-width: 0;
		padding-top: 0.75rem;
	}
	.eyebrow {
		margin: 0.5rem 0 0;
		font-size: 0.72rem;
		letter-spacing: 0.07em;
		text-transform: uppercase;
		color: var(--color-muted);
	}
	h1 {
		font-size: 1.2rem;
		line-height: 1.25;
		margin: 0.1rem 0 0;
		text-wrap: balance;
		overflow-wrap: anywhere;
	}
	h1.solo {
		margin-top: 0.5rem;
	}
	.tabs {
		display: flex;
		border-bottom: 1px solid var(--color-border);
	}
	.tabs button {
		flex: 1;
		margin: 0;
		font: inherit;
		font-size: 0.9rem;
		padding: 0.55rem 0.2rem;
		border: 0;
		border-bottom: 2px solid transparent;
		border-radius: 0;
		background: none;
		color: var(--color-muted);
		cursor: pointer;
		display: grid;
		align-content: center;
	}
	/* The label as it is with a two-digit count, unseen: the tab takes the lines
	   that needs, so neither the "…" nor the count landing changes its height. */
	.tabs button::before {
		content: attr(data-widest);
		visibility: hidden;
	}
	.tabs button::before,
	.tabs button span {
		grid-area: 1 / 1;
	}
	.tabs button span {
		align-self: center;
	}
	.tabs button[aria-selected='true'] {
		color: var(--color-primary);
		border-bottom-color: var(--color-primary);
		font-weight: 650;
	}
	.range {
		display: flex;
		flex-wrap: wrap;
		align-items: center;
		gap: 0.4rem;
	}
	.range-label {
		font-size: 0.7rem;
		letter-spacing: 0.06em;
		text-transform: uppercase;
		color: var(--color-muted);
	}
	.chip {
		margin: 0;
		font: inherit;
		font-size: 0.8rem;
		padding: 0.35rem 0.7rem;
		min-height: 36px;
		border-radius: var(--radius-pill);
		border: 1px solid var(--color-border);
		background: var(--color-surface);
		color: var(--color-text);
		cursor: pointer;
	}
	.chip[aria-pressed='true'] {
		background: color-mix(in srgb, var(--color-primary) 14%, transparent);
		border-color: var(--color-primary);
		color: var(--color-primary);
		font-weight: 650;
	}
	.stepper {
		display: inline-flex;
		align-items: center;
		gap: 0.3rem;
		margin-left: auto;
		font-size: 0.8rem;
		font-variant-numeric: tabular-nums;
	}
	.stepper span {
		min-width: 2.4rem;
		text-align: center;
	}
	.body {
		background: var(--color-surface);
		border: 1px solid var(--color-border);
		border-radius: var(--radius-lg);
		padding: 0.25rem 0.75rem;
	}
	/* A new range is on its way: these are still the last one's rows. */
	.body.updating {
		opacity: 0.55;
	}
	.row {
		display: grid;
		grid-template-columns: minmax(0, 1fr) auto;
		gap: 0.35rem 0.5rem;
		align-items: center;
		padding: 0.65rem 0;
	}
	.row + .row {
		border-top: 1px solid color-mix(in srgb, var(--color-border) 60%, transparent);
	}
	.row-main {
		display: flex;
		flex-direction: column;
		min-width: 0;
	}
	.row-grades {
		grid-column: 1 / -1;
	}
	.word {
		font-size: 1.05rem;
	}
	.gloss {
		margin: 0;
		font: inherit;
		font-size: 0.85rem;
		color: var(--color-muted);
		background: none;
		border: 0;
		padding: 0.1rem 0;
		text-align: left;
		cursor: pointer;
	}
	/* A hidden answer: the blurred stand-in, at its own width. */
	.gloss.veiled,
	.english.veiled {
		align-self: flex-start;
		filter: blur(5px);
	}
	.due {
		justify-self: end;
		font-size: 0.75rem;
		color: var(--color-muted);
		font-variant-numeric: tabular-nums;
	}
	.due.over {
		font-weight: 700;
		color: var(--color-text);
	}
	.step {
		font-size: 0.72rem;
		color: var(--color-muted);
	}
	.prompt {
		font-size: 0.95rem;
	}
	.say {
		font-size: 1.05rem;
		line-height: 2.1;
	}
	/* An exercise step (h0q3.83): the picture held to 160px so the row stays a row. */
	.lineart {
		max-width: 100%;
		max-height: 160px;
		width: auto;
		align-self: flex-start;
		object-fit: contain;
		border-radius: 6px;
		margin-bottom: 0.3rem;
	}
	/* Wolff's line art is black on white; on the dark theme it inverts to light on dark. */
	:global(:root[data-theme='dark']) .lineart {
		filter: invert(1);
	}
	.who {
		font-size: 0.8rem;
		font-weight: 600;
		color: var(--color-muted);
	}
	.choices {
		display: flex;
		flex-wrap: wrap;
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
	/* A blank: the sentence rows' blurred stand-in (.hidden-word), tapped to open the answer
	   (tunatale-5i1p.15, owner 2026-12-04: an underline was less obvious to tap than a blur). */
	.gap {
		margin: 0 0.15em;
		vertical-align: baseline;
	}
	.say mark {
		background: var(--color-highlight);
		color: var(--color-text);
		font-weight: 650;
		border-radius: 4px;
		padding: 0 0.15rem;
	}
	.also {
		font-size: 0.85rem;
		color: var(--color-muted);
	}
	/* The hidden word: the reader's production blur, over the fixed stand-in until tapped. */
	.hidden-word {
		margin: 0;
		font: inherit;
		border: 0;
		border-radius: 6px;
		padding: 0.15rem 0.3rem;
		cursor: pointer;
		background: color-mix(in srgb, var(--color-primary) 18%, transparent);
		color: transparent;
		text-shadow: 0 0 9px var(--color-primary);
		/* Its own box at the text's height: a button took the line's 2.1 line-height and stood
		   40px tall in a 25px line (owner 2026-12-10). */
		display: inline-block;
		line-height: 1.2;
		vertical-align: baseline;
	}
	/* The blank this row asks for, marked on purpose (the owner's call, 2026-12-10). */
	button.hidden-word:not(.shown) {
		outline: 2px solid var(--color-primary);
		outline-offset: -2px;
	}
	.hidden-word.shown {
		color: var(--color-primary);
		text-shadow: none;
		font-weight: 650;
	}
	.prompt-english {
		display: grid;
		grid-template-columns: max-content minmax(0, 1fr);
		column-gap: 0.75rem;
		font-size: 0.8rem;
		color: var(--color-muted);
	}
	.prompt-english .w {
		font-weight: 600;
	}
	.english {
		display: block;
		margin: 0;
		font: inherit;
		font-size: 0.8rem;
		color: var(--color-muted);
		background: none;
		border: 0;
		padding: 0.1rem 0;
		text-align: left;
		cursor: pointer;
	}
	.first {
		margin: 0;
		font-size: 0.95rem;
	}
	/* Why some cards wait: the day's new cards, and what used them. */
	.budget {
		display: flex;
		flex-direction: column;
		gap: 0.15rem;
		padding: 0.6rem 0.75rem;
		border: 1px solid var(--color-border);
		border-radius: var(--radius-lg);
		background: var(--color-surface-2);
		font-size: 0.85rem;
	}
	.group h2 {
		font-size: 0.85rem;
		margin: 0.6rem 0 0;
	}
	.toggle {
		margin: 0;
		font: inherit;
		font-size: 0.8rem;
		min-width: 5.5rem;
		min-height: 36px;
		padding: 0.35rem 0.6rem;
		border-radius: var(--radius-sm);
		border: 1px solid var(--color-border);
		background: var(--color-surface);
		color: var(--color-muted);
		cursor: pointer;
	}
	.toggle[aria-pressed='true'] {
		background: var(--color-success);
		border-color: var(--color-success);
		color: var(--color-on-primary);
		font-weight: 650;
	}
	.muted {
		color: var(--color-muted);
		font-size: 0.85rem;
		margin: 0.6rem 0;
	}
	.error {
		color: var(--color-danger);
		margin: 0;
	}
	.foot {
		position: sticky;
		bottom: 0;
		display: flex;
		flex-direction: column;
		gap: 0.5rem;
		padding: 0.5rem 0 calc(0.5rem + env(safe-area-inset-bottom, 0px));
		background: var(--color-bg);
	}
	.notice {
		margin: 0;
		color: var(--color-success);
		font-size: 0.85rem;
	}
	.not-made {
		margin: 0;
		color: var(--color-danger);
		font-size: 0.85rem;
		font-weight: 600;
	}
	.group-head {
		display: flex;
		align-items: baseline;
		justify-content: space-between;
		gap: 0.5rem;
	}
	.group-count {
		font-size: 0.75rem;
		color: var(--color-muted);
		font-variant-numeric: tabular-nums;
		text-align: right;
	}
	.sentences .hint {
		font-size: 0.75rem;
	}
	.sentences :global(.line + .line) {
		border-top: 1px solid color-mix(in srgb, var(--color-border) 60%, transparent);
	}
	.disclose {
		font: inherit;
		font-size: 0.85rem;
		color: var(--color-primary);
		background: none;
		border: 0;
		padding: 0.55rem 0;
		cursor: pointer;
		text-align: left;
		font-weight: 600;
	}
	.hint {
		margin: 0;
		color: var(--color-muted);
		font-size: 0.85rem;
	}
	.save {
		margin: 0;
		font: inherit;
		font-weight: 650;
		padding: 0.75rem;
		border-radius: var(--radius-pill);
		border: 0;
		background: var(--color-primary);
		color: var(--color-on-primary);
		cursor: pointer;
	}
	.save:disabled {
		opacity: 0.5;
		cursor: not-allowed;
	}
</style>
