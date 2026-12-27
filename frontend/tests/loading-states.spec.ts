import type { Page } from '@playwright/test';
import { test, expect } from './fixtures';
import { expectStill, hold, spots } from './held';

/**
 * Loading states, read at the screen (tunatale-xnv9.12; mockup approved by the
 * owner 2026-12-21). One journey per screen, with every response held back and
 * let go in turn:
 *   (a) nothing already on the page moves when an answer lands,
 *   (b) nothing reads as zero, "none yet" or "not generated" while unknown,
 *   (c) a 503 says so in that spot, and Retry brings the answer.
 * Geometry is the browser's, so this is E2E (test-tiers.md).
 */

test.use({ viewport: { width: 412, height: 900 }, serviceWorkers: 'block' });

const CID = 'c-held';
const LANGUAGES = {
	languages: [
		{ code: 'sl', name: 'Slovene' },
		{ code: 'no', name: 'Norwegian' },
	],
	active: 'sl',
	sync_available: true,
};
const STATS = {
	new: 12, learning: 4, review: 31, daily_new_cap: 20, cap_source: 'cache',
	fsrs_source: 'cache', daily_review_cap: 100, review_cap_source: 'cache',
};
const REFERENCE = { pages: [{ id: 'verb-chart', title: 'The verb chart' }] };

const day = (n: number, title: string) => ({
	day: n, position: n, title, focus: '', collocations: [], learning_objective: '', story_guidance: '',
	kind: 'thematic', pattern: '', group: 'l1', group_title: 'Lesson 1',
});
const CURRICULUM = {
	id: CID, topic: 'Beginning course', language_code: 'sl', cefr_level: 'A2', proposed: null,
	generation_mode: 'auto',
	days: [day(1, 'Visiting'), day(2, 'Here and there'), day(3, 'Asking the way'), day(4, 'At the market')],
};
const PROGRESS = [1, 2, 3, 4].map((n) => ({ day: n, position: n, lesson_id: `les-${n}` }));
const LISTENS = {
	lessons: [1, 2].map((n) => ({
		lesson_id: `les-${n}`, listen_count: 1, last_listened_at: `2026-12-0${n}T10:00:00+00:00`,
	})),
};
const SESSION_ROWS = [
	{ id: 's1', session_date: '2026-12-18', title: 'Rain on the bus', language_code: 'sl', review_requested: ['a'], review_used: ['a'] },
];
const SESSIONS = { sessions: SESSION_ROWS };
const DUE = { counts: { 'les-1': 3 } };
const OUTLINE = [1, 2, 3, 4].map((n) => ({ day: n, parts: ['key_phrases', 'dialogue'], drills: [] }));
const LESSON = {
	id: 'les-2', title: 'Here and there', day: 2, curriculum_id: CID, language_code: 'sl',
	key_phrases: [{ phrase: 'dober dan', translation: 'good day' }],
	sections: [], scenes: [], drill: null, gloss_entry_count: null, review_requested: null, review_used: null,
};

/** What every screen asks for and these journeys do not hold, answered at once. */
async function quiet(page: Page) {
	const answer = async (path: RegExp, json: unknown) =>
		page.route((url) => path.test(url.pathname), (route) => route.fulfill({ json }));
	await answer(/\/api\/languages$/, LANGUAGES);
	await answer(/\/api\/ui-catalog$/, { locale: 'en', messages: {} });
	await answer(/\/api\/ui-catalog\/switched$/, { keys: [] });
	await answer(/\/api\/srs\/queue-stats$/, STATS);
	await answer(/\/api\/reference$/, REFERENCE);
	await answer(/\/api\/srs\/listens$/, LISTENS);
	await answer(new RegExp(`/api/curriculum/${CID}$`), CURRICULUM);
	await answer(new RegExp(`/api/curriculum/${CID}/progress$`), PROGRESS);
	await answer(new RegExp(`/api/curriculum/${CID}/outline$`), OUTLINE);
	await answer(new RegExp(`/api/curriculum/${CID}/dialogues$`), []);
	await answer(/\/api\/srs\/due-counts$/, DUE);
	await answer(/\/api\/curriculum$/, [{ id: CID, topic: CURRICULUM.topic, created_at: '2026-12-01 00:00:00' }]);
	await answer(/\/api\/review-sessions$/, SESSIONS);
}

const body = (page: Page) => page.locator('body').innerText();

// ── Header ──────────────────────────────────────────────────────────────

