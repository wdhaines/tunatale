import { readFileSync } from 'node:fs';
import type { Page } from '@playwright/test';
import { test, expect } from './fixtures';

/**
 * S1 of design-xqqz2-ui-catalogs-2026-12.md (tunatale-xqqz.2): the owner's layout
 * preview, as a journey. `?ui-preview=all` puts every label the language's catalog
 * has on the Review card, with a banner naming the preview; without it the card
 * stays English, because nothing is switched until the switch rule exists.
 *
 * It runs once per committed catalog (Cebuano; Norwegian since tunatale-xqqz.6; Slovene since
 * tunatale-xqqz.7). The e2e backend serves none of them, so GET /api/ui-catalog is served the
 * committed catalog's texts, and the queue is one stubbed card in that language. The route itself
 * (texts without citations, {} for a language without a file) is C7 in
 * backend/tests/test_ui_catalog.py. Expected labels are read from the file, so
 * a re-drafted word changes this spec's oracle with it.
 */

type Entry = { text: string | Record<string, string> };
type Catalog = { locale: string; texts: Record<string, Entry['text']> };
const load = (code: string): Catalog => {
	const file = JSON.parse(
		readFileSync(
			new URL(`../../backend/app/plugins/languages/${code}/data/ui_catalog.json`, import.meta.url),
			'utf-8',
		),
	) as { locale: string; messages: Record<string, Entry> };
	return {
		locale: file.locale,
		texts: Object.fromEntries(Object.entries(file.messages).map(([k, e]) => [k, e.text])),
	};
};
const CARDS: Record<string, { text: string; translation: string }> = {
	ceb: { text: 'balay', translation: 'house' },
	no: { text: 'hus', translation: 'house' },
	sl: { text: 'hiša', translation: 'house' },
};

async function stub(page: Page, code: string, catalog: Catalog) {
	await page.route('**/api/ui-catalog', (route) =>
		route.fulfill({ json: { locale: catalog.locale, messages: catalog.texts } }),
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
						...CARDS[code],
						state: 'review',
						due_at: new Date().toISOString(),
						stability: 5,
						difficulty: 5,
						reps: 3,
						lapses: 0,
						last_review: null,
						language_code: code,
						card_type: 'vocab',
						direction: 'recognition',
						pending_rating: null,
					},
				],
			},
		}),
	);
}

const GRADE_KEYS = ['grade.again', 'grade.hard', 'grade.good', 'grade.easy'];

for (const code of Object.keys(CARDS)) {
	const catalog = load(code);
	const label = (key: string) => catalog.texts[key] as string;

	test(`${code}: ?ui-preview=all shows the catalog on the Review card, under a banner`, async ({ page }) => {
		await stub(page, code, catalog);
		await page.goto('/review?ui-preview=all');

		await expect(page.locator('.ui-preview-banner')).toContainText('Preview: every');
		await page.getByRole('button', { name: label('drillCard.show'), exact: true }).click();
		for (const key of GRADE_KEYS) {
			await expect(page.getByRole('button', { name: label(key), exact: true })).toBeVisible();
		}
		// The English label is replaced, not shown beside it.
		await expect(page.getByRole('button', { name: 'Again', exact: true })).toHaveCount(0);
	});
}

test('without the flag the same card is English and carries no banner', async ({ page }) => {
	await stub(page, 'ceb', load('ceb'));
	await page.goto('/review');

	await page.getByRole('button', { name: 'Show', exact: true }).click();
	for (const name of ['Again', 'Hard', 'Good', 'Easy']) {
		await expect(page.getByRole('button', { name, exact: true })).toBeVisible();
	}
	await expect(page.locator('.ui-preview-banner')).toHaveCount(0);
});
