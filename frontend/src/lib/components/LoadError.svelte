<script lang="ts">
	/**
	 * A load that failed, said where its answer would have been, with a retry
	 * (tunatale-xnv9.12, rule 4). The owner prefers loud failures: a blank spot
	 * reads as "there is nothing here".
	 */
	import { t } from '#lib/i18n/i18n.svelte.js';

	interface Props {
		message: string;
		onretry: () => unknown;
	}
	let { message, onretry }: Props = $props();

	let busy = $state(false);
	async function retry() {
		busy = true;
		try {
			await onretry();
		} finally {
			busy = false;
		}
	}
</script>

<p class="load-error" role="alert">
	{message}
	<button type="button" onclick={retry} disabled={busy} aria-busy={busy}>{t('loadError.retry')}</button>
</p>

<style>
	.load-error {
		margin: 0;
		padding: 0.35rem 0;
		color: var(--color-danger);
		font-size: 0.85rem;
		font-weight: 600;
	}
	button {
		margin: 0 0 0 0.35rem;
		padding: 0.35rem 0.5rem;
		border: 0;
		background: none;
		color: inherit;
		font: inherit;
		text-decoration: underline;
		cursor: pointer;
	}
	button:disabled {
		opacity: 0.5;
		cursor: progress;
	}
</style>
