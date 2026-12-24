/**
 * A call or a navigation prompt while a recording loads (tunatale-h0q3.129). The browser
 * does not know that recording yet and pauses the silent sound ALONE (measured with real
 * audio focus, review of 2026-12-24), so these pause only that one and check that the
 * player holds the recording itself. Seeded like hands-free-passes.spec.ts.
 */
import type { Page, Route } from "@playwright/test";
import { test, expect } from "./fixtures";
import { backendAvailable, seedWithCannedStory, serveWav } from "./helpers";

test.use({
	viewport: { width: 412, height: 915 },
	serviceWorkers: "block",
	launchOptions: { args: ["--autoplay-policy=no-user-gesture-required", "--mute-audio"] },
});

const PASSES = ["natural_speed", "slow_speed", "translated"];
const ID = "hfi-a";
const FIRST = `**/api/audio/${ID}-natural_speed`;
const SECOND = `**/api/audio/${ID}-slow_speed`;

let seeded: { curriculumId: string; lessonId: string } | null = null;
test.beforeEach(async ({ page, request }) => {
	test.skip(!(await backendAvailable(request)), "Backend not available");
	seeded ??= await seedWithCannedStory(request, "hands-free-interrupted-e2e");
	const { lessonId } = seeded;
	const sections = PASSES.map((type, i) => ({
		audio_id: `${ID}-${type}`,
		section_index: i,
		section_type: type,
		title: type,
		cues: [
			{
				index: 0,
				start_ms: 0,
				end_ms: 30000,
				section_index: i,
				section_type: type,
				phrase_index: 0,
				role: "female-1",
				language_code: "sl",
				text: "Dober dan!",
				ref: { kind: "line", target_index: 0 },
			},
		],
	}));
	await page.route(`**/api/audio/lesson/${lessonId}`, (route) =>
		route.fulfill({ json: { audio_id: ID, lesson_id: lessonId, sections, cues: sections[0].cues } }),
	);
	for (const type of PASSES) await serveWav(page, `**/api/audio/${ID}-${type}`, 30);
	await page.addInitScript(() => {
		const made: HTMLAudioElement[] = [];
		(window as unknown as { made: HTMLAudioElement[] }).made = made;
		const Real = window.Audio;
		window.Audio = function (src?: string) {
			const el = new Real(src);
			made.push(el);
			el.addEventListener("play", () => (el.dataset.told = el.src));
			return el;
		} as unknown as typeof Audio;
		window.Audio.prototype = Real.prototype;
	});
});
test.afterEach(({ page }) => page.unrouteAll({ behavior: "ignoreErrors" }));

const open = (page: Page) => page.goto(`/c/${seeded!.curriculumId}/l/${seeded!.lessonId}`);
const recording = (page: Page) =>
	page.evaluate((id) => {
		const all = (window as unknown as { made: HTMLAudioElement[] }).made;
		const el = all.filter((a) => a.src.includes(`/api/audio/${id}-`)).at(-1);
		return el && { src: el.src.split("-").pop(), paused: el.paused, loaded: el.readyState > 0 };
	}, ID);
/** The interruption: the silent sound, and only it, is paused or played again. */
const silentSound = (page: Page, does: "pause" | "play") =>
	page.evaluate(async (what) => {
		const all = (window as unknown as { made: HTMLAudioElement[] }).made;
		await all.filter((a) => a.src.startsWith("blob:")).at(-1)![what]();
	}, does);
const button = (page: Page, name: "Play" | "Pause") =>
	page.getByRole("button", { name, exact: true });
const banner = (page: Page) =>
	page.getByText("Can’t reach TunaTale. Playing goes on by itself when it’s back.");

/** Section forward to a recording whose load gets no answer yet; gives back the answer. */
async function loadingTheNextPass(page: Page) {
	const held: Route[] = [];
	const answer = { with: null as null | ((route: Route) => Promise<void>) };
	await page.route(SECOND, (route) =>
		answer.with ? answer.with(route) : void held.push(route),
	);
	await open(page);
	await page.getByRole("button", { name: "Listen", exact: true }).click();
	await page.locator(".hands-free-toggle").click();
	if ((await recording(page))!.paused) await button(page, "Play").click();
	await expect.poll(() => recording(page)).toEqual({ src: "natural_speed", paused: false, loaded: true });
	await page.getByRole("button", { name: "Next section" }).click();
	await expect.poll(() => recording(page)).toEqual({ src: "slow_speed", paused: false, loaded: false });
	await expect.poll(() => held.length).toBeGreaterThan(0);
	// The player has heard its "play": an interruption in that same millisecond is no case.
	await expect
		.poll(() =>
			page.evaluate(() =>
				(window as unknown as { made: HTMLAudioElement[] }).made.some((a) =>
					a.dataset.told?.endsWith("slow_speed"),
				),
			),
		)
		.toBe(true);
	return async (how: (route: Route) => Promise<void>) => {
		answer.with = how;
		for (const route of held.splice(0)) await how(route);
	};
}

test("a call while a recording loads: it lands silent, and plays when the call ends", async ({ page }) => {
	const answer = await loadingTheNextPass(page);
	await silentSound(page, "pause");
	await expect(button(page, "Play")).toBeVisible();
	await answer((route) => route.fallback());
	await expect.poll(() => recording(page)).toEqual({ src: "slow_speed", paused: true, loaded: true });
	await silentSound(page, "play");
	await expect.poll(() => recording(page)).toEqual({ src: "slow_speed", paused: false, loaded: true });
	await expect(button(page, "Pause")).toBeVisible();
});

test("a prompt while a recording loads, and then the load fails: it is waited for", async ({ page }) => {
	const answer = await loadingTheNextPass(page);
	await silentSound(page, "pause");
	await expect(button(page, "Play")).toBeVisible();
	await silentSound(page, "play");
	await expect(button(page, "Pause")).toBeVisible();
	await answer((route) => route.fulfill({ status: 502 }));
	await expect(banner(page)).toBeVisible();
	await answer((route) => route.fallback());
	await page.evaluate(() => window.dispatchEvent(new Event("online")));
	await expect.poll(() => recording(page)).toEqual({ src: "slow_speed", paused: false, loaded: true });
	await expect(banner(page)).toHaveCount(0);
});

test("a line tapped on Read after its recording failed plays", async ({ page }) => {
	const failing = (route: Route) => route.fulfill({ status: 502 });
	await page.route(FIRST, failing);
	await open(page);
	await page.getByRole("button", { name: "Read", exact: true }).click();
	const failed = () =>
		page.evaluate(
			(id) =>
				(window as unknown as { made: HTMLAudioElement[] }).made.some(
					(a) => a.src.includes(`/api/audio/${id}-`) && a.error !== null,
				),
			ID,
		);
	await expect.poll(failed).toBe(true);
	await page.getByRole("tab", { name: "Dialogue" }).click();
	const line = page.locator(".seek-btn").first();
	await line.click();
	await expect(banner(page)).toBeVisible();
	await page.unroute(FIRST, failing);
	await line.click();
	await expect
		.poll(() => recording(page), { timeout: 15000 })
		.toEqual({ src: "natural_speed", paused: false, loaded: true });
	await expect(banner(page)).toHaveCount(0);
});
