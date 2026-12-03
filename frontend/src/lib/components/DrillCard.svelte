<script lang="ts">
	import type { FocusRun, SRSItemDetail } from '#lib/api.js';
	import { t } from '#lib/i18n/i18n.svelte.js';
	import GradeButtons from './GradeButtons.svelte';
	import { drillFront as drillFrontText } from '#lib/grading/grade.js';

	type Rating = 'again' | 'hard' | 'good' | 'easy';

	let {
		item,
		direction,
		onRate,
		pendingRating = null
	}: {
		item: SRSItemDetail;
		direction: 'recognition' | 'production';
		onRate: (rating: Rating, timeMs: number) => Promise<void>;
		// The listen preview's provisional grade for this card, if any. Only the
		// four gradeable ratings are meaningful here — "skip" (or no suggestion)
		// means nothing is highlighted.
		pendingRating?: Rating | null;
	} = $props();

	// The L2 headword shown to the learner: gender article prefixed (e.g. "en
	// orden"), and the part of speech appended in parens ("fange (noun)") only
	// when the backend flagged the surface as ambiguous. Empty article/pos
	// collapse to the bare word, so non-gendered languages are unaffected.
	// No cloze-rewrite control here, deliberately (tunatale-keb0). It lives in
	// the Cards viewer, reachable from the "Card details ↗" link beside this
	// card: rewriting a sentence is card MAINTENANCE, and a maintenance action
	// on the answer side of a card you are mid-way through grading invites a
	// click you did not mean — which is what made a one-click rewrite feel like
	// a gamble.

	const headword = $derived(`${item.article ? item.article + ' ' : ''}${item.text}`);
	const posLabel = $derived(item.pos ? ` (${item.pos})` : '');

	// Rich back-of-card fields, grouped by where they render on the answer:
	// summary inline, details inside one collapsed disclosure, deep (the verbose
	// dictionary entry) behind its own nested disclosure.
	// The headword tier sits under the word itself, wherever the card shows the
	// word (the Cebuano Handbook spelling, tunatale-h0q3.2), not in the panel.
	const headwordExtras = $derived((item.extras ?? []).filter((e) => e.tier === 'headword'));
	const summaryExtras = $derived((item.extras ?? []).filter((e) => e.tier === 'summary'));
	const detailExtras = $derived((item.extras ?? []).filter((e) => e.tier === 'details'));
	const deepExtras = $derived((item.extras ?? []).filter((e) => e.tier === 'deep'));

	let revealed = $state(false);

	// A contrast card (tunatale-ve4p.6) whose sentence is its blank and nothing
	// else. The grid already shows that blank beside its English, so the
	// sentence line would only repeat "[...]". A card with a lesson line keeps
	// the line, under the grid.
	const blankOnly = $derived(item.paradigm != null && /^\{\{c1::[^}]*\}\}$/.test(item.source_sentence ?? ''));
	let inFlight = $state(false);
	let audioEl: HTMLAudioElement | undefined = $state();
	let wordAudioEl: HTMLAudioElement | undefined = $state();
	let cueAudioEl: HTMLAudioElement | undefined = $state();

	// A sentence card (tunatale-h0q3.42): the sentence split around its blank.
	// A whole-sentence card is all blank: nothing before or after.
	const sentenceParts = $derived.by(() => {
		const s = item.sentence;
		if (!s) return null;
		const start = s.blank_start ?? 0;
		const end = s.blank_end ?? s.text.length;
		return { before: s.text.slice(0, start), blank: s.text.slice(start, end), after: s.text.slice(end) };
	});
	// A drill card (tunatale-5i1p.4): the front's clips in the order they are
	// said (a transformation's worked pair, the sentence before, the cue), played
	// one after another through one element.
	// Read only under `{#if item.drill}`, and $derived is lazy.
	const drillFront = $derived(
		[item.drill?.before_cue_audio_url, item.drill?.before_audio_url, item.drill?.cue_audio_url].filter(
			(u): u is string => !!u
		)
	);
	let drillClip = $state(0);
	let drillAudioEl: HTMLAudioElement | undefined = $state();

	function nextDrillClip() {
		if (drillClip < drillFront.length - 1) drillClip += 1;
	}

	function replayDrillFront() {
		drillClip = 0;
		drillAudioEl?.load();
		drillAudioEl?.play().catch(() => {});
	}
	const startedAt = performance.now();

	function show() {
		revealed = true;
	}

	async function rate(r: Rating) {
		if (inFlight) return;
		inFlight = true;
		try {
			const elapsed = Math.min(60000, Math.round(performance.now() - startedAt));
			await onRate(r, elapsed);
		} finally {
			inFlight = false;
		}
	}

	const RATING_KEYS: Record<string, Rating> = {
		'1': 'again',
		'2': 'hard',
		'3': 'good',
		'4': 'easy'
	};

	const TYPING_TAGS = new Set(['INPUT', 'TEXTAREA', 'SELECT']);

	function isTypingTarget(target: EventTarget | null): boolean {
		if (!(target instanceof HTMLElement)) return false;
		if (TYPING_TAGS.has(target.tagName)) return true;
		return target.getAttribute('contenteditable') === 'true';
	}

	function handleKeyDown(event: KeyboardEvent) {
		if (event.repeat || event.metaKey || event.ctrlKey || event.altKey) return;
		if (isTypingTarget(event.target)) return;
		if (inFlight) return;

		if (!revealed) {
			if (event.key === ' ' || event.key === 'Enter') {
				event.preventDefault();
				show();
			}
			return;
		}

		if (event.key === ' ' || event.key === 'Enter') {
			event.preventDefault();
			rate('good');
			return;
		}

		const rating = RATING_KEYS[event.key];
		if (rating) {
			event.preventDefault();
			rate(rating);
		}
	}

	function playAudio() {
		audioEl?.play().catch(() => {});
	}

	function playWordAudio() {
		wordAudioEl?.play().catch(() => {});
	}

	function playCueAudio() {
		cueAudioEl?.play().catch(() => {});
	}

	function escapeRegex(s: string): string {
		return s.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
	}

	// Cloze markup can repeat: make_morphology_cloze_text wraps *every* occurrence
	// of the surface, so a surface appearing twice yields two {{c1::...}} spans.
	// Replace them all (global regex), and use replacer functions so `$`/`&` in a
	// surface or hint can't be reinterpreted as replacement-string specials.
	function clozePromptHtml(): string {
		const sent = item.source_sentence!;
		if (/\{\{c1::.+?\}\}/.test(sent)) {
			return sent
				.replace(/\{\{c1::(.+?)::(.+?)\}\}/g, () => '[...]')
				.replace(/\{\{c1::(.+?)\}\}/g, () => '[...]');
		}
		const escaped = escapeRegex(item.text);
		const re = new RegExp(`(?<!\\p{L})${escaped}(?!\\p{L})`, 'giu');
		return sent.replace(re, '[...]');
	}

	function clozeAnswerHtml(): string {
		const sent = item.source_sentence!;
		if (/\{\{c1::.+?\}\}/.test(sent)) {
			return sent
				.replace(
					/\{\{c1::(.+?)::(.+?)\}\}/g,
					(_m, surface) => `<mark class="cloze-answer">${surface}</mark>`
				)
				.replace(
					/\{\{c1::(.+?)\}\}/g,
					(_m, surface) => `<mark class="cloze-answer">${surface}</mark>`
				);
		}
		const escaped = escapeRegex(item.text);
		const re = new RegExp(`(?<!\\p{L})${escaped}(?!\\p{L})`, 'giu');
		return sent.replace(re, '<mark class="cloze-answer">$&</mark>');
	}
