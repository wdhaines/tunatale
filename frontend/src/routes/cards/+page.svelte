<script lang="ts">
	import { onMount } from 'svelte';
	import { api } from '#lib/api.js';
	import { dueStudyDay } from '#lib/studyDay.js';
	import type { SRSItemDetail, SRSListParams, QueueStats } from '#lib/api.js';
	import { syncStore } from '#lib/stores/sync.svelte.js';
	import LoadError from '#lib/components/LoadError.svelte';
	import Skeleton from '#lib/components/Skeleton.svelte';
	import ImageEditModal from '#lib/components/ImageEditModal.svelte';
	import SoundsWrongSheet from '#lib/components/SoundsWrongSheet.svelte';
	import ClozeSentenceModal from '#lib/components/ClozeSentenceModal.svelte';
	import { confirmDialog } from '#lib/components/ConfirmDialog.svelte';
	import { t, formatLocale, getLocale, type MessageKey } from '#lib/i18n/i18n.svelte.js';

	const PAGE_SIZE = 50;

	let search = $state('');
	let stateFilter = $state<'' | SRSItemDetail['state']>('');
	// A row names its state as the filter above it does, in the language's words once they switch (aam8.2).
	const STATE_LABEL: Record<SRSItemDetail['state'], MessageKey> = {
		new: 'cards.stateNew',
		learning: 'cards.stateLearning',
		review: 'cards.stateReview',
		relearning: 'cards.stateRelearning',
		suspended: 'cards.stateSuspended',
		known: 'cards.stateKnown'
	};
	let sort = $state<NonNullable<SRSListParams['sort']>>('text');
	let order = $state<'asc' | 'desc'>('asc');
	let page = $state(0);
	let items = $state<SRSItemDetail[]>([]);
	let total = $state(0);
	let fetchSeq = 0;
	let selected = $state<Set<number>>(new Set());
	let editingId = $state<number | null>(null);
	let editText = $state('');
	let editTranslation = $state('');
	let loading = $state(true);
	// The list has landed at least once; from then on a reload keeps its rows.
	let loaded = $state(false);
	let listFailed = $state(false);
	let statsFailed = $state(false);
	let error = $state<string | null>(null);
	let queueStats = $state<QueueStats | null>(null);
	let syncStatus = $state<string | null>(null);
	let openMenuId = $state<number | null>(null);
	let imageEditItem = $state<SRSItemDetail | null>(null);
	// Rewriting a cloze's sentence lives HERE, not on the drill card's answer
	// side (tunatale-keb0). It is card maintenance: it changes what the card
	// asks for good, and it belongs beside the other maintenance actions rather
	// than one stray click away from a grade button.
	let clozeEditItem = $state<SRSItemDetail | null>(null);
	// "Sounds wrong?" lives here too (tunatale-d4h5, owner 2026-12-04), off the
	// Review card: reporting a take is maintenance. A kept take reloads the list.
	let reportItem = $state<SRSItemDetail | null>(null);
	// Row to highlight + scroll to, from a /cards?focus=<id> deep-link (the
	// "Card details" link on the Review screen). null when not deep-linked.
	let focusId = $state<number | null>(null);

	function handleSyncResult() {
		syncStatus = t('cards.synced');
		loadItems();
	}

	let debounceTimer: ReturnType<typeof setTimeout>;
	let lastSearch = $state('');

	async function loadItems() {
		const seq = ++fetchSeq;
		loading = true;
		error = null;
		try {
			const params: SRSListParams = {
				sort,
				order,
				limit: PAGE_SIZE,
				offset: page * PAGE_SIZE
			};
			if (lastSearch) params.search = lastSearch;
			if (stateFilter) params.state = stateFilter;
			// The badge must not hold the list back: awaiting both together let a
			// 5s queue-stats response delay an 11ms item list, so a card's new
			// image stayed invisible after the image modal closed (tunatale-o8ik).
			api.fetchQueueStats().then(
				(stats) => {
					if (seq !== fetchSeq) return;
					queueStats = stats;
					statsFailed = false;
				},
				() => {
					if (seq === fetchSeq) statsFailed = true;
				}
			);
			const data = await api.listSRSItems(params);
			if (seq !== fetchSeq) return;
			items = data.items;
			total = data.total;
			loaded = true;
			listFailed = false;
		} catch {
			if (seq === fetchSeq) listFailed = true;
		} finally {
			if (seq === fetchSeq) loading = false;
		}
	}

	$effect(() => {
		// track reactive dependencies
		const _sort = sort;
		const _order = order;
		const _page = page;
		const _stateFilter = stateFilter;
		const _lastSearch = lastSearch;
		void _sort, _order, _page, _stateFilter, _lastSearch;
		loadItems();
	});

	function onSearchInput() {
		clearTimeout(debounceTimer);
		debounceTimer = setTimeout(() => {
			lastSearch = search;
		}, 250);
	}

	function setSort(col: NonNullable<SRSListParams['sort']>) {
		if (sort === col) {
			order = order === 'asc' ? 'desc' : 'asc';
		} else {
			sort = col;
			order = 'asc';
		}
		page = 0;
	}

	function sortIndicator(col: string) {
		if (sort !== col) return '';
		return order === 'asc' ? ' ▲' : ' ▼';
	}

	function toggleSelect(id: number) {
		// eslint-disable-next-line svelte/prefer-svelte-reactivity -- refactor to SvelteSet is a separate task
		const next = new Set(selected);
		if (next.has(id)) next.delete(id);
		else next.add(id);
		selected = next;
	}

	function toggleSelectAll() {
		if (selected.size === items.length) {
			selected = new Set();
		} else {
			selected = new Set(items.map((i) => i.id));
		}
	}

	function toggleMenu(id: number) {
		openMenuId = openMenuId === id ? null : id;
	}

	function closeMenu() {
		openMenuId = null;
	}

	function handleDocumentClick(e: MouseEvent) {
		const target = e.target as HTMLElement;
		if (target.closest('.actions-menu')) return;
		closeMenu();
	}

	function handleDocumentKeydown(e: KeyboardEvent) {
		if (e.key === 'Escape') closeMenu();
	}

	$effect(() => {
		if (openMenuId === null) return;
		document.addEventListener('click', handleDocumentClick);
		document.addEventListener('keydown', handleDocumentKeydown);
		return () => {
			document.removeEventListener('click', handleDocumentClick);
			document.removeEventListener('keydown', handleDocumentKeydown);
		};
	});

	function startEdit(item: SRSItemDetail) {
		closeMenu();
		editingId = item.id;
		editText = item.text;
		editTranslation = item.translation;
	}

	function cancelEdit() {
		editingId = null;
	}

	async function saveEdit(id: number) {
		try {
			await api.updateSRSItem(id, { text: editText, translation: editTranslation });
			editingId = null;
			await loadItems();
		} catch (e) {
			error = e instanceof Error ? e.message : String(e);
		}
	}

	async function deleteItem(id: number) {
		if (!(await confirmDialog(t('cards.confirmDeleteItem'), { destructive: true }))) return;
		try {
			await api.deleteSRSItem(id);
			await loadItems();
		} catch (e) {
			error = e instanceof Error ? e.message : String(e);
		}
	}

	async function resetItem(id: number) {
		if (!(await confirmDialog(t('cards.confirmResetItem'), { destructive: true }))) return;
		try {
			await api.resetSRSItem(id);
			await loadItems();
		} catch (e) {
			error = e instanceof Error ? e.message : String(e);
		}
	}

	async function toggleSuspend(item: SRSItemDetail) {
		const suspending = item.state !== 'suspended';
		try {
			await api.suspendSRSItem(item.id, suspending);
			await loadItems();
		} catch (e) {
			error = e instanceof Error ? e.message : String(e);
		}
	}

	async function bulkDelete() {
		if (!(await confirmDialog(t('cards.confirmBulkDelete', { count: selected.size }), { destructive: true }))) return;
		try {
			await api.bulkDeleteSRSItems([...selected]);
			selected = new Set();
			await loadItems();
		} catch (e) {
			error = e instanceof Error ? e.message : String(e);
		}
	}

	const totalPages = $derived(Math.max(1, Math.ceil(total / PAGE_SIZE)));

	function stripSoundTags(value: string): string {
		return value.replace(/\[sound:[^\]]*\]/g, '');
	}

	/** The due date as a STUDY day: a learning/relearning due_at is an intraday
	 *  instant, and its UTC date is a day late in the evening west of UTC. */
	// A day-level (re)learning step's due_at names a day, as a review's does: read by its
	// UTC date, not as an instant (PR #570 review F3).
	function formatDue(iso: string | null | undefined, state: string, dayLevel = false): string {
		// A new card has no due date, only a queue position (Anki's browser shows "New #n");
		// its stored due_at is a placeholder the sync stops refreshing (Layer 110).
		if (!iso || state === 'new') return '';
		const d = new Date(iso);
		if (isNaN(d.getTime())) return iso;
		const day = dueStudyDay(d, !dayLevel && (state === 'learning' || state === 'relearning'));
		return new Date(day).toLocaleDateString(formatLocale(getLocale()), {
			year: 'numeric',
			month: 'short',
			day: 'numeric',
			timeZone: 'UTC',
		});
	}

	$effect(() => {
		if (syncStore.lastResult) handleSyncResult();
	});

	$effect(() => {
		// After each load, bring the deep-linked row into view. Depends on `items`
		// so it re-runs once the row is actually in the DOM.
		if (focusId === null) return;
		if (!items.some((i) => i.id === focusId)) return;
		document.querySelector(`[data-item-id="${focusId}"]`)?.scrollIntoView({ block: 'center' });
	});

	onMount(() => {
		// Honor a /cards?focus=<id>&q=<text> deep-link from the Review screen: seed
		// the search box with the text (so the row is on the first page) and flag
		// the id to highlight + scroll to once it loads.
		const params = new URLSearchParams(window.location.search);
		const q = params.get('q');
		if (q) {
			search = q;
			lastSearch = q;
		}
		const focus = Number(params.get('focus'));
		if (Number.isFinite(focus) && focus > 0) focusId = focus;
		loadItems();
	});
