<script lang="ts">
	import { themeStore, type ThemePref } from '#lib/stores/theme.svelte.js';
	import { prefetchPrefStore } from '#lib/stores/prefetchPref.svelte.js';
	import { authStore } from '#lib/stores/auth.svelte.js';
	import {
		mediaTraceEnabled,
		readMediaTrace,
		clearMediaTrace,
		setMediaTraceEnabled,
		mediaTraceSource,
		setMediaTraceSource
	} from '#lib/mediaTrace.js';
	import LevelSetting from '#lib/components/LevelSetting.svelte';
	import { api } from '#lib/api.js';
	import { t, type MessageKey } from '#lib/i18n/i18n.svelte.js';

	// The header used to carry these controls inline; they're set-and-forget
	// preferences, so they live here and only critical CTAs stay in the nav.
	// Keys, not text: t() runs in the markup, so a label follows the language's labels when they land
	// after the page (a fresh load of /settings), as everywhere else (tunatale-aam8.2).
	const THEME_OPTIONS: { value: ThemePref; label: MessageKey; icon: string }[] = [
		{ value: 'system', label: 'settings.themeSystem', icon: '🖥️' },
		{ value: 'light', label: 'settings.themeLight', icon: '☀️' },
		{ value: 'dark', label: 'settings.themeDark', icon: '🌙' }
	];

	// Media button log — the on-device trace is read HERE, on the phone, after
	// the drive, and a snapshot of the buffer is taken at mount. Switched on and
	// sent from here (owner, 2026-12-20: typing ?mediatrace=on and pasting a
	// Copy were both awkward on a phone); the URL switch still works.
	let mediaTraceOn = $state(mediaTraceEnabled());
	let mediaTraceEntries: string[] = $state(mediaTraceEnabled() ? readMediaTrace() : []);

	// What is sending the buttons: nothing in the platform tells a car from a
	// headset or Google apart, so the learner says (mediaTrace.ts).
	const SOURCES: { value: string; label: MessageKey }[] = [
		{ value: 'car', label: 'settings.mediaTraceSourceCar' },
		{ value: 'voice', label: 'settings.mediaTraceSourceVoice' },
		{ value: 'headset', label: 'settings.mediaTraceSourceHeadset' },
		{ value: 'phone', label: 'settings.mediaTraceSourcePhone' }
	];
	let source = $state(mediaTraceSource());
	function chooseSource(value: string) {
		setMediaTraceSource(value);
		source = value;
	}

	function turnOnMediaTrace() {
		setMediaTraceEnabled(true);
		mediaTraceOn = true;
		mediaTraceEntries = readMediaTrace();
	}

	let sendNote = $state('');
	let sendError = $state('');
	let sending = $state(false);
	async function sendMediaTrace() {
		sending = true;
		sendNote = '';
		sendError = '';
		try {
			const kept = await api.sendMediaTrace(source, mediaTraceEntries);
			sendNote = t('settings.mediaTraceSent', { count: kept });
		} catch (e) {
			sendError = t('settings.mediaTraceSendFailed', { error: e instanceof Error ? e.message : String(e) });
		} finally {
			sending = false;
		}
	}

	function copyMediaTrace() {
		const text = mediaTraceEntries.join('\n');
		const clipboard = navigator.clipboard;
		if (!clipboard) return;
		clipboard.writeText(text).catch(() => {});
	}

	function clearMediaTraceView() {
		clearMediaTrace();
		mediaTraceEntries = [];
	}

	function turnOffMediaTrace() {
		setMediaTraceEnabled(false);
		mediaTraceOn = false;
	}
</script>

<svelte:head>
	<title>{t('settings.heading')} · TunaTale</title>
</svelte:head>

