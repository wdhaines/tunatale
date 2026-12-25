import type { Locator, Page } from '@playwright/test';
import { test, expect } from './fixtures';

/**
 * What looks like one thing to tap is one thing to tap (tunatale-kmln; the owner
 * tapped "Up next" on Home and nothing happened). Where a tap lands is the
 * browser's hit test, so this is E2E (test-tiers.md).
 */

test.use({ viewport: { width: 412, height: 900 }, hasTouch: true, isMobile: true, serviceWorkers: 'block' });

const LEAD = 'c-lead';
const OTHER = 'c-other';
const day = (n: number) => ({
	day: n, position: n, title: `Lesson ${n}`, focus: '', collocations: [], learning_objective: '',
	story_guidance: '', kind: 'thematic', pattern: '', group: 'l1', group_title: 'Lesson 1',
});
const curriculum = (id: string, topic: string) => ({
	id, topic, language_code: 'sl', cefr_level: 'A2', proposed: null, generation_mode: 'auto',
	days: [day(1), day(2), day(3)],
});
const SESSION = {
	id: 's1', session_date: '2026-12-18', title: 'Rain on the bus', language_code: 'sl',
	review_requested: ['a'], review_used: ['a'],
};

async function answers(page: Page) {
	const answer = async (path: RegExp, json: unknown) =>
		page.route((url) => path.test(url.pathname), (route) => route.fulfill({ json }));
	await answer(/\/api\/curriculum$/, [
		{ id: LEAD, topic: 'Beginning course', created_at: '2026-12-02 00:00:00' },
		{ id: OTHER, topic: 'Market', created_at: '2026-12-01 00:00:00' },
	]);
	for (const [id, topic] of [[LEAD, 'Beginning course'], [OTHER, 'Market']]) {
		await answer(new RegExp(`/api/curriculum/${id}$`), curriculum(id, topic));
		await answer(
			new RegExp(`/api/curriculum/${id}/progress$`),
			[1, 2, 3].map((n) => ({ day: n, position: n, lesson_id: `${id}-${n}` })),
		);
	}
	await answer(/\/api\/srs\/listens$/, {
		lessons: [{ lesson_id: `${LEAD}-1`, listen_count: 1, last_listened_at: '2026-12-02T10:00:00+00:00' }],
	});
	await answer(/\/api\/review-sessions$/, { sessions: [SESSION] });
	// The lesson page these taps open waits for both. Left to the shared backend, one lost
	// answer held the page on Home for the whole 5 s (2026-12-25). Only the address matters here.
	await page.route(/\/api\/(story|audio\/lesson)\//, (route) => route.fulfill({ status: 404, json: { detail: 'none' } }));
}

/** Where *box* is once it is there and still: a list redraws as its answers land. */
async function settled(box: Locator) {
	await box.scrollIntoViewIfNeeded();
	let b = await box.boundingBox();
	await expect
		.poll(async () => {
			const last = JSON.stringify(b);
			b = await box.boundingBox();
			return b !== null && JSON.stringify(b) === last;
		})
		.toBe(true);
	return b!;
}

/** Tap *box* at a place given as a share of its size. */
async function tapAt(page: Page, box: Locator, x: number, y: number) {
	const b = await settled(box);
	await page.touchscreen.tap(b.x + b.width * x, b.y + b.height * y);
}

test.beforeEach(async ({ page }) => {
	await answers(page);
	// Quiet first: the page draws its lists again as the last answers land.
	await page.goto('/', { waitUntil: 'networkidle' });
	// Everything has landed, so no row moves under the tap.
	await expect(page.locator('.pill')).toBeVisible();
	await expect(page.getByTestId('other-curriculum-row')).toContainText('0');
	await expect(page.getByTestId('review-session-row')).toBeVisible();
});

test('the "Up next" pill opens its lesson', async ({ page }) => {
	await tapAt(page, page.locator('.pill'), 0.5, 0.5);
	await expect(page).toHaveURL(new RegExp(`/c/${LEAD}/`));
});

for (const [where, x, y] of [['corner', 0.98, 0.06], ['space beside the note', 0.8, 0.85]] as const) {
	test(`a lesson card opens its lesson from the ${where}`, async ({ page }) => {
		await tapAt(page, page.getByTestId('recent-lesson-row').first(), x, y);
		await expect(page).toHaveURL(new RegExp(`/c/${LEAD}/`));
	});
}

test('a review session card opens its session from its corner', async ({ page }) => {
	await tapAt(page, page.getByTestId('review-session-row').first(), 0.98, 0.94);
	await expect(page).toHaveURL(/\/review-sessions\/s1$/);
});

test('another curriculum opens from its day count, and its row is a thumb high', async ({ page }) => {
	const row = page.getByTestId('other-curriculum-row');
	expect((await settled(row)).height).toBeGreaterThanOrEqual(44);
	await tapAt(page, row, 0.97, 0.5);
	await expect(page).toHaveURL(new RegExp(`/c/${OTHER}$`));
});

// The small controls answer a 44px area around them on a touch screen, painted over what is
// beside them. So: each is big enough, and none reaches over another one.
const SMALL = '.brand, .nav-link, .settings-link, .new-btn, .all-link, .curric-topic, summary';

test('the small controls on Home are a thumb high', async ({ page }) => {
	await settled(page.locator('.all-link').last());
	const heights = await page.locator(SMALL).evaluateAll((els) =>
		els.map((el) => {
			el.scrollIntoView({ block: 'center', behavior: 'instant' });
			const r = el.getBoundingClientRect();
			const x = r.x + r.width / 2;
			const y = r.y + r.height / 2;
			const hit = (dy: number) => {
				const at = document.elementFromPoint(x, y + dy);
				return at !== null && (at === el || el.contains(at));
			};
			let up = 0;
			let down = 0;
			while (up < 60 && hit(-up - 1)) up += 1;
			while (down < 60 && hit(down + 1)) down += 1;
			return [el.className, up + down + 1] as const;
		}),
	);
	expect(heights.length).toBeGreaterThan(8);
	// Not 44: the header's two rows are 8px apart, so their areas meet at about 39.
	expect(heights.filter(([, high]) => high < 36)).toEqual([]);
});

test('no control on Home reaches over another, and the header does not scroll up and down', async ({ page }) => {
	await settled(page.locator('.all-link').last());
	const covered = await page.locator('a[href], button, summary, select').evaluateAll((els) =>
		els.flatMap((el) => {
			// Inside a closed fold: it has a place on paper and is not on the screen.
			if (el.tagName !== 'SUMMARY' && el.closest('details:not([open])')) return [];
			el.scrollIntoView({ block: 'center', behavior: 'instant' });
			const r = el.getBoundingClientRect();
			return [0.1, 0.5, 0.9].flatMap((fx) =>
				[0.15, 0.85].flatMap((fy) => {
					const at = document.elementFromPoint(r.x + r.width * fx, r.y + r.height * fy);
					const other = at?.closest('a[href], button, summary, select');
					return other && other !== el ? [`${el.className} under ${other.className}`] : [];
				}),
			);
		}),
	);
	expect(covered).toEqual([]);
	const nav = await page.locator('.nav-links').evaluate((el) => [el.scrollHeight, el.clientHeight]);
	expect(nav[0]).toBeLessThanOrEqual(nav[1]);
});
