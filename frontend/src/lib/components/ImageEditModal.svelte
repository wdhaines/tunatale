<script lang="ts">
	import { untrack } from 'svelte';
	import type { SRSItemDetail, ImageCandidate, ImageItemResponse, LangeekCandidatesResponse } from '#lib/api.js';
	import { api } from '#lib/api.js';
	import { t } from '#lib/i18n/i18n.svelte.js';

	let { item, onclose, onupdated }: {
		item: SRSItemDetail;
		onclose: () => void;
		onupdated: () => void;
	} = $props();

	let candidates = $state<ImageCandidate[]>([]);
	let candidateQuery = $state('');
	let candidateLoading = $state(false);
	let candidateError = $state<string | null>(null);
	let noApiKey = $state(false);

	// LanGeek's illustrated senses (tunatale-iiwm.3): the learner picks the
	// sense, so each picture carries its definition. Null until it answers.
	let langeek = $state<LangeekCandidatesResponse | null>(null);
	let langeekFailed = $state(false);

	let pasteUrl = $state('');
	let pasteLoading = $state(false);

	let busy = $state(false);
	let error = $state<string | null>(null);

	// tunatale-iiwm.10: a picture another card already shows is saved anyway
	// (the owner may share one on purpose), and the modal stays open to say so.
	// Once saved, every way out refreshes the list.
	let sharedWith = $state<ImageItemResponse['shared_with']>(null);

	function afterSave(resp: ImageItemResponse) {
		if (resp.shared_with) sharedWith = resp.shared_with;
		else onupdated();
	}

	function close() {
		if (sharedWith) onupdated();
		else onclose();
	}

	function handleKeydown(e: KeyboardEvent) {
		if (e.key === 'Escape') close();
	}

	function handleBackdropClick(e: MouseEvent) {
		if (e.target === e.currentTarget) close();
	}

	async function loadLangeek() {
		langeekFailed = false;
		try {
			langeek = await api.fetchLangeekCandidates(item.id, candidateQuery || undefined);
		} catch {
			langeek = null;
			langeekFailed = true;
		}
	}

	async function search() {
		loadLangeek();
		loadCandidates();
	}

	async function loadCandidates() {
		candidateLoading = true;
		candidateError = null;
		noApiKey = false;
		candidates = [];
		try {
			const resp = await api.fetchImageCandidates(item.id, candidateQuery || undefined);
			if (resp.status === 'rate_limited') {
				candidateError = t('imageEditModal.rateLimited');
				return;
			}
			if (resp.status === 'api_error') {
				candidateError = t('imageEditModal.pixabayUnavailable');
				return;
			}
			candidates = resp.candidates;
		} catch (e) {
			const msg = e instanceof Error ? e.message : String(e);
			if (msg.includes('409')) {
				noApiKey = true;
			} else {
				candidateError = msg || t('imageEditModal.fetchFailed');
			}
		} finally {
			candidateLoading = false;
		}
	}

	async function selectCandidate(url: string) {
		busy = true;
		error = null;
		try {
			afterSave(await api.setItemImageFromUrl(item.id, url));
		} catch (e) {
			error = e instanceof Error ? e.message : String(e);
		} finally {
			busy = false;
		}
	}

	async function removeImage() {
		busy = true;
		error = null;
		try {
			await api.removeItemImage(item.id);
			onupdated();
		} catch (e) {
			error = e instanceof Error ? e.message : String(e);
		} finally {
			busy = false;
		}
	}

	async function setFromPaste() {
		if (!pasteUrl.trim()) return;
		pasteLoading = true;
		error = null;
		try {
			const resp = await api.setItemImageFromUrl(item.id, pasteUrl.trim());
			pasteUrl = '';
			afterSave(resp);
		} catch (e) {
			error = e instanceof Error ? e.message : String(e);
		} finally {
			pasteLoading = false;
		}
	}

	async function handleFileUpload(e: Event) {
		const input = e.target as HTMLInputElement;
		const file = input.files?.[0];
		if (!file) return;
		busy = true;
		error = null;
		try {
			afterSave(await api.uploadItemImage(item.id, file));
		} catch (err) {
			error = err instanceof Error ? err.message : String(err);
		} finally {
			busy = false;
			input.value = '';
		}
	}

	// Load once on mount. untrack: loadCandidates reads candidateQuery (bound to
	// the search box) synchronously, so without this the effect would re-run —
	// and fire a Pixabay search — on every keystroke. Re-search is driven only
	// by the explicit Search button / Enter key.
	$effect(() => {
		untrack(() => search());
	});
