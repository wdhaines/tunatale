/**
 * A hands-free run carries on into the next lesson, on Listen, and survives a
 * restart (tunatale-dstl, two regressions of #456 and one older). A core
 * journey: the owner's drive. Each part needs real navigation in one page's
 * life (the pager keeps LessonReader mounted) or a real reload.
 */
import type { Page } from "@playwright/test";
import { test, expect } from "./fixtures";
import { backendAvailable, seedWithCannedStory, serveWav } from "./helpers";

test.use({
	viewport: { width: 412, height: 915 },
	// The worker's own fetches bypass page.route, so a recording asked for twice would be a 404.
	serviceWorkers: "block",
	launchOptions: { args: ["--autoplay-policy=no-user-gesture-required", "--mute-audio"] },
});

const SECONDS = 30;
const PASSES = ["key_phrases", "natural_speed", "slow_speed", "translated"];
const IDS = ["hf-a", "hf-b", "hf-c"];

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

/** Three lessons of one curriculum, each with four passes; *noAudio* ids have not been rendered. */
async function stub(page: Page, curriculumId: string, lessonId: string, noAudio: string[] = []) {
	const last = (url: string) => url.split("?")[0].split("/").pop()!;
	await page.route("**/api/curriculum/*/progress", async (route) => {
		const [day] = await (await route.fetch()).json();
		await route.fulfill({ json: IDS.map((id, i) => ({ ...day, day: i + 1, position: i + 1, lesson_id: id })) });
	});
	await page.route("**/api/story/hf-*", async (route) => {
		const id = last(route.request().url());
		const real = await (await route.fetch({ url: route.request().url().replace(id, lessonId) })).json();
		await route.fulfill({ json: { ...real, id, day: IDS.indexOf(id) + 1, title: id } });
	});
	await page.route("**/api/audio/lesson/hf-*", (route) => {
		const id = last(route.request().url());
		if (noAudio.includes(id)) return route.fulfill({ status: 404, json: { detail: "none" } });
		const sections = PASSES.map((type, i) => ({
			audio_id: `${id}-${type}`,
			section_index: i,
			section_type: type,
			title: type,
			cues: [cue(i, type)],
		}));
		return route.fulfill({ json: { audio_id: id, lesson_id: id, sections, cues: [cue(0, PASSES[0])] } });
	});
	for (const id of IDS) for (const type of PASSES) await serveWav(page, `**/api/audio/${id}-${type}`, SECONDS);
	await page.addInitScript(() => {
		const made: HTMLAudioElement[] = [];
		(window as unknown as { made: HTMLAudioElement[] }).made = made;
		const Real = window.Audio;
		window.Audio = function (src?: string) {
			const el = new Real(src);
			made.push(el);
			return el;
		} as unknown as typeof Audio;
		window.Audio.prototype = Real.prototype;
	});
	return (id: string) => `/c/${curriculumId}/l/${id}`;
}

/** The lesson's own audio element: what it plays, where, and whether it is playing. */
const player = (page: Page) =>
	page.evaluate(() => {
		const all = (window as unknown as { made: HTMLAudioElement[] }).made;
		const el = all.filter((a) => a.src.includes("/api/audio/hf-")).at(-1);
		return el ? { src: el.src.split("/").pop(), t: Math.round(el.currentTime), playing: !el.paused } : null;
	});
const seek = (page: Page, seconds: number) =>
	page.evaluate((s) => {
		const all = (window as unknown as { made: HTMLAudioElement[] }).made;
		all.filter((a) => a.src.includes("/api/audio/hf-")).at(-1)!.currentTime = s;
	}, seconds);
// A pass is ended by its own `ended` event, the app's only signal for it: Chromium stalls short of
// the end of a recording served by a route, so playing there never gets one.
const end = (page: Page) =>
	page.evaluate(() => {
		const all = (window as unknown as { made: HTMLAudioElement[] }).made;
		all.filter((a) => a.src.includes("/api/audio/hf-")).at(-1)!.dispatchEvent(new Event("ended"));
	});
