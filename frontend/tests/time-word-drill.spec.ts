/**
 * A pattern's time-word drill on a phone (tunatale-frl5.3): from the second
 * lesson of a pattern on, Cebuano cues ("gahapon") ask for the verb form. Row C8
 * of .beads-tasks/briefs/design-exercise-library-2026-12-22.md § S3: Read's
 * Drill tab lists the steps and each plays; Listen's caption follows.
 *
 * The cues and the table are the real backend's, for a Cebuano story lesson
 * (fixtures/time-word-drill.json, held fresh by
 * backend/tests/test_time_word_screen_fixture.py): the e2e backend has no
 * Cebuano. The page, its shell and the player are real, over a silent WAV.
 */
import { readFileSync } from "node:fs";
import { test, expect } from "./fixtures";
import { backendAvailable, seedWithCannedStory, serveWav } from "./helpers";

test.use({ viewport: { width: 412, height: 915 }, hasTouch: true, isMobile: true, serviceWorkers: "block" });

/**
 * The two kinds of drill: a verb form asked for by a time word, and an object-focus one (tunatale-frl5.7,
 * row G9), whose cues are also the object with its og or ang.
 */
const DRILLS = [
	{ name: "mo-/mi-", file: "time-word-drill.json", model: "Moanhi ko ugma.", cue: "gahapon", answer: "Mianhi ko gahapon.", note: "The first is for", roots: 4 },
	{ name: "-on/gi-", file: "focus-time-word-drill.json", model: "Imnon ko ang gatas ugma.", cue: "og gatas", answer: "Moinom ko og gatas ugma.", note: "the thing takes ang", roots: 3 },
];
/** The player's clock at a cue: "1:14". */
const clockAt = (cue: { start_ms: number }) => {
	const seconds = Math.floor(cue.start_ms / 1000);
	return `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, "0")}`;
};

for (const { name, file, model, cue, answer, note, roots } of DRILLS) {
test(`the ${name} time-word drill: every step listed and playable on Read, the caption following on Listen`, async ({
	page,
	request,
}) => {
	test.skip(!(await backendAvailable(request)), "Backend not available");
	const { drill, cues } = JSON.parse(readFileSync(new URL(`./fixtures/${file}`, import.meta.url), "utf-8"));
	const { curriculumId, lessonId } = await seedWithCannedStory(request, `time-word-drill-e2e ${name}`);
	await page.route("**/api/story/*", async (route) => {
		if (route.request().method() !== "GET") return route.continue();
		const real = await (await route.fetch()).json();
		await route.fulfill({
			status: 200,
			contentType: "application/json",
			body: JSON.stringify({ ...real, sections: [...real.sections, { type: "affix_drill", phrases: [] }], drill }),
		});
	});
	await page.route("**/api/audio/lesson/*", (route) =>
		route.fulfill({
			status: 200,
			contentType: "application/json",
			body: JSON.stringify({
				audio_id: "stub-audio",
				lesson_id: "any",
				sections: [{ audio_id: "stub-drill", section_index: 0, section_type: "affix_drill", title: "Drill", cues }],
				cues,
			}),
		}),
	);
	await serveWav(page, "**/api/audio/stub-drill", 120);
	await page.goto(`/c/${curriculumId}/l/${lessonId}`);

	// The Outline names it: 16 steps are the learner's, the first two are shown.
	const outline = page.getByRole("button", { name: /^Drill 1/ });
	await expect(outline).toContainText("Drill 1 · 16 steps", { timeout: 15000 });
	await expect(outline).toContainText(model);
	await outline.tap();

	// Read: the instruction, what the forms are for, two examples, then every step.
	const panel = page.getByRole("tabpanel");
	await expect(panel.locator(".instruction")).toHaveText("Say it with the new word.");
	await expect(panel.locator(".hint")).toContainText(note);
	await expect(panel.locator(".steps .example")).toHaveCount(2);
	await expect(panel.locator(".steps .example").first()).toContainText(cue);
	await expect(panel.locator(".steps .example").first()).toContainText(answer);
	await expect(panel.getByRole("button", { name: "Show the answer" })).toHaveCount(16);

	// A step plays from its own cue, not the drill's start.
	const own = cues.filter((c: { role: string }) => c.role === "prompt");
	const last = own[own.length - 1];
	const clock = page.locator(".time-labels span").first();
	await expect(page.locator(".time-labels span").nth(1)).toHaveText("2:00", { timeout: 15000 });
	await panel.locator(".steps li").last().getByRole("button", { name: /play/i }).tap();
	await expect(clock).toHaveText(clockAt(last), { timeout: 1900 });

	// Under the steps: the pattern's forms and how far the learner is with it.
	await expect(panel.getByRole("heading", { name: "In this drill" })).toBeVisible();
	await expect(panel.locator(".drill-roots li")).toHaveCount(roots);
	await expect(panel.locator(".meters")).toContainText("Days you heard the drill");
	expect(await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)).toBe(0);

	await page.screenshot({ path: `test-results/time-word-drill-${roots}-read.png`, fullPage: true });

	// Listen: the same place, the line naming the drill, and the cue as the caption.
	await page.getByRole("button", { name: "Listen", exact: true }).tap();
	await expect(page.locator(".section-line")).toContainText("Drill 1 of 1");
	await expect(page.locator(".current-line")).toHaveText(/\S/);
	const captions = cues.map((c: { text: string }) => c.text);
	expect(captions).toContain((await page.locator(".current-line").textContent())!.trim());
});
}

