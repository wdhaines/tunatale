<!-- G2 sabotage drill (tunatale-xqqz.5): four planted bare strings. Line numbers are pinned by tests/ui-strings/guard.test.ts. -->
<script lang="ts">
	import { t } from '../../../src/lib/i18n/i18n.svelte';
	let { n = 3 }: { n?: number } = $props();
	const counted = $derived(`${n} planted words`);
</script>

<p>Bare planted text</p>
<span>{counted}</span>
<button aria-label="Planted close label">×</button>
<em>{t('transcript.cancel')} planted suffix</em>
