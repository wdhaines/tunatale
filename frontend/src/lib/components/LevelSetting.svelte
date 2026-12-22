<script lang="ts">
	import { api, type CefrLevel, type EffectiveLevel } from '#lib/api.js';
	import { levelText } from '#lib/cefrLevel.js';
	import { t } from '#lib/i18n/i18n.svelte.js';
	import { languageStore } from '#lib/stores/language.svelte.js';

	// The level new content is written at, one per language (tunatale-ny9k): it follows
	// the course, or the learner sets it here.
	const LEVELS: CefrLevel[] = ['A1', 'A2', 'B1', 'B2'];

	let current = $state<EffectiveLevel | null>(null);
	let error = $state('');

	const chosen = $derived(current?.source === 'override' ? current.level : '');

	// Only the newest request may land: a slow answer for a language just left, or
	// for a choice just changed, would otherwise show the wrong level.
	let newest = 0;
	async function show(request: Promise<EffectiveLevel>) {
		const mine = ++newest;
		error = '';
		try {
			const level = await request;
			if (mine === newest) current = level;
		} catch (e) {
			if (mine === newest) error = t('settings.levelFailed', { error: e instanceof Error ? e.message : String(e) });
		}
	}

	$effect(() => {
		// The header can switch language while this page is open. No code yet = still finding out.
		if (!languageStore.code) return;
		current = null;
		void show(api.getCefrLevel());
	});
</script>

<section class="card level">
	<div class="head">
		<h2>{t('home.cefrLabel')}</h2>
		<p>{t('settings.levelDesc')}</p>
		{#if current}<p class="now" data-testid="level-now">{levelText(current)}</p>{/if}
		{#if error}<p class="error" role="alert">{error}</p>{/if}
	</div>
	<div class="choices" role="group" aria-label={t('home.cefrLabel')}>
		<button
			type="button"
			class:active={current !== null && chosen === ''}
			aria-pressed={current !== null && chosen === ''}
			disabled={current === null}
			onclick={() => show(api.setCefrLevel(null))}>{t('settings.levelAuto')}</button
		>
		{#each LEVELS as level (level)}
			<button
				type="button"
				class:active={chosen === level}
				aria-pressed={chosen === level}
				disabled={current === null}
				onclick={() => show(api.setCefrLevel(level))}>{level}</button
			>
		{/each}
	</div>
</section>

<style>
	.level {
		display: flex;
		flex-wrap: wrap;
		align-items: center;
		justify-content: space-between;
		gap: 1rem;
	}
	h2 {
		margin: 0;
		font-size: 1.05rem;
	}
	.head p {
		margin: 0.2rem 0 0;
		font-size: 0.85rem;
		color: var(--color-muted);
	}
	.head .now {
		color: var(--color-text);
		font-weight: 600;
	}
	.head .error {
		color: var(--color-danger);
	}
	.choices {
		display: inline-flex;
		padding: 0.2rem;
		gap: 0.2rem;
		border: 1px solid var(--color-border);
		border-radius: var(--radius-pill);
		background: var(--color-surface-2);
	}
	button {
		padding: 0.35rem 0.75rem;
		border: none;
		border-radius: var(--radius-pill);
		background: transparent;
		color: var(--color-secondary);
		font-size: 0.85rem;
		font-weight: 600;
		cursor: pointer;
	}
	button.active {
		background: var(--color-surface);
		color: var(--color-primary);
		box-shadow: var(--shadow-sm);
	}
</style>
