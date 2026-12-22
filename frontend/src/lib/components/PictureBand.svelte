<script lang="ts">
	// The sentence band under a card's picture (tunatale-fau0.7): pick a line from the
	// card's own examples, or type one, and see the front exactly as it will be drawn.
	import { onMount } from 'svelte';
	import type { PictureBandPreview, PictureBandResponse, SRSItemDetail } from '#lib/api.js';
	import { api } from '#lib/api.js';
	import { t } from '#lib/i18n/i18n.svelte.js';

	const PREVIEW_DELAY_MS = 250;

	let { item, onsaved }: { item: SRSItemDetail; onsaved: () => void } = $props();

	let line = $state('');
	let saved = $state<string | null>(null);
	let suggestions = $state<PictureBandResponse['suggestions']>([]);
	let adaptable = $state(false);
	let noneAdapted = $state(false);
	let adapted = $state<string[]>([]);
	let preview = $state<PictureBandPreview | null>(null);
	let working = $state<'' | 'adapt' | 'save'>('');
	let error = $state<string | null>(null);

	let timer: ReturnType<typeof setTimeout> | undefined;
	let asked = 0;

	const message = (e: unknown) => (e instanceof Error ? e.message : String(e));

	onMount(() => {
		load();
		return () => clearTimeout(timer);
	});

	async function load() {
		try {
			const band = await api.getPictureBand(item.id);
			saved = band.line;
			suggestions = band.suggestions;
			adaptable = band.adaptable;
			// A slow answer must not replace what the learner has typed or picked since.
			if (asked === 0) line = band.line ?? '';
		} catch (e) {
			error = message(e);
		}
	}

	/** Draw the line once typing rests; an answer to an older line is dropped. */
	function changed(delay = PREVIEW_DELAY_MS) {
		clearTimeout(timer);
		preview = null;
		error = null;
		const mine = ++asked;
		if (!line.trim()) return;
		timer = setTimeout(async () => {
			try {
				const drawn = await api.previewPictureBand(item.id, line);
				if (mine === asked) preview = drawn;
			} catch (e) {
				if (mine === asked) error = message(e);
			}
		}, delay);
	}

	function pick(suggestion: string) {
		line = suggestion;
		changed(0);
	}

	async function adapt() {
		working = 'adapt';
		error = null;
		try {
			const known = new Set(suggestions.map((s) => s.line));
			const fresh = (await api.adaptPictureBand(item.id)).suggestions.filter((s) => !known.has(s.line));
			suggestions = [...suggestions, ...fresh];
			adapted = [...adapted, ...fresh.map((s) => s.line)];
			noneAdapted = fresh.length === 0;
		} catch (e) {
			error = message(e);
		} finally {
			working = '';
		}
	}

	async function write(call: () => Promise<unknown>) {
		working = 'save';
		error = null;
		try {
			await call();
			onsaved();
		} catch (e) {
			error = message(e);
		} finally {
			working = '';
		}
	}
</script>

<section class="band">
	<h3>{t('pictureBand.title')}</h3>
	<p class="muted">{t('pictureBand.hint')}</p>
	{#if error}
		<p class="problem" role="alert">{error}</p>
	{/if}
	{#if suggestions.length > 0}
		<ul>
			{#each suggestions as s (s.line)}
				<li>
					<button class="suggestion" class:picked={s.line === line} onclick={() => pick(s.line)}>
						<span lang={item.language_code}>{s.line}</span>
						<span class="muted">{s.english}</span>
						{#if adapted.includes(s.line)}
							<span class="muted">{t('pictureBand.adapted')}</span>
						{/if}
					</button>
				</li>
			{/each}
		</ul>
	{/if}
	{#if adaptable}
		<button onclick={adapt} disabled={working !== ''}>
			{working === 'adapt' ? t('pictureBand.adapting') : t('pictureBand.adapt')}
		</button>
	{/if}
	{#if noneAdapted}
		<p class="muted" role="status">{t('pictureBand.noneAdapted')}</p>
	{/if}
	<input
		type="text"
		aria-label={t('pictureBand.line')}
		lang={item.language_code}
		placeholder="___"
		autocomplete="off"
		bind:value={line}
		oninput={() => changed()}
	/>
	{#if preview?.problem}
		<p class="problem" role="status">{preview.problem}</p>
	{:else if preview?.svg}
		<img class="preview" src={`data:image/svg+xml;charset=utf-8,${encodeURIComponent(preview.svg)}`} alt={t('pictureBand.preview')} />
	{/if}
	<div class="actions">
		<button onclick={() => write(() => api.setPictureBand(item.id, line))} disabled={working !== '' || !preview?.svg || line.trim() === saved}>
			{t('pictureBand.save')}
		</button>
		{#if saved !== null}
			<button class="danger" onclick={() => write(() => api.removePictureBand(item.id))} disabled={working !== ''}>
				{t('pictureBand.remove')}
			</button>
		{/if}
	</div>
</section>

<style>
	.band {
		display: flex;
		flex-direction: column;
		align-items: flex-start;
		gap: 0.5rem;
		margin-bottom: 1rem;
	}
	h3,
	p,
	ul {
		margin: 0;
	}
	h3 {
		font-size: 0.9rem;
		font-weight: 600;
	}
	.muted {
		color: var(--color-muted);
		font-size: 0.85rem;
	}
	.problem {
		color: var(--color-danger);
		font-size: 0.85rem;
	}
	ul {
		list-style: none;
		padding: 0;
		width: 100%;
		display: grid;
		gap: 0.35rem;
	}
	.suggestion {
		width: 100%;
		display: flex;
		flex-direction: column;
		align-items: flex-start;
		gap: 0.1rem;
		padding: 0.4rem 0.6rem;
		border: 1px solid var(--color-border);
		border-radius: var(--radius);
		background: none;
		color: var(--color-text);
		text-align: left;
		cursor: pointer;
	}
	.suggestion:hover,
	.suggestion.picked {
		border-color: var(--color-primary);
	}
	input {
		width: 100%;
		box-sizing: border-box;
		padding: 0.35rem 0.6rem;
		border: 1px solid var(--color-border);
		border-radius: var(--radius);
		background: var(--color-surface);
		color: var(--color-text);
		font-size: 1rem;
	}
	.preview {
		width: 260px;
		max-width: 100%;
		border: 1px solid var(--color-border);
		border-radius: var(--radius);
	}
	.actions {
		display: flex;
		flex-wrap: wrap;
		gap: 0.5rem;
	}
	.danger {
		border-color: var(--color-danger);
		color: var(--color-danger);
	}
</style>
