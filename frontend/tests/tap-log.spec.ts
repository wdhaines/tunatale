/**
 * A slow screen can be timed from the server's log alone (tunatale-xnv9.7): opening a lesson and
 * grading a card each send the wait that followed the tap, and it matches the clock here. The
 * page, its navigation and the backend are real; one answer of each is held back, so the wait is
 * long enough to tell from the machine's own noise.
 */
import type { Page } from '@playwright/test';
import { test, expect } from './fixtures';
import { backendAvailable, resetSRSItems, seedSRSItems, seedWithCannedStory } from './helpers';

test.use({ viewport: { width: 412, height: 915 }, hasTouch: true, isMobile: true, serviceWorkers: 'block' });

const HELD_MS = 800;

/** Every tap the page sends from here on. It sends them when it is put away. */
function sentTaps(page: Page) {
	const taps: { id: string; action: string; screen: string; to: string; ms: number; end: string; freeze: number; coarse: boolean }[] = [];
	const refused: number[] = [];
	page.on('request', (r) => {
		if (r.url().endsWith('/api/tap-log')) taps.push(...r.postDataJSON().taps);
	});
	page.on('response', (r) => {
		if (r.url().endsWith('/api/tap-log') && !r.ok()) refused.push(r.status());
	});
	// Until the server has answered: the send leaves the page before Playwright hears of it.
	const putAway = async () => {
		const answered = page.waitForResponse((r) => r.url().endsWith('/api/tap-log'));
		await page.evaluate(() => window.dispatchEvent(new Event('pagehide')));
		await answered;
	};
	return { taps, refused, putAway };
}

/**
 * A stopwatch in the page: from the finger landing until *button* is drawn. Playwright's own waits
 * look again only every so often, and were up to half a second late (measured 2026-12-24).
 */
function stopwatch(page: Page, button: string) {
	return page.evaluateHandle((name) => {
		const drawn = () => [...document.querySelectorAll('button')].some((b) => b.textContent?.trim() === name);
		const ms = new Promise<number>((done) => {
			document.addEventListener(
				'pointerdown',
				() => {
					const started = performance.now();
					let gone = !drawn();
					const look = () => {
						gone ||= !drawn();
						if (gone && drawn()) done(performance.now() - started);
						else requestAnimationFrame(look);
					};
					look();
				},
				{ capture: true, once: true },
			);
		});
		return { ms };
	}, button);
}

async function holdBack(page: Page, url: RegExp) {
	const ids: (string | undefined)[] = [];
	await page.route(url, async (route) => {
		ids.push(route.request().headers()['x-tt-tap']);
		await new Promise((r) => setTimeout(r, HELD_MS));
		await route.continue();
	});
	return ids;
}

test('opening a lesson and grading a card each log the wait the learner had', async ({ page, request }) => {
	test.skip(!(await backendAvailable(request)), 'Backend not available');
	const { curriculumId, lessonId } = await seedWithCannedStory(request, 'tap-log-e2e');
	await resetSRSItems(request);
	await seedSRSItems(request, [
		{ text: 'zdravo', translation: 'hello' },
		{ text: 'hvala', translation: 'thank you' },
	]);
	const { taps, refused, putAway } = sentTaps(page);

	await page.goto(`/c/${curriculumId}`);
	const story = await holdBack(page, new RegExp(`/api/story/${lessonId}$`));
	const day = page.getByTestId('day-1');
	await expect(day.locator('.dot')).toBeVisible();
	const opening = await stopwatch(page, 'Listen');
	await day.tap();
	const opened = await opening.evaluate((w) => w.ms);
	await page.waitForTimeout(600);
	await putAway();

	expect(taps).toHaveLength(1);
	expect(taps[0]).toMatchObject({
		action: 'open',
		screen: '/c/[curriculumId]',
		to: '/c/[curriculumId]/l/[lessonId]',
		end: 'done',
		coarse: true,
	});
	// A real browser's own count: null would mean it was never asked.
	expect(taps[0].freeze).toBeGreaterThanOrEqual(0);
	expect(taps[0].freeze).toBeLessThan(taps[0].ms);
	expect(story).toContain(taps[0].id);
	expect(taps[0].ms).toBeGreaterThanOrEqual(HELD_MS);
	// The page draws once the lesson is in, then asks for more, so the wait runs a little past it.
	expect(taps[0].ms).toBeGreaterThan(opened - 200);
	expect(taps[0].ms).toBeLessThan(opened + 1000);


	await page.goto('/review');
	await page.getByRole('button', { name: 'Show' }).tap();
	const queue = await holdBack(page, /\/api\/srs\/review-queue/);
	const grading = await stopwatch(page, 'Show');
	await page.getByRole('button', { name: 'Easy' }).tap();
	const graded = await grading.evaluate((w) => w.ms);
	await page.waitForTimeout(400);
	taps.length = 0;
	await putAway();

	expect(taps).toHaveLength(1);
	expect(taps[0]).toMatchObject({ action: 'grade', screen: '/review', to: '', end: 'done' });
	expect(queue).toEqual([taps[0].id]);
	expect(taps[0].ms).toBeGreaterThanOrEqual(HELD_MS);
	expect(Math.abs(taps[0].ms - graded)).toBeLessThan(200);
	expect(refused).toEqual([]);
});
