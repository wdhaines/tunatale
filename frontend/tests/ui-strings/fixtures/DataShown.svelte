<!-- G3: data shaped like the real thing, shown with no t(). It must never fail. -->
<script lang="ts">
	let { gloss, note, english, word }: { gloss: string; note: string; english: string; word: string } = $props();
</script>

<p>{word}</p>
<p title={gloss}>{gloss}</p>
<div>{@html note}</div>
<p>{english}</p>
