<script lang="ts">
	// The "Sounds wrong?" sheet (tunatale-n4hj), opened from the Cards page's row menu (tunatale-d4h5). Owner decisions on
	// the mockup, 2026-12-04: label the take (wrong letter, what happened, what
	// was heard; all optional), draw a new one, hear old against new, keep one.
	// A Forvo recording offers another speaker or the app's voice. Every report
	// is saved before the draw, so a label survives a draw that fails.
	import type { AudioLabel, SRSItemDetail } from '#lib/api.js';
	import { api } from '#lib/api.js';
	import { t } from '#lib/i18n/i18n.svelte.js';

	let {
		item,
		onclose,
		onkept
	}: {
		item: SRSItemDetail;
		onclose: () => void;
		onkept: (audioUrl: string) => void;
	} = $props();

	type Stage = 'form' | 'drawing' | 'result' | 'noSpeaker' | 'failed';
	const VOICE_LABELS: AudioLabel[] = ['stress', 'sound', 'twice', 'english', 'other'];
	const FORVO_LABELS: AudioLabel[] = ['wrong_word', 'stress', 'bad_recording', 'other'];

	const forvo = $derived(item.audio_source === 'forvo');
	const labels = $derived(forvo ? FORVO_LABELS : VOICE_LABELS);
	const letters = $derived([...item.text]);

	let stage = $state<Stage>('form');
	let picked = $state<number[]>([]);
	let what = $state<AudioLabel[]>([]);
	let heard = $state('');
	let reportId = $state<number | null>(null);
	// After "Still wrong, again" the next report labels the take this one drew.
	let previousReportId = $state<number | null>(null);
	let candidate = $state<{ url: string; source: string } | null>(null);
	let failure = $state('');
	let newEl: HTMLAudioElement | undefined = $state();
	let oldEl: HTMLAudioElement | undefined = $state();

	function toggle<T>(list: T[], value: T): T[] {
		return list.includes(value) ? list.filter((v) => v !== value) : [...list, value];
	}

	async function drawOn(id: number, source: 'tts' | 'forvo') {
		stage = 'drawing';
		try {
			const drawn = await api.drawAudioTake(id, source);
			candidate = { url: drawn.candidate_url, source: drawn.candidate_source };
			stage = 'result';
		} catch (e) {
			const err = e as Error & { status?: number; detail?: unknown };
			if (err.status === 409 && err.detail === 'no_other_speaker') {
				stage = 'noSpeaker';
			} else {
				failure = typeof err.detail === 'string' ? err.detail : err.message;
				stage = 'failed';
			}
		}
	}

	async function submit(source: 'tts' | 'forvo') {
		stage = 'drawing';
		try {
			reportId = await api.reportAudio(
				item.id,
				{ letters: [...picked].sort((a, b) => a - b), what: [...what], heard: heard.trim() },
				previousReportId
			);
		} catch (e) {
			failure = (e as Error).message;
			stage = 'failed';
			return;
		}
		await drawOn(reportId, source);
	}

	async function decide(verdict: 'keep_new' | 'keep_old' | 'again') {
		// Only the result stage decides, and it is reached only with a report drawn.
		const decided = await api.decideAudioTake(reportId as number, verdict);
		if (verdict === 'keep_new' && decided.audio_url) onkept(decided.audio_url);
		if (verdict === 'again') {
			previousReportId = reportId;
			reportId = null;
			candidate = null;
			picked = [];
			what = [];
			heard = '';
			stage = 'form';
			return;
		}
		onclose();
	}
</script>