</script>

<!-- svelte-ignore a11y_no_static_element_interactions -->
<div class="backdrop" role="dialog" tabindex="-1" aria-label={t('imageEditModal.ariaEditImage')} onclick={handleBackdropClick} onkeydown={handleKeydown}>
	<!-- svelte-ignore a11y_no_static_element_interactions -->
	<div class="modal" onclick={(e) => e.stopPropagation()} onkeydown={(e) => e.stopPropagation()} tabindex="-1">
		<div class="modal-header">
			<h2>{t('imageEditModal.title')}</h2>
			<button class="close-btn" onclick={close} aria-label={t('imageEditModal.close')}>&times;</button>
		</div>

		{#if error}
			<p class="error" role="alert">{error}</p>
		{/if}

		{#if sharedWith}
			<div class="shared" role="status">
				<span>{t('imageEditModal.sharedWith', { id: sharedWith.id, text: sharedWith.text })}</span>
				<button onclick={onupdated}>{t('imageEditModal.done')}</button>
			</div>
		{/if}

		{#if busy}
			<p class="muted">{t('imageEditModal.working')}</p>
		{/if}

		<section class="current-image">
			<h3>{t('imageEditModal.currentImage')}</h3>
			{#if item.image_url}
				<div class="current-img-wrap">
					<img src={item.image_url} alt={item.text} class="current-img" />
					<button class="danger" onclick={removeImage} disabled={busy}>{t('imageEditModal.remove')}</button>
				</div>
			{:else}
				<p class="muted">{t('imageEditModal.noImage')}</p>
			{/if}
		</section>

		{#if langeekFailed || (langeek && langeek.status !== 'disabled')}
		<section class="langeek-section">
			<h3>{t('imageEditModal.langeekCandidates')}</h3>
			{#if langeekFailed || langeek?.status === 'api_error'}
				<p class="muted">{t('imageEditModal.langeekUnavailable')}</p>
			{:else if langeek && langeek.senses.length > 0}
				<div class="langeek-grid">
					{#each langeek.senses as sense (sense.sense_id)}
						<button class="langeek-btn" onclick={() => selectCandidate(sense.photo_url)} disabled={busy} title={sense.definition}>
							<img src={sense.photo_url} alt={sense.definition} />
							<span class="definition">{sense.definition}</span>
						</button>
					{/each}
				</div>
			{:else if langeek}
				<p class="muted">{t('imageEditModal.langeekNone', { term: langeek.term })}</p>
			{/if}
		</section>
		{/if}

		{#if !noApiKey}
		<section class="candidates-section">
			<h3>{t('imageEditModal.pixabayCandidates')}</h3>
			<div class="candidate-controls">
				<input
					type="text"
					placeholder={t('imageEditModal.searchQuery')}
					bind:value={candidateQuery}
					onkeydown={(e) => { if (e.key === 'Enter') search(); }}
				/>
				<button onclick={search} disabled={candidateLoading}>
					{candidateLoading ? t('imageEditModal.searching') : t('imageEditModal.search')}
				</button>
			</div>
			{#if candidateError}
				<p class="muted">{candidateError}</p>
			{:else if candidates.length > 0}
				<div class="candidate-grid">
					{#each candidates as c (c.webformat_url)}
						<button class="candidate-btn" onclick={() => selectCandidate(c.webformat_url)} disabled={busy} title={c.tags}>
							<img src={c.preview_url} alt={c.tags} />
						</button>
					{/each}
				</div>
			{:else if !candidateLoading}
				<p class="muted">{t('imageEditModal.noResults')}</p>
			{/if}
		</section>
		{/if}

		<section class="paste-section">
			<h3>{t('imageEditModal.pasteUrl')}</h3>
			<div class="paste-controls">
				<input
					type="url"
					placeholder={t('imageEditModal.urlPlaceholder')}
					bind:value={pasteUrl}
					onkeydown={(e) => { if (e.key === 'Enter') setFromPaste(); }}
				/>
				<button onclick={setFromPaste} disabled={pasteLoading || !pasteUrl.trim()}>
					{t('imageEditModal.set')}
				</button>
			</div>
		</section>

		<section class="upload-section">
			<h3>{t('imageEditModal.uploadFile')}</h3>
			<input type="file" accept="image/*" onchange={handleFileUpload} disabled={busy} />
		</section>
	</div>
</div>

<style>
	.backdrop {
		position: fixed;
		inset: 0;
		z-index: 100;
		display: flex;
		align-items: center;
		justify-content: center;
		background: rgba(0, 0, 0, 0.5);
	}
	.modal {
		background: var(--color-surface);
		border-radius: var(--radius-lg);
		box-shadow: var(--shadow);
		padding: 1.5rem;
		max-width: 600px;
		width: 90vw;
		max-height: 80vh;
		overflow-y: auto;
	}
	.modal-header {
		display: flex;
		justify-content: space-between;
		align-items: center;
		margin-bottom: 1rem;
	}
	.modal-header h2 {
		margin: 0;
		font-size: 1.2rem;
	}
	.close-btn {
		background: none;
		border: none;
		font-size: 1.5rem;
		cursor: pointer;
		padding: 0;
		line-height: 1;
		color: var(--color-muted);
	}
	.close-btn:hover {
		color: var(--color-text);
	}
	section {
		margin-bottom: 1rem;
	}
	section h3 {
		margin: 0 0 0.5rem;
		font-size: 0.9rem;
		font-weight: 600;
	}
	.muted {
		color: var(--color-muted);
		font-size: 0.85rem;
	}
	.error {
		color: var(--color-danger);
		font-size: 0.85rem;
		padding: 0.4rem;
		border: 1px solid var(--color-danger);
		border-radius: var(--radius);
		margin-bottom: 0.5rem;
	}
	.shared {
		display: flex;
		flex-wrap: wrap;
		align-items: center;
		gap: 0.5rem;
		font-size: 0.85rem;
		padding: 0.4rem;
		border: 1px solid var(--color-warning);
		border-radius: var(--radius);
		margin-bottom: 0.5rem;
	}
	.current-img-wrap {
		display: flex;
		align-items: center;
		gap: 0.75rem;
	}
	.current-img {
		width: 6rem;
		height: 6rem;
		object-fit: cover;
		border-radius: var(--radius);
	}
	.candidate-controls, .paste-controls {
		display: flex;
		gap: 0.5rem;
		margin-bottom: 0.5rem;
	}
	.candidate-controls input, .paste-controls input {
		flex: 1;
		padding: 0.35rem 0.6rem;
		border: 1px solid var(--color-border);
		border-radius: var(--radius);
		background: var(--color-surface);
		color: var(--color-text);
		font-size: 0.85rem;
	}
	.candidate-grid {
		display: grid;
		grid-template-columns: repeat(auto-fill, minmax(5rem, 1fr));
		gap: 0.5rem;
	}
	.candidate-btn {
		padding: 0;
		border: 2px solid transparent;
		border-radius: var(--radius);
		overflow: hidden;
		cursor: pointer;
		background: none;
		aspect-ratio: 1;
	}
	.langeek-grid {
		display: grid;
		grid-template-columns: repeat(auto-fill, minmax(7.5rem, 1fr));
		gap: 0.5rem;
	}
	.langeek-btn {
		display: flex;
		flex-direction: column;
		gap: 0.25rem;
		padding: 0.25rem;
		border: 2px solid transparent;
		border-radius: var(--radius);
		cursor: pointer;
		background: none;
		color: var(--color-text);
		text-align: left;
	}
	.langeek-btn:hover {
		border-color: var(--color-primary);
	}
	.langeek-btn img {
		width: 100%;
		aspect-ratio: 1;
		object-fit: contain;
		background: #fff;
		border-radius: var(--radius);
	}
	.definition {
		font-size: 0.75rem;
		line-height: 1.25;
		color: var(--color-muted);
	}
	.candidate-btn:hover {
		border-color: var(--color-primary);
	}
	.candidate-btn img {
		width: 100%;
		height: 100%;
		object-fit: cover;
		display: block;
	}
	button.danger {
		border-color: var(--color-danger);
		color: var(--color-danger);
	}
	button.danger:hover {
		background: color-mix(in srgb, var(--color-danger) 12%, transparent);
	}
</style>