test('header: the row keeps its places while the counts, languages and Reference tab load', async ({ page }) => {
	await quiet(page);
	// A first visit, so the phone knows this language has a Reference tab.
	await page.goto('/settings');
	await expect(page.locator('.review-badge')).toContainText('31');
	await expect(page.locator('.nav-links a[href="/reference"]')).toBeVisible();

	const languages = await hold(page, /\/api\/languages$/, LANGUAGES);
	const stats = await hold(page, /\/api\/srs\/queue-stats$/, STATS);
	const reference = await hold(page, /\/api\/reference$/, REFERENCE);
	await page.reload();
	const row = {
		Review: '.nav-links a[href="/review"]',
		Lessons: '.nav-links a[href="/"]',
		Cards: '.nav-links a[href="/cards"]',
		Reference: '.nav-links a[href="/reference"]',
		Settings: '.settings-link',
	};
	const before = await spots(page, row);
	expect(await page.locator('.nav-links').innerText()).not.toMatch(/\d/);
	await languages.release();
	await expectStill(page, row, before, 'the languages landed');
	await reference.release();
	await expectStill(page, row, before, 'the reference pages landed');
	await stats.release();
	await expect(page.locator('.review-badge')).toContainText('31');
	await expectStill(page, row, before, 'the review counts landed');
});

test('header: counts that failed read "?", not nothing', async ({ page }) => {
	await quiet(page);
	const stats = await hold(page, /\/api\/srs\/queue-stats$/, STATS);
	await page.goto('/settings');
	await stats.fail();
	await expect(page.locator('.review-badge')).toHaveText('?');
});

test('a tap answers at once: a bar shows while the next page loads', async ({ page }) => {
	await quiet(page);
	await page.goto('/');
	await expect(page.locator('.curric-topic')).toBeVisible();
	const next = await hold(page, new RegExp(`/api/curriculum/${CID}$`), CURRICULUM);
	await page.locator('.curric-topic').click();
	await expect(page.locator('.nav-progress')).toBeVisible();
	await next.release();
	await expect(page).toHaveURL(new RegExp(`/c/${CID}$`));
	await expect(page.locator('.nav-progress')).toHaveCount(0);
});

test('a page opened cold shows a bar before the app has drawn anything', async ({ page }) => {
	await quiet(page);
	const curriculum = await hold(page, new RegExp(`/api/curriculum/${CID}$`), CURRICULUM);
	await page.goto(`/c/${CID}`);
	await expect(page.locator('#boot-bar')).toBeVisible();
	await curriculum.release();
	await expect(page.locator('.curriculum-section')).toBeVisible();
	await expect(page.locator('#boot-bar')).toHaveCount(0);
});

// ── Home ────────────────────────────────────────────────────────────────

const HOME = {
	'the lead curriculum': '[data-testid="lead-curriculum"]',
	'the first lesson row': '[data-testid^="recent-lesson-row"]',
	'the review sessions heading': '.rs-head',
	'the first session row': '[data-testid^="review-session-row"]',
};
const HOME_UNKNOWN = /No review sessions yet|No curricula yet|\b0 of\b/;

test('home: every answer lands in the place held for it', async ({ page }) => {
	await quiet(page);
	const list = await hold(page, /\/api\/curriculum$/, [
		{ id: CID, topic: CURRICULUM.topic, created_at: '2026-12-01 00:00:00' },
	]);
	const sessions = await hold(page, /\/api\/review-sessions$/, SESSIONS);
	const listens = await hold(page, /\/api\/srs\/listens$/, LISTENS);
	const progress = await hold(page, new RegExp(`/api/curriculum/${CID}/progress$`), PROGRESS);
	const titles = await hold(page, new RegExp(`/api/curriculum/${CID}$`), CURRICULUM);
	await page.goto('/');
	const before = await spots(page, HOME);
	expect(await body(page)).not.toMatch(HOME_UNKNOWN);

	for (const [what, held] of [
		['the curricula landed', list],
		['the progress landed', progress],
		['the listens landed', listens],
		['the titles landed', titles],
	] as const) {
		// The independent requests are already out; none waits for another it does not need.
		await expect.poll(held.asked).toBeGreaterThan(0);
		await held.release();
		expect(await body(page), what).not.toMatch(HOME_UNKNOWN);
		await expectStill(page, HOME, before, what);
	}
	await sessions.release();
	await expect(page.getByText('Rain on the bus')).toBeVisible();
	await expectStill(page, HOME, before, 'the sessions landed');
	await expect(page.locator('[data-testid="recent-lesson-row"]').first()).toContainText('Asking the way');
	await expect(page.locator('main .sk')).toHaveCount(0);
});

