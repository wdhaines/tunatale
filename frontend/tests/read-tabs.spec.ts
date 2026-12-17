/**
 * The lesson's Read side as one tab bar, on a phone (tunatale-cs3p slice 3, the
 * owner's Option A of 2026-11-24). Oracle rows R1, R3 and L3 of
 * .beads-tasks/briefs/design-curriculum-page-2026-11.md, in a real browser with
 * real taps:
 *
 * - R1: a lesson's first open is Read on the Outline tab; a reload keeps the side chosen.
 * - R3: a practice lesson has the switch, an Outline of its drills, and a tab per
 *   drill that jumps the ONE drill recording to that drill's first cue.
 * - L3: the Read/Listen switch toggles, and Listen's position survives a round trip.
 *
 * The lesson is a real seeded one, served as the shape of the live Wolff
 * practice lesson l01p1 (one affix_drill section, its cues as the story-drill
 * builder emits them), and its recording is a silent WAV so seeks are real.
 */
import { test, expect } from "./fixtures";
import { backendAvailable, seedWithCannedStory, serveWav } from "./helpers";

// The service worker caches audio, and its fetches never reach page.route: once
// it controls the page, a stubbed recording comes back 404 from the backend.
test.use({ viewport: { width: 412, height: 915 }, hasTouch: true, isMobile: true, serviceWorkers: "block" });

const SECONDS = 30;

// l01p1's shape: title, then per drill one narrator instruction (its ref is the
// drill's first item), a model, and prompt/answer pairs sharing a ref.
let at = 0;
function cue(role: string, text: string, target: number | null, language_code = "ceb") {
	const i = at++;
	return {
		index: i,
		start_ms: i * 2000,
		end_ms: i * 2000 + 1500,
		section_index: 0,
		section_type: "affix_drill",
		phrase_index: i,
		role,
		language_code,
		text,
		ref: target === null ? { kind: "narration" } : { kind: "drill", target_index: target },
	};
}
const CUES = [
	cue("narrator", "Drill", null, "en"),
	cue("narrator", "Change the sentence.", 0, "en"), // drill 1 opens at 0:02
	cue("model", "Nia siya dinhi.", 0),
	cue("prompt", "si Huwan", 1),
	cue("answer", "Nia si Huwan dinhi.", 1),
	cue("prompt", "sila", 2),
	cue("answer", "Nia sila dinhi.", 2),
	cue("narrator", "Change the sentence.", 3, "en"), // drill 2 opens at 0:14
	cue("model", "Ibilin ko kining akong amigo dinhi.", 3),
	cue("prompt", "kana", 4),
	cue("answer", "Ibilin ko kanang akong amigo dinhi.", 4),
];

// tunatale-h0q3.16: two drills as an opted-in lesson serves them. Drill 1 says
// its Cebuano and then its English, with a hint and a model; drill 2 is past
// that, and its instruction (no model after it) is narration, like the title.
at = 0;
const SWITCHED = [
	cue("narrator", "Drill", null, "en"),
	{ ...cue("narrator", "Gamita ang bag-ong pulong.", 0), english: "Say it with the new word." }, // 0:02
	cue("instruction_english", "Say it with the new word.", 0, "en"),
	cue("instruction_note", "A short word like ko goes right after dili.", 0, "en"),
	cue("model", "Dili ko moadto.", 0),
	cue("prompt", "siya", 1),
	cue("answer", "Dili siya moadto.", 1),
	{ ...cue("narrator", "Tubaga ang pangutana.", null), english: "Answer the question." }, // 0:14
	cue("prompt", "Kinsa ang dinhi?", 2),
	cue("answer", "Si Inting.", 2),
];

