<script lang="ts">
	// Names the preview on every screen it changes, so a screenshot taken under
	// ?ui-preview=all is never mistaken for what the learner sees (tunatale-xqqz.2).
	import { uiPreview } from '#lib/i18n/uiPreview.svelte.js';
	import { languageStore } from '#lib/stores/language.svelte.js';
	import { t } from '#lib/i18n/i18n.svelte.js';
</script>

{#if uiPreview.active}
	<div class="ui-preview-banner" role="status">
		{t('uiPreview.banner', { language: languageStore.name })}
	</div>
{/if}

<style>
	.ui-preview-banner {
		padding: 0.3rem 0.75rem;
		font-size: 0.8rem;
		font-weight: 600;
		text-align: center;
		color: var(--color-warning);
		background: color-mix(in srgb, var(--color-warning) 14%, transparent);
	}
</style>
