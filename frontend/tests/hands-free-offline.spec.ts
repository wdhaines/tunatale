/**
 * A hand-off with no network (tunatale-h0q3.124): a dialogue heard before opens and
 * plays, one never heard waits here for the network. And a network lost mid-lesson
 * (tunatale-h0q3.125): hands-free has downloaded what it will play. And what ends a wait
 * besides the network (tunatale-h0q3.126, .128): a pause, which only a browser sends as
 * the car does. The service worker is
 * on and the network is really off, so what plays comes from the device.
 */
import { execFileSync } from "node:child_process";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import type { Page } from "@playwright/test";
import { test, expect } from "./fixtures";
import { backendAvailable, seedWithCannedStory } from "./helpers";

test.use({
	viewport: { width: 412, height: 915 },
	launchOptions: { args: ["--autoplay-policy=no-user-gesture-required", "--mute-audio"] },
});

const PASSES = ["natural_speed", "slow_speed", "translated"];
const IDS = ["off-a", "off-b"];
// These have real recordings on the backend: the worker fetches past any stub.
const REAL = ["off-c", "off-d"];
const seen = { offline: false };

type Probe = {
	made: HTMLAudioElement[];
	started: string[];
	acts: Record<string, (() => void) | null>;
};

let seeded: { curriculumId: string; lessonId: string } | null = null;
test.beforeEach(async ({ request }) => {
	test.skip(!(await backendAvailable(request)), "Backend not available");
	seeded ??= await seedWithCannedStory(request, "hands-free-offline-e2e");
	seen.offline = false;
});
test.afterEach(({ page }) => page.unrouteAll({ behavior: "ignoreErrors" }));