const ready = (page: Page, id: string) =>
	expect.poll(async () => (await player(page))?.src ?? "", { timeout: 15000 }).toContain(id);
const listen = (page: Page) => page.getByRole("button", { name: "Listen", exact: true });
const read = (page: Page) => page.getByRole("button", { name: "Read", exact: true });

/** Play lesson *id* hands-free from its last pass, so that its end hands off. */
async function runOut(page: Page, id: string) {
	await listen(page).click();
	const hf = page.locator(".hands-free-toggle");
	if ((await hf.getAttribute("aria-pressed")) !== "true") await hf.click();
	if (!(await player(page))!.playing) await page.getByRole("button", { name: "Play", exact: true }).click();
	for (let i = 0; i < PASSES.length + 1 && page.url().endsWith(id); i++) {
		await expect.poll(async () => (await player(page))?.playing).toBe(true);
		const at = (await player(page))!.src;
		await end(page);
		await expect.poll(async () => (await player(page))?.src !== at || !page.url().endsWith(id), { timeout: 8000 }).toBe(true);
	}
}

let seeded: { curriculumId: string; lessonId: string } | null = null;
test.beforeEach(async ({ request }) => {
	test.skip(!(await backendAvailable(request)), "Backend not available");
	seeded ??= await seedWithCannedStory(request, "hands-free-handoff-e2e");
});

test.afterEach(({ page }) => page.unrouteAll({ behavior: "ignoreErrors" }));

async function handOffToB(page: Page, noAudio: string[] = []) {
	const url = await stub(page, seeded!.curriculumId, seeded!.lessonId, noAudio);
	await page.goto(url("hf-a"));
	await ready(page, "hf-a");
	return url;
}

test("a hand-off plays on, on Listen, though the pager already showed that lesson", async ({ page }) => {
	await handOffToB(page);
	await page.locator('a[href$="hf-b"]').first().click();
	await ready(page, "hf-b");
	await expect(read(page)).toHaveClass(/active/); // its first open: the answer #456 kept
	await page.locator('a[href$="hf-a"]').first().click();
	await ready(page, "hf-a");
	await runOut(page, "hf-a");
	await page.waitForURL("**/hf-b");
	await expect(listen(page)).toHaveClass(/active/);
	await expect.poll(() => player(page)).toMatchObject({ src: "hf-b-key_phrases", playing: true });
});

for (const [k, pass] of PASSES.entries()) {
	test(`a reload after a hand-off resumes Listen in the ${pass} pass`, async ({ page }) => {
		await handOffToB(page);
		await runOut(page, "hf-a");
		await page.waitForURL("**/hf-b");
		for (let i = 0; i < k; i++) {
			const at = (await player(page))!.src;
			await end(page);
			await expect.poll(async () => (await player(page))?.src).not.toBe(at);
		}
		const before = (await player(page))!.src;
		await seek(page, 20);
		await page.waitForTimeout(700); // the place is saved as it plays
		await page.reload();
		await expect(listen(page)).toHaveClass(/active/, { timeout: 15000 });
		await expect.poll(async () => (await player(page))?.src).toBe(before);
		await expect.poll(async () => (await player(page))!.t).toBeGreaterThanOrEqual(19);
	});
}

test("a hand-off the learner switches to Read stays on Read after a reload", async ({ page }) => {
	await handOffToB(page);
	await runOut(page, "hf-a");
	await page.waitForURL("**/hf-b");
	await ready(page, "hf-b");
	await read(page).click();
	await page.reload();
	await expect(read(page)).toHaveClass(/active/, { timeout: 15000 });
});

test("a hand-off to a lesson with no audio does not start a later lesson", async ({ page }) => {
	await handOffToB(page, ["hf-b"]);
	await runOut(page, "hf-a");
	await page.waitForURL("**/hf-b");
	await expect(page.getByRole("heading", { name: "hf-b" })).toBeVisible();
	await page.locator('a[href$="hf-c"]').first().click();
	await ready(page, "hf-c");
	await page.waitForTimeout(500);
	expect(await player(page)).toMatchObject({ playing: false });
});
