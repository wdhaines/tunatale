<script lang="ts">
	import Banner from '#lib/components/Banner.svelte';
	import { llmHealthStore } from '#lib/stores/llmHealth.svelte.js';
	import { rateLimitStore } from '#lib/stores/rateLimit.svelte.js';
	import { t } from '#lib/i18n/i18n.svelte.js';

	let probing = $state(false);

	const status = $derived(llmHealthStore.status);

	const isMock = $derived(status?.llm_mode === 'mock');
	const show = $derived(!!status && !status.healthy && !isMock);

	const lastError = $derived(status?.last_error ?? null);
	const fallbackSuffix = $derived(
		status?.fallback_allowed ? t('llmHealthBanner.fallbackSuffix') : '',
	);

	const label = $derived.by(() => {
		if (!lastError)
			return t('llmHealthBanner.failing', { fallback: fallbackSuffix });
		const ago = lastError.ago_s < 60
			? t('llmHealthBanner.agoSeconds', { count: Math.round(lastError.ago_s) })
			: t('llmHealthBanner.agoMinutes', { count: Math.round(lastError.ago_s / 60) });
		return t('llmHealthBanner.failingWithError', {
			message: lastError.message,
			ago,
			fallback: fallbackSuffix
		});
	});

	async function checkNow() {
		probing = true;
		await rateLimitStore.probe();
		await llmHealthStore.refresh();
		probing = false;
	}
</script>

{#if show}
	<Banner tone="danger" actionLabel={t('llmHealthBanner.checkNow')} busyLabel={t('llmHealthBanner.checking')} busy={probing} onaction={checkNow}>
		<span>{label}</span>
	</Banner>
{/if}
