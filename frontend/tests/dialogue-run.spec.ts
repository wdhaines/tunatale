/**
 * A dialogues-only run, from the course page's card to the next round
 * (tunatale-h0q3.119, .120; screen rows S4-S8 of design-dialogue-runs-2026-12-21.md).
 * A core journey: it needs real navigations in one document, and a real reload.
 */
import type { Page } from "@playwright/test";
import { test, expect } from "./fixtures";
import { backendAvailable, seedWithCannedStory, serveWav } from "./helpers";

test.use({
	viewport: { width: 412, height: 915 },
	// The worker's own fetches bypass page.route.
	serviceWorkers: "block",
	launchOptions: { args: ["--autoplay-policy=no-user-gesture-required", "--mute-audio"] },
});

const SECONDS = 30;
const DIALOGUE = ["key_phrases", "natural_speed", "slow_speed", "translated"];
// Course order: a dialogue, a lesson that is only a drill, a dialogue.
const LESSONS: Record<string, string[]> = {
	"dr-a": DIALOGUE,
	"dr-drill": ["affix_drill"],
	"dr-b": DIALOGUE,
};
const IDS = Object.keys(LESSONS);

const cue = (section: number, type: string) => ({
	index: 0,
	start_ms: 0,
	end_ms: SECONDS * 1000,
	section_index: section,
	section_type: type,
	phrase_index: 0,
	role: "female-1",
	language_code: "sl",
	text: "Dober dan!",
	ref: { kind: "line", target_index: 0 },
});

let seeded: { curriculumId: string; lessonId: string } | null = null;
test.beforeEach(async ({ request }) => {
	test.skip(!(await backendAvailable(request)), "Backend not available");
	seeded ??= await seedWithCannedStory(request, "dialogue-run-e2e");
});
test.afterEach(({ page }) => page.unrouteAll({ behavior: "ignoreErrors" }));

/** The course page with *dialogues* learned; returns the recordings the page asks for, in order. */
async function course(page: Page, dialogues = ["dr-a", "dr-b"]) {
	const { lessonId } = seeded!;
	const last = (url: string) => url.split("?")[0].split("/").pop()!;
	const day = (id: string) => IDS.indexOf(id) + 1;
	await page.route("**/api/curriculum/*/progress", async (route) => {
		const [first] = await (await route.fetch()).json();
		await route.fulfill({
			json: IDS.map((id) => ({ ...first, day: day(id), position: day(id), lesson_id: id })),
		});
	});
	await page.route("**/api/curriculum/*/dialogues", (route) =>
		route.fulfill({
			json: dialogues.map((id) => ({
				day: day(id),
				lesson_id: id,
				title: `Title ${id} (part ${day(id)})`,
				learned: true,
				familiarity: "learning",
				seconds: { natural: SECONDS, enunciated: SECONDS, english: SECONDS },
			})),
		}),
	);
	await page.route("**/api/story/dr-*", async (route) => {
		const id = last(route.request().url());
		const real = await (await route.fetch({ url: route.request().url().replace(id, lessonId) })).json();
		await route.fulfill({ json: { ...real, id, day: day(id), title: id } });
	});
	await page.route("**/api/audio/lesson/dr-*", (route) => {
		const id = last(route.request().url());
		const sections = LESSONS[id].map((type, i) => ({
			audio_id: `${id}-${type}`,
			section_index: i,
			section_type: type,
			title: type,
			cues: [cue(i, type)],
		}));
		return route.fulfill({
			json: { audio_id: id, lesson_id: id, sections, cues: [cue(0, LESSONS[id][0])] },
		});
	});
	for (const id of IDS) for (const type of LESSONS[id]) await serveWav(page, `**/api/audio/${id}-${type}`, SECONDS);
	await page.addInitScript(() => {
		const w = window as unknown as { made: HTMLAudioElement[]; started: string[] };
		w.made = [];
		w.started = [];
		const Real = window.Audio;
		window.Audio = function (src?: string) {
			const el = new Real(src);
			w.made.push(el);
			// The call, not the `playing` event: a pass this test ends at once may never fire it.
			const play = el.play.bind(el);
			el.play = () => {
				const name = el.src.split("/").pop()!;
				if (el.src.includes("/api/audio/dr-") && w.started.at(-1) !== name) w.started.push(name);
				return play();
			};
			return el;
		} as unknown as typeof Audio;
		window.Audio.prototype = Real.prototype;
	});
	await page.goto(`/c/${seeded!.curriculumId}`);
	await expect(page.getByText("Listen to the dialogues")).toBeVisible();
}

const player = (page: Page) =>
	page.evaluate(() => {
		const all = (window as unknown as { made: HTMLAudioElement[] }).made;
		const el = all.filter((a) => a.src.includes("/api/audio/dr-")).at(-1);
		return el ? { src: el.src.split("/").pop(), t: Math.round(el.currentTime), playing: !el.paused } : null;
	});
const playing = (page: Page, src: string) =>
	expect.poll(() => player(page), { timeout: 15000 }).toMatchObject({ src, playing: true });
