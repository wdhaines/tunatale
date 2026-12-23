/**
 * A hand-off with no network (tunatale-h0q3.124): a dialogue heard before opens and
 * plays, one never heard waits here for the network. The service worker is on and the
 * network is really off, so what plays comes from the device.
 */
import type { Page } from "@playwright/test";
import { test, expect } from "./fixtures";
import { backendAvailable, seedWithCannedStory } from "./helpers";

test.use({
	viewport: { width: 412, height: 915 },
	launchOptions: { args: ["--autoplay-policy=no-user-gesture-required", "--mute-audio"] },
});

const PASSES = ["natural_speed", "slow_speed", "translated"];
const IDS = ["off-a", "off-b"];
const seen = { offline: false };

let seeded: { curriculumId: string; lessonId: string } | null = null;
test.beforeEach(async ({ request }) => {
	test.skip(!(await backendAvailable(request)), "Backend not available");
	seeded ??= await seedWithCannedStory(request, "hands-free-offline-e2e");
	seen.offline = false;
});
test.afterEach(({ page }) => page.unrouteAll({ behavior: "ignoreErrors" }));

/** Start the run on two dialogues whose recordings in *heard* are already on the device. */
async function start(page: Page, heard: string[]) {
	const last = (url: string) => url.split("?")[0].split("/").pop()!;
	const day = (id: string) => IDS.indexOf(id) + 1;
	const { lessonId, curriculumId } = seeded!;
	// A stub answers even when the browser is offline, so each one asks first.
	const stub = (url: string, json: (id: string) => unknown) =>
		page.route(url, async (route) => {
			if (seen.offline) return route.abort("internetdisconnected");
			await route.fulfill({ json: await json(last(route.request().url())) });
		});
	const story = await (await page.request.get(`/api/story/${lessonId}`)).json();
	await stub("**/api/curriculum/*/progress", () =>
		IDS.map((id) => ({ day: day(id), position: day(id), lesson_id: id })),
	);
	await stub("**/api/curriculum/*/dialogues", () =>
		IDS.map((id) => ({
			day: day(id),
			lesson_id: id,
			title: `Title ${id}`,
			learned: true,
			familiarity: "learning",
			seconds: { natural: 30, enunciated: 30, english: 30 },
		})),
	);
	await stub("**/api/story/off-*", (id) => ({ ...story, id, day: day(id), title: id }));
	const cue = (section: number, type: string) => ({
		index: 0,
		start_ms: 0,
		end_ms: 30000,
		section_index: section,
		section_type: type,
		phrase_index: 0,
		role: "female-1",
		language_code: "sl",
		text: "Dober dan!",
		ref: { kind: "line", target_index: 0 },
	});
	await stub("**/api/audio/lesson/off-*", (id) => ({
		audio_id: id,
		lesson_id: id,
		cues: [cue(0, PASSES[0])],
		sections: PASSES.map((type, i) => ({
			audio_id: `${id}-${type}`,
			section_index: i,
			section_type: type,
			title: type,
			cues: [cue(i, type)],
		})),
	}));
	await page.addInitScript(() => {
		const w = window as unknown as { made: HTMLAudioElement[]; started: string[] };
		w.made = [];
		w.started = [];
		const Real = window.Audio;
		window.Audio = function (src?: string) {
			const el = new Real(src);
			w.made.push(el);
			const play = el.play.bind(el);
			el.play = () => {
				if (el.src.includes("/api/audio/off-")) w.started.push(el.src.split("/").pop()!);
				return play();
			};
			return el;
		} as unknown as typeof Audio;
		window.Audio.prototype = Real.prototype;
	});
	await page.goto(`/c/${curriculumId}`);
	await page.waitForFunction(() => navigator.serviceWorker?.controller, null, { timeout: 15000 });
	await page.evaluate(
		async (paths) => {
			const rate = 8000;
			const n = rate * 30;
			const b = new Uint8Array(44 + n).fill(0x80);
			const v = new DataView(b.buffer);
			const text = (at: number, s: string) => [...s].forEach((c, i) => (b[at + i] = c.charCodeAt(0)));
			text(0, "RIFF");
			v.setUint32(4, 36 + n, true);
			text(8, "WAVEfmt ");
			v.setUint32(16, 16, true);
			v.setUint16(20, 1, true);
			v.setUint16(22, 1, true);
			v.setUint32(24, rate, true);
			v.setUint32(28, rate, true);
			v.setUint16(32, 1, true);
			v.setUint16(34, 8, true);
			text(36, "data");
			v.setUint32(40, n, true);
			const cache = await caches.open("tt-audio-v1");
			for (const p of paths)
				await cache.put(p, new Response(b, { headers: { "Content-Type": "audio/wav" } }));
		},
		heard.flatMap((id) => PASSES.map((type) => `/api/audio/${id}-${type}`)),
	);
	await page.getByRole("button", { name: "Play the dialogues" }).click();
}

const playing = (page: Page, src: string) =>
	expect
		.poll(
			() =>
				page.evaluate(() => {
					const all = (window as unknown as { made: HTMLAudioElement[] }).made;
					const el = all.filter((a) => a.src.includes("/api/audio/off-")).at(-1);
					return el && !el.paused && el.duration > 0 ? el.src.split("/").pop() : null;
				}),
			{ timeout: 15000 },
		)
		.toBe(src);
const end = (page: Page) =>
	page.evaluate(() => {
		const all = (window as unknown as { made: HTMLAudioElement[] }).made;
		all.filter((a) => a.src.includes("/api/audio/off-")).at(-1)!.dispatchEvent(new Event("ended"));
	});
async function playOut(page: Page, id: string) {
	for (const type of PASSES) {
		await playing(page, `${id}-${type}`);
		await end(page);
	}
}

test("the second round plays both dialogues with no network", async ({ page, context }) => {
	await start(page, IDS);
	await playOut(page, "off-a");
	await playing(page, "off-b-natural_speed");
	seen.offline = true;
	await context.setOffline(true);
	await playOut(page, "off-b");
	await playOut(page, "off-a");
	await playing(page, "off-b-natural_speed");
	await expect(page.getByText("not found")).toHaveCount(0);
});

test("a dialogue never heard waits here, then plays when the network is back", async ({
	page,
	context,
}) => {
	await start(page, ["off-a"]);
	await playing(page, "off-a-natural_speed");
	seen.offline = true;
	await context.setOffline(true);
	await playOut(page, "off-a");
	await expect(page.getByRole("status").filter({ hasText: "Can’t reach TunaTale" })).toBeVisible();
	expect(page.url()).toContain("/l/off-a");
	seen.offline = false;
	await context.setOffline(false);
	await page.waitForURL("**/l/off-b");
	await expect
		.poll(() => page.evaluate(() => (window as unknown as { started: string[] }).started.at(-1)))
		.toBe("off-b-natural_speed");
	await expect(page.getByText("Can’t reach TunaTale")).toHaveCount(0);
});