<main class="settings">
	<h1>{t('settings.heading')}</h1>

	<section class="card setting">
		<div class="setting-head">
			<h2>{t('settings.appearance')}</h2>
			<p>{t('settings.appearanceDesc')}</p>
		</div>
		<div class="segmented" role="group" aria-label={t('settings.themeAriaLabel')}>
			{#each THEME_OPTIONS as option (option.value)}
				<button
					type="button"
					class="segment tap"
					class:active={themeStore.pref === option.value}
					aria-pressed={themeStore.pref === option.value}
					onclick={() => themeStore.set(option.value)}
				>
					<span aria-hidden="true">{option.icon}</span>
					{t(option.label)}
				</button>
			{/each}
		</div>
	</section>

	<LevelSetting />

	<section class="card setting">
		<div class="setting-head">
			<h2>{t('settings.downloads')}</h2>
			<p>{t('settings.downloadsDesc')}</p>
			<p>{t('settings.downloadsMobile')}</p>
		</div>
		<button
			type="button"
			class="toggle"
			class:on={prefetchPrefStore.enabled}
			role="switch"
			aria-checked={prefetchPrefStore.enabled}
			onclick={() => prefetchPrefStore.toggle()}
		>
			<span class="toggle-track"><span class="toggle-thumb"></span></span>
			{t('settings.autoDownload')}{prefetchPrefStore.enabled ? t('settings.on') : t('settings.off')}
		</button>
	</section>

	{#if authStore.enabled}
		<section class="card setting">
			<div class="setting-head">
				<h2>{t('settings.account')}</h2>
				<p>{t('settings.signedInAs', { email: authStore.email ?? '' })}</p>
			</div>
			<button class="signout" onclick={() => authStore.logout()}>{t('settings.signOut')}</button>
		</section>
	{/if}

	<section class="card setting">
		<div class="setting-head">
			<h2>{t('settings.mediaTraceHeading')}</h2>
			<p>
				{mediaTraceOn
					? t('settings.mediaTraceCount', { count: mediaTraceEntries.length })
					: t('settings.mediaTraceDesc')}
			</p>
		</div>
		<a class="voice-link" href="/settings/voice">{t('voiceTest.heading')}</a>
		{#if !mediaTraceOn}
			<button type="button" class="media-trace-button" onclick={turnOnMediaTrace}>{t('settings.mediaTraceTurnOn')}</button>
		{:else}
			<div class="media-trace-body">
				<p class="media-trace-ask">{t('settings.mediaTraceSourceAsk')}</p>
				<div class="segmented" role="group" aria-label={t('settings.mediaTraceSourceAsk')}>
					{#each SOURCES as option (option.value)}
						<button
							type="button"
							class="segment tap"
							class:active={source === option.value}
							aria-pressed={source === option.value}
							onclick={() => chooseSource(option.value)}>{t(option.label)}</button
						>
					{/each}
				</div>
				<div class="media-trace-actions">
					<button type="button" class="media-trace-button send" onclick={sendMediaTrace} disabled={sending}
						>{t('settings.mediaTraceSend')}</button
					>
					<button type="button" class="media-trace-button" onclick={copyMediaTrace}>{t('settings.mediaTraceCopy')}</button>
					<button type="button" class="media-trace-button" onclick={clearMediaTraceView}>{t('settings.mediaTraceClear')}</button>
					<button type="button" class="media-trace-button" onclick={turnOffMediaTrace}>{t('settings.mediaTraceTurnOff')}</button>
				</div>
				{#if sendNote}<p class="media-trace-note">{sendNote}</p>{/if}
				{#if sendError}<p class="media-trace-error" role="alert">{sendError}</p>{/if}
				<pre class="media-trace">{mediaTraceEntries.slice().reverse().join('\n')}</pre>
			</div>
		{/if}
	</section>
</main>

<style>
	.settings {
		max-width: 42rem;
		margin: 0 auto;
		padding: 1.5rem 1rem 3rem;
		display: flex;
		flex-direction: column;
		gap: 1rem;
	}
	h1 {
		margin: 0 0 0.25rem;
		font-size: 1.6rem;
		letter-spacing: -0.01em;
	}
	.setting {
		display: flex;
		flex-wrap: wrap;
		align-items: center;
		justify-content: space-between;
		gap: 1rem;
	}
	.setting-head h2 {
		margin: 0;
		font-size: 1.05rem;
	}
	.setting-head p {
		margin: 0.2rem 0 0;
		font-size: 0.85rem;
		color: var(--color-muted);
	}
	.segmented {
		display: inline-flex;
		padding: 0.2rem;
		gap: 0.2rem;
		border: 1px solid var(--color-border);
		border-radius: var(--radius-pill);
		background: var(--color-surface-2);
	}
	.segment {
		display: inline-flex;
		align-items: center;
		gap: 0.35rem;
		padding: 0.35rem 0.75rem;
		border: none;
		border-radius: var(--radius-pill);
		background: transparent;
		color: var(--color-secondary);
		font-size: 0.85rem;
		font-weight: 600;
		cursor: pointer;
		transition: background 0.15s ease, color 0.15s ease;
	}
	.segment:hover {
		color: var(--color-text);
	}
	.segment.active {
		background: var(--color-surface);
		color: var(--color-primary);
		box-shadow: var(--shadow-sm);
	}
	.toggle {
		display: inline-flex;
		align-items: center;
		gap: 0.55rem;
		padding: 0.4rem 0.75rem 0.4rem 0.4rem;
		border: 1px solid var(--color-border);
		border-radius: var(--radius-pill);
		background: var(--color-surface);
		color: var(--color-text);
		font-size: 0.85rem;
		font-weight: 600;
		cursor: pointer;
	}
	.toggle-track {
		display: inline-flex;
		align-items: center;
		width: 38px;
		height: 22px;
		padding: 2px;
		border-radius: var(--radius-pill);
		background: var(--color-border);
		transition: background 0.15s ease;
	}
	.toggle.on .toggle-track {
		background: var(--color-success);
	}
	.toggle-thumb {
		width: 18px;
		height: 18px;
		border-radius: 50%;
		background: #fff;
		box-shadow: var(--shadow-sm);
		transition: transform 0.15s ease;
	}
	.toggle.on .toggle-thumb {
		transform: translateX(16px);
	}
	.signout {
		padding: 0.4rem 0.75rem;
		border: 1px solid var(--color-border);
		border-radius: var(--radius-pill);
		background: var(--color-surface);
		color: var(--color-text);
		font-size: 0.85rem;
		font-weight: 600;
		cursor: pointer;
	}
	.voice-link {
		display: inline-flex;
		align-items: center;
		min-height: 44px;
	}
	.media-trace-body {
		width: 100%;
		display: flex;
		flex-direction: column;
		align-items: flex-start;
		gap: 0.6rem;
	}
	.media-trace {
		width: 100%;
		box-sizing: border-box;
		margin: 0;
		padding: 0.6rem 0.75rem;
		max-height: 20rem;
		overflow: auto;
		background: var(--color-surface-2);
		border-radius: var(--radius-sm);
		font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
		font-size: 0.75rem;
		line-height: 1.45;
		white-space: pre-wrap;
		word-break: break-word;
	}
	.media-trace-actions {
		display: inline-flex;
		gap: 0.5rem;
		flex-wrap: wrap;
	}
	.media-trace-ask,
	.media-trace-note,
	.media-trace-error {
		margin: 0;
		font-size: 0.85rem;
	}
	.media-trace-error {
		color: var(--color-danger);
	}
	.media-trace-button.send {
		background: var(--color-primary);
		border-color: var(--color-primary);
		color: var(--color-on-primary);
	}
	.media-trace-button {
		min-height: 44px;
		padding: 0.4rem 0.9rem;
		border: 1px solid var(--color-border);
		border-radius: var(--radius-pill);
		background: var(--color-surface);
		color: var(--color-text);
		font-size: 0.85rem;
		font-weight: 600;
		cursor: pointer;
	}
</style>
