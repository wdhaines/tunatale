/**
 * Long-press the Hands-free chip to choose its passes (tunatale-i3ds), on the
 * real Listen screen: a real press opens the popover, unticking Enunciated makes
 * the run go Natural -> English, and the choice and its dot survive a reload.
 * Seeded like hands-free-handoff.spec.ts.
 */
import type { Page } from "@playwright/test";
import { test, expect } from "./fixtures";
import { backendAvailable, seedWithCannedStory, serveWav } from "./helpers";

test.use({
	viewport: { width: 412, height: 915 },
	serviceWorkers: "block",
	launchOptions: { args: ["--autoplay-policy=no-user-gesture-required", "--mute-audio"] },
});

const SECONDS = 30;
const PASSES = ["key_phrases", "natural_speed", "slow_speed", "translated"];
const ID = "hfp-a";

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

async function stub(page: Page, curriculumId: string, lessonId: string) {
	await page.route(`**/api/story/${ID}`, async (route) => {
		const real = await (await route.fetch({ url: route.request().url().replace(ID, lessonId) })).json();
		await route.fulfill({ json: { ...real, id: ID, title: ID } });
	});
	await page.route(`**/api/audio/lesson/${ID}`, (route) => {
		const sections = PASSES.map((type, i) => ({
			audio_id: `${ID}-${type}`,
			section_index: i,
			section_type: type,
			title: type,
			cues: [cue(i, type)],
		}));
		return route.fulfill({ json: { audio_id: ID, lesson_id: ID, sections, cues: [cue(0, PASSES[0])] } });
	});
	for (const type of PASSES) await serveWav(page, `**/api/audio/${ID}-${type}`, SECONDS);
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
	return `/c/${curriculumId}/l/${ID}`;
}

const player = (page: Page) =>
	page.evaluate((id) => {
		const all = (window as unknown as { made: HTMLAudioElement[] }).made;
		const el = all.filter((a) => a.src.includes(`/api/audio/${id}-`)).at(-1);
		return el ? { src: el.src.split("/").pop(), playing: !el.paused } : null;
	}, ID);
// Chromium stalls short of the end of a routed recording, so the pass is ended
// by its own `ended` event (as in hands-free-handoff.spec.ts).
const end = (page: Page) =>
	page.evaluate((id) => {
		const all = (window as unknown as { made: HTMLAudioElement[] }).made;
		all.filter((a) => a.src.includes(`/api/audio/${id}-`)).at(-1)!.dispatchEvent(new Event("ended"));
	}, ID);

let seeded: { curriculumId: string; lessonId: string } | null = null;
test.beforeEach(async ({ request }) => {
	test.skip(!(await backendAvailable(request)), "Backend not available");
	seeded ??= await seedWithCannedStory(request, "hands-free-passes-e2e");
});

test.afterEach(({ page }) => page.unrouteAll({ behavior: "ignoreErrors" }));

test("long-press, untick Enunciated: Natural hands on to English, and the choice persists", async ({ page }) => {
	const url = await stub(page, seeded!.curriculumId, seeded!.lessonId);
	await page.goto(url);
	await page.getByRole("button", { name: "Listen", exact: true }).click();
	const chip = page.locator(".hands-free-toggle");
	await expect(chip).toHaveAttribute("aria-pressed", "false");
	await expect(chip.locator(".passes-dot")).toHaveCount(0);

	// A real press, held past the 450 ms long-press.
	const box = (await chip.boundingBox())!;
	await page.mouse.move(box.x + box.width / 2, box.y + box.height / 2);
	await page.mouse.down();
	await page.waitForTimeout(700);
	await page.mouse.up();
	const popover = page.getByRole("dialog", { name: "Hands-free plays" });
	await expect(popover).toBeVisible();
	await expect(chip).toHaveAttribute("aria-pressed", "false"); // the press did not cycle the mode

	await popover.getByLabel("Enunciated").uncheck();
	await expect(chip.locator(".passes-dot")).toHaveCount(1);
	await page.keyboard.press("Escape");
	await expect(popover).toBeHidden();

	await chip.click();
	await expect(chip).toHaveAttribute("aria-pressed", "true");
	if (!(await player(page))!.playing) await page.getByRole("button", { name: "Play", exact: true }).click();
	// Listen opens on the dialogue's Natural pass.
	await expect.poll(async () => await player(page)).toMatchObject({ src: `${ID}-natural_speed`, playing: true });
	await end(page);
	await expect.poll(async () => await player(page)).toMatchObject({ src: `${ID}-translated`, playing: true });

	await page.reload();
	await expect(chip.locator(".passes-dot")).toHaveCount(1, { timeout: 15000 });
	await chip.dispatchEvent("contextmenu");
	await expect(popover.getByLabel("Enunciated")).not.toBeChecked();
	await expect(popover.getByLabel("Natural")).toBeChecked();
});
