import { devices, type APIRequestContext, type Page } from "@playwright/test";
import { test, expect } from "./fixtures";
import { backendAvailable, BACKEND, readDialogue } from "./helpers";

/**
 * bd tunatale-v7c4.3 — adding a word from the reader when the server is slow.
 * Live 2026-12-19 a tapped word showed nothing for 38 s, and a learner who left
 * the lesson and came back meanwhile found it still drawn as not started. Walked
 * in a browser because the claim spans two mounts of the page, the real
 * endpoint and the real re-read.
 */

// Invented: E2E specs share a DB and SRS items are keyed per lemma. Fixed rather
// than random, because the model is asked for it by name and the cassette
// (backend/tests/cassettes/e2e.json) holds the answer, once: one test may add it.
const WORD = "vrelnik";

/** Drop the card an earlier run made, so the word is unknown again. */
async function forget(request: APIRequestContext, word: string) {
	const found = await request.get(`${BACKEND}/api/srs/items?search=${word}`);
	for (const item of (await found.json()).items) {
		await request.delete(`${BACKEND}/api/srs/items/${item.id}`);
	}
}

async function seedLesson(request: APIRequestContext, word: string) {
	await forget(request, word);
	const topic = `reader-add-word-${word}`;
	const curr = await request.post(`${BACKEND}/api/curriculum/import`, {
		data: {
			topic,
			language_code: "sl",
			cefr_level: "A2",
			days: [
				{
					day: 1,
					title: "Day 1",
					focus: topic,
					collocations: [`vidi ${word}`],
					learning_objective: "add a word",
					story_guidance: topic,
				},
			],
		},
	});
	if (!curr.ok()) throw new Error(`curriculum import failed: ${curr.status()} ${await curr.text()}`);
	const id = (await curr.json()).id;
	const imp = await request.post(`${BACKEND}/api/story/import`, {
		data: {
			curriculum_id: id,
			day: 1,
			story: {
				title: "Add a word",
				key_phrases: [],
				scenes: [
					{
						label: "Scene one",
						lines: [
							{
								speaker: "female-1",
								text: `Marta vidi ${word} danes.`,
								translation: "Marta sees a kettle today.",
							},
						],
					},
				],
				dialogue_glosses: [
					{ word: "marta", translation: "Marta" },
					{ word: "vidi", translation: "sees" },
					{ word, translation: "kettle" },
					{ word: "danes", translation: "today" },
				],
				morphology_focus: [],
			},
		},
	});
	if (!imp.ok()) throw new Error(`story import failed: ${imp.status()} ${await imp.text()}`);
	return id as string;
}

async function openLesson(page: Page) {
	await page.getByTestId("day-1").click();
	await expect(page.getByRole("button", { name: "Render Audio" })).toBeVisible({ timeout: 15000 });
	await readDialogue(page);
}

const wrapOf = (page: Page, word: string) =>
	page
		.locator(".dialogue-words .tt-wrap")
		.filter({ has: page.locator(`.word:text-is("${word}")`) });

test.describe("adding a word from the reader", () => {
	const PIXEL = devices["Pixel 7"];
	test.use({
		viewport: PIXEL.viewport,
		userAgent: PIXEL.userAgent,
		deviceScaleFactor: PIXEL.deviceScaleFactor,
		isMobile: PIXEL.isMobile,
		hasTouch: PIXEL.hasTouch,
	});

	test("the word shows it is being added, and a lesson reopened meanwhile ends up showing it learning", async ({
		page,
		request,
	}) => {
		test.skip(!(await backendAvailable(request)), "Backend not available");
		const word = WORD;
		const id = await seedLesson(request, word);

		// The add is held until the test lets it through.
		let letThrough = () => {};
		const held = new Promise<void>((resolve) => (letThrough = resolve));
		await page.route("**/api/srs/items/base", async (route) => {
			await held;
			await route.continue();
		});

		await page.goto(`/c/${id}`);
		await openLesson(page);
		const wrap = wrapOf(page, word);
		const el = wrap.locator(".word");
		await expect(el).toHaveClass(/word-unstarted/);
		await el.tap();
		await wrap.getByRole("button", { name: "Start learning" }).tap();

		await expect(el).toHaveAttribute("aria-busy", "true");
		await expect(wrap.getByRole("status")).toHaveText("Adding…");

		// Leave and come back, in the app: the request is still out.
		await page.locator("a.breadcrumb").tap();
		await openLesson(page);
		await expect(el).toHaveAttribute("aria-busy", "true");

		const added = page.waitForResponse((r) => r.url().endsWith("/api/srs/items/base"));
		letThrough();
		expect((await added).status()).toBe(200);
		await expect(el).not.toHaveAttribute("aria-busy", "true");
		await expect(el).not.toHaveClass(/word-unstarted/);
	});

	test("a word that could not be added says so, and offers the button again", async ({
		page,
		request,
	}) => {
		test.skip(!(await backendAvailable(request)), "Backend not available");
		const word = WORD;
		const id = await seedLesson(request, word);
		await page.route("**/api/srs/items/base", (route) => route.abort());

		await page.goto(`/c/${id}`);
		await openLesson(page);
		const wrap = wrapOf(page, word);
		const el = wrap.locator(".word");
		await el.tap();
		await wrap.getByRole("button", { name: "Start learning" }).tap();
		await expect(wrap.getByRole("status")).toHaveText("Not added. Try again.");
		await expect(el).toHaveClass(/word-add-failed/);
		await expect(wrap.getByRole("button", { name: "Start learning" })).toBeVisible();
	});
});