/** Start the run on two dialogues whose recordings in *heard* are already on the device. */
async function start(page: Page, heard: string[], ids = IDS) {
	const last = (url: string) => url.split("?")[0].split("/").pop()!;
	const day = (id: string) => ids.indexOf(id) + 1;
	const { lessonId, curriculumId } = seeded!;
	// A stub answers even when the browser is offline, so each one asks first.
	const stub = (url: string, json: (id: string) => unknown) =>
		page.route(url, async (route) => {
			if (seen.offline) return route.abort("internetdisconnected");
			await route.fulfill({ json: await json(last(route.request().url())) });
		});
	const story = await (await page.request.get(`/api/story/${lessonId}`)).json();
	await stub("**/api/curriculum/*/progress", () =>
		ids.map((id) => ({ day: day(id), position: day(id), lesson_id: id })),
	);
	await stub("**/api/curriculum/*/dialogues", () =>
		ids.map((id) => ({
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
		const w = window as unknown as Probe;
		w.made = [];
		w.started = [];
		w.acts = {};
		const session = navigator.mediaSession;
		const set = session.setActionHandler.bind(session);
		session.setActionHandler = (name, handler) => {
			w.acts[name] = handler as (() => void) | null;
			set(name, handler);
		};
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

/** Give the REAL lessons a three-second recording for each pass, on the backend. */
function storeRealRecordings() {
	const here = dirname(fileURLToPath(import.meta.url));
	const db = `tunatale-test-${Number(process.env.TEST_PARALLEL_INDEX ?? 0)}.db`;
	const rows = REAL.flatMap((id) => PASSES.map((type, i) => [`${id}-${type}`, id, i, type]));
	execFileSync(
		"uv",
		[
			"run",
			"python",
			"-c",
			`
import json, pathlib, shutil, sqlite3, sys
out = pathlib.Path("output/audio/e2e-ahead.opus").resolve()
out.parent.mkdir(parents=True, exist_ok=True)
shutil.copyfile(sys.argv[1], out)
con = sqlite3.connect(sys.argv[2])
for id, lesson, i, kind in json.loads(sys.argv[3]):
    con.execute("INSERT OR REPLACE INTO audio_files (id, lesson_id, file_path, section_index, section_type)"
                " VALUES (?,?,?,?,?)", (id, lesson, str(out), i, kind))
con.commit()
`,
			resolve(here, "fixtures/silence-3s.opus"),
			db,
			JSON.stringify(rows),
		],
		{ cwd: resolve(here, "../../backend") },
	);
}

// Longer than the app's own retry (RETRY_MS, 15 s): the browser can say it is online before the
// service worker's requests get through, and the one lost then is made up for by that retry.
const SOUNDS_WITHIN = 20000;
const playing = (page: Page, src: string) =>
	expect
		.poll(
			() =>
				page.evaluate(() => {
					const all = (window as unknown as { made: HTMLAudioElement[] }).made;
					const el = all.filter((a) => a.src.includes("/api/audio/off-")).at(-1);
					return el && !el.paused && el.duration > 0 ? el.src.split("/").pop() : null;
				}),
			{ timeout: SOUNDS_WITHIN },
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
	test.setTimeout(45000);
	// Real recordings: a dialogue whose own are missing says "Can’t reach TunaTale" again as it opens.
	storeRealRecordings();
	await page.addInitScript(() => localStorage.setItem("prefetchOnWifi", "false"));
	await start(page, ["off-c"], REAL);
	await playing(page, "off-c-natural_speed");
	seen.offline = true;
	await context.setOffline(true);
	await playOut(page, "off-c");
	await expect(page.getByRole("status").filter({ hasText: "Can’t reach TunaTale" })).toBeVisible();
	expect(page.url()).toContain("/l/off-c");
	seen.offline = false;
	await context.setOffline(false);
	await page.waitForURL("**/l/off-d");
	await playing(page, "off-d-natural_speed");
	await expect(page.getByText("Can’t reach TunaTale")).toHaveCount(0);
});

test("a network lost in the first pass stops neither this lesson nor the next", async ({
	page,
	context,
}) => {
	storeRealRecordings();
	await start(page, [], REAL);
	await playing(page, "off-c-natural_speed");
	const kept = () =>
		page.evaluate(async () => (await (await caches.open("tt-audio-v1")).keys()).length);
	await expect.poll(kept, { timeout: 2500 }).toBe(REAL.length * PASSES.length);
	seen.offline = true;
	await context.setOffline(true);
	// The recordings are three seconds long and play out by themselves.
	await playing(page, "off-d-natural_speed");
	expect(
		await page.evaluate(() => [...new Set((window as unknown as { started: string[] }).started)]),
	).toEqual([...PASSES.map((type) => `off-c-${type}`), "off-d-natural_speed"]);
});

// tunatale-h0q3.126: the learner stopped it, or the car's sound went, and the next lesson
// started out loud when the signal was back.
const banner = (page: Page) =>
	page.getByText("Can’t reach TunaTale. Playing goes on by itself when it’s back.");
/** Play the recording's last moment, so that the browser itself ends it. */
const finish = (page: Page) =>
	page.evaluate(() => {
		const all = (window as unknown as Probe).made;
		const el = all.filter((a) => a.src.includes("/api/audio/off-")).at(-1)!;
		el.currentTime = el.duration - 0.1;
	});
const started = (page: Page) =>
	page.evaluate(() => (window as unknown as Probe).started.length);
const sounding = (page: Page) =>
	page.evaluate(() => (window as unknown as Probe).made.filter((a) => !a.paused).length);

async function goesOffline(page: Page) {
	seen.offline = true;
	await page.context().setOffline(true);
}
async function goesOnline(page: Page) {
	seen.offline = false;
	await page.context().setOffline(false);
}
/** On the last pass of the only dialogue on the device, with no network. */
async function lastPassOffline(page: Page) {
	await start(page, ["off-a"]);
	await playing(page, "off-a-natural_speed");
	await goesOffline(page);
	for (const type of PASSES.slice(0, -1)) {
		await playing(page, `off-a-${type}`);
		await finish(page);
	}
	await playing(page, `off-a-${PASSES.at(-1)}`);
}
async function staysSilent(page: Page) {
	await expect(banner(page)).toHaveCount(0);
	await expect.poll(() => sounding(page)).toBe(0);
	const before = await started(page);
	await goesOnline(page);
	await page.waitForTimeout(1500); // the hand-off opened 0.3 s after the network, measured
	expect(page.url()).toContain("/l/off-a");
	expect(await started(page)).toBe(before);
	expect(await sounding(page)).toBe(0);
}

for (const [name, pause] of [
	["Pause in the car", () => (window as unknown as Probe).acts.pause!()],
	["the car's sound going", () => (window as unknown as Probe).made.forEach((a) => a.pause())],
] as const) {
	test(`${name} calls off the wait for the next dialogue`, async ({ page }) => {
		await lastPassOffline(page);
		await finish(page);
		await expect(banner(page)).toBeVisible();
		await expect.poll(() => sounding(page)).toBe(1); // the silent sound
		await page.evaluate(pause);
		await staysSilent(page);
	});
}

test("Section forward in the middle of the last pass, then Pause: nothing starts later", async ({
	page,
}) => {
	await lastPassOffline(page);
	await page.getByRole("button", { name: "Next section" }).click();
	await expect(banner(page)).toBeVisible();
	await page.getByRole("button", { name: "Pause", exact: true }).click();
	await staysSilent(page);
});

test("a pass that did not load plays when the network is back", async ({ page }) => {
	test.setTimeout(45000);
	storeRealRecordings();
	await page.addInitScript(() => localStorage.setItem("prefetchOnWifi", "false"));
	await start(page, [], REAL);
	await playing(page, "off-c-natural_speed");
	await goesOffline(page);
	await expect(banner(page)).toBeVisible({ timeout: 10000 });
	await expect.poll(() => sounding(page)).toBeGreaterThan(0); // the silent sound
	await goesOnline(page);
	await playing(page, "off-c-slow_speed");
	await expect(banner(page)).toHaveCount(0);
});