for (const [what, path, json, message, arrives] of [
	['curricula', /\/api\/curriculum$/, [{ id: CID, topic: 'Beginning course', created_at: 'x' }], "Couldn't load your curricula.", 'Beginning course'],
	['sessions', /\/api\/review-sessions$/, SESSIONS, "Couldn't load your review sessions.", 'Rain on the bus'],
	['progress', new RegExp(`/api/curriculum/${CID}/progress$`), PROGRESS, "Couldn't load your lessons.", 'Asking the way'],
	['titles', new RegExp(`/api/curriculum/${CID}$`), CURRICULUM, "Couldn't load the lesson titles.", 'Asking the way'],
	['listens', /\/api\/srs\/listens$/, LISTENS, "Couldn't load your listening progress.", '2 of 4 days'],
] as const) {
	test(`home: ${what} that failed say so, and Retry brings them`, async ({ page }) => {
		await quiet(page);
		const held = await hold(page, path, json);
		await page.goto('/');
		await held.fail();
		const alert = page.getByRole('alert').filter({ hasText: message });
		await expect(alert).toBeVisible();
		expect(await body(page)).not.toMatch(HOME_UNKNOWN);
		await held.release();
		await alert.getByRole('button', { name: 'Retry' }).click();
		await expect(page.getByText(arrives).first()).toBeVisible();
		await expect(alert).toHaveCount(0);
	});
}

// ── Curriculum ──────────────────────────────────────────────────────────

test('curriculum: rows, dots, counts and Next up land in their places', async ({ page }) => {
	await quiet(page);
	const progress = await hold(page, new RegExp(`/api/curriculum/${CID}/progress$`), PROGRESS);
	const listens = await hold(page, /\/api\/srs\/listens$/, LISTENS);
	const outline = await hold(page, new RegExp(`/api/curriculum/${CID}/outline$`), OUTLINE);
	const due = await hold(page, /\/api\/srs\/due-counts$/, DUE);
	await page.goto(`/c/${CID}`);
	const rows = {
		'the block heading': '.block-head',
		'day 1': '[data-testid="day-1"]',
		'day 2': '[data-testid="day-2"]',
		'day 4': '[data-testid="day-4"]',
		'day 1 title': '[data-testid="day-1"] b',
		'the plan link': '.plan-link',
	};
	const before = await spots(page, rows);
	const unknown = async (when: string) => {
		expect(await page.locator('.block-head').innerText(), when).not.toMatch(/\d of \d/);
		expect(await page.locator('.state-empty').count(), `not-generated dots ${when}`).toBe(0);
	};
	await unknown('at first');
	await progress.release();
	await unknown('with the listens still out');
	await expectStill(page, rows, before, 'the progress landed');
	await listens.release();
	await expect(page.locator('.block-head')).toContainText('2 of 4');
	await expectStill(page, rows, before, 'the listens landed');
	await outline.release();
	await expect(page.getByText('Key phrases, Dialogue').first()).toBeVisible();
	await expectStill(page, rows, before, 'the outlines landed');
	await due.release();
	await expect(page.getByTestId('due-badge')).toHaveText('3');
	await expectStill(page, rows, before, 'the card counts landed');
});

