import { execFileSync } from "node:child_process";
import { devices } from "@playwright/test";
import { test, expect } from "./fixtures";
import { backendAvailable, BACKEND, readDialogue } from "./helpers";

/**
 * bd tunatale-dvdm.4 — the reader's "Make a production card", walked with real
 * touch taps (E2E by the core-journey door: the reader popover is a path the
 * learner walks on the phone; the claim is that the tap, the endpoint and the
 * re-read transcript join up).
 *
 * The word needs the shape the live Norwegian deck has 1,386 of (2026-12-14): a
 * recognition card on an Anki note and no production card. No public endpoint
 * makes that shape (an API-created word gets both directions and no note), so the
 * seed reshapes the row in this worker's own throwaway TT database, the same file
 * the worker's backend serves (playwright.config.ts: `tunatale-test-<i>.db` under
 * backend/). It also clears an earlier run's request, so the spec is idempotent.
 */

const TOPIC = "make-production-card-e2e";
const WORD = "vrelik"; // invented: E2E specs share a DB, and SRS items are keyed per lemma
const LINE = "Marta vidi vrelik danes.";

const STORY = {
	title: "Make a production card",
	key_phrases: [],
	scenes: [
		{
			label: "Scene one",
			lines: [{ speaker: "female-1", text: LINE, translation: "Marta sees a kettle today." }],
		},
	],
	dialogue_glosses: [
		{ word: "marta", translation: "Marta" },
		{ word: "vidi", translation: "sees" },
		{ word: WORD, translation: "kettle" },
		{ word: "danes", translation: "today" },
	],
	morphology_focus: [],
};

let curriculumId: string | null = null;

async function seedLesson(request: import("@playwright/test").APIRequestContext) {
	if (curriculumId !== null) return curriculumId;
	const curr = await request.post(`${BACKEND}/api/curriculum/import`, {
		data: {
			topic: TOPIC,
			language_code: "sl",
			cefr_level: "A2",
			days: [
				{
					day: 1,
					title: "Day 1",
					focus: TOPIC,
					collocations: ["vidi vrelik"],
					learning_objective: "ask for a production card",
					story_guidance: `Practice ${TOPIC}`,
				},
			],
		},
	});
	if (!curr.ok()) throw new Error(`curriculum import failed: ${curr.status()} ${await curr.text()}`);
	const id = (await curr.json()).id;
	const imp = await request.post(`${BACKEND}/api/story/import`, {
		data: { curriculum_id: id, day: 1, story: STORY },
	});
	if (!imp.ok()) throw new Error(`story import failed: ${imp.status()} ${await imp.text()}`);
	curriculumId = id;
	return id;
}

/** A recognition-only word on an Anki note, never asked for. */
async function seedRecognitionOnlyWord(request: import("@playwright/test").APIRequestContext) {
	const created = await request.post(`${BACKEND}/api/srs/items`, {
		data: { text: WORD, translation: "kettle", language_code: "sl", word_count: 1 },
	});
	if (!created.ok() && created.status() !== 409)
		throw new Error(`seed item failed: ${created.status()} ${await created.text()}`);
	const db = `tunatale-test-${Number(process.env.TEST_PARALLEL_INDEX ?? 0)}.db`;
	const script = [
		"import sqlite3, sys",
		"conn = sqlite3.connect(sys.argv[1])",
		"(cid,) = conn.execute('SELECT id FROM collocations WHERE lower(text) = ?', (sys.argv[2],)).fetchone()",
		"conn.execute(\"DELETE FROM collocation_directions WHERE collocation_id = ? AND direction = 'production'\", (cid,))",
		"conn.execute('DELETE FROM production_requests WHERE collocation_id = ?', (cid,))",
		"conn.execute('UPDATE collocations SET anki_note_id = ? WHERE id = ?', (1700000000000 + cid, cid))",
		"conn.commit()",
	].join("\n");
	execFileSync("uv", ["run", "python", "-c", script, db, WORD], { cwd: "../backend" });
}

test.describe("make a production card", () => {
	const PIXEL = devices["Pixel 7"];
	test.use({
		viewport: PIXEL.viewport,
		userAgent: PIXEL.userAgent,
		deviceScaleFactor: PIXEL.deviceScaleFactor,
		isMobile: PIXEL.isMobile,
		hasTouch: PIXEL.hasTouch,
	});

	test("a tap on a dashed produce rail asks for the card, and the popover says a sync will add it", async ({
		page,
		request,
	}) => {
		test.skip(!(await backendAvailable(request)), "Backend not available");
		const id = await seedLesson(request);
		await seedRecognitionOnlyWord(request);

		await page.goto(`/c/${id}`);
		expect(
			await page.evaluate(() => matchMedia("(hover: hover)").matches),
			"(hover: hover) — the popover would open on hover and the tap path would go untested",
		).toBe(false);
		await page.getByTestId("day-1").click();
		await expect(page.getByRole("button", { name: "Render Audio" })).toBeVisible({ timeout: 15000 });
		await readDialogue(page);

		const wrap = page
			.locator(".dialogue-words .tt-wrap")
			.filter({ has: page.locator(`.word:text-is("${WORD}")`) });
		await expect(wrap, `no reader word exactly '${WORD}'`).toHaveCount(1);
		const tip = wrap.locator("> .tt");

		await wrap.locator(".word").tap();
		await expect(tip).toBeVisible();
		const make = tip.getByRole("button", { name: "Make a production card" });
		await expect(make).toBeVisible();

		const asked = page.waitForResponse(
			(r) => r.url().endsWith("/request-production") && r.request().method() === "POST",
		);
		await make.tap();
		expect((await asked).status()).toBe(200);

		// The transcript is re-read: the offer is gone and the popover says when.
		await expect(wrap.locator("> .tt")).toBeVisible();
		await expect(tip.locator(".tt-production-asked")).toHaveText(
			"Production card asked for: a sync will add it",
		);
		await expect(tip.getByRole("button", { name: "Make a production card" })).toHaveCount(0);
	});
});
