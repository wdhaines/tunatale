import { test, expect } from './fixtures';
import { BACKEND, backendAvailable, resetSRSItems, textContrast } from './helpers';

// Core journey (test-tiers.md door 1): a lesson's drill card, minted by the
// real listen route and served by the real review queue, reviewed on the real
// Review page. PR #421 shipped the drill payload with no component reading it,
// so this card showed a bare "[...]" while every backend test was green
// (fixed in #427). A new card kind adds its card to this journey (AGENTS.md
// § "Work the learner sees is done at the screen").
//
// Invented Norwegian drill (the course text never enters the public repo); the
// strings are opaque to the drill card, so the Slovene curriculum the e2e
// backend serves carries it unchanged.

const SUBSTITUTION = {
	kind: 'substitution',
	model: 'Han er her.',
	model_written: 'Hán er her.',
	speaker: 'male-1',
	steps: [
		{ cue: 'hun', answer: 'Hun er her.', cue_written: 'hún', answer_written: 'Hún er her.', english: 'She is here.' },
		{ cue: 'de', answer: 'De er her.' },
		{ cue: 'der', answer: 'De er der.' },
		{ cue: 'vi', answer: 'Vi er der.', english: 'We are there.' },
	],
};

test.beforeEach(async ({ request }) => {
	if (await backendAvailable(request)) await resetSRSItems(request);
});

test('review: a drill card shows its step and cue, then its answer', async ({ page, request }) => {
	test.skip(!(await backendAvailable(request)), 'Backend not available');

	const topic = 'e2e drill card review';
	const curr = await request.post(`${BACKEND}/api/curriculum/import`, {
		data: {
			topic,
			language_code: 'sl',
			cefr_level: 'A1',
			days: [
				{
					day: 1,
					title: 'Drills',
					focus: topic,
					collocations: ['Han er her.'],
					learning_objective: 'drill',
					story_guidance: 'drill',
				},
			],
		},
	});
	expect(curr.ok(), await curr.text()).toBe(true);
	const { id: curriculumId } = await curr.json();

	const story = {
		title: 'Drills',
		drills: [SUBSTITUTION],
		cards: { set: 'e2e-drill', items: [{ kind: 'drill', drill: 1, role: 'male-1' }] },
	};
	const imp = await request.post(`${BACKEND}/api/story/import`, {
		data: { curriculum_id: curriculumId, day: 1, story },
	});
	expect(imp.ok(), await imp.text()).toBe(true);
	const { id: lessonId } = await imp.json();

	// The listen mints the lesson's card list.
	const listen = await request.post(`${BACKEND}/api/srs/listen`, { data: { content_id: lessonId } });
	expect(listen.ok(), await listen.text()).toBe(true);

	await page.goto('/review');
	const card = page.locator('.drill-card');

	// Front: the step, the sentence before it and the cue; never the answer, never a bare blank.
	await expect(card.getByText('step 1 of 4')).toBeVisible({ timeout: 10000 });
	await expect(card.getByText('Hán er her.')).toBeVisible();
	await expect(card.getByText('+ hún')).toBeVisible();
	await expect(card).not.toContainText('Hún er her.');
	// Nor its English, which is on the back only (h0q3.63).
	await expect(card).not.toContainText('She is here.');
	await expect(card).not.toContainText('[...]');

	// Back: the answer.
	await page.getByRole('button', { name: 'Show' }).click();
	await expect(card.locator('.drill-answer')).toHaveText('Hún er her.');
	await expect(card.locator('.answer-text.english')).toHaveText('She is here.');

	// The answer reads in both themes (qcj3): the browser's own <mark> colour was
	// black on the dark theme's brown, contrast 1.84. 4.5 is WCAG's floor for text.
	for (const theme of ['light', 'dark'] as const) {
		const ratios = await textContrast(page, '.drill-card .cloze-answer', theme);
		expect(ratios.length, theme).toBeGreaterThan(0);
		for (const r of ratios) expect(r, theme).toBeGreaterThanOrEqual(4.5);
	}
});

// Exercise cards (tunatale-h0q3.83, oracle W1-W3 of design-h0q3.45-exercise-cards-2026-12.md):
// three choice cards from one lesson, minted and served by the real backend, drawn on the
// real Review page at a phone's width, then the same rows on the Grade page.
// Invented Norwegian; the picture is served by the test, black line art on white.
const PICTURE = 'e2e-lineart.svg';
const PICTURE_SVG =
	'<svg xmlns="http://www.w3.org/2000/svg" width="600" height="400" viewBox="0 0 600 400">' +
	'<rect width="600" height="400" fill="#fff"/><path d="M40 360 L300 40 L560 360 Z" fill="none" stroke="#000" stroke-width="6"/></svg>';
