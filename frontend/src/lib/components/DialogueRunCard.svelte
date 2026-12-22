<script lang="ts">
	/**
	 * "Listen to the dialogues" on the course page (tunatale-h0q3.119): starts a
	 * run that plays the learned dialogues one after another, and asks how well
	 * the learner knows each, which decides how often it plays. The rounds are
	 * playback/dialogueRun.ts; the player follows them (tunatale-h0q3.120).
	 */
	import { onMount } from 'svelte';
	import { goto } from '$app/navigation';
	import type { CurriculumDialogue } from '#lib/api.js';
	import { t, type MessageKey } from '#lib/i18n/i18n.svelte.js';
	import { splitTitle, type Familiarity, type RunPlace } from '#lib/playback/dialogueRun.js';
	import { dialogueRun } from '#lib/stores/dialogueRun.svelte.js';
	import { dialoguePasses, handsFreePassesPref, handsFreePref } from '#lib/stores/handsFreePref.svelte.js';
	import LoadError from './LoadError.svelte';
	import Skeleton from './Skeleton.svelte';

	interface Props {
		curriculumId: string;
	}
	let { curriculumId }: Props = $props();

	const ANSWERS: { value: Familiarity; label: MessageKey; often: MessageKey }[] = [
		{ value: 'learning', label: 'dialogueRun.learning', often: 'dialogueRun.learningOften' },
		{ value: 'well', label: 'dialogueRun.well', often: 'dialogueRun.wellOften' },
		{ value: 'by_heart', label: 'dialogueRun.byHeart', often: 'dialogueRun.byHeartOften' }
	];
	const answerLabel = (f: Familiarity) => t(ANSWERS.find((a) => a.value === f)!.label);

	let loading = $state<'loading' | 'loaded' | 'failed'>('loading');
	let open = $state(false);
	/** The dialogue whose three choices are showing. */
	let choosing = $state<number | null>(null);
	let saveFailed = $state<number | null>(null);

	async function load() {
		try {
			await dialogueRun.load(curriculumId);
			loading = 'loaded';
		} catch {
			loading = 'failed';
		}
	}
	onMount(() => {
		// Back on the course page: a lesson opened from here is opened by hand.
		dialogueRun.stop();
		void load();
	});

	const run = $derived(dialogueRun.get(curriculumId));
	const dialogues = $derived(run.dialogues);
	const learned = $derived(dialogues.filter((d) => d.learned));
	const newOne = $derived(dialogues.find((d) => !d.learned));
	const place = $derived(dialogueRun.resume(curriculumId));

	const byDay = (day: number) => dialogues.find((d) => d.day === day)!;
	/** How long the passes this device plays take. */
	function seconds(d: CurriculumDialogue): number {
		const has = dialoguePasses((p) => d.seconds[p] !== null);
		const passes = handsFreePassesPref.forLesson(has);
		return has.filter((p) => passes.isOn(p)).reduce((sum, p) => sum + d.seconds[p]!, 0);
	}
	const minutes = (list: CurriculumDialogue[]) =>
		t('dialogueRun.minutes', { count: Math.max(1, Math.round(list.reduce((s, d) => s + seconds(d), 0) / 60)) });

	function roundLine(at: RunPlace): string {
		const { days } = dialogueRun.round(curriculumId, at.round, false)!;
		return [t('dialogueRun.inRound', { count: days.length }), minutes(days.map(byDay))].join(' · ');
	}
	const smallLine = (d: CurriculumDialogue, ...more: string[]) =>
		[splitTitle(d.title).detail, minutes([d]), ...more].filter(Boolean).join(' · ');

	function play(at: RunPlace, all = false) {
		dialogueRun.start(curriculumId, at, all);
		// Repeat would play this one dialogue over and over.
		handsFreePref.set('on');
		handsFreePref.armHandoff();
		// In the same document, on the tap: a full load would lose the browser's leave to play.
		void goto(`/c/${curriculumId}/l/${byDay(at.day).lesson_id}`);
	}
	const playDay = (day: number) => play({ round: place?.round ?? run.round, day });

	async function answer(day: number, familiarity: Familiarity) {
		saveFailed = null;
		if (!(await dialogueRun.answer(curriculumId, day, familiarity))) saveFailed = day;
	}
