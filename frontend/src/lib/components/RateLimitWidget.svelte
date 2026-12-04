<script lang="ts">
	import { rateLimitStore } from '#lib/stores/rateLimit.svelte.js';
	import { formatCompactNumber } from '#lib/formatCompactNumber.js';
	import { t } from '#lib/i18n/i18n.svelte.js';

	let probing = $state(false);
	let now = $state(Date.now());
	let lastFetchAt = $state(0);

	$effect(() => {
		const id = setInterval(() => {
			now = Date.now();
		}, 1000);
		return () => clearInterval(id);
	});

	$effect(() => {
		if (rateLimitStore.status) {
			lastFetchAt = Date.now();
		}
	});

	const status = $derived(rateLimitStore.status);
	const probeError = $derived(rateLimitStore.probeError);

	const isMock = $derived(status?.llm_mode === 'mock');
	const snapshot = $derived(status?.snapshot ?? null);
	const last429 = $derived(status?.last_429 ?? null);

	const elapsed = $derived(
		lastFetchAt > 0 ? (now - lastFetchAt) / 1000 : 0,
	);

	const retryIn = $derived(
		last429?.retry_in_s != null
			? Math.max(0, Math.round(last429.retry_in_s - elapsed))
			: null,
	);

	const is429Active = $derived(retryIn != null && retryIn > 0);

	const tokensResetIn = $derived(
		snapshot?.tokens_reset_in_s != null
			? Math.max(0, Math.round(snapshot.tokens_reset_in_s - elapsed))
			: null,
	);

	const requestsResetIn = $derived(
		snapshot?.requests_reset_in_s != null
			? Math.max(0, Math.round(snapshot.requests_reset_in_s - elapsed))
			: null,
	);

	const chipLabel = $derived.by(() => {
		if (is429Active) return t('rateLimitWidget.rateLimited', { retryIn: retryIn ?? 0 });
		if (snapshot) {
			const tokensRem = formatCompactNumber(snapshot.tokens_remaining ?? 0);
			const tokensLim = formatCompactNumber(snapshot.tokens_limit ?? 0);
			const reset = tokensResetIn != null ? String(tokensResetIn) : '?';
			return t('rateLimitWidget.usage', { tokensRem, tokensLim, reset });
		}
		return t('rateLimitWidget.unknown');
	});

	const tokensPct = $derived(
		snapshot?.tokens_remaining != null && snapshot?.tokens_limit != null
			? snapshot.tokens_remaining / snapshot.tokens_limit
			: null,
	);

	const dailyPct = $derived(
		status?.tokens_used_day != null && status?.tokens_per_day_limit != null
			? status.tokens_used_day / status.tokens_per_day_limit
			: null,
	);

	const requestsPct = $derived(
		status?.requests_used_day != null && status?.requests_per_day_limit != null
			? status.requests_used_day / status.requests_per_day_limit
			: null,
	);

	const isWarning = $derived(
		!is429Active &&
			((tokensPct != null && tokensPct < 0.2) ||
				(dailyPct != null && dailyPct > 0.8) ||
				(requestsPct != null && requestsPct > 0.8)),
	);

	const ageElapsed = $derived(
		snapshot?.age_s != null ? Math.round(snapshot.age_s + elapsed) : null,
	);

	// A coarse duration for the day and month counters: minutes under an hour,
	// hours under two days, days beyond. Never "0m" for a bucket still draining.
	function duration(seconds: number): string {
		if (seconds < 3600) return t('rateLimitWidget.minutes', { n: Math.max(1, Math.round(seconds / 60)) });
		if (seconds < 2 * 86400) return t('rateLimitWidget.hours', { n: Math.round(seconds / 3600) });
		return t('rateLimitWidget.days', { n: Math.round(seconds / 86400) });
	}

	// The daily figures are leaky-bucket fill: the reset is when the bucket is
	// empty again, 0 once it is. Nothing to say for an empty or unknown bucket.
	function drainsIn(seconds: number | null): string {
		const left = Number(seconds) - elapsed;
		return left > 0 ? t('rateLimitWidget.drainsIn', { duration: duration(left) }) : '';
	}

	// Azure TTS is billed per month whatever the LLM mode, so mock mode shows it too.
	const azureLine = $derived.by(() => {
		const s = status!;
		return (
			t('rateLimitWidget.azureMonth', {
				used: formatCompactNumber(s.azure_tts_chars_used_month),
				limit: formatCompactNumber(s.azure_tts_chars_per_month_limit),
			}) +
			t('rateLimitWidget.resetsIn', {
				duration: duration(Math.max(0, s.azure_tts_month_reset_in_s - elapsed)),
			})
		);
	});

	const detailTitle = $derived.by(() => {
		const s = status!;
		const parts: string[] = [];
		if (snapshot) {
			parts.push(
				t('rateLimitWidget.tokensPerMin', {
					remaining: snapshot.tokens_remaining ?? '?',
					limit: snapshot.tokens_limit ?? '?',
				}) + (tokensResetIn != null ? t('rateLimitWidget.resetsInSeconds', { seconds: tokensResetIn }) : ''),
			);
			parts.push(
				t('rateLimitWidget.requestsPerDay', {
					remaining: snapshot.requests_remaining ?? '?',
					limit: snapshot.requests_limit ?? '?',
				}) +
					(requestsResetIn != null
						? t('rateLimitWidget.resetsInMinutes', { minutes: Math.round(requestsResetIn / 60) })
						: ''),
			);
		}
		if (s.tokens_used_day != null && s.tokens_per_day_limit != null) {
			parts.push(
				t('rateLimitWidget.tokensToday', {
					used: formatCompactNumber(s.tokens_used_day),
					limit: formatCompactNumber(s.tokens_per_day_limit),
				}) + drainsIn(s.tokens_day_reset_in_s),
			);
		}
		if (s.requests_used_day != null && s.requests_per_day_limit != null) {
			parts.push(
				t('rateLimitWidget.requestsToday', {
					used: formatCompactNumber(s.requests_used_day),
					limit: formatCompactNumber(s.requests_per_day_limit),
				}) + drainsIn(s.requests_day_reset_in_s),
			);
		}
		// The three split fields come from one ledger read, so they are null together.
		if (s.tokens_prompt_24h != null) {
			parts.push(
				t('rateLimitWidget.spend24h', {
					prompt: formatCompactNumber(s.tokens_prompt_24h),
					completion: formatCompactNumber(Number(s.tokens_completion_24h)),
					reasoning: formatCompactNumber(Number(s.tokens_reasoning_24h)),
				}),
			);
		}
		parts.push(azureLine);
		if (s.model) parts.push(t('rateLimitWidget.model', { model: s.model }));
		if (ageElapsed != null) parts.push(t('rateLimitWidget.asOfAgo', { seconds: ageElapsed }));
		parts.push(t('rateLimitWidget.orgWide'));
		return parts.join(' · ');
	});

	async function handleProbe() {
		probing = true;
		await rateLimitStore.probe();
		probing = false;
	}