</script>

<svelte:window onkeydown={handleKeyDown} />

{#snippet extraField(e: { label: string; html: string })}
	<div class="extra-field">
		<span class="extra-eyebrow">{e.label}</span>
		<div class="extra-value">{@html e.html}</div>
	</div>
{/snippet}

<!-- A focus card's side: the bold runs are served with the card, never stored. -->
{#snippet runs(parts: FocusRun[])}{#each parts as part, i (i)}{#if part.bold}<b>{part.text}</b>{:else}{part.text}{/if}{/each}{/snippet}

{#snippet underHeadword()}
	{#each headwordExtras as e (e.label)}
		<div class="headword-extra slovene">{@html e.html}</div>
	{/each}
{/snippet}

{#snippet backExtras()}
	{#if summaryExtras.length > 0 || detailExtras.length > 0 || deepExtras.length > 0}
		<div class="extras">
			{#if summaryExtras.length > 0}
				<div class="extras-summary">
					{#each summaryExtras as e (e.label)}
						{@render extraField(e)}
					{/each}
				</div>
			{/if}
			{#if detailExtras.length > 0 || deepExtras.length > 0}
				<details class="extras-details">
					<summary><span class="disc-label">{t('drillCard.details')}</span></summary>
					<div class="extras-body">
						{#each detailExtras as e (e.label)}
							{@render extraField(e)}
						{/each}
						{#each deepExtras as e (e.label)}
							<details class="extra-deep">
								<summary><span class="disc-label">{e.label}</span></summary>
								<div class="extra-value extra-dict">{@html e.html}</div>
							</details>
						{/each}
					</div>
				</details>
			{/if}
		</div>
	{/if}
{/snippet}

<div class="drill-card" class:revealed>
	<div class="prompt" class:revealed>
		{#if direction === 'recognition'}
			{#if item.audio_url}
				<audio bind:this={audioEl} src={item.audio_url} autoplay preload="auto"></audio>
				<button class="play-btn" onclick={playAudio} aria-label={t('drillCard.playAudio')}>▶</button>
			{/if}
			<p class="main-text slovene">{headword}{posLabel}</p>
			{@render underHeadword()}
			<!-- Two cards with one spelling: the sentence this one was met in says
			     which is being asked, without answering it (bd tunatale-p7ak). -->
			{#if item.context_sentence}
				<p class="context-sentence slovene">{item.context_sentence}</p>
			{/if}
		{:else if direction === 'production'}
			{#if item.drill?.kind === 'choice'}
				<!-- An exercise step (h0q3.83): the picture and who speaks, the question
				     (if any), Wolff's list, then the sentence with its blanks as gap
				     elements. A fill-in has no audio: its clip would say the answer. -->
				<p class="drill-step">{t('drillCard.step', { step: item.drill.step, of: item.drill.of })}</p>
				{#if item.drill.picture_url}
					<img src={item.drill.picture_url} alt="" class="prompt-image lineart" />
				{/if}
				{#if item.drill.who}
					<p class="choice-who">{item.drill.who}</p>
				{/if}
				{#if item.drill.cue}
					<p class="main-text drill-cue slovene">{item.drill.cue}</p>
				{/if}
				{#if drillFront.length}
					<audio bind:this={drillAudioEl} src={drillFront[drillClip]} autoplay preload="auto" onended={nextDrillClip}></audio>
					<button class="play-btn" onclick={replayDrillFront} aria-label={t('drillCard.playCue')}>▶</button>
				{/if}
				<div class="choices">
					{#each item.drill.choices as c, i (i)}<span class="choice slovene">{c}</span>{/each}
				</div>
				{#if !revealed}
					<p class="main-text choice-sentence slovene">
						{#each item.drill.parts as p, i (i)}{#if p.hidden}<span class="gap"></span>{:else}{p.text}{/if}{/each}
					</p>
				{/if}
			{:else if item.drill}
				<!-- The step its passed steps ask for, as the Anki note shows it:
				     the sentence before, then the cue on its own line. -->
				<p class="drill-step">{t('drillCard.step', { step: item.drill.step, of: item.drill.of })}</p>
				{@const front = drillFrontText(item.drill)}
				{#if front.before != null}
					<p class="drill-before slovene">{front.before}</p>
				{/if}
				<p class="main-text drill-cue slovene">{front.cue}</p>
				{#if drillFront.length}
					<audio bind:this={drillAudioEl} src={drillFront[drillClip]} autoplay preload="auto" onended={nextDrillClip}></audio>
					<button class="play-btn" onclick={replayDrillFront} aria-label={t('drillCard.playCue')}>▶</button>
				{/if}
			{:else if sentenceParts && item.sentence}
				<!-- No English on the front (h0q3.42): the line before, with its own
				     take, then who answers it. An opener has a picture, or nothing. -->
				{#if item.sentence.picture_url}
					<img src={item.sentence.picture_url} alt="" class="prompt-image" />
				{:else if item.sentence.cue}
					<div class="sentence-cue">
						<span class="sentence-who">{item.sentence.cue.speaker}</span>
						<span class="slovene">{item.sentence.cue.text}</span>
						{#if item.sentence.cue.audio_url}
							<audio bind:this={cueAudioEl} src={item.sentence.cue.audio_url} autoplay preload="auto"></audio>
							<button class="play-btn" onclick={playCueAudio} aria-label={t('drillCard.playCue')}>▶</button>
						{/if}
					</div>
				{/if}
				<p class="main-text sentence-say slovene">
					<span class="sentence-who">{item.sentence.speaker}:</span>
					{sentenceParts.before}[...]{sentenceParts.after}
				</p>
			{:else if item.card_type === 'cloze' && item.source_sentence}
				{#if item.focus}
					<!-- A whole sentence to say (tunatale-ve4p.9): the English, its
					     focus in bold, is the whole front. -->
					<p class="main-text focus-prompt">{@render runs(item.focus.prompt)}</p>
				{/if}
				{#if item.paradigm}
					<!-- One root across an affix pattern. The filled cells are the
					     model; the blank is the form asked for, and it is filled in
					     here, marked, once the card is revealed. -->
					<div class="paradigm">
						<p class="paradigm-root">
							<span class="slovene">{item.paradigm.root}</span> · {item.paradigm.english}
						</p>
						<dl class="paradigm-grid">
							{#each item.paradigm.cells as cell (cell.form)}
								<dt>{cell.english}</dt>
								<dd class="slovene">
									{#if !cell.blank}
										{cell.form}
									{:else if revealed}
										<mark class="cloze-answer">{cell.form}</mark>
									{:else}
										[...]
									{/if}
								</dd>
							{/each}
						</dl>
					</div>
				{/if}
				{#if !blankOnly && !item.focus}
					<p class="main-text">{@html clozePromptHtml()}</p>
				{/if}
			{:else if item.image_url != null}
				<img src={item.image_url} alt={item.translation} class="prompt-image" />
			{:else}
				<p class="main-text">{item.translation}</p>
			{/if}
		{/if}
	</div>

	{#if revealed}
		<hr class="answer-divider" />
		<div class="answer">
			{#if direction === 'recognition'}
				{#if item.image_url != null}
					<img src={item.image_url} alt={item.translation} class="answer-image" />
				{/if}
				<p class="answer-text english">{item.translation}</p>
				{#if item.grammar}
					<div class="gram">{@html item.grammar}</div>
				{/if}
				{#if item.note}
					<div class="note">{@html item.note}</div>
				{/if}
				{@render backExtras()}
			{:else if direction === 'production' && item.drill?.kind === 'choice'}
				{#if item.drill.answer_audio_url}
					<audio bind:this={audioEl} src={item.drill.answer_audio_url} autoplay preload="auto"></audio>
					<button class="play-btn" onclick={playAudio} aria-label={t('drillCard.playAudio')}>▶</button>
				{/if}
				<p class="main-text drill-answer slovene">
					{#each item.drill.parts as p, i (i)}{#if p.hidden}<mark class="cloze-answer">{p.text}</mark>{:else}{p.text}{/if}{/each}
				</p>
				{#if item.drill.also}
					<p class="choice-also">{t('drillCard.also', { word: item.drill.also })}</p>
				{/if}
				{#if item.drill.english}
					<p class="answer-text english">{item.drill.english}</p>
				{/if}
				{#if item.drill.where}
					<p class="choice-where">{item.drill.where}</p>
				{/if}
			{:else if direction === 'production' && item.drill}
				{#if item.drill.answer_audio_url}
					<audio bind:this={audioEl} src={item.drill.answer_audio_url} autoplay preload="auto"></audio>
					<button class="play-btn" onclick={playAudio} aria-label={t('drillCard.playAudio')}>▶</button>
				{/if}
				<p class="main-text drill-answer slovene"><mark class="cloze-answer">{item.drill.answer}</mark></p>
				{#if item.drill.english}
					<p class="answer-text english">{item.drill.english}</p>
				{/if}
				{#if item.drill.where}
					<p class="choice-where">{item.drill.where}</p>
				{/if}
			{:else if direction === 'production' && sentenceParts && item.sentence}
				{#if item.audio_url}
					<audio bind:this={audioEl} src={item.audio_url} autoplay preload="auto"></audio>
					<button class="play-btn" onclick={playAudio} aria-label={t('drillCard.playAudio')}>▶</button>
				{/if}
				<p class="main-text slovene sentence-answer">
					<span class="sentence-who">{item.sentence.speaker}:</span>
					{#if item.sentence.blank_start != null}{sentenceParts.before}<mark class="cloze-answer">{sentenceParts.blank}</mark>{sentenceParts.after}{:else}{item.sentence.text}{/if}
				</p>
				{#if item.sentence.blank_start != null}
					<div class="sentence-blank-gloss"><b>{sentenceParts.blank}</b> = {@html item.sentence.blank_gloss_html}</div>
				{/if}
				<p class="answer-text english">{item.sentence.english}</p>
				<!-- A line with no build-up rows (Wolff's "Màáyo.") would open onto nothing. -->
				{#if item.sentence.glosses.length}
					<details class="sentence-words" open>
						<summary>{t('drillCard.wordByWord')}</summary>
						{#each item.sentence.glosses as g, i (i)}
							<div class="sentence-gloss"><b>{g.word}</b> {@html g.gloss_html}</div>
						{/each}
					</details>
				{/if}
				{#if item.sentence.cue}
					<details class="sentence-cue-means">
						<summary>{t('drillCard.cueMeans')}</summary>
						{#each item.sentence.cue.glosses as g, i (i)}
							<div class="sentence-gloss"><b>{g.word}</b> {@html g.gloss_html}</div>
						{/each}
						<p class="english">{item.sentence.cue.english}</p>
					</details>
				{/if}
			{:else if direction === 'production'}
				{#if item.card_type === 'cloze' && item.source_sentence}
					{#if item.audio_url}
						<audio bind:this={audioEl} src={item.audio_url} autoplay preload="auto"></audio>
						<button class="play-btn" onclick={playAudio} aria-label={t('drillCard.playAudio')}>▶</button>
					{/if}
					{#if item.focus}
						<p class="main-text slovene focus-answer">{@render runs(item.focus.answer)}</p>
					{:else if !blankOnly}
						<p class="main-text">{@html clozeAnswerHtml()}</p>
					{/if}
					{#if item.word_audio_url}
						<audio bind:this={wordAudioEl} src={item.word_audio_url} preload="auto"></audio>
						<button class="word-audio-btn" onclick={playWordAudio} aria-label={t('drillCard.playWordAudio')}>🔊 {item.text}</button>
					{/if}
					{#if item.source_sentence_translation}
						<p class="answer-text english">{item.source_sentence_translation}</p>
					{/if}
				{:else}
					{#if item.audio_url}
						<audio bind:this={audioEl} src={item.audio_url} autoplay preload="auto"></audio>
						<button class="play-btn" onclick={playAudio} aria-label={t('drillCard.playAudio')}>▶</button>
					{/if}
					<p class="answer-text slovene">{headword}{posLabel}</p>
					{@render underHeadword()}
				{/if}
				<!-- A contrast card's grid already says both, above: the English of
				     the form is its row label and the root line is its heading.
				     Its `grammar` is the root line again, kept in the data for the
				     Anki note and for a card the table has stopped vouching for. -->
				{#if !item.paradigm}
					<!-- A focus card's English is its front. -->
					{#if !item.focus}
						<p class="answer-text english">{item.translation}</p>
					{/if}
					{#if item.grammar}
						<div class="gram">{@html item.grammar}</div>
					{/if}
				{/if}
				{#if item.note}
					<div class="note">{@html item.note}</div>
				{/if}
				{@render backExtras()}
			{/if}
		</div>
		<div class="ratings">
			<GradeButtons variant="card" suggested={pendingRating} onRate={rate} />
		</div>
	{:else}
		<div class="actions">
			<button onclick={show}>{t('drillCard.show')}</button>
		</div>
	{/if}
	<p class="key-hint">{t('drillCard.keyHint')}</p>
</div>

<style>
	.drill-card {
		text-align: center;
		padding: 0.75rem;
	}
	/* A sentence card reads as a dialogue: left-aligned, the speaker first (owner, 11-05). */
	.sentence-cue,
	.sentence-say,
	.sentence-answer,
	.sentence-blank-gloss,
	.sentence-words,
	.sentence-cue-means {
		text-align: left;
	}
	.sentence-cue {
		background: var(--color-surface-alt, rgba(127, 127, 127, 0.1));
		border-radius: 8px;
		padding: 0.4rem 0.7rem;
		margin-bottom: 0.6rem;
		font-size: 1.15rem;
	}
	.sentence-who {
		display: inline-block;
		font-size: 0.85rem;
		font-weight: 600;
		color: var(--color-muted);
		margin-right: 0.3rem;
	}
	.sentence-blank-gloss {
		margin: 0.25rem 0 0.5rem;
	}
	.sentence-words,
	.sentence-cue-means {
		margin-top: 0.5rem;
	}
	.drill-step {
		font-size: 0.85rem;
		color: var(--color-muted);
		margin: 0 0 0.5rem;
	}
	/* An exercise step (h0q3.83), as mocked (tt-pic-front, tt-fill-back). */
	.choices {
		display: flex;
		flex-wrap: wrap;
		justify-content: center;
		gap: 0.4rem;
		margin: 0.25rem 0 0.75rem;
	}
	.choice {
		padding: 0.2rem 0.75rem;
		border-radius: 999px;
		background: var(--color-surface-2);
		border: 1px solid var(--color-border);
		font-size: 1.05rem;
	}
	/* A blank is an element, never underscores in the text: it wraps as a word and
	   carries no glyphs a screen reader would read out. */
	.gap {
		display: inline-block;
		width: 3.5em;
		height: 1em;
		margin: 0 0.15em;
		vertical-align: baseline;
		border-bottom: 3px solid var(--color-accent);
	}
	.choice-who {
		font-size: 0.95rem;
		font-weight: 600;
		color: var(--color-muted);
		margin: 0 0 0.4rem;
	}
	.choice-also,
	.choice-where {
		color: var(--color-muted);
		margin: 0.25rem 0;
	}
	.choice-where {
		font-size: 0.85rem;
	}
	/* Wolff's pictures are black line art on white; on the dark theme they invert
	   to light lines on dark, as the Anki note does (tt-lineart). */
	:global(:root[data-theme='dark']) .lineart {
		filter: invert(1);
	}
	.drill-before {
		font-size: 1.15rem;
		color: var(--color-muted);
		margin: 0 0 0.4rem;
	}
	.main-text {
		font-size: 1.5rem;
		font-weight: bold;
		margin-bottom: 0.5rem;
	}
	.paradigm {
		margin-bottom: 0.75rem;
	}
	.paradigm-root {
		font-size: 1rem;
		color: var(--color-muted);
		margin: 0 0 0.5rem;
	}
	.paradigm-root .slovene {
		font-weight: bold;
		color: var(--color-text);
	}
	/* Two columns meeting in the middle of the card: the English reads up to
	   the gap from the left and the form starts at it, so a pair lines up as a
	   pair whatever the lengths are. */
	.paradigm-grid {
		display: grid;
		grid-template-columns: minmax(0, 1fr) minmax(0, 1fr);
		gap: 0.35rem 0.9rem;
		align-items: baseline;
		margin: 0;
	}
	.paradigm-grid dt {
		text-align: right;
		font-size: 1rem;
		color: var(--color-muted);
	}
	.paradigm-grid dd {
		margin: 0;
		text-align: left;
		font-size: 1.5rem;
		font-weight: bold;
		overflow-wrap: anywhere;
	}
	/* Directly under the word, a step down from it: it is the same word,
	   spelled to show stress and glottal stops. */
	.headword-extra {
		font-size: 1.15rem;
		color: var(--color-text);
		margin: -0.25rem 0 0.5rem;
	}
	.context-sentence {
		font-size: 1rem;
		opacity: 0.8;
		margin-bottom: 0.5rem;
	}
	.prompt-image {
		max-width: 100%;
		max-height: 32vh;
		max-height: 32dvh;
		width: auto;
		height: auto;
		object-fit: contain;
		border-radius: 8px;
		margin-bottom: 0.5rem;
		transition: max-height 0.2s ease, opacity 0.2s ease;
	}
	/* Once revealed, the answer text is the focus — shrink and fade the prompt
	   image so it stops dominating the card. */
	.prompt.revealed .prompt-image {
		max-height: 18vh;
		max-height: 18dvh;
		opacity: 0.6;
	}
	.answer-divider {
		border: none;
		border-top: 1px solid var(--color-border, #ccc);
		margin: 0.75rem 0;
	}
	.answer-image {
		max-width: 100%;
		max-height: 32vh;
		max-height: 32dvh;
		width: auto;
		height: auto;
		object-fit: contain;
		border-radius: 8px;
		margin-bottom: 0.5rem;
	}
	.answer-text {
		font-size: 1rem;
		color: var(--color-muted);
		margin-bottom: 0.4rem;
	}
	/* The first answer line is the primary answer (e.g. the target word) — make
	   it the visually dominant element on the revealed card. */
	.answer-text:first-of-type {
		font-size: 1.5rem;
		font-weight: bold;
		color: var(--color-text);
		margin-bottom: 0.5rem;
	}
	.slovene {
		/* Semantic hook for per-language typography — currently inherits .main-text */
		font: inherit;
	}
	.english {
		/* Semantic hook for per-language typography — currently inherits .answer-text */
		font: inherit;
	}
	.gram {
		font-size: 0.9rem;
		color: var(--color-muted);
		font-style: italic;
		margin-bottom: 0.5rem;
	}
	.note {
		font-size: 0.85rem;
		color: var(--color-muted);
		margin-bottom: 0.75rem;
	}
	/* Rich back-of-card fields (IPA, inflections, dictionary entry…) live in a
	   contained, tinted "reference" panel. The fill + border set it apart from
	   the centered answer as a clearly secondary layer, while text inside is
	   left-aligned so definitions, tables and lists stay readable (Anki centers
	   these, which reads poorly for prose). */
	.extras {
		margin: 1rem auto 0;
		padding: 0.7rem 0.85rem;
		background: var(--color-surface-2);
		border: 1px solid var(--color-border);
		border-radius: var(--radius);
		text-align: left;
	}
	.extra-field {
		margin-bottom: 0.6rem;
	}
	.extra-field:last-child {
		margin-bottom: 0;
	}
	/* Tiny eyebrow label above each field — structure without shouting. */
	.extra-eyebrow {
		display: block;
		font-size: 0.66rem;
		font-weight: 700;
		letter-spacing: 0.07em;
		text-transform: uppercase;
		color: var(--color-muted);
		margin-bottom: 0.15rem;
	}
	.extra-value {
		font-size: 0.95rem;
		line-height: 1.5;
		color: var(--color-text);
	}
	/* Disclosures: understated toggles with a chevron that rotates when open. */
	.extras-summary + .extras-details {
		margin-top: 0.7rem;
		border-top: 1px solid var(--color-border);
		padding-top: 0.6rem;
	}
	.extras-details > summary,
	.extra-deep > summary {
		cursor: pointer;
		display: flex;
		align-items: center;
		gap: 0.45rem;
		list-style: none;
	}
	.extras-details > summary::-webkit-details-marker,
	.extra-deep > summary::-webkit-details-marker {
		display: none;
	}
	.extras-details > summary::before,
	.extra-deep > summary::before {
		content: '▸';
		color: var(--color-primary);
		font-size: 1rem;
		line-height: 1;
		transition: transform 0.15s ease;
	}
	.extras-details[open] > summary::before,
	.extra-deep[open] > summary::before {
		transform: rotate(90deg);
	}
	.disc-label {
		font-size: 0.76rem;
		font-weight: 700;
		letter-spacing: 0.04em;
		text-transform: uppercase;
		color: var(--color-primary);
	}
	.extras-details > summary:hover .disc-label,
	.extra-deep > summary:hover .disc-label {
		text-decoration: underline;
	}
	.extras-body {
		margin-top: 0.7rem;
	}
	.extra-deep {
		margin-top: 0.6rem;
	}
	/* The verbose dictionary entry expands in full when opened — it's already
	   triple-gated (reveal → Details → Dictionary entry), so an inner scroll
	   would just hide content behind an undiscoverable affordance. */
	.extra-dict {
		margin-top: 0.5rem;
	}
	/* Anki ships inflection/comparison fields as small bordered tables; restyle
	   them (and headings/lists in the dictionary entry) now that the inline
	   <style> Anki carried is stripped. */
	.extra-value :global(table) {
		border-collapse: collapse;
		margin: 0.3rem 0;
	}
	.extra-value :global(td),
	.extra-value :global(th) {
		border: 1px solid var(--color-border);
		padding: 0.2rem 0.5rem;
		text-align: center;
	}
	/* The Cebuano Verb field (tunatale-iiwm.7, the owner's layout B3): one table
	   per sense, so the not-begun and begun forms line up in their columns; a
	   trigger row names the subject once; each example folds under its row. */
	.extra-value :global(table.wolff-verb) {
		width: 100%;
		table-layout: fixed;
		margin: 0.35rem 0 0.25rem;
	}
	.extra-value :global(table.wolff-verb th),
	.extra-value :global(table.wolff-verb td) {
		border: 0;
		border-top: 1px solid var(--color-border);
		padding: 0.3rem 0.4rem 0.3rem 0;
		text-align: left;
		vertical-align: top;
		overflow-wrap: anywhere;
	}
	.extra-value :global(table.wolff-verb th) {
		border-top: 0;
		font-size: 0.66rem;
		font-weight: 700;
		letter-spacing: 0.07em;
		text-transform: uppercase;
		color: var(--color-muted);
	}
	.extra-value :global(table.wolff-verb td:first-child) {
		width: 40%;
	}
	.extra-value :global(.wolff-trigger td) {
		border-top: 0;
		padding-top: 0.7rem;
	}
	.extra-value :global(.wolff-role),
	.extra-value :global(.wolff-short) {
		font-size: 0.82rem;
		color: var(--color-muted);
	}
	/* A verb-forms row's way into the chart, added as TT serves the card (tunatale-h0q3.47). */
	.extra-value :global(a.chart-link) {
		color: var(--color-primary);
		margin-left: 2px;
		font-size: 0.8em;
		font-weight: 600;
		text-decoration: none;
		white-space: nowrap;
	}
	.extra-value :global(.wolff-here td) {
		background: var(--color-highlight);
	}
	.extra-value :global(.wolff-dim td) {
		color: var(--color-muted);
	}
	.extra-value :global(.wolff-ex td) {
		border-top: 0;
		padding: 0 0 0.5rem 0.75rem;
		font-size: 0.88rem;
	}
	.extra-value :global(.wolff-ex summary) {
		cursor: pointer;
		color: var(--color-primary);
		font-size: 0.78rem;
		font-weight: 600;
	}
	/* The tables fold under one closed "Verb forms" disclosure (tunatale-lvqq). */
	.extra-value :global(details.wolff-forms > summary) {
		cursor: pointer;
		color: var(--color-primary);
		font-size: 0.85rem;
		font-weight: 600;
		margin-top: 0.3rem;
	}
	.extra-value :global(.wolff-ceb) {
		font-style: italic;
	}
	.extra-value :global(.wolff-en) {
		color: var(--color-muted);
	}
	.extra-value :global(h2) {
		font-size: 1.05rem;
		margin: 0.4rem 0 0.2rem;
	}
	.extra-value :global(h3) {
		font-size: 0.9rem;
		margin: 0.5rem 0 0.2rem;
	}
	.extra-value :global(p) {
		margin: 0.3rem 0;
	}
	.extra-value :global(ul),
	.extra-value :global(ol) {
		padding-left: 1.2rem;
		margin: 0.25rem 0;
	}
	:global(.cloze-answer) {
		background: var(--color-highlight, #fff3cd);
		/* A <mark> paints the browser's own text colour (black) unless told otherwise:
		   unreadable on the dark theme's highlight (qcj3). */
		color: var(--color-text, inherit);
		/* No side padding: a blank inside a word ("[kirí]ng", Cebuano's -ng linker) must sit
		   flush against its suffix, or the padding reads as a space ("kirí ng"). */
		padding: 0.1em 0;
		border-radius: 3px;
		font-weight: bold;
	}
	.play-btn {
		background: var(--color-text, #333);
		border: 1px solid var(--color-text, #333);
		border-radius: 50%;
		width: 36px;
		height: 36px;
		cursor: pointer;
		font-size: 1rem;
		color: var(--color-bg, #fff);
		margin-bottom: 0.4rem;
		display: inline-flex;
		align-items: center;
		justify-content: center;
	}
	.word-audio-btn {
		background: var(--color-primary);
		border: 1px solid var(--color-primary);
		border-radius: var(--radius-pill);
		cursor: pointer;
		font-size: 0.85rem;
		color: var(--color-on-primary);
		margin-bottom: 0.75rem;
		padding: 0.25rem 0.6rem;
		display: inline-flex;
		align-items: center;
		gap: 0.3rem;
	}
	/* Show shares .ratings' box model so the two can dock identically on small
	   viewports — the thumb taps Show and then a grade without leaving the strip
	   (user request 2026-08-18). */
	.actions {
		display: flex;
		justify-content: center;
		margin-top: 1rem;
	}
	.actions button {
		margin-top: 0;
		min-height: 44px;
	}
	.ratings {
		display: flex;
		justify-content: center;
		gap: 0.5rem;
		flex-wrap: wrap;
		margin-top: 1rem;
	}
	button {
		margin-top: 0.75rem;
		padding: 0.5rem 1.25rem;
		background: var(--color-primary);
		color: var(--color-on-primary);
		border: none;
		border-radius: var(--radius-pill);
		font-weight: 600;
		cursor: pointer;
	}
	/* Mobile-first: ratings are a 2-up grid with big touch targets.
	   NOTE: the viewport-height image caps below do NOT keep the buttons on
	   screen — they bound each IMAGE, never the SUM of image + text + grammar +
	   note + ratings. That is what the docked bar at the end of this file is
	   for; this comment used to claim the caps were sufficient, which is the
	   belief that shipped tunatale-asi. */
	/* The buttons themselves are GradeButtons' `card` variant: a 2-up grid of
	   44px pills on a phone, one row from 641px. */

	.key-hint {
		margin: 0.75rem 0 0;
		font-size: 0.75rem;
		color: var(--color-muted);
	}
	/* Touch-primary devices have no keyboard, so the hint is just clutter. */
	@media (hover: none) {
		.key-hint {
			display: none;
		}
	}

	/* ── Small viewports: dock the grade row to the bottom of the screen ──
	   The four grade buttons are the only controls that MUST be reachable
	   without scrolling, and no per-element clamp can guarantee that: `.gram`
	   and `.note` are variable-length, so the card's total height is unbounded
	   by construction. Taking the row out of flow is the only fix that holds
	   for every content combination (tunatale-asi).

	   `position: sticky` was tried first and cannot work here: a sticky element
	   is confined to its containing block, and `.ratings` is the second-to-last
	   child of `.drill-card` — with `.key-hint` hidden on touch devices it has
	   about 12px of travel. It would read as correct and do nothing. */
	@media (max-width: 640px) {
		.ratings,
		.actions {
			position: fixed;
			left: 0;
			right: 0;
			bottom: 0;
			margin-top: 0;
			padding: 0.5rem 0.75rem;
			/* Opaque: the card scrolls underneath this. */
			background: var(--color-surface);
			border-top: 1px solid var(--color-border);
			/* Above page content, below the sticky nav (50) and modals (100+). */
			z-index: 20;
			/* Clear of the iOS home indicator. */
			padding-bottom: calc(0.5rem + env(safe-area-inset-bottom, 0px));
		}
		/* The only control in the strip, so it takes the whole width. */
		.actions button {
			flex: 1 1 auto;
		}
		/* ⚠️ The height these fixed bars vacate is reserved by the PAGE, not here
		   — `.card-section`'s margin-bottom in src/routes/review/+page.svelte.
		   It lived here as `.drill-card { padding-bottom }` until 2026-08-18 and
		   was wrong twice over: `.drill-card` sits INSIDE `.card-section`, the
		   element that paints the white card, so the reservation inflated the
		   visible card rather than the page and read as a large empty band
		   inside it on both sides. Margin on the section is outside the border
		   box, so the page scrolls clear of the bar without the card growing.
		   Keep the arithmetic there in step with the 44px button rows above. */
	}

	@media (min-width: 641px) {
		.drill-card { padding: 2rem 1rem; }
		.main-text { font-size: 2rem; margin-bottom: 1rem; }
		.prompt-image,
		.answer-image {
			max-width: 240px;
			max-height: 240px;
			margin-bottom: 1rem;
		}
		.answer-divider { margin: 1.5rem 0; }
		.answer-text { font-size: 1.1rem; margin-bottom: 0.75rem; }
		.answer-text:first-of-type { font-size: 1.75rem; margin-bottom: 0.75rem; }
		.prompt.revealed .prompt-image { max-height: 120px; }
		.play-btn { margin-bottom: 0.75rem; }
		.ratings { gap: 0.75rem; }
	}
</style>
