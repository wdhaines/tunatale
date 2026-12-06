import { readFileSync } from 'node:fs';
import type { Page } from '@playwright/test';
import { test, expect } from './fixtures';

/**
 * S10 of design-xqqz4-switch-rule-2026-12.md (tunatale-xqqz.4): long-pressing a
 * switched Grade button shows its English and grades nothing; a plain tap still
 * grades. A seam: the press is the browser's pointerdown/pointerup/click
 * sequence (test-tiers.md), which jsdom's labelReveal.test.ts only imitates.
 *
 * The e2e backend serves no Cebuano deck, so the catalog is the committed file's
 * texts, the switched set is the four grade keys, and the queue is one card.
 */

const catalog = JSON.parse(
	readFileSync(new URL('../../backend/app/plugins/languages/ceb/data/ui_catalog.json', import.meta.url), 'utf-8'),
) as { locale: string; messages: Record<string, { text: string | Record<string, string> }> };
const texts = Object.fromEntries(Object.entries(catalog.messages).map(([k, e]) => [k, e.text]));
const GRADE_KEYS = ['grade.again', 'grade.hard', 'grade.good', 'grade.easy'];

async function stub(page: Page): Promise<string[]> {
	const graded: string[] = [];
	await page.route('**/api/ui-catalog', (route) =>
		route.fulfill({ json: { locale: catalog.locale, messages: texts } }),
	);
	await page.route('**/api/ui-catalog/switched', (route) =>
		route.fulfill({ json: { keys: ['drillCard.show', ...GRADE_KEYS] } }),
	);
	await page.route('**/api/srs/queue-stats', (route) =>
		route.fulfill({ json: { new: 0, learning: 0, review: 1, daily_new_cap: 20, cap_source: 'test' } }),
	);
	await page.route('**/api/srs/review-queue*', (route) =>
		route.fulfill({
			json: {
				queue: [
					{
						id: 1,
						text: 'balay',
						translation: 'house',
						state: 'review',
						due_at: new Date().toISOString(),
						stability: 5,
						difficulty: 5,
						reps: 3,
						lapses: 0,
						last_review: null,
						language_code: 'ceb',
						card_type: 'vocab',
						direction: 'recognition',
						pending_rating: null,
					},
				],
			},
		}),
	);
	await page.route('**/api/srs/items/1/direction/recognition/feedback', (route) => {
		graded.push(route.request().postDataJSON().rating);
		return route.fulfill({
			json: { new_due_at: new Date(Date.now() + 86400000).toISOString(), new_state: 'review' },
		});
	});
	return graded;
}

test('long-press on a switched Grade button shows its English and grades nothing; a tap grades', async ({
	page,
}) => {
	const graded = await stub(page);
	await page.goto('/review');
	await page.getByRole('button', { name: texts['drillCard.show'] as string, exact: true }).click();

	const good = page.getByRole('button', { name: texts['grade.good'] as string, exact: true });
	await expect(good).toBeVisible();
	const box = (await good.boundingBox())!;
	await page.mouse.move(box.x + box.width / 2, box.y + box.height / 2);
	await page.mouse.down();
	const bubble = page.locator('[data-label-reveal]');
	await expect(bubble).toHaveText('Good');
	await page.mouse.up();
	await expect(bubble).toHaveCount(0);
	// The press ended in a click the reveal swallowed: still on the same card.
	await expect(good).toBeVisible();
	expect(graded).toEqual([]);

	await good.click();
	await expect.poll(() => graded).toEqual(['good']);
});