</script>

{#if !status}
	<span
		class="llm-chip"
		class:busy={probing}
		role="button"
		tabindex="0"
		title={probeError ? probeError : t('rateLimitWidget.noCallYet')}
		onclick={handleProbe}
		onkeydown={(e) => e.key === 'Enter' && handleProbe()}
	>
		{probing ? t('rateLimitWidget.probing') : probeError ? t('rateLimitWidget.error') : t('rateLimitWidget.idle')}
	</span>
{:else if isMock}
	<span class="llm-chip muted" title={`${t('rateLimitWidget.mockMode')} · ${azureLine}`}>{t('rateLimitWidget.mock')}</span>
{:else}
	<span
		class="llm-chip"
		class:danger={is429Active}
		class:warning={isWarning}
		title={detailTitle}
	>
		{chipLabel}
		<button class="probe-btn" title={t('rateLimitWidget.refreshQuota')} onclick={handleProbe}>↻</button>
	</span>
{/if}

<style>
	.llm-chip {
		display: inline-flex;
		align-items: center;
		gap: 0.3rem;
		padding: 0.2rem 0.5rem;
		border-radius: var(--radius-pill);
		font-size: 0.78rem;
		font-weight: 600;
		background: var(--color-surface-2);
		color: var(--color-muted);
		cursor: default;
		white-space: nowrap;
	}
	.llm-chip.busy {
		opacity: 0.7;
	}
	.llm-chip.muted {
		opacity: 0.6;
	}
	.llm-chip.warning {
		color: var(--color-warning);
		background: color-mix(in srgb, var(--color-warning) 14%, transparent);
	}
	.llm-chip.danger {
		color: var(--color-danger);
		background: color-mix(in srgb, var(--color-danger) 14%, transparent);
	}
	.probe-btn {
		display: inline-flex;
		align-items: center;
		justify-content: center;
		padding: 0;
		margin: 0;
		border: none;
		background: none;
		color: inherit;
		font-size: inherit;
		font-weight: inherit;
		cursor: pointer;
		line-height: 1;
		opacity: 0.7;
		transition: opacity 0.15s ease;
	}
	.probe-btn:hover {
		opacity: 1;
	}
</style>
