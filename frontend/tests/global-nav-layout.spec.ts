import { readFileSync } from 'node:fs';
import type { Page } from '@playwright/test';
import { test, expect } from './fixtures';

/**
 * The global nav on a phone (tunatale-f37j): the owner's Android screenshot
 * (2026-12-14, Review page, Cebuano labels, a three-number badge) showed
 * "Reperensiya" on a second row of its own. Layout is a seam (test-tiers.md):
 * which row a link lands on is the engine's answer, not the app's.
 *
 * The e2e backend has no Cebuano, so the labels are the committed catalog's
 * texts shown through `?ui-preview=all`, and the badge and the Reference tab
 * come from stubs. The links must stay on one row and never widen the page,
 * at a 16px root and at Android's larger font settings.
 */

const catalog = JSON.parse(
	readFileSync(new URL('../../backend/app/plugins/languages/ceb/data/ui_catalog.json', import.meta.url), 'utf-8'),
) as { locale: string; messages: Record<string, { text: string | Record<string, string> }> };
const texts = Object.fromEntries(Object.entries(catalog.messages).map(([k, e]) => [k, e.text]));

async function stub(page: Page) {
	// The badge renders only where the Anki plugin is available; the e2e backend may not be.
	await page.route('**/api/languages', async (route) => {
		const resp = await route.fetch();
		route.fulfill({ response: resp, json: { ...(await resp.json()), sync_available: true } });
	});
	await page.route('**/api/ui-catalog', (route) =>
		route.fulfill({ json: { locale: catalog.locale, messages: texts } }),
	);
	await page.route('**/api/ui-catalog/switched', (route) => route.fulfill({ json: { keys: [] } }));
	await page.route('**/api/srs/queue-stats', (route) =>
		route.fulfill({ json: { new: 5, learning: 11, review: 55, daily_new_cap: 20, cap_source: 'test' } }),
	);
	await page.route('**/api/reference', (route) =>
		route.fulfill({ json: { pages: [{ id: 'verb-chart', title: 'The verb chart' }] } }),
	);
}

for (const width of [412, 360]) {
	for (const rootPx of [16, 20]) {
		test(`the nav links share one row at ${width}px, ${rootPx}px root, without widening the page`, async ({
			page,
		}) => {
			await page.setViewportSize({ width, height: 800 });
			await stub(page);
			await page.addInitScript((px) => {
				document.addEventListener('DOMContentLoaded', () => {
					document.documentElement.style.fontSize = `${px}px`;
				});
			}, rootPx);
			await page.goto('/review?ui-preview=all');
			const nav = page.locator('nav.global-nav');
			await expect(nav.getByRole('link', { name: texts['layout.navReference'] as string })).toBeVisible({
				timeout: 15000,
			});
			await expect(nav.locator('.review-badge')).toBeVisible();

			const geo = await nav.evaluate((el) => {
				const links = [...el.querySelectorAll('.nav-links > *')];
				const tops = links.map((l) => Math.round(l.getBoundingClientRect().top));
				const root = document.documentElement;
				const row = el.querySelector('.nav-links')!;
				return {
					tops,
					overflow: root.scrollWidth - root.clientWidth,
					hidden: row.scrollWidth - row.clientWidth,
				};
			});
			expect(geo.tops.length, JSON.stringify(geo)).toBe(4);
			expect(new Set(geo.tops).size, JSON.stringify(geo)).toBe(1);
			expect(geo.overflow, JSON.stringify(geo)).toBe(0);
			// On the owner's 412px phone at the default font every link is in view; a
			// narrower screen or a larger font may scroll the row, never the page.
			if (width === 412 && rootPx === 16) expect(geo.hidden, JSON.stringify(geo)).toBe(0);
		});
	}
}
