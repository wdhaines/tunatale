import { expect, type Page } from '@playwright/test';

/**
 * Hold an API response back until the test lets it go (tunatale-xnv9.12).
 *
 * A loading state only exists between the request and its answer, and on this
 * machine that is a few milliseconds. So each response is answered by the test:
 * `release()` sends the JSON, `fail()` a 503, and either can be changed later
 * for a retry.
 */
export interface Held {
	release(): Promise<void>;
	fail(): Promise<void>;
	/** How many requests have asked for it so far. */
	asked(): number;
}

export async function hold(page: Page, path: RegExp, json: unknown): Promise<Held> {
	let mode: 'held' | 'ok' | 'fail' = 'held';
	let asked = 0;
	let open!: () => void;
	const opened = new Promise<void>((resolve) => (open = resolve));
	await page.route(
		(url) => path.test(url.pathname),
		async (route) => {
			asked++;
			await opened;
			// A page closed by the end of the test has no route left to answer.
			await (mode === 'fail'
				? route.fulfill({ status: 503, json: { detail: 'held back by the test' } })
				: route.fulfill({ json })
			).catch(() => {});
		},
	);
	const settle = async (next: 'ok' | 'fail') => {
		mode = next;
		open();
		// Two frames: the answer is read, then painted.
		await page.waitForTimeout(60);
	};
	return { release: () => settle('ok'), fail: () => settle('fail'), asked: () => asked };
}

type Spots = Record<string, { top: number; left: number }>;

/** Where each named element is; every one of them must be on the page. */
export async function spots(page: Page, tracked: Record<string, string>): Promise<Spots> {
	const out: Spots = {};
	for (const [name, selector] of Object.entries(tracked)) {
		const el = page.locator(selector).first();
		await expect(el, `${name} has no place on the page yet`).toBeVisible();
		const box = (await el.boundingBox())!;
		out[name] = { top: Math.round(box.y), left: Math.round(box.x) };
	}
	return out;
}

/** The tracked elements are where they were (1px of rounding allowed). */
export async function expectStill(
	page: Page,
	tracked: Record<string, string>,
	before: Spots,
	after: string,
): Promise<void> {
	const now = await spots(page, tracked);
	for (const name of Object.keys(tracked)) {
		expect(Math.abs(now[name].top - before[name].top), `${name} moved down or up when ${after}`).toBeLessThanOrEqual(1);
		expect(Math.abs(now[name].left - before[name].left), `${name} moved sideways when ${after}`).toBeLessThanOrEqual(1);
	}
}