<div class="scrim" aria-hidden="true" onclick={onclose}></div>
<div class="sheet" role="dialog" aria-modal="true" aria-labelledby="sounds-wrong-title">
	{#if stage === 'form'}
		<h3 id="sounds-wrong-title">{t('soundsWrong.title', { word: item.text })}</h3>
		<p class="intro">{forvo ? t('soundsWrong.introForvo') : t('soundsWrong.introVoice')}</p>

		{#if !forvo}
			<p class="label">{t('soundsWrong.lettersLabel')}</p>
			<div class="letters">
				{#each letters as letter, i (i)}
					<button
						type="button"
						class="letter"
						class:on={picked.includes(i)}
						aria-pressed={picked.includes(i)}
						aria-label={t('soundsWrong.letterAria', { n: i + 1, letter })}
						onclick={() => (picked = toggle(picked, i))}>{letter}</button
					>
				{/each}
			</div>
		{/if}

		<p class="label">{t('soundsWrong.whatLabel')}</p>
		<div class="chips">
			{#each labels as code (code)}
				<button
					type="button"
					class="chip"
					class:on={what.includes(code)}
					aria-pressed={what.includes(code)}
					onclick={() => (what = toggle(what, code))}>{t(`soundsWrong.label.${code}`)}</button
				>
			{/each}
		</div>

		<label class="label" for="sounds-wrong-heard">{t('soundsWrong.heardLabel')}</label>
		<input id="sounds-wrong-heard" class="heard" type="text" autocomplete="off" bind:value={heard} />

		{#if forvo}
			<div class="row">
				<button type="button" class="primary" onclick={() => submit('forvo')}>{t('soundsWrong.anotherSpeaker')}</button>
				<button type="button" class="secondary" onclick={() => submit('tts')}>{t('soundsWrong.appVoice')}</button>
			</div>
		{:else}
			<button type="button" class="primary wide" onclick={() => submit('tts')}>{t('soundsWrong.newTake')}</button>
		{/if}
		<button type="button" class="link" onclick={onclose}>{t('soundsWrong.cancel')}</button>
	{:else if stage === 'drawing'}
		<h3 id="sounds-wrong-title">{t('soundsWrong.resultTitle', { word: item.text })}</h3>
		<div class="spin" role="status">
			<span class="dial" aria-hidden="true"></span>
			<span>{t('soundsWrong.drawing')}</span>
		</div>
	{:else if stage === 'result' && candidate}
		<h3 id="sounds-wrong-title">{t('soundsWrong.resultTitle', { word: item.text })}</h3>
		<div class="take">
			<audio bind:this={newEl} src={candidate.url} autoplay preload="auto"></audio>
			<button type="button" class="play" aria-label={t('soundsWrong.playNew')} onclick={() => newEl?.play().catch(() => {})}>▶</button>
			<div>
				<strong>{t('soundsWrong.newLabel')}</strong>
				<span class="note">{candidate.source === 'forvo' ? t('soundsWrong.newFromForvo') : t('soundsWrong.newFromVoice')}</span>
			</div>
		</div>
		<div class="take old">
			<audio bind:this={oldEl} src={item.audio_url} preload="auto"></audio>
			<button type="button" class="play" aria-label={t('soundsWrong.playOld')} onclick={() => oldEl?.play().catch(() => {})}>▶</button>
			<div>
				<strong>{t('soundsWrong.oldLabel')}</strong>
				<span class="note">{t('soundsWrong.oldNote')}</span>
			</div>
		</div>
		<div class="row">
			<button type="button" class="keep" onclick={() => decide('keep_new')}>{t('soundsWrong.keepNew')}</button>
			<button type="button" class="secondary" onclick={() => decide('again')}>{t('soundsWrong.again')}</button>
		</div>
		<button type="button" class="link" onclick={() => decide('keep_old')}>{t('soundsWrong.keepOld')}</button>
	{:else if stage === 'noSpeaker'}
		<h3 id="sounds-wrong-title">{t('soundsWrong.resultTitle', { word: item.text })}</h3>
		<p class="intro">{t('soundsWrong.noOtherSpeaker')}</p>
		<div class="row">
			<button type="button" class="primary" onclick={() => reportId !== null && drawOn(reportId, 'tts')}>{t('soundsWrong.appVoice')}</button>
			<button type="button" class="secondary" onclick={onclose}>{t('soundsWrong.close')}</button>
		</div>
	{:else}
		<h3 id="sounds-wrong-title">{t('soundsWrong.resultTitle', { word: item.text })}</h3>
		<p class="intro">{t('soundsWrong.failed', { detail: failure })}</p>
		<button type="button" class="secondary wide" onclick={onclose}>{t('soundsWrong.close')}</button>
	{/if}
</div>

<style>
	.scrim {
		position: fixed;
		inset: 0;
		background: rgba(20, 20, 20, 0.38);
		z-index: 50;
	}
	.sheet {
		position: fixed;
		left: 0;
		right: 0;
		bottom: 0;
		z-index: 51;
		max-width: 700px;
		margin: 0 auto;
		box-sizing: border-box;
		max-height: 90vh;
		overflow-y: auto;
		background: var(--color-surface);
		color: var(--color-text);
		border-radius: 18px 18px 0 0;
		box-shadow: 0 -6px 24px rgba(0, 0, 0, 0.18);
		padding: 1rem 1.1rem calc(1.2rem + env(safe-area-inset-bottom, 0px));
	}
	h3 {
		margin: 0.1rem 0 0.2rem;
		font-size: 1.1rem;
		font-weight: 800;
	}
	.intro {
		margin: 0 0 0.6rem;
		color: var(--color-muted);
		font-size: 0.9rem;
	}
	.label {
		display: block;
		margin: 0.7rem 0 0.35rem;
		font-size: 0.75rem;
		font-weight: 700;
		letter-spacing: 0.08em;
		text-transform: uppercase;
		color: var(--color-muted);
	}
	.letters,
	.chips {
		display: flex;
		flex-wrap: wrap;
		gap: 0.35rem;
	}
	.letters {
		justify-content: center;
	}
	.letter {
		min-width: 2.4rem;
		min-height: 2.75rem;
		border: 1px solid var(--color-border);
		border-radius: 8px;
		background: transparent;
		color: inherit;
		font: inherit;
		font-size: 1.35rem;
		font-weight: 700;
	}
	.chip {
		min-height: 2.75rem;
		padding: 0 0.8rem;
		border: 1px solid var(--color-border);
		border-radius: 999px;
		background: transparent;
		color: inherit;
		font: inherit;
	}
	.letter.on {
		background: var(--color-danger);
		border-color: var(--color-danger);
		color: var(--color-on-primary);
	}
	.chip.on {
		background: var(--color-primary);
		border-color: var(--color-primary);
		color: var(--color-on-primary);
	}
	.heard {
		width: 100%;
		box-sizing: border-box;
		min-height: 2.75rem;
		padding: 0.5rem 0.7rem;
		border: 1px solid var(--color-border);
		border-radius: 10px;
		background: transparent;
		color: inherit;
		font: inherit;
		font-size: 16px;
	}
	.row {
		display: grid;
		grid-template-columns: minmax(0, 1fr) minmax(0, 1fr);
		gap: 0.5rem;
		margin-top: 0.9rem;
	}
	.primary,
	.secondary,
	.keep {
		min-height: 46px;
		border-radius: 999px;
		font: inherit;
		font-weight: 700;
	}
	.primary {
		border: 0;
		background: var(--color-primary);
		color: var(--color-on-primary);
	}
	.keep {
		border: 0;
		background: var(--color-success);
		color: var(--color-on-primary);
	}
	.secondary {
		border: 1px solid var(--color-border);
		background: transparent;
		color: inherit;
	}
	.wide {
		display: block;
		width: 100%;
		margin-top: 0.9rem;
	}
	.link {
		display: block;
		margin: 0.6rem auto 0;
		min-height: 44px;
		border: 0;
		background: none;
		color: var(--color-muted);
		font: inherit;
		text-decoration: underline;
	}
	.take {
		display: flex;
		align-items: center;
		gap: 0.8rem;
		margin: 0.4rem 0;
		padding: 0.6rem 0.7rem;
		border: 1px solid var(--color-border);
		border-radius: 12px;
	}
	.take div {
		display: flex;
		flex-direction: column;
	}
	.take.old {
		opacity: 0.75;
	}
	.play {
		width: 2.75rem;
		height: 2.75rem;
		flex: none;
		border: 0;
		border-radius: 50%;
		background: var(--color-text);
		color: var(--color-surface);
		font-size: 1rem;
	}
	.note {
		font-size: 0.85rem;
		color: var(--color-muted);
	}
	.spin {
		display: flex;
		flex-direction: column;
		align-items: center;
		gap: 0.6rem;
		padding: 1.4rem 0;
	}
	.dial {
		width: 34px;
		height: 34px;
		border-radius: 50%;
		border: 4px solid var(--color-border);
		border-top-color: var(--color-primary);
		animation: turn 0.9s linear infinite;
	}
	@keyframes turn {
		to {
			transform: rotate(360deg);
		}
	}
	@media (prefers-reduced-motion: reduce) {
		.dial {
			animation: none;
		}
	}
</style>