test("Repeat on a drill's cue goes deeper with each tap: cue, pause, answer, off (tunatale-cggd)", async ({ page, request }) => {
	test.skip(!(await backendAvailable(request)), "Backend not available");
	const { drill, cues } = JSON.parse(readFileSync(new URL("./fixtures/time-word-drill.json", import.meta.url), "utf-8"));
	const { curriculumId, lessonId } = await seedWithCannedStory(request, "time-word-drill-e2e repeat");
	await page.route("**/api/story/*", async (route) => {
		if (route.request().method() !== "GET") return route.continue();
		const real = await (await route.fetch()).json();
		await route.fulfill({ json: { ...real, sections: [...real.sections, { type: "affix_drill", phrases: [] }], drill } });
	});
	await page.route("**/api/audio/lesson/*", (route) =>
		route.fulfill({
			json: {
				audio_id: "stub-audio",
				lesson_id: "any",
				sections: [{ audio_id: "stub-drill", section_index: 0, section_type: "affix_drill", title: "Drill", cues }],
				cues,
			},
		}),
	);
	await serveWav(page, "**/api/audio/stub-drill", 120);
	await page.goto(`/c/${curriculumId}/l/${lessonId}`);
	await page.getByRole("button", { name: /^Drill 1/ }).tap();
	await expect(page.locator(".time-labels span").nth(1)).toHaveText("2:00", { timeout: 15000 });
	await page.getByRole("tabpanel").locator(".steps li:not(.example)").first().getByRole("button", { name: /play/i }).tap();
	await page.getByRole("button", { name: "Listen", exact: true }).tap();

	const [cue, answer] = ["prompt", "answer"].map((role) => cues.find((c: { role: string }) => c.role === role));
	const caption = page.locator(".current-line");
	await expect(caption).toHaveText(cue.text);
	const repeat = page.locator("button[aria-pressed]", { hasText: "Repeat" });
	const fits = () => page.evaluate(() => {
		const row = document.querySelector(".sentence-row")!;
		return row.scrollWidth <= row.clientWidth && document.documentElement.scrollWidth <= innerWidth;
	});
	for (const depth of [1, 2, 3]) {
		await repeat.tap();
		await expect(repeat).toHaveAccessibleName(`Repeat ${depth}`);
		await expect(repeat).toHaveAttribute("aria-pressed", "true");
		expect(await fits()).toBe(true);
	}
	// At the last depth the answer is heard, and then the cue again.
	await expect(caption).toHaveText(answer.text, { timeout: 8000 });
	await expect(caption).toHaveText(cue.text, { timeout: 8000 });
	await repeat.tap();
	await expect(repeat).toHaveAccessibleName("Repeat");
	await expect(repeat).toHaveAttribute("aria-pressed", "false");
});
