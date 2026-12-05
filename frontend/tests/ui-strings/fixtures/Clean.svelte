<!-- G2 control: the same shape as Planted.svelte, every string through t(). -->
<script lang="ts">
	import { t } from '../../../src/lib/i18n/i18n.svelte';
	let { n = 3 }: { n?: number } = $props();
</script>

<p>{t('transcript.cancel')}</p>
<span>{n} {t('masteryBands.holdsDays', { count: n })}</span>
<button aria-label={t('transcript.cancel')}>×</button>
<em>{t('transcript.cancel')}</em>