</script>

{#if loading === 'loading'}
	<!-- The card's place, by the last list this device had: a course without
	     dialogues gets no card, so holding a place there would move the rows. -->
	{#if dialogues.length > 0}
		<div class="dialogues" data-testid="dialogues-pending">
			<div class="head">
				<span class="text">
					<b><Skeleton width="12rem" /></b>
					<small><Skeleton width="9rem" /></small>
					<small><Skeleton width="11rem" /></small>
				</span>
				<span class="play place"></span>
			</div>
			<div class="more"></div>
		</div>
	{/if}
{:else if loading === 'failed'}
	<LoadError message={t('dialogueRun.failed')} onretry={load} />
{:else if dialogues.length > 0}
	<section class="dialogues" aria-label={t('dialogueRun.title')}>
		<div class="head">
			{#if place}
				{@const start = splitTitle(byDay(place.day).title).name}
				<span class="text">
					<b>{t('dialogueRun.title')}</b>
					<small>{roundLine(place)}</small>
					<small>{run.day === null ? t('dialogueRun.startsAt', { title: start }) : t('dialogueRun.carriesOnAt', { title: start })}</small>
				</span>
				<button type="button" class="play" aria-label={t('dialogueRun.play')} onclick={() => play(place)}>
					<svg viewBox="0 0 16 16" width="1.1em" height="1.1em" aria-hidden="true"><polygon points="4,2 14,8 4,14" fill="currentColor" /></svg>
				</button>
			{:else}
				<span class="text">
					<b>{t('dialogueRun.title')}</b>
					<small>{t('dialogueRun.allResting')}</small>
				</span>
				<button type="button" class="pill" onclick={() => play(dialogueRun.resume(curriculumId, true)!, true)}>
					{t('dialogueRun.playAll')}
				</button>
			{/if}
		</div>
		<button type="button" class="more" aria-expanded={open} onclick={() => (open = !open)}>
			<span>{open ? t('dialogueRun.hide') : t('dialogueRun.show')}</span>
			<span aria-hidden="true">{open ? '▴' : '▾'}</span>
		</button>
		{#if open}
			{#if learned.length > 0}
				<div class="label">{t('dialogueRun.tapTitle')}</div>
			{/if}
			{#each learned as d (d.day)}
				<div class="row" class:resting={d.familiarity === 'by_heart'}>
					<button type="button" class="start" onclick={() => playDay(d.day)}>
						<b>{splitTitle(d.title).name}</b>
						<small>{smallLine(d)}</small>
					</button>
					<button
						type="button"
						class="pill"
						aria-expanded={choosing === d.day}
						onclick={() => (choosing = choosing === d.day ? null : d.day)}
					>{answerLabel(d.familiarity)} <span aria-hidden="true">▾</span></button>
				</div>
				{#if choosing === d.day}
					<div class="choices" role="group" aria-label={t('dialogueRun.question')}>
						{#each ANSWERS as a (a.value)}
							<button
								type="button"
								class:on={d.familiarity === a.value}
								aria-pressed={d.familiarity === a.value}
								onclick={() => answer(d.day, a.value)}
							>{t(a.label)}<small>{t(a.often)}</small></button>
						{/each}
					</div>
				{/if}
				{#if saveFailed === d.day}
					<p class="save-failed" role="alert">{t('dialogueRun.saveFailed')}</p>
				{/if}
			{/each}
			{#if newOne}
				<div class="label">{t('dialogueRun.newOne')}</div>
				<div class="row new">
					<button type="button" class="start" onclick={() => playDay(newOne.day)}>
						<b>{splitTitle(newOne.title).name}</b>
						<small>{run.includeNew ? smallLine(newOne, t('dialogueRun.playsLast')) : smallLine(newOne)}</small>
					</button>
					<!-- With nothing learned yet the new one is the whole run: there is nothing to leave it out of. -->
					{#if learned.length > 0}
						<button
							type="button"
							class="switch"
							role="switch"
							aria-checked={run.includeNew}
							aria-label={t('dialogueRun.includeNew')}
							onclick={() => dialogueRun.setIncludeNew(curriculumId, !run.includeNew)}
						></button>
					{/if}
				</div>
			{/if}
		{/if}
	</section>
{/if}

<style>
	.dialogues {
		margin-top: 0.75rem;
		border: 1px solid var(--color-border);
		border-radius: var(--radius-lg);
		background: var(--color-bg);
		overflow: hidden;
	}
	button {
		margin: 0;
		font: inherit;
		cursor: pointer;
	}
	.head,
	.row {
		display: grid;
		grid-template-columns: minmax(0, 1fr) auto;
		align-items: center;
		gap: 0.6rem;
		padding: 0.55rem 1rem;
	}
	.head {
		gap: 0.75rem;
		padding-block: 0.8rem;
	}
	.row {
		border-top: 1px solid var(--color-border);
	}
	.row.new {
		border-top: 0;
		padding-top: 0;
	}
	small {
		display: block;
		color: var(--color-muted);
		font-size: 0.8rem;
		font-weight: 400;
	}
	b {
		display: block;
		font-weight: 600;
		overflow-wrap: anywhere;
	}
	.play {
		display: grid;
		place-items: center;
		width: 52px;
		height: 52px;
		padding: 0;
		border: 0;
		border-radius: 50%;
		background: var(--color-primary);
		color: var(--color-on-primary);
	}
	.play.place {
		background: var(--color-surface-2);
	}
	.more {
		box-sizing: border-box;
		display: flex;
		justify-content: space-between;
		align-items: center;
		width: 100%;
		min-height: 44px;
		padding: 0.6rem 1rem;
		border: 0;
		border-top: 1px solid var(--color-border);
		border-radius: 0;
		background: none;
		color: var(--color-primary);
		font-size: 0.88rem;
		font-weight: 600;
		text-align: left;
	}
	.label {
		padding: 0.55rem 1rem 0.35rem;
		border-top: 1px solid var(--color-border);
		color: var(--color-muted);
		font-size: 0.8rem;
		font-weight: 600;
	}
	.start {
		min-height: 44px;
		padding: 0;
		border: 0;
		background: none;
		color: var(--color-text);
		font-size: 0.95rem;
		text-align: left;
	}
	.resting b {
		color: var(--color-muted);
	}
	.pill {
		min-height: 36px;
		padding: 0.35rem 0.7rem;
		border: 1px solid var(--color-border);
		border-radius: var(--radius-pill);
		background: var(--color-surface);
		color: var(--color-text);
		font-size: 0.8rem;
		font-weight: 600;
		white-space: nowrap;
	}
	.choices {
		display: grid;
		grid-template-columns: repeat(3, 1fr);
		margin: 0 1rem 0.7rem;
		border: 1px solid var(--color-border);
		border-radius: 12px;
		overflow: hidden;
	}
	.choices button {
		min-height: 44px;
		padding: 0.5rem 0.2rem;
		border: 0;
		border-left: 1px solid var(--color-border);
		border-radius: 0;
		background: var(--color-surface);
		color: var(--color-text);
		font-size: 0.86rem;
		font-weight: 600;
		line-height: 1.2;
	}
	.choices button:first-child {
		border-left: 0;
	}
	.choices small {
		font-size: 0.72rem;
	}
	.choices .on {
		background: color-mix(in srgb, var(--color-primary) 14%, var(--color-surface));
		color: var(--color-primary);
	}
	.save-failed {
		margin: 0;
		padding: 0 1rem 0.6rem;
		color: var(--color-danger);
		font-size: 0.85rem;
		font-weight: 600;
	}
	.switch {
		position: relative;
		width: 46px;
		height: 28px;
		padding: 0;
		border: 0;
		border-radius: var(--radius-pill);
		background: var(--color-muted);
	}
	.switch::after {
		content: '';
		position: absolute;
		top: 3px;
		left: 3px;
		width: 22px;
		height: 22px;
		border-radius: 50%;
		background: #fff;
		transition: left 0.15s ease;
	}
	.switch[aria-checked='true'] {
		background: var(--color-primary);
	}
	.switch[aria-checked='true']::after {
		left: 21px;
	}
</style>