async function stubPractice(
	page: import("@playwright/test").Page,
	hold?: Promise<void>,
	CUES_SERVED: typeof CUES = CUES,
) {
	await page.route("**/api/story/*", async (route) => {
		if (route.request().method() !== "GET") return route.continue();
		const real = await (await route.fetch()).json();
		await route.fulfill({
			status: 200,
			contentType: "application/json",
			body: JSON.stringify({
				...real,
				title: "Who Is Here (Wolff 1, practice 1)",
				key_phrases: [],
				sections: [{ type: "affix_drill", phrases: [] }],
				drill: null,
				gloss_entry_count: 0,
			}),
		});
	});
	await page.route("**/api/audio/lesson/*", (route) =>
		route.fulfill({
			status: 200,
			contentType: "application/json",
			body: JSON.stringify({
				audio_id: "stub-audio",
				lesson_id: "any",
				sections: [
					{ audio_id: "stub-drill", section_index: 0, section_type: "affix_drill", title: "Drill", cues: CUES_SERVED },
				],
				cues: CUES_SERVED,
			}),
		}),
	);
	await serveWav(page, "**/api/audio/stub-drill", SECONDS, hold);
}

let seeded: { curriculumId: string; lessonId: string } | null = null;

const overflowX = (page: import("@playwright/test").Page) =>
	page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);

test("a practice lesson on a phone: Outline first, a tab per drill that seeks, and Listen kept across the switch", async ({
	page,
	request,
}) => {
	test.skip(!(await backendAvailable(request)), "Backend not available");
	// Seeded once per worker: a second import of the same topic is refused, and
	// each test's fresh browser context still opens it for the first time (R1).
	seeded ??= await seedWithCannedStory(request, "read-tabs-e2e");
	const { curriculumId, lessonId } = seeded;
	await stubPractice(page);
	await page.goto(`/c/${curriculumId}/l/${lessonId}`);

	// R1: first open, on a phone (where the old default was Listen): Read, Outline.
	const read = page.getByRole("button", { name: "Read", exact: true });
	const listen = page.getByRole("button", { name: "Listen", exact: true });
	await expect(page.getByRole("tab", { name: "Outline" })).toHaveAttribute("aria-selected", "true", {
		timeout: 15000,
	});
	await expect(read).toHaveClass(/active/);

	// R3: the Outline lists each drill: its count, model and instruction.
	const first = page.getByRole("button", { name: /^Drill 1/ });
	await expect(first).toContainText("Drill 1 · 2 steps");
	await expect(first).toContainText("Nia siya dinhi.");
	await expect(page.getByRole("button", { name: /^Drill 2/ })).toContainText("Drill 2 · 1 step");
	expect(await overflowX(page)).toBe(0);

	// A drill tab jumps the one recording to that drill's first cue.
	// Read's player keeps the same clock as Listen's unless it is collapsed.
	const clock = page.locator(".time-labels span").first();
	await expect(page.locator(".time-labels span").nth(1)).toHaveText(`0:${SECONDS}`, { timeout: 15000 });
	await page.getByRole("button", { name: /^Drill 2/ }).tap();
	await expect(page.getByRole("tab", { name: "Drill 2" })).toHaveAttribute("aria-selected", "true");
	await expect(clock).toHaveText("0:14");
	await page.getByRole("tab", { name: "Drill 1" }).tap();
	await expect(clock).toHaveText("0:02");

	// Every step written out, the answer blurred until tapped.
	await expect(page.getByText("si Huwan", { exact: true })).toBeVisible();
	const hidden = page.getByRole("button", { name: "Show the answer" }).first();
	await expect(hidden).toHaveText("Nia si Huwan dinhi.");
	await hidden.tap();
	await expect(page.locator(".steps .answer.ceb").first()).toHaveText("Nia si Huwan dinhi.");
	expect(await overflowX(page)).toBe(0);

	// L3: Listen, move, back to Read and to Listen again: the position holds.
	await listen.tap();
	await expect(page.getByRole("tablist")).toHaveCount(0);
	await expect(clock).toHaveText("0:02");
	await page.getByTitle("Forward 10s").tap();
	await expect(clock).toHaveText("0:12");
	await read.tap();
	await expect(page.getByRole("tablist")).toBeVisible();
	await expect(clock).toHaveText("0:12");
	await listen.tap();
	await expect(clock).toHaveText("0:12");

	// R1: the side chosen is the one the lesson reopens on.
	await page.reload();
	await expect(listen).toHaveClass(/active/, { timeout: 15000 });
	await expect(page.getByRole("tablist")).toHaveCount(0);
});