</script>

<svelte:head><title>{t('cards.pageTitle')} · TunaTale</title></svelte:head>

<main>
	<div class="toolbar">
		<h1>{t('cards.pageTitle')} <span class="muted">· {#if loaded}{total}{:else}<Skeleton width="2.2rem" />{/if} {t('cards.statTotal')}{#if queueStats} · {queueStats.new} {t('cards.statNew')} · {queueStats.learning} {t('cards.statLearning')} · {queueStats.review} {t('cards.statReview')}{:else if !statsFailed} · <Skeleton width="0.8rem" /> {t('cards.statNew')} · <Skeleton width="0.8rem" /> {t('cards.statLearning')} · <Skeleton width="1.4rem" /> {t('cards.statReview')}{/if}</span></h1>
		{#if statsFailed && !queueStats}
			<LoadError message={t('curriculum.dueFailed')} onretry={loadItems} />
		{/if}
		<div class="controls">
			<input
				type="search"
				class="tap-field"
				placeholder={t('cards.searchPlaceholder')}
				bind:value={search}
				oninput={onSearchInput}
			/>
			<select class="tap-field" bind:value={stateFilter} onchange={() => { page = 0; }}>
				<option value="">{t('cards.allStates')}</option>
				<option value="new">{t('cards.stateNew')}</option>
				<option value="learning">{t('cards.stateLearning')}</option>
				<option value="review">{t('cards.stateReview')}</option>
				<option value="relearning">{t('cards.stateRelearning')}</option>
				<option value="suspended">{t('cards.stateSuspended')}</option>
			</select>
			{#if selected.size > 0}
				<button class="danger" onclick={bulkDelete}>{t('cards.deleteSelected', { count: selected.size })}</button>
			{/if}
			<button onclick={loadItems} title={t('cards.refresh')}>⟳</button>
		</div>
	</div>

	{#if syncStatus}
		<p class="sync-status">{syncStatus}</p>
	{/if}

	{#if error}
		<p class="error">{error}</p>
	{/if}

	<div class="table-wrap" class:updating={loading && loaded} aria-busy={loading}>
		<div class="row header">
			<label class="col-check tap">
				<input type="checkbox" checked={selected.size === items.length && items.length > 0} onchange={toggleSelectAll} />
			</label>
			<span class="col-img"></span>
			<span class="col-text"><button class="sort-btn" onclick={() => setSort('text')}>{t('cards.colText')}{sortIndicator('text')}</button></span>
			<span class="col-trans"><button class="sort-btn" onclick={() => setSort('translation')}>{t('cards.colTranslation')}{sortIndicator('translation')}</button></span>
			<span class="col-state"><button class="sort-btn" onclick={() => setSort('state')}>{t('cards.colState')}{sortIndicator('state')}</button></span>
			<span class="col-due"><button class="sort-btn" onclick={() => setSort('due_at')}>{t('cards.colDue')}{sortIndicator('due_at')}</button></span>
			<span class="col-reps"><button class="sort-btn" onclick={() => setSort('reps')}>{t('cards.colReps')}{sortIndicator('reps')}</button></span>
			<span class="col-actions">{t('cards.colActions')}</span>
		</div>

		{#if listFailed}
			<div class="failed"><LoadError message={t('cards.failed')} onretry={loadItems} /></div>
		{:else if !loaded}
			{#each { length: 8 } as _, i (i)}
				<div class="row">
					<span class="col-check"></span>
					<span class="col-img"><span class="thumb-btn"><Skeleton width="100%" height="100%" /></span></span>
					<span class="col-text"><Skeleton width="8rem" /></span>
					<span class="col-trans"><Skeleton width="7rem" /></span>
					<span class="col-state"><Skeleton width="4rem" /></span>
					<span class="col-due"><Skeleton width="5rem" /></span>
					<span class="col-reps"><Skeleton width="2rem" /></span>
					<span class="col-actions"></span>
				</div>
			{/each}
		{:else if items.length === 0}
			<p class="muted">{t('cards.noItemsFound')}</p>
		{:else}
			{#each items as item (item.id)}
				{#if editingId === item.id}
					<div class="row editing">
						<span class="col-check"></span>
						<span class="col-img"></span>
						<input class="col-text" bind:value={editText} />
						<input class="col-trans" bind:value={editTranslation} />
						<span class="col-state">{t(STATE_LABEL[item.state])}</span>
						<span class="col-due">{formatDue(item.due_at, item.state, item.due_day_level)}</span>
						<span class="col-reps">{item.reps}</span>
						<span class="col-actions">
							<button onclick={() => saveEdit(item.id)}>{t('cards.save')}</button>
							<button onclick={cancelEdit}>{t('cards.cancel')}</button>
						</span>
					</div>
				{:else}
					<div class="row" class:focused={item.id === focusId} data-item-id={item.id}>
						<label class="col-check tap">
							<input type="checkbox" checked={selected.has(item.id)} onchange={() => toggleSelect(item.id)} />
						</label>
						<span class="col-img">
							{#if item.image_url}
								<button class="thumb-btn" onclick={() => { closeMenu(); imageEditItem = item; }} title={t('cards.changeImageTitle')}>
									<img src={item.image_url} alt="" />
								</button>
							{:else}
								<button class="thumb-btn thumb-empty" onclick={() => { closeMenu(); imageEditItem = item; }} title={t('cards.addImage')}>+</button>
							{/if}
						</span>
						<span class="col-text">{stripSoundTags(item.text)}</span>
						<span class="col-trans">{stripSoundTags(item.translation)}</span>
						<span class="col-state state-{item.state}">{t(STATE_LABEL[item.state])}</span>
						<span class="col-due">{formatDue(item.due_at, item.state, item.due_day_level)}</span>
						<span class="col-reps">{item.reps}</span>
						<span class="col-actions actions-menu">
							<button
								class="actions-trigger"
								aria-label={t('cards.actionsFor', { text: stripSoundTags(item.text) })}
								aria-haspopup="menu"
								aria-expanded={openMenuId === item.id}
								onclick={() => toggleMenu(item.id)}
							>
								⋯
							</button>
							{#if openMenuId === item.id}
								<div class="menu" role="menu">
									<button role="menuitem" onclick={() => { closeMenu(); imageEditItem = item; }}>{t('cards.changeImage')}</button>
									<!-- A lesson card's row is a cloze too, but its text is the lesson's line:
									     neither the sentence rewrite nor Edit is offered on it. -->
									{#if item.card_type === 'cloze' && !item.lesson_line && !item.drill}
										<button role="menuitem" onclick={() => { closeMenu(); clozeEditItem = item; }}>{t('cards.clozeSentence')}</button>
									{/if}
									{#if !item.lesson_line && !item.drill}
										<button role="menuitem" onclick={() => startEdit(item)}>{t('cards.edit')}</button>
									{/if}
									{#if item.card_type === 'vocab' && item.audio_url && item.audio_redraws}
										<button role="menuitem" onclick={() => { closeMenu(); reportItem = item; }}>{t('soundsWrong.button')}</button>
									{/if}
									<button role="menuitem" onclick={() => { closeMenu(); resetItem(item.id); }}>{t('cards.reset')}</button>
									<button role="menuitem" onclick={() => { closeMenu(); toggleSuspend(item); }}>
										{item.state === 'suspended' ? t('cards.unsuspend') : t('cards.suspend')}
									</button>
									<div class="menu-divider"></div>
									<button role="menuitem" class="danger" onclick={() => { closeMenu(); deleteItem(item.id); }}>{t('cards.delete')}</button>
								</div>
							{/if}
						</span>
					</div>
				{/if}
			{/each}
		{/if}
	</div>

	<div class="pagination">
		<button disabled={page === 0} onclick={() => { page -= 1; }}>◀ {t('cards.prev')}</button>
		<span>{t('cards.pageLabel')} {page + 1} / {#if loaded}{totalPages}{:else}<Skeleton width="1.5rem" />{/if}</span>
		<button disabled={page >= totalPages - 1} onclick={() => { page += 1; }}>{t('cards.next')} ▶</button>
	</div>
</main>

{#if imageEditItem}
	<ImageEditModal item={imageEditItem} onclose={() => imageEditItem = null} onupdated={() => { imageEditItem = null; loadItems(); }} />
{/if}

{#if reportItem}
	<SoundsWrongSheet item={reportItem} onclose={() => reportItem = null} onkept={() => loadItems()} />
{/if}

{#if clozeEditItem}
	<ClozeSentenceModal item={clozeEditItem} onclose={() => clozeEditItem = null} onupdated={() => { clozeEditItem = null; loadItems(); }} />
{/if}

<style>
	main {
		max-width: 1100px;
		margin: 0 auto;
		padding: 1rem;
	}
	h1 {
		margin: 0 0 0.5rem;
		font-size: 1.3rem;
		font-weight: 800;
		letter-spacing: -0.01em;
	}
	.muted {
		color: var(--color-muted);
		font-weight: normal;
	}
	.toolbar {
		display: flex;
		flex-direction: column;
		gap: 0.5rem;
		margin-bottom: 1rem;
	}
	.controls {
		display: flex;
		gap: 0.5rem;
		flex-wrap: wrap;
		align-items: center;
		width: 100%;
	}
	input[type='search'] {
		padding: 0.4rem 0.7rem;
		border: 1px solid var(--color-border);
		border-radius: var(--radius-pill);
		background: var(--color-surface);
		color: var(--color-text);
		font-size: 0.9rem;
		flex: 1;
	}
	select {
		padding: 0.4rem 0.6rem;
		border: 1px solid var(--color-border);
		border-radius: var(--radius);
		background: var(--color-surface);
		color: var(--color-text);
		font-size: 0.9rem;
	}
	button {
		padding: 0.35rem 0.75rem;
		border: 1px solid var(--color-border);
		border-radius: var(--radius);
		background: var(--color-surface);
		color: var(--color-text);
		cursor: pointer;
		font-size: 0.85rem;
		transition: background 0.12s ease, border-color 0.12s ease;
	}
	button:hover {
		background: var(--color-surface-2);
	}
	button:disabled {
		opacity: 0.4;
		cursor: default;
	}
	button.danger {
		border-color: var(--color-danger);
		color: var(--color-danger);
	}
	button.danger:hover {
		background: color-mix(in srgb, var(--color-danger) 12%, transparent);
	}
	.error {
		color: var(--color-danger);
		padding: 0.5rem;
		border: 1px solid var(--color-danger);
		border-radius: var(--radius);
		margin-bottom: 1rem;
	}
	.anki-warning {
		font-size: 0.85rem;
		color: var(--color-muted);
	}
	/* Mobile-first: rows render as stacked cards; the shared grid table is layered
	   on at the desktop breakpoint below. */
	.table-wrap {
		display: block;
		border: 1px solid var(--color-border);
		border-radius: var(--radius-lg);
		/* No `overflow: hidden` here — it would clip the row-actions dropdown, which
		   opens below the trigger and, on a short stacked card, lands outside the
		   container (the menu was invisible on mobile). Rounded corners are instead
		   preserved by rounding the first/last rows directly, below. */
		background: var(--color-surface);
		box-shadow: var(--shadow-sm);
	}
	/* The last answer's rows, while the next one (a sort, a search) is on its way. */
	.table-wrap.updating {
		opacity: 0.55;
	}
	.table-wrap > .failed {
		padding: 0.5rem 0.75rem;
	}
	.table-wrap > :first-child {
		border-top-left-radius: var(--radius-lg);
		border-top-right-radius: var(--radius-lg);
	}
	.table-wrap > :last-child {
		border-bottom-left-radius: var(--radius-lg);
		border-bottom-right-radius: var(--radius-lg);
	}
	.table-wrap > p {
		margin: 0;
		padding: 0.5rem 0.75rem;
	}
	.row {
		display: flex;
		flex-direction: column;
		gap: 0.35rem;
		padding: 0.75rem;
		position: relative;
		border-bottom: 1px solid var(--color-border);
	}
	.row:last-child {
		border-bottom: none;
	}
	/* Column header row is meaningless in the stacked-card layout */
	.row.header {
		display: none;
		background: var(--color-surface-2);
		font-weight: 600;
		font-size: 0.85rem;
	}
	.row.editing {
		background: var(--color-highlight);
	}
	/* Deep-linked row: a one-shot flash that fades on its own, so it draws the eye
	   on arrival without leaving a persistent, distracting highlight. */
	.row.focused {
		animation: focus-flash 2.4s ease-out;
	}
	@keyframes focus-flash {
		0%,
		30% {
			background: var(--color-highlight);
		}
		100% {
			background: transparent;
		}
	}
	.sort-btn {
		appearance: none;
		background: none;
		border: none;
		padding: 0;
		margin: 0;
		font: inherit;
		font-weight: 600;
		font-size: 0.85rem;
		cursor: pointer;
		text-align: left;
		color: inherit;
		display: block;
		width: 100%;
	}
	/* Checkbox pinned to the card's top-right on mobile */
	.col-check {
		position: absolute;
		top: 0.75rem;
		right: 0.75rem;
	}
	.col-actions { display: flex; gap: 0.3rem; flex-wrap: wrap; padding-top: 0.25rem; }
	.col-actions button { min-height: 44px; flex: 1; }
	/* Mobile: the row is a full-width stacked card, so left-align the thumbnail and
	   give it real size. Compacted back to a centered 3rem cell in the desktop
	   grid (its column is only 3rem wide) below. */
	.col-img { display: flex; align-items: center; justify-content: flex-start; }
	.thumb-btn {
		padding: 0;
		border: none;
		background: none;
		cursor: pointer;
		border-radius: 4px;
		overflow: hidden;
		width: 6rem;
		height: 6rem;
	}
	.thumb-btn img {
		width: 100%;
		height: 100%;
		object-fit: cover;
		display: block;
	}
	.thumb-empty {
		color: var(--color-muted);
		font-size: 1.2rem;
		display: flex;
		align-items: center;
		justify-content: center;
	}
	.thumb-btn:hover { outline: 2px solid var(--color-primary); }
	.actions-menu {
		position: relative;
		justify-content: flex-end;
		flex-wrap: nowrap;
	}
	.actions-trigger {
		flex: 0 0 auto;
		min-width: 44px;
		font-size: 1.1rem;
		line-height: 1;
		font-weight: 700;
	}
	.menu {
		position: absolute;
		top: calc(100% + 0.25rem);
		/* Mobile: span the full card width for big, easy-to-tap targets. Narrowed
		   to a right-aligned dropdown at the desktop breakpoint below. */
		left: 0;
		right: 0;
		z-index: 10;
		display: flex;
		flex-direction: column;
		padding: 0.25rem;
		gap: 0.15rem;
		border: 1px solid var(--color-border);
		border-radius: var(--radius);
		background: var(--color-surface);
		box-shadow: var(--shadow);
	}
	.menu button[role='menuitem'] {
		min-height: 44px;
		flex: 0 0 auto;
		width: 100%;
		text-align: left;
		border: none;
		background: transparent;
	}
	.menu button[role='menuitem']:hover {
		background: var(--color-surface-2);
	}
	.menu button[role='menuitem'].danger {
		color: var(--color-danger);
	}
	.menu button[role='menuitem'].danger:hover {
		background: color-mix(in srgb, var(--color-danger) 12%, transparent);
	}
	.menu-divider {
		height: 1px;
		margin: 0.2rem 0.25rem;
		background: var(--color-border);
	}
	.col-text, .col-trans { white-space: normal; overflow: visible; font-size: 0.95rem; }
	.col-trans { color: var(--color-muted); font-style: italic; }
	.col-state { font-size: 0.8rem; }
	.col-due, .col-reps { font-size: 0.8rem; color: var(--color-muted); }
	.col-due { white-space: nowrap; }
	.state-suspended { color: var(--color-muted); font-style: italic; }
	.state-review { color: var(--color-success); }
	.state-learning, .state-relearning { color: var(--color-warning); }
	.pagination {
		display: flex;
		align-items: center;
		gap: 1rem;
		margin-top: 1rem;
		justify-content: center;
		font-size: 0.9rem;
	}
	.pagination button { min-height: 44px; padding: 0.5rem 1rem; }
	.row.editing input {
		width: 100%;
		padding: 0.25rem 0.4rem;
		border: 1px solid var(--color-border);
		border-radius: 4px;
		background: var(--color-surface);
		color: var(--color-text);
		font-size: 0.85rem;
	}

	@media (min-width: 641px) {
		main { padding: 1.5rem; }
		h1 { font-size: 1.6rem; }
		.toolbar { flex-direction: row; align-items: flex-start; flex-wrap: wrap; gap: 1rem; }
		.controls { margin-left: auto; width: auto; }
		input[type='search'] { min-width: 180px; flex: 0 1 auto; }

		.table-wrap {
			display: grid;
			grid-template-columns: 2rem 3rem 1fr 1fr 7rem 7rem 4rem auto;
		}
		.table-wrap > p { grid-column: 1 / -1; }
		.row {
			display: grid;
			grid-template-columns: subgrid;
			grid-column: 1 / -1;
			align-items: center;
			gap: 0.5rem;
			padding: 0.5rem 0.75rem;
			position: static;
		}
		.row.header { display: grid; }
		.row.header .col-actions { justify-self: start; }
		.col-check { position: static; justify-self: center; top: auto; right: auto; }
		.col-text, .col-trans { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; font-size: 0.9rem; }
		.col-trans { color: inherit; font-style: normal; }
		.col-actions { padding-top: 0; }
		.col-actions button { min-height: 0; flex: 0 1 auto; }
		.col-img { justify-content: center; }
		.thumb-btn { width: 3rem; height: 3rem; }
		/* Desktop: narrow right-aligned dropdown instead of the full-width mobile menu. */
		.menu { left: auto; right: 0; min-width: 9rem; }
		.pagination button { min-height: 0; padding: 0.3rem 0.7rem; }
	}
</style>