const EXERCISES = [
	{
		kind: 'choice',
		title: 'Bok 1 · exercise IV',
		grammar: '1 A 2',
		choices: ['han', 'hun', 'her', 'der'],
		picture: PICTURE,
		steps: [
			{
				item: 1,
				answer: '[Hun] er [her] i dag.',
				also: 'der',
				who: 'C → A',
				english: 'She is here today.',
			},
		],
	},
	{
		kind: 'choice',
		title: 'Bok 1 · exercise V',
		grammar: '1 B',
		choices: ['hjem', 'ute'],
		// A blank inside a word (Cebuano's [kirí]ng): the mark must sit flush against its suffix.
		steps: [{ item: 2, answer: 'Han er [hjem]me nå.', english: 'He is at home now.' }],
	},
	{
		kind: 'choice',
		title: 'Bok 1 · exercise VI',
		grammar: '1 C',
		choices: ['nei', 'ikke', 'ingen'],
		steps: [{ item: 3, cue: 'Er han ute?', answer: '[Nei.]', english: 'Is he out? No.' }],
	},
];
/** What each card's front must say, and must not, in the order of EXERCISES (told apart by the first choice). */
const FRONTS = [
	{ english: 'She is here today.', where: 'Bok 1 · exercise IV, item 1 · grammar 1 A 2', hidden: ['Hun', 'her'], gaps: 2 },
	{ english: 'He is at home now.', where: 'Bok 1 · exercise V, item 2 · grammar 1 B', hidden: ['hjem'], gaps: 1 },
	{ english: 'Is he out? No.', where: 'Bok 1 · exercise VI, item 3 · grammar 1 C', hidden: ['Nei.'], gaps: 1 },
];

/** The three exercise cards' lesson, imported and listened to, so its rows are minted NEW. */
async function importExercises(request: import('@playwright/test').APIRequestContext): Promise<string> {
	const topic = 'e2e exercise cards';
	const curr = await request.post(`${BACKEND}/api/curriculum/import`, {
		data: {
			topic,
			language_code: 'sl',
			cefr_level: 'A1',
			days: [
				{
					day: 1,
					title: 'Exercises',
					focus: topic,
					collocations: ['Hun er her.'],
					learning_objective: 'exercise',
					story_guidance: 'exercise',
				},
			],
		},
	});
	expect(curr.ok(), await curr.text()).toBe(true);
	// A lesson of exercises alone is refused (it has no drills, phrases or scenes); Wolff's go into
	// practice lessons that have drills. The drill has no card-list item, so it mints no card.
	const story = {
		title: 'Exercises',
		drills: [SUBSTITUTION],
		exercises: EXERCISES,
		cards: {
			set: 'e2e-ex',
			items: EXERCISES.map((_, i) => ({ kind: 'exercise', exercise: i + 1, role: 'female-1' })),
		},
	};
	const imp = await request.post(`${BACKEND}/api/story/import`, {
		data: { curriculum_id: (await curr.json()).id, day: 1, story },
	});
	expect(imp.ok(), await imp.text()).toBe(true);
	const { id: lessonId } = await imp.json();
	const listen = await request.post(`${BACKEND}/api/srs/listen`, { data: { content_id: lessonId } });
	expect(listen.ok(), await listen.text()).toBe(true);

	return lessonId;
}

function servePicture(page: import('@playwright/test').Page) {
	return page.route(`**/api/srs/media/${PICTURE}`, (route) =>
		route.fulfill({ status: 200, contentType: 'image/svg+xml', body: PICTURE_SVG })
	);
}

const pageOverflow = (page: import('@playwright/test').Page) =>
	page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);

