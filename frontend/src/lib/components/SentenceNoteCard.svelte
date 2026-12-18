<script lang="ts">
	// A sentence, drill or exercise card's body, drawn as Anki draws it (tunatale-h0q3.81): the
	// "TT Sentence" notetype's own template over the note's fields, in TT's colours. The front
	// template on the front; on reveal the back template replaces it, so the line shows once.
	// Each [sound:] is one play button; the side's own clips autoplay as the card always did
	// (the front's in order; on the back, the answer's).
	import notetype from '#lib/sentence-card/notetype.json';
	import { renderCard } from '#lib/sentence-card/render.js';
	import { NOTE_CSS, ROOT } from '#lib/sentence-card/style.js';
	import { t } from '#lib/i18n/i18n.svelte.js';

	let { note, revealed }: { note: { fields: Record<string, string>; ord: number }; revealed: boolean } = $props();

	const SOUND = /\[sound:([^\]]+)\]/g;

	function mediaUrl(name: string): string {
		return `/api/srs/media/${encodeURIComponent(name)}`;
	}

	function escapeAttr(s: string): string {
		return s.replaceAll('&', '&amp;').replaceAll('"', '&quot;');
	}

	/** Files the note names, made TT URLs: a play button per [sound:], and each <img src> served by TT. */
	function toPage(html: string): string {
		return html
			.replace(
				SOUND,
				(_m, f: string) =>
					`<button type="button" class="replay-button" data-src="${escapeAttr(mediaUrl(f))}" aria-label="${escapeAttr(t('drillCard.playAudio'))}">▶</button>`
			)
			.replace(/<img([^>]*?) src="([^"/]+)"/g, (_m, attrs: string, f: string) => `<img${attrs} src="${escapeAttr(mediaUrl(f))}"`);
	}

	function sounds(field: string): string[] {
		return [...field.matchAll(SOUND)].map((m) => mediaUrl(m[1]));
	}

	const html = $derived(
		toPage(renderCard(revealed ? notetype.afmt : notetype.qfmt, note.fields, note.ord, revealed ? 'back' : 'front'))
	);
	// The front plays the cue's clips: a line's are in CueAudio, a drill's in the rows of its Cue
	// (tunatale-h0q3.105, each beside the part it says), as Anki plays every sound on the front.
	const autoplay = $derived(
		revealed ? sounds(note.fields.AnswerAudio) : sounds(note.fields.CueAudio + note.fields.Cue)
	);

	let queue: string[] = $state([]);
	let audioEl: HTMLAudioElement | undefined = $state();
	let clip = $state(0);
	$effect(() => {
		queue = autoplay;
		clip = 0;
	});

	function next() {
		if (clip < queue.length - 1) clip += 1;
	}

	function onclick(event: MouseEvent) {
		const button = (event.target as HTMLElement).closest('.replay-button');
		if (!(button instanceof HTMLElement)) return;
		const src = button.dataset.src!;
		if (queue.length === 1 && queue[0] === src && audioEl) {
			audioEl.currentTime = 0; // the same clip again: the element's src does not change
			audioEl.play().catch(() => {});
			return;
		}
		queue = [src];
		clip = 0;
	}
</script>

<svelte:head>{@html `<style id="tt-note-css">${NOTE_CSS}</style>`}</svelte:head>

<!-- svelte-ignore a11y_click_events_have_key_events, a11y_no_static_element_interactions -->
<!-- The clicks are the play buttons' own (real <button>s); this only delegates them. -->
<div class={ROOT} {onclick}>
	{@html html}
	{#if queue.length}
		<audio bind:this={audioEl} src={queue[clip]} autoplay preload="auto" onended={next}></audio>
	{/if}
</div>