// tunatale-fyhu, the two items a real media element decides: where ▶ lands
// (the instruction and the model share a ref), and a tab tapped while the
// recording is still loading. Both assert on the player's clock.
test("a drill's Model ▶ plays the model, and a tab tapped before the recording loads keeps its place", async ({
	page,
	request,
}) => {
	test.skip(!(await backendAvailable(request)), "Backend not available");
	seeded ??= await seedWithCannedStory(request, "read-tabs-e2e");
	const { curriculumId, lessonId } = seeded;
	// The recording answers nothing until released.
	let release!: () => void;
	await stubPractice(page, new Promise<void>((resolve) => (release = resolve)));
	await page.goto(`/c/${curriculumId}/l/${lessonId}`);

	const clock = page.locator(".time-labels span").first();
	const total = page.locator(".time-labels span").nth(1);
	// Item 4: Drill 2 tapped while the recording has not loaded.
	await page.getByRole("tab", { name: "Drill 2" }).tap({ timeout: 15000 });
	await expect(total).not.toHaveText(`0:${SECONDS}`);
	release();
	await expect(total).toHaveText(`0:${SECONDS}`, { timeout: 15000 });
	await expect(clock).toHaveText("0:14");

	// Item 1: Drill 1's model is at 0:04; its instruction, sharing the ref, at 0:02.
	await page.getByRole("tab", { name: "Drill 1" }).tap();
	await expect(clock).toHaveText("0:02");
	await page.getByRole("button", { name: "Play the model sentence" }).tap();
	// Within a second: played from the instruction, the clock reaches 0:04 too, two seconds on.
	await expect(clock).toHaveText(/^0:0[45]$/, { timeout: 1000 });
});

test("a drill whose instruction is said in Cebuano: as many tabs, the hint under it, English on a long-press", async ({
	page,
	request,
}) => {
	test.skip(!(await backendAvailable(request)), "Backend not available");
	seeded ??= await seedWithCannedStory(request, "read-tabs-e2e");
	const { curriculumId, lessonId } = seeded;
	await stubPractice(page, undefined, SWITCHED);
	await page.goto(`/c/${curriculumId}/l/${lessonId}`);

	// The Outline: what the narrator says, and the hint in English.
	const second = page.getByRole("button", { name: /^Drill 2/ });
	await expect(second).toContainText("Tubaga ang pangutana.", { timeout: 15000 });
	await expect(page.getByRole("button", { name: /^Drill 1/ })).toContainText("A short word like ko goes right after dili.");
	await expect(page.getByRole("tab", { name: /^Drill/ })).toHaveCount(2);

	// A press held on it shows the English, and opens nothing.
	const bubble = page.locator("[data-label-reveal]");
	const holdOn = async (text: string) => {
		const box = (await page.getByText(text, { exact: true }).boundingBox())!;
		await page.mouse.move(box.x + box.width / 2, box.y + box.height / 2);
		await page.mouse.down();
	};
	await holdOn("Tubaga ang pangutana.");
	await expect(bubble).toHaveText("Answer the question.");
	await page.mouse.up();
	await expect(bubble).toHaveCount(0);
	await expect(page.getByRole("tab", { name: "Outline" })).toHaveAttribute("aria-selected", "true");

	// The drill's own tab, landing on its instruction though that cue is narration.
	const clock = page.locator(".time-labels span").first();
	await expect(page.locator(".time-labels span").nth(1)).toHaveText(`0:${SECONDS}`, { timeout: 15000 });
	await second.tap();
	await expect(clock).toHaveText("0:14");
	await page.getByRole("tab", { name: "Drill 1" }).tap();
	await expect(clock).toHaveText("0:02");
	await expect(page.locator(".hint")).toHaveText("A short word like ko goes right after dili.");
	await holdOn("Gamita ang bag-ong pulong.");
	await expect(bubble).toHaveText("Say it with the new word.");
	await page.mouse.up();

	// Listen: the line under the player names the drill playing.
	await page.getByRole("tab", { name: "Drill 2" }).tap();
	await page.getByRole("button", { name: "Listen", exact: true }).tap();
	await expect(page.locator(".section-line")).toHaveText("Drill 2 of 2 · Tubaga ang pangutana.");
	expect(await overflowX(page)).toBe(0);
});