test('review: exercise cards show choices and gaps, then the marked answer', async ({ page, request }) => {
	test.skip(!(await backendAvailable(request)), 'Backend not available');
	await page.setViewportSize({ width: 390, height: 844 });
	await servePicture(page);
	await importExercises(request);

	await page.goto('/review');
	const card = page.locator('.drill-card');
	const seen = new Set<number>();
	for (let n = 0; n < FRONTS.length; n++) {
		// The next card is up once its Show is (the graded card leaves first).
		await expect(page.getByRole('button', { name: 'Show' })).toBeVisible({ timeout: 10000 });
		await expect(card.locator('.choices')).toBeVisible();
		const which = await card.locator('.choices .choice').first().textContent();
		const k = ['han', 'hjem', 'nei'].indexOf(which ?? '');
		expect(k, `an unexpected card: ${which}`).toBeGreaterThanOrEqual(0);
		seen.add(k);
		const f = FRONTS[k];

		// W1: the blanks are elements, and no hidden word is on the front outside the choices.
		await expect(card.locator('.choice-sentence .gap')).toHaveCount(f.gaps);
		const outside = await card.locator('.prompt').evaluate((el) =>
			[...el.childNodes]
				.filter((c) => !(c instanceof Element && c.classList.contains('choices')))
				.map((c) => c.textContent)
				.join(' ')
		);
		for (const h of f.hidden) expect(outside, h).not.toContain(h);
		// W3: no text node on the front is English; "step k of n" is the one exception.
		const texts = await card.locator('.prompt').evaluate((el) => {
			const w = document.createTreeWalker(el, NodeFilter.SHOW_TEXT);
			const out: string[] = [];
			while (w.nextNode()) if (w.currentNode.textContent!.trim()) out.push(w.currentNode.textContent!.trim());
			return out;
		});
		for (const t of texts) {
			if (/^step \d+ of \d+$/.test(t)) continue;
			// Containment one way only: a one-word chip ("her") is a substring of English ("here").
			expect(t, 'English on the front').not.toContain(f.english);
			expect(t, 'the source line on the front').not.toContain(f.where);
		}
		// 390px: nothing pushes the page sideways.
		expect(await pageOverflow(page)).toBeLessThanOrEqual(0);

		if (k === 0) {
			// The picture and who speaks; line art inverts on the dark theme only.
			const img = card.locator('img.lineart');
			await expect(img).toBeVisible();
			await expect(card.locator('.choice-who')).toHaveText('C → A');
			const filters = await page.evaluate(() => {
				const el = document.querySelector('.drill-card img.lineart')!;
				const read = (theme: string) => {
					document.documentElement.setAttribute('data-theme', theme);
					return getComputedStyle(el).filter;
				};
				const was = document.documentElement.getAttribute('data-theme');
				const out = { light: read('light'), dark: read('dark') };
				if (was) document.documentElement.setAttribute('data-theme', was);
				else document.documentElement.removeAttribute('data-theme');
				return out;
			});
			expect(filters).toEqual({ light: 'none', dark: 'invert(1)' });
		}
		if (k === 2) await expect(card.locator('.drill-cue')).toHaveText('Er han ute?');

		// After Show the hidden words are marked in the sentence, and the back says where it is from.
		await page.getByRole('button', { name: 'Show' }).click();
		await expect(card.locator('.drill-answer mark.cloze-answer')).toHaveText(f.hidden);
		await expect(card.locator('.answer-text.english')).toHaveText(f.english);
		await expect(card.locator('.choice-where')).toHaveText(f.where);
		if (k === 0) await expect(card.locator('.choice-also')).toHaveText('also der');
		if (k === 1) {
			// The mark's padding once opened a space-wide gap: "kirí ng" for "kiríng". Letter to
			// letter, since an inline box's own rect includes its padding.
			const gap = await card.locator('.drill-answer mark.cloze-answer').evaluate((mark) => {
				const glyph = (node: Node, at: number) => {
					const r = document.createRange();
					r.setStart(node, at);
					r.setEnd(node, at + 1);
					return r.getBoundingClientRect();
				};
				const last = mark.lastChild!;
				// The first letter after the mark (Svelte leaves empty text nodes between).
				const walk = document.createTreeWalker(mark.parentElement!, NodeFilter.SHOW_TEXT);
				walk.currentNode = last;
				let next = walk.nextNode();
				while (next && !next.textContent) next = walk.nextNode();
				return glyph(next!, 0).left - glyph(last, last.textContent!.length - 1).right;
			});
			expect(Math.abs(gap)).toBeLessThan(1);
		}
		await page.getByRole('button', { name: 'Good' }).click();
	}
	expect([...seen].sort()).toEqual([0, 1, 2]);
});

test('grade: exercise rows show choices and gaps, the answers hidden until a gap is tapped', async ({
	page,
	request,
}) => {
	test.skip(!(await backendAvailable(request)), 'Backend not available');
	await page.setViewportSize({ width: 390, height: 844 });
	await servePicture(page);
	const lessonId = await importExercises(request);
	// A NEW card is never a Grade row, and one graded in Review waits out its learning step. A
	// card put into learning is due today, so the page grades it now (as review-pressure does).
	const queue = await (await request.get(`${BACKEND}/api/srs/review-queue?session_start=1`)).json();
	const ids = queue.queue
		.filter((i: { drill: { kind: string } | null }) => i.drill?.kind === 'choice')
		.map((i: { id: number }) => i.id);
	expect(ids).toHaveLength(3);
	for (const id of ids) {
		const r = await request.post(`${BACKEND}/api/srs/items/${id}/state`, { data: { state: 'learning' } });
		expect(r.ok(), await r.text()).toBe(true);
	}

	await page.goto(`/grade/${lessonId}`);
	await page.getByRole('tab', { name: /Say it/ }).click();
	const row = page.locator('[data-row-text="Hun er her i dag."]');
	await expect(row.locator('.choice')).toHaveText(['han', 'hun', 'her', 'der'], { timeout: 10000 });
	await expect(row.locator('.say .gap')).toHaveCount(2);
	await expect(row.locator('.say')).not.toContainText('Hun');
	// The picture is held to 160px: loaded at its own 400 first, or a broken image passes for free.
	const img = row.locator('img.lineart');
	await expect.poll(() => img.evaluate((el: HTMLImageElement) => el.naturalHeight)).toBe(400);
	expect((await img.boundingBox())!.height).toBeLessThanOrEqual(160);
	await expect(row.locator('.who')).toHaveText('C → A');
	await row.locator('.say .gap').first().click();
	await expect(row.locator('.say mark')).toHaveText(['Hun', 'her']);
	await expect(row.locator('.also')).toHaveText('also der');
	const question = page.locator('[data-row-text="Nei."]');
	await expect(question.locator('.prompt')).toHaveText('Er han ute?');
	await expect(question.locator('.say .gap')).toHaveCount(1);
	await expect(question).not.toContainText('Nei.');
	expect(await pageOverflow(page)).toBeLessThanOrEqual(0);
});