for (const [what, path, json, message] of [
	['progress', new RegExp(`/api/curriculum/${CID}/progress$`), PROGRESS, /Couldn't load your listening progress/],
	['outlines', new RegExp(`/api/curriculum/${CID}/outline$`), OUTLINE, "Couldn't load what each lesson holds."],
	['card counts', /\/api\/srs\/due-counts$/, DUE, "Couldn't load the card counts."],
] as const) {
	test(`curriculum: ${what} that failed say so, and Retry brings them`, async ({ page }) => {
		await quiet(page);
		const held = await hold(page, path, json);
		await page.goto(`/c/${CID}`);
		await held.fail();
		const alert = page.getByRole('alert').filter({ hasText: message });
		await expect(alert).toBeVisible();
		expect(await page.locator('.state-empty').count()).toBe(0);
		// Nothing goes on shimmering beside the message (tunatale-xnv9.13).
		await expect
			.poll(() => page.locator('main .sk').evaluateAll((els) => els.filter((el) => el.getAnimations().length > 0).length))
			.toBe(0);
		await held.release();
		await alert.getByRole('button', { name: 'Retry' }).click();
		await expect(alert).toHaveCount(0);
	});
}

// ── Lesson ──────────────────────────────────────────────────────────────

const TRANSCRIPT = { lesson_id: 'les-2', key_phrases: [], dialogue_lines: [] };

async function openLesson(page: Page) {
	await quiet(page);
	await page.route((u) => /\/api\/story\/les-2$/.test(u.pathname), (r) => r.fulfill({ json: LESSON }));
	await page.route((u) => /\/api\/audio\/lesson\//.test(u.pathname), (r) =>
		r.fulfill({ status: 404, json: { detail: 'none' } }),
	);
}

test('lesson: the pager arrives in its place', async ({ page }) => {
	await openLesson(page);
	const progress = await hold(page, new RegExp(`/api/curriculum/${CID}/progress$`), PROGRESS);
	const transcript = await hold(page, /\/transcript$/, TRANSCRIPT);
	await page.goto(`/c/${CID}/l/les-2`);
	const parts = { 'the title': '.player-title-area h1', 'the action row': '.player-card a[href^="/grade/"]' };
	const before = await spots(page, parts);
	await progress.release();
	await expect(page.locator('.pager-link')).toHaveCount(2);
	await expectStill(page, parts, before, 'the pager landed');
	await transcript.release();
	await expectStill(page, parts, before, 'the transcript landed');
});

test('lesson: a tap opens it though its audio list never answers, and the player comes when it does', async ({ page }) => {
	await openLesson(page);
	const audio = await hold(page, /\/api\/audio\/lesson\/les-2$/, {
		audio_id: 'a1', lesson_id: 'les-2', sections: [],
	});
	await page.route((u) => /\/transcript$/.test(u.pathname), (r) => r.fulfill({ json: TRANSCRIPT }));
	await page.goto('/');
	await page.getByTestId('recent-lesson-row').filter({ hasText: 'Here and there' }).click();
	await expect.poll(() => audio.asked()).toBe(1);
	// Held for the wait (5 s), then the lesson, without a word on whether it has audio.
	await expect(page.locator('.player-title-area h1')).toHaveText('Here and there', { timeout: 12_000 });
	await expect(page.locator('.render-row .sk')).toBeVisible();
	expect(await body(page)).not.toContain('Render Audio');
	await audio.release();
	await expect(page.locator('section.player')).toBeVisible();
	await expect(page.locator('.render-row')).toHaveCount(0);
});

test('lesson: opening it asks for each thing once, and for the tools only when they open', async ({ page }) => {
	await openLesson(page);
	const answer = (path: RegExp, json: unknown) =>
		page.route((u) => path.test(u.pathname), (r) => r.fulfill({ json }));
	await answer(/\/transcript$/, TRANSCRIPT);
	await answer(/\/api\/audio\/lesson\/les-2$/, {
		audio_id: 'a1', lesson_id: 'les-2',
		sections: [{ audio_id: 's1', section_index: 0, section_type: 'key_phrases', title: 'Key Phrases' }],
	});
	await answer(/\/pipeline$/, { active: false, days: [] });
	await answer(/\/render-estimate$/, {
		billable_chars: 10, new_clips: 1, cached_clips: 0, gemini_usd: 0, monthly_allowance: 500000,
	});
	await page.goto('/');
	await expect(page.getByTestId('recent-lesson-row')).toHaveCount(3);
	const asked: string[] = [];
	page.on('request', (r) => {
		const path = new URL(r.url()).pathname;
		if (path.startsWith('/api/')) asked.push(`${r.method()} ${path} ${r.postData() ?? ''}`.trim());
	});
	const of = (part: RegExp) => asked.filter((a) => part.test(a)).length;
	const twice = () => asked.filter((a, i) => asked.indexOf(a) !== i);
	const TOOLS = /render-estimate|\/pipeline|\/llm\//;

	await page.getByTestId('recent-lesson-row').filter({ hasText: 'Here and there' }).click();
	await expect(page.locator('section.player')).toBeVisible();
	await expect(page.locator('.pager-link')).toHaveCount(2);
	await page.waitForLoadState('networkidle');
	expect(of(/\/transcript/), 'the lesson asked for its transcript').toBe(1);
	expect(twice()).toEqual([]);
	expect(of(TOOLS)).toBe(0);

	await page.locator('.tools-card > summary').click();
	await expect(page.locator('.rerender')).toContainText('10');
	await page.waitForLoadState('networkidle');
	expect(of(/render-estimate/)).toBe(1);
	expect(of(/\/pipeline/)).toBe(1);
});

test('lesson: a transcript that failed keeps the text, says so, and Retry brings it', async ({ page }) => {
	await openLesson(page);
	const transcript = await hold(page, /\/transcript$/, TRANSCRIPT);
	await page.goto(`/c/${CID}/l/les-2`);
	await transcript.fail();
	await page.getByRole('tab', { name: /key phrases/i }).click();
	const alert = page.getByRole('alert').filter({ hasText: "Couldn't load the word marks." });
	await expect(alert).toBeVisible();
	await expect(page.locator('.kp-phrase')).toHaveText('dober dan');
	await transcript.release();
	await alert.getByRole('button', { name: 'Retry' }).click();
	await expect(alert).toHaveCount(0);
});

test('lesson: a pager that failed says so', async ({ page }) => {
	await openLesson(page);
	const progress = await hold(page, new RegExp(`/api/curriculum/${CID}/progress$`), PROGRESS);
	await page.route((u) => /\/transcript$/.test(u.pathname), (r) => r.fulfill({ json: TRANSCRIPT }));
	await page.goto(`/c/${CID}/l/les-2`);
	await progress.fail();
	const alert = page.getByRole('alert').filter({ hasText: "Couldn't load the next lesson." });
	await expect(alert).toBeVisible();
	await progress.release();
	await alert.getByRole('button', { name: 'Retry' }).click();
	await expect(page.locator('.pager-link')).toHaveCount(2);
});

// ── Grade, Review, Cards, Reference ─────────────────────────────────────

const PLAN = {
	studied: true, studied_today: false, last_studied_at: '2026-12-04T19:00:00+00:00', listen_count: 2, range_days: 3,
	cards: [1, 2, 3, 4, 5].map((i) => ({
		item_id: i, direction: 'recognition', kind: 'word', text: `beseda${i}`, gloss: 'word',
		due_at: '2026-12-20T04:00:00+00:00', grade_class: 'ahead', line_key: null, blank_start: null, blank_end: null, drill: null,
	})),
	later: { recognition: 0, production: 0 }, waiting_new: 0,
	suggestions: { words: [], contrast: [], drills: [], sentences: [] },
};

// The second font is wider than this machine's own, as CI's and a phone set to
// large text are: there "Understand · …" broke onto two lines and "· 5" did not.
for (const [font, width] of [['the default font', 412], ['Verdana', 412], ['Verdana', 320]] as const)
test(`grade: rows, tab counts and the Save bar wait for the plan in place (${font}, ${width}px)`, async ({ page }) => {
	await page.setViewportSize({ width, height: 900 });
	await quiet(page);
	if (font === 'Verdana') {
		await page.addInitScript(() =>
			document.addEventListener('DOMContentLoaded', () => {
				const style = document.createElement('style');
				style.textContent = '* { font-family: Verdana, "DejaVu Sans" !important; }';
				document.head.append(style);
			}),
		);
	}
	const plan = await hold(page, /\/grade-plan$/, PLAN);
	await page.route((u) => /\/transcript$/.test(u.pathname), (r) => r.fulfill({ json: TRANSCRIPT }));
	await page.goto('/grade/les-2?title=Here');
	const parts = { 'the tabs': '.tabs', 'the first row': '.body .row', 'the save button': '.save' };
	// The header has its own journey; on a device's first visit its pill arrives late.
	await expect(page.locator('.global-nav').getByRole('combobox')).toBeVisible();
	await expect(page.locator('.review-badge.pending')).toHaveCount(0);
	const before = await spots(page, parts);
	expect(await page.locator('.tabs').innerText()).not.toMatch(/0/);
	expect(await page.locator('.save').innerText()).not.toMatch(/0/);
	const tabs = await page.locator('.tabs').evaluate((el) => el.scrollWidth - el.clientWidth);
	expect(tabs, 'the tabs fit the screen').toBeLessThanOrEqual(0);
	await plan.release();
	await expect(page.getByText('beseda1')).toBeVisible();
	await expectStill(page, parts, before, 'the plan landed');
});

test('grade: a plan that failed says so, and Retry brings it', async ({ page }) => {
	await quiet(page);
	const plan = await hold(page, /\/grade-plan$/, PLAN);
	await page.goto('/grade/les-2');
	await plan.fail();
	const alert = page.getByRole('alert').filter({ hasText: "Couldn't load your cards." });
	await expect(alert).toBeVisible();
	expect(await page.locator('.tabs').innerText()).not.toMatch(/0/);
	await plan.release();
	await alert.getByRole('button', { name: 'Retry' }).click();
	await expect(page.getByText('beseda1')).toBeVisible();
});

test('review: the card has its place before it lands, and a failure says so', async ({ page }) => {
	await quiet(page);
	const queue = await hold(page, /\/api\/srs\/review-queue$/, { queue: [] });
	await page.goto('/review');
	const parts = { 'the heading': 'main h1', 'the card': '.card-section' };
	await spots(page, parts);
	expect(await page.locator('main').innerText()).not.toMatch(/Done for today|\d/);
	await queue.fail();
	const alert = page.getByRole('alert').filter({ hasText: "Couldn't load your reviews." });
	await expect(alert).toBeVisible();
	await queue.release();
	await alert.getByRole('button', { name: 'Retry' }).click();
	await expect(page.getByText('Done for today')).toBeVisible();
});

const ITEM = {
	id: 1, text: 'miza', translation: 'table', state: 'review', due_at: '2026-12-22T04:00:00+00:00', due_day_level: false,
	reps: 3, card_type: 'vocab', image_url: null, audio_url: null, audio_redraws: false, lesson_line: false, drill: null,
};

test('cards: the list and its counts wait in place, and a failure says so', async ({ page }) => {
	await quiet(page);
	const items = await hold(page, /\/api\/srs\/items$/, { items: [ITEM], total: 1 });
	await page.goto('/cards');
	const parts = { 'the heading': 'main h1', 'the search box': 'input[type="search"]', 'the first row': '.table-wrap .row:not(.header)' };
	const before = await spots(page, parts);
	expect(await body(page)).not.toMatch(/\b0 total|No items found|1 \/ 1/);
	await items.fail();
	const alert = page.getByRole('alert').filter({ hasText: "Couldn't load your cards." });
	await expect(alert).toBeVisible();
	expect(await body(page)).not.toMatch(/\b0 total|No items found/);
	await items.release();
	await alert.getByRole('button', { name: 'Retry' }).click();
	await expect(page.getByText('miza')).toBeVisible();
	await expectStill(page, parts, before, 'the cards landed');
});

test('reference: pages still loading are not "none", and a failure says so', async ({ page }) => {
	await quiet(page);
	const pages = await hold(page, /\/api\/reference$/, REFERENCE);
	await page.goto('/reference');
	await expect(page.locator('main .sk').first()).toBeVisible();
	expect(await body(page)).not.toMatch(/No reference pages/);
	await pages.fail();
	const alert = page.getByRole('alert').filter({ hasText: "Couldn't load the reference pages." });
	await expect(alert).toBeVisible();
	await pages.release();
	await alert.getByRole('button', { name: 'Retry' }).click();
	await expect(page.locator('main').getByText('The verb chart')).toBeVisible();
});

// On a phone, with the numbers a real deck has (found on the live data, 2026-12-21):
// the Cards heading wraps there, and the Review card sits under two rows.
test.describe('on a phone', () => {
	test.use({ viewport: { width: 412, height: 839 } });

	test('review: the counts, badges and card land in the places held for them', async ({ page }) => {
		await quiet(page);
		const queue = await hold(page, /\/api\/srs\/review-queue$/, {
			queue: [
				{
					id: 1, text: 'knjiga', translation: 'book', state: 'review', due_at: new Date().toISOString(),
					stability: 5, difficulty: 5, reps: 3, lapses: 0, last_review: null, language_code: 'sl',
					card_type: 'vocab', direction: 'recognition',
				},
			],
		});
		await page.goto('/review');
		const parts = { 'the badges': '.card-meta .badge', 'the card': '.card-section' };
		const before = await spots(page, parts);
		await queue.release();
		await expect(page.getByText('knjiga')).toBeVisible();
		await expectStill(page, parts, before, 'the card landed');
	});

	test('cards: the heading wraps the same before and after its numbers', async ({ page }) => {
		await quiet(page);
		const items = await hold(page, /\/api\/srs\/items$/, { items: [ITEM], total: 983 });
		const stats = await hold(page, /\/api\/srs\/queue-stats$/, { ...STATS, new: 7, learning: 0, review: 90 });
		await page.goto('/cards');
		const parts = { 'the search box': 'input[type="search"]' };
		const before = await spots(page, parts);
		expect(await page.locator('main h1').innerText()).not.toMatch(/\d/);
		await stats.release();
		await items.release();
		await expect(page.locator('main h1')).toContainText('983');
		await expectStill(page, parts, before, 'the counts landed');
	});
});
