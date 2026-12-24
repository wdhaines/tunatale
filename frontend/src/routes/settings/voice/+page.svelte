<script lang="ts">
	import { onDestroy } from 'svelte';
	import { t } from '#lib/i18n/i18n.svelte.js';
	import { PHRASES, createVoiceTest, type Device } from '#lib/voiceTest.svelte.js';

	const test = createVoiceTest();
	onDestroy(() => test.destroy());

	const DEVICES: { value: Device; label: 'voiceTest.phone' | 'voiceTest.car' }[] = [
		{ value: 'phone', label: 'voiceTest.phone' },
		{ value: 'car', label: 'voiceTest.car' }
	];

	let note = $state('');
	let error = $state('');
	let sending = $state(false);

	/** Run a step that can fail, and say so on the page. */
	async function attempt(step: () => Promise<void> | void) {
		note = '';
		error = '';
		try {
			await step();
		} catch (e) {
			error = t('voiceTest.failed', { error: e instanceof Error ? e.message : String(e) });
		}
	}

	async function send() {
		sending = true;
		await attempt(async () => {
			note = t('settings.mediaTraceSent', { count: await test.send() });
		});
		sending = false;
	}
</script>

<svelte:head>
	<title>{t('voiceTest.heading')} · TunaTale</title>
</svelte:head>

<main class="voice">
	<a class="back" href="/settings">← {t('settings.heading')}</a>
	<h1>{t('voiceTest.heading')}</h1>
	<ol class="how">
		<li>{t('voiceTest.howDevice')}</li>
		<li>{t('voiceTest.howStart')}</li>
		<li>{t('voiceTest.howArm')}</li>
	</ol>

	<div class="controls">
		<div class="segmented" role="group" aria-label={t('voiceTest.where')}>
			{#each DEVICES as d (d.value)}
				<button
					type="button"
					class:active={test.device === d.value}
					aria-pressed={test.device === d.value}
					onclick={() => test.setDevice(d.value)}>{t(d.label)}</button
				>
			{/each}
		</div>
		<button type="button" class="main" onclick={() => attempt(() => test.toggle())}
			>{test.playing ? t('voiceTest.pauseSound') : t('voiceTest.startSound')}</button
		>
		<button type="button" onclick={send} disabled={sending || test.unsent === 0}>{t('settings.mediaTraceSend')}</button>
		<button type="button" onclick={() => test.clear()}>{t('settings.mediaTraceClear')}</button>
	</div>
	{#if note}<p class="note">{note}</p>{/if}
	{#if error}<p class="error" role="alert">{error}</p>{/if}
	{#if test.refused.length > 0}<p class="note">{t('voiceTest.refused', { actions: test.refused.join(', ') })}</p>{/if}

	<ul class="phrases">
		{#each PHRASES as wordings (wordings[0])}
			<li class="card">
				{#each wordings as phrase (phrase)}
					{@const result = test.result(phrase)}
					<div class="phrase" data-phrase={phrase}>
						<button
							type="button"
							class="arm"
							class:armed={test.armed === phrase}
							aria-pressed={test.armed === phrase}
							onclick={() => test.arm(phrase)}><span lang="en">{t(`voiceTest.say.${phrase}`)}</span></button
						>
						{#if result}
							<div class="result">
								{#each result.heard as h, i (i)}
									<code class:action={h.action}>{h.action ? '✓ ' : ''}+{h.after}s {h.what}</code>
								{/each}
								{#if test.armed === phrase}<span class="listening">{t('voiceTest.listening')}</span>{/if}
								{#if result.done && !result.heard.some((h) => h.action)}
									<span class="nothing">{t('voiceTest.nothing')}</span>
								{/if}
							</div>
						{/if}
					</div>
				{/each}
			</li>
		{/each}
	</ul>
</main>

<style>
	.voice {
		max-width: 42rem;
		margin: 0 auto;
		padding: 1.5rem 1rem 3rem;
	}
	.back {
		display: inline-flex;
		align-items: center;
		min-height: 44px;
	}
	h1 {
		margin: 0;
		font-size: 1.6rem;
	}
	.how {
		padding-left: 1.25rem;
		font-size: 0.9rem;
		color: var(--color-muted);
	}
	.controls {
		position: sticky;
		top: 0;
		z-index: 1;
		display: flex;
		flex-wrap: wrap;
		gap: 0.5rem;
		padding: 0.5rem 0;
		background: var(--color-bg);
	}
	button {
		min-height: 44px;
		padding: 0.4rem 0.9rem;
		border: 1px solid var(--color-border);
		border-radius: var(--radius-pill);
		background: var(--color-surface);
		color: var(--color-text);
		font-size: 0.9rem;
		font-weight: 600;
		cursor: pointer;
	}
	button:disabled {
		opacity: 0.5;
		cursor: default;
	}
	.segmented {
		display: inline-flex;
		gap: 0.2rem;
	}
	button.active,
	button.main,
	button.armed {
		border-color: var(--color-primary);
		background: var(--color-primary);
		color: var(--color-on-primary);
	}
	.phrases {
		display: flex;
		flex-direction: column;
		gap: 0.75rem;
		margin: 0.75rem 0 0;
		padding: 0;
		list-style: none;
	}
	.phrases .card {
		display: flex;
		flex-direction: column;
		gap: 0.6rem;
	}
	.phrase {
		display: flex;
		flex-wrap: wrap;
		align-items: center;
		gap: 0.6rem;
	}
	.result {
		display: flex;
		flex-direction: column;
		font-size: 0.8rem;
		overflow-wrap: anywhere;
	}
	code {
		color: var(--color-muted);
	}
	code.action {
		color: var(--color-text);
		font-weight: 700;
	}
	.nothing,
	.listening,
	.note,
	.error {
		margin: 0;
		font-size: 0.85rem;
	}
	.error {
		color: var(--color-danger);
	}
</style>