// A pass is ended by its own `ended` event, as in hands-free-handoff.spec.ts.
const end = (page: Page) =>
	page.evaluate(() => {
		const all = (window as unknown as { made: HTMLAudioElement[] }).made;
		all.filter((a) => a.src.includes("/api/audio/dr-")).at(-1)!.dispatchEvent(new Event("ended"));
	});
const started = (page: Page) => page.evaluate(() => (window as unknown as { started: string[] }).started);
const line = (page: Page) => page.locator(".run b");

/** Play the dialogue passes of *id* to the end. */
async function playOut(page: Page, id: string) {
	for (const type of DIALOGUE.slice(1)) {
		await playing(page, `${id}-${type}`);
		await end(page);
	}
}

test("S4 the card plays the dialogues alone, then starts the next round", async ({ page }) => {
	const pages: string[] = [];
	page.on("framenavigated", (f) => pages.push(f.url().split("/").pop()!));
	await course(page);
	await page.getByRole("button", { name: "Play the dialogues" }).click();
	await playing(page, "dr-a-natural_speed");
	await expect(line(page)).toHaveText("Dialogues · 1 of 2");
	await playOut(page, "dr-a");
	await playing(page, "dr-b-natural_speed");
	await expect(line(page)).toHaveText("Dialogues · 2 of 2");
	await playOut(page, "dr-b");
	await playing(page, "dr-a-natural_speed");
	await expect(line(page)).toHaveText("Dialogues · 1 of 2");

	const passes = (id: string) => DIALOGUE.slice(1).map((type) => `${id}-${type}`);
	expect(await started(page)).toEqual([...passes("dr-a"), ...passes("dr-b"), "dr-a-natural_speed"]);
	expect(pages).not.toContain("dr-drill");
});

test("S5 the only dialogue plays again", async ({ page }) => {
	await course(page, ["dr-a"]);
	await page.getByRole("button", { name: "Play the dialogues" }).click();
	await playOut(page, "dr-a");
	await playing(page, "dr-a-natural_speed");
});

test("S6 a reload stays in the run, at its pass and place", async ({ page }) => {
	await course(page);
	await page.getByRole("button", { name: "Play the dialogues" }).click();
	await playOut(page, "dr-a");
	await playing(page, "dr-b-natural_speed");
	await end(page);
	await playing(page, "dr-b-slow_speed");
	await page.evaluate(() => {
		const all = (window as unknown as { made: HTMLAudioElement[] }).made;
		all.filter((a) => a.src.includes("/api/audio/dr-")).at(-1)!.currentTime = 20;
	});
	await page.waitForTimeout(700); // the place is saved as it plays
	await page.reload();
	await expect(line(page)).toHaveText("Dialogues · 2 of 2");
	await expect.poll(async () => (await player(page))?.src).toBe("dr-b-slow_speed");
	await expect.poll(async () => (await player(page))!.t).toBeGreaterThanOrEqual(19);
});

test("S7 Play everything goes back to the full course", async ({ page }) => {
	await course(page);
	await page.getByRole("button", { name: "Play the dialogues" }).click();
	await playing(page, "dr-a-natural_speed");
	await page.getByRole("button", { name: "Play everything" }).click();
	await expect(line(page)).toHaveCount(0);
	await playing(page, "dr-a-natural_speed");
	await playOut(page, "dr-a");
	await playing(page, "dr-drill-affix_drill");
});

test("S7 a lesson opened by hand from the run plays in full", async ({ page }) => {
	await course(page);
	await page.getByRole("button", { name: "Play the dialogues" }).click();
	await playing(page, "dr-a-natural_speed");
	await page.locator('a[href$="dr-drill"]').first().click();
	await page.waitForURL("**/dr-drill");
	await page.locator('a[href$="dr-a"]').first().click();
	await page.waitForURL("**/dr-a");
	await expect(page.getByRole("button", { name: "Key Phrases" })).toBeVisible();
	await expect(line(page)).toHaveCount(0);
});

test("S8 with natural off, a dialogue starts at enunciated", async ({ page }) => {
	await page.addInitScript(() => localStorage.setItem("handsFreePassesOff", "natural"));
	await course(page);
	await page.getByRole("button", { name: "Play the dialogues" }).click();
	await playing(page, "dr-a-slow_speed");
});

test("the card lands in the place held for it", async ({ page }) => {
	await course(page); // this device now knows the course has dialogues
	let release = () => {};
	const held = new Promise<void>((r) => (release = r));
	await page.route("**/api/curriculum/*/dialogues", async (route) => {
		await held;
		await route.fallback();
	});
	await page.reload();
	const pending = page.getByTestId("dialogues-pending");
	const before = (await pending.boundingBox())!;
	release();
	const card = page.getByRole("region", { name: "Listen to the dialogues" });
	await expect(card).toBeVisible();
	const after = (await card.boundingBox())!;
	expect(Math.abs(after.height - before.height)).toBeLessThanOrEqual(1);
});
