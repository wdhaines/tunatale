import { devices } from "@playwright/test";
import { test, expect } from "./fixtures";
import { backendAvailable, BACKEND } from "./helpers";

/**
 * Layout guards for the lesson page's sticky player card, in a REAL browser.
 *
 * Same reason as listen-preview-layout.spec.ts: jsdom performs no layout, so
 * the unit suite reports every element at 0×0 and can assert structure but
 * never geometry. Every invariant here is geometric.
 *
 * 1. The stats line spans the card's full content width. When the card header
 *    became a two-column row (title | Read/Listen toggle) on 2026-07-27, the
 *    stats line inherited the LEFT column's width and wrapped to two lines on a
 *    phone — the toggle is only two lines tall, so there is no reason for the
 *    stats to keep clearing it.
 * 2. "Mark as Listened" stays horizontally centered in the card. Folding the
 *    action block from a centered column into a row left-aligned it.
 * 3. The player's setting chips never move, resize, wrap or cut off a value as
 *    their values change. Content-sized chips reflowed the row on every Speed
 *    tap on a phone (2026-09-11: "Enunciated" pushed Mic onto a second row).
 *    Mic left on 2026-10-07 (bd tunatale-685k) and Hands-free took its place:
 *    the row is Speed, English, Captions, Hands-free, on one line from 360px up.
 */

const PHONE = { width: 390, height: 844 };

const TOPIC = "lesson-header-layout-e2e";

/**
 * Imported, not generated: the shared "ordering coffee" cassette has a fixed
 * number of recorded plays and another consumer would exhaust it. Deliberately
 * wordy — enough distinct lemmas that the stats line has several segments and
 * is long enough for the full-width assertion to bite.
 */
const STORY = {
	title: "Lesson header layout",
	key_phrases: [{ phrase: "dober dan", translation: "good day" }],
	scenes: [
		{
			label: "At the Café",
			lines: [
				{ speaker: "female-1", text: "Dober dan, prosim kavo.", translation: "Good day, a coffee please." },
				{ speaker: "male-1", text: "Enainštirideset evrov, prosim.", translation: "Forty-one euros, please." },
				{ speaker: "female-1", text: "Hvala lepa, nasvidenje.", translation: "Thank you, goodbye." },
			],
		},
	],
	dialogue_glosses: [
		{ word: "kavo", translation: "coffee" },
		{ word: "evrov", translation: "euros" },
		{ word: "hvala", translation: "thanks" },
		{ word: "nasvidenje", translation: "goodbye" },
	],
	morphology_focus: [],
};

let seededCurriculumId: string | null = null;

async function curriculumId(
	request: import("@playwright/test").APIRequestContext,
): Promise<string> {
	if (seededCurriculumId !== null) return seededCurriculumId;

	const currRes = await request.post(`${BACKEND}/api/curriculum/import`, {
		data: {
			topic: TOPIC,
			language_code: "sl",
			cefr_level: "A2",
			days: [
				{
					day: 1,
					title: "Day 1",
					focus: TOPIC,
					collocations: ["dober dan"],
					learning_objective: "greet and order",
					story_guidance: `Practice ${TOPIC}`,
				},
			],
		},
	});
	if (!currRes.ok())
		throw new Error(`curriculum import failed: ${currRes.status()} ${await currRes.text()}`);
	const curriculum = await currRes.json();

	const impRes = await request.post(`${BACKEND}/api/story/import`, {
		data: { curriculum_id: curriculum.id, day: 1, story: STORY },
	});
	if (!impRes.ok()) throw new Error(`story import failed: ${impRes.status()} ${await impRes.text()}`);

	const id: string = curriculum.id;
	seededCurriculumId = id;
	return id;
}

async function openLesson(page: import("@playwright/test").Page, cid: string) {
	await page.goto(`/c/${cid}`);
	await page.getByTestId("day-1").click();
	await expect(page.getByRole("button", { name: "Render Audio" })).toBeVisible({ timeout: 15000 });
	// The card's stats band is Listen's: on Read it moves into the Outline tab
	// (tunatale-cs3p slice 3), and a lesson's first open is Read.
	await page.getByRole("button", { name: "Listen", exact: true }).click();
	const card = page.locator(".player-card");
	await expect(card.locator(".mastery-line")).toBeVisible({ timeout: 10000 });
	return card;
}

test.describe.configure({ mode: "serial" });

test("lesson card: stats span the card's full content width on a phone", async ({
	page,
	request,
}) => {
	test.skip(!(await backendAvailable(request)), "Backend not available");
	await page.setViewportSize(PHONE);
	const card = await openLesson(page, await curriculumId(request));

	const stats = await card.locator(".mastery-line").boundingBox();
	const toggle = await card.locator(".toggle-pill").boundingBox();
	const cardBox = await card.boundingBox();
	expect(stats && toggle && cardBox).toBeTruthy();

	// The right edge clears the toggle column entirely — that's what "full
	// width" means here, and it is exactly what the two-column header denied.
	expect(stats!.x + stats!.width).toBeGreaterThanOrEqual(toggle!.x + toggle!.width - 1);

	// And it reaches the card's content box (padding is the only slack).
	const pad = stats!.x - cardBox!.x;
	expect(stats!.width).toBeGreaterThanOrEqual(cardBox!.width - 2 * pad - 1);

	// One line, not two: the wrap this test exists to prevent doubles the height.
	// Reference is a segment chip inside it — one inline box on one line — since
	// computed line-height here is `normal`, which parses to NaN. (The percentage
	// span used as the reference was removed in tunatale-yh47.7.)
	const oneLine = await card.locator(".mastery-line .mastery-segment").first().boundingBox();
	expect(oneLine).toBeTruthy();
	expect(stats!.height).toBeLessThan(oneLine!.height * 1.5);
});

/**
 * The setting chips (Speed / English / Captions / Hands-free) exist only on a lesson
 * whose audio carries every section with per-section cues, and e2e never renders
 * audio — so the audio response is stubbed with all seven. Without the stub
 * there are no chips and every assertion below would pass on an empty row.
 */
const SECTION_TYPES = [
	"key_phrases",
	"natural_speed",
	"slow_speed",
	"translated",
	"slow_translated",
	"en_translated",
	"slow_en_translated",
];

async function stubFullAudio(page: import("@playwright/test").Page) {
	await page.route("**/api/audio/lesson/*", async (route) => {
		const sections = SECTION_TYPES.map((section_type, section_index) => {
			const cue = {
				index: 0,
				start_ms: 0,
				end_ms: 900,
				section_index,
				section_type,
				phrase_index: 0,
				role: "female-1",
				language_code: "sl",
				text: "Dober dan, prosim kavo.",
				ref:
					section_type === "key_phrases"
						? { kind: "key_phrase", target_index: 0 }
						: { kind: "line", target_index: 0 },
			};
			return { audio_id: `stub-${section_type}`, section_index, section_type, title: section_type, cues: [cue] };
		});
		await route.fulfill({
			status: 200,
			contentType: "application/json",
			body: JSON.stringify({
				audio_id: "stub-audio",
				lesson_id: "any",
				sections,
				cues: sections.flatMap((s) => s.cues),
			}),
		});
	});
}

type ChipBox = {
	value: string;
	x: number;
	y: number;
	w: number;
	h: number;
	/** Top of the value text, relative to the row. */
	valueY: number;
	wrapped: boolean;
	clipped: boolean;
	labelClipped: boolean;
};

/** Each chip's box RELATIVE to the row, plus whether its value wrapped or its value or label was cut off. */
async function chipBoxes(row: import("@playwright/test").Locator): Promise<ChipBox[]> {
	return row.evaluate((el) => {
		const origin = el.getBoundingClientRect();
		return [...el.children].map((c) => {
			const r = c.getBoundingClientRect();
			const v = c.querySelector(".chip-value") as HTMLElement;
			const l = c.querySelector(".chip-label") as HTMLElement;
			const lineHeight = parseFloat(getComputedStyle(v).lineHeight);
			return {
				value: (v.textContent ?? "").trim(),
				x: Math.round(r.x - origin.x),
				y: Math.round(r.y - origin.y),
				w: Math.round(r.width),
				h: Math.round(r.height),
				valueY: Math.round(v.getBoundingClientRect().y - origin.y),
				wrapped: v.getBoundingClientRect().height > lineHeight * 1.5,
				clipped: v.scrollWidth > v.clientWidth,
				labelClipped: l.scrollWidth > l.clientWidth,
			};
		});
	});
}

// 375 is the common iPhone width, where the reported wrap happened: "Enunciated"
// widened the Speed chip and pushed the fourth chip onto the second row. 320 is
// the floor — the chips may stack there, but they must still never reflow or
// cut a value. The fourth chip is Hands-free, whose label takes two lines in a
// quarter of a phone's width: the four VALUES must still share one line.
for (const { width, fourAcross } of [
	{ width: 375, fourAcross: true },
	{ width: 320, fourAcross: false },
]) {
	test(`player: setting chips hold their places through every value at ${width}px`, async ({
		page,
		request,
	}) => {
		test.skip(!(await backendAvailable(request)), "Backend not available");
		await page.setViewportSize({ width, height: 844 });
		const cid = await curriculumId(request);
		await stubFullAudio(page);
		await page.goto(`/c/${cid}`);
		await page.getByTestId("day-1").click();
		// The setting chips are Listen's; a lesson's first open is Read (tunatale-cs3p slice 3).
		await page.getByRole("button", { name: "Listen", exact: true }).click();

		const row = page.locator(".player-card .controls-row");
		const speed = row.locator(".enunciation-btn");
		// If this times out the stub stopped working — do NOT relax it, or every
		// check below measures a row with no chips in it and passes.
		await expect(speed).toBeVisible({ timeout: 15000 });

		const baseline = await chipBoxes(row);
		const rowHeight = (await row.boundingBox())!.height;
		const seen: string[] = [];

		async function checkState() {
			const boxes = await chipBoxes(row);
			seen.push(boxes.map((b) => b.value).join("|"));
			for (const [i, b] of boxes.entries()) {
				expect(b.wrapped, `"${b.value}" wraps inside its chip`).toBe(false);
				expect(b.clipped, `"${b.value}" is cut off`).toBe(false);
				expect(b.labelClipped, `the label over "${b.value}" is cut off`).toBe(false);
				const { value: _v, wrapped: _w, clipped: _c, labelClipped: _lc, ...box } = b;
				const { value: _bv, wrapped: _bw, clipped: _bc, labelClipped: _blc, ...base } = baseline[i];
				expect(box, `"${b.value}" moved or resized a chip`).toEqual(base);
			}
			expect((await row.boundingBox())!.height).toBeCloseTo(rowHeight, 0);
		}

		await checkState();
		// Every value each chip can show, one axis at a time, back to the start.
		for (const [chip, clicks] of [
			[speed, 4],
			[row.locator(".english-btn"), 3],
			[row.locator(".caption-blur-btn"), 2],
			[row.locator(".hands-free-toggle"), 3],
		] as const) {
			for (let i = 0; i < clicks; i++) {
				await chip.click();
				await checkState();
			}
		}
		// Guard against a vacuous pass: the loop really did cycle the labels.
		expect(new Set(seen).size).toBeGreaterThanOrEqual(9);
		expect(baseline, "Speed, English, Captions, Hands-free").toHaveLength(4);

		if (fourAcross) {
			const tops = new Set(baseline.map((b) => b.y));
			expect(tops.size, "the four setting chips share one row").toBe(1);
			const valueTops = new Set(baseline.map((b) => b.valueY));
			expect(valueTops.size, "the four values share one line").toBe(1);
		}
	});
}

// tunatale-i3ds: a pass turned off puts a dot on the Hands-free chip. A dot,
// not text, because "Repeat · 2/3" truncated to "Repe…" at 360 px: the chip row
// must stay one line in every mode, and the long-press popover must open inside
// the glass.
test("player: the passes dot keeps the chip row on one line at 360px, and the popover fits", async ({
	page,
	request,
}) => {
	test.skip(!(await backendAvailable(request)), "Backend not available");
	await page.setViewportSize({ width: 360, height: 800 });
	await page.addInitScript(() => localStorage.setItem("handsFreePassesOff", "enunciated"));
	const cid = await curriculumId(request);
	await stubFullAudio(page);
	await page.goto(`/c/${cid}`);
	await page.getByTestId("day-1").click();
	await page.getByRole("button", { name: "Listen", exact: true }).click();

	const row = page.locator(".player-card .controls-row");
	const chip = row.locator(".hands-free-toggle");
	await expect(row.locator(".enunciation-btn")).toBeVisible({ timeout: 15000 });
	await expect(chip.locator(".passes-dot")).toHaveCount(1);

	const sideways = () => page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
	for (let mode = 0; mode < 3; mode++) {
		const boxes = await chipBoxes(row);
		expect(boxes, "Speed, English, Captions, Hands-free").toHaveLength(4);
		expect(new Set(boxes.map((b) => b.y)).size, "the chip row is one line").toBe(1);
		// No clipping assertion here: on CI's Linux fonts the Speed chip's
		// "Natural" was cut off at exactly 360px (PR #507's first CI run; the
		// 2x2 media query starts at 359px). The dot is absolutely positioned and
		// takes no width, so that is the Speed chip's own, recorded on
		// tunatale-i3ds; this test is about the dot and the popover.
		expect(await sideways(), "the document scrolls sideways").toBeLessThanOrEqual(0);
		await chip.click();
	}

	await chip.dispatchEvent("contextmenu");
	const popover = page.getByRole("dialog", { name: "Hands-free plays" });
	await expect(popover).toBeVisible();
	const pb = (await popover.boundingBox())!;
	expect(pb.x, "the popover's left edge").toBeGreaterThanOrEqual(0);
	expect(pb.x + pb.width, "the popover's right edge").toBeLessThanOrEqual(360);
	expect(await sideways(), "the open popover scrolls the document sideways").toBeLessThanOrEqual(0);
});

// The sentence row gained a fifth button, Section ▶ (tunatale-0w2w), in a row
// that is `flex-wrap: nowrap` on a phone. So the failure is not a wrap, it is an
// OVERFLOW: the row runs past the card and the last button is cut off or
// scrolls away. 412 and 360 are common Android widths (the user tests on
// Android); 320 is the floor.
for (const width of [412, 360, 320]) {
	test(`player: the five sentence-row buttons fit one line at ${width}px`, async ({ page, request }) => {
		test.skip(!(await backendAvailable(request)), "Backend not available");
		await page.setViewportSize({ width, height: 844 });
		const cid = await curriculumId(request);
		await stubFullAudio(page);
		await page.goto(`/c/${cid}`);
		await page.getByTestId("day-1").click();

		const row = page.locator(".player-card .sentence-row");
		// If this times out the stub stopped working — do NOT relax it, or the
		// checks below measure an absent row and pass.
		await expect(row).toBeVisible({ timeout: 15000 });
		const m = await row.evaluate((el) => {
			const buttons = [...el.querySelectorAll("button")];
			const card = el.closest(".player-card")!.getBoundingClientRect();
			return {
				count: buttons.length,
				overflow: el.scrollWidth - el.clientWidth,
				tops: [...new Set(buttons.map((b) => Math.round(b.getBoundingClientRect().top)))],
				clipped: buttons.filter((b) => b.scrollWidth > b.clientWidth).map((b) => b.textContent?.trim()),
				outside: buttons
					.filter((b) => {
						const r = b.getBoundingClientRect();
						return r.left < card.left - 0.5 || r.right > card.right + 0.5;
					})
					.map((b) => b.textContent?.trim()),
				pageOverflow: document.documentElement.scrollWidth - document.documentElement.clientWidth,
			};
		});
		expect(m.count, "the row should hold five buttons").toBe(5);
		expect(m.overflow, "the row overflows its own box").toBeLessThanOrEqual(0);
		expect(m.tops.length, "the buttons share one line").toBe(1);
		expect(m.clipped, "a button's label is cut off").toEqual([]);
		expect(m.outside, "a button sits outside the card").toEqual([]);
		expect(m.pageOverflow, "the page scrolls horizontally").toBeLessThanOrEqual(0);
	});
}

for (const viewport of [PHONE, { width: 320, height: 700 }]) {
test(`lesson card @ ${viewport.width}px: Mark as Listened and Grade share one centered line`, async ({ page, request }) => {
	test.skip(!(await backendAvailable(request)), "Backend not available");
	await page.setViewportSize(viewport);
	const card = await openLesson(page, await curriculumId(request));

	const cardBox = await card.boundingBox();
	expect(cardBox).toBeTruthy();

	// This lesson has never been listened to, so the row holds the button and
	// the Grade link beside it (tunatale-5i1p.3), on one line, and the pair lands
	// dead centre.
	const row = await card.locator(".listen-actions").evaluate((el) => {
		const boxes = [...el.children].map((c) => c.getBoundingClientRect());
		return {
			items: [...el.children].map((c) => c.textContent?.trim()),
			// Slack left in the row's own box: how much wider fonts (CI's Linux
			// ones run wider than macOS's) can grow before Grade wraps.
			slack: Math.round(el.getBoundingClientRect().width - boxes.reduce((n, b) => n + b.width, 0)),
			left: Math.min(...boxes.map((b) => b.left)),
			right: Math.max(...boxes.map((b) => b.right)),
			lines: new Set(boxes.map((b) => Math.round(b.top))).size,
			heights: boxes.map((b) => Math.round(b.height)),
		};
	});
	expect(row.items).toEqual(["Mark as Listened", "Grade"]);
	expect(row.lines, `the button and Grade share one line: ${JSON.stringify(row)}`).toBe(1);
	expect(new Set(row.heights).size, `the two pills differ in height: ${row.heights}`).toBe(1);
	const rowCenter = (row.left + row.right) / 2;
	const cardCenter = cardBox!.x + cardBox!.width / 2;
	expect(Math.abs(rowCenter - cardCenter)).toBeLessThanOrEqual(1);

	// Pinned as a rule too, because the geometry above only covers the
	// unlistened state: once a listen adds a confirmation / check-work link
	// beside it, the ROW stays centered and the pair reads as one unit.
	const justify = await card
		.locator(".listen-actions")
		.evaluate((el) => getComputedStyle(el).justifyContent);
	expect(justify).toBe("center");
});
}


/**
 * tunatale-b2mn. On Android a tap leaves `:hover` stuck on the button, and
 * `.ctrl-btn:hover` painted exactly what `.active` paints. So turning Repeat OFF
 * left it looking ON; the user tapped again to turn it off, and that tap
 * ENGAGED the loop and rewound — "a second tap repeats the sentence". The device
 * trace showed every tap registering correctly (on/off/on/off/on, all
 * `by=toggle`, one controller), so the fault is what the button SHOWS, and only
 * a real touch browser has a sticky hover to show it.
 */
test.describe("Repeat on a touch screen", () => {
	const PIXEL = devices["Pixel 7"];
	test.use({
		viewport: PIXEL.viewport,
		userAgent: PIXEL.userAgent,
		deviceScaleFactor: PIXEL.deviceScaleFactor,
		isMobile: PIXEL.isMobile,
		hasTouch: PIXEL.hasTouch,
	});

	// tunatale-9k7j: under full-gate load this test flakes (2 of 5 gates on
	// 2026-09-26): the tap lands, the current cue is on screen, and yet
	// aria-pressed never reads true. The saved trace shows a media load failing
	// right after the tap, but not WHAT cleared the latch. The player's own
	// media trace names it (`latch:off by=<action>`), so record it on every run
	// and attach it on failure instead of guessing again.
	test.beforeEach(async ({ page }) => {
		await page.addInitScript(() => localStorage.setItem("mediaTrace", "on"));
	});
	test.afterEach(async ({ page }, testInfo) => {
		if (testInfo.status === testInfo.expectedStatus) return;
		const log = await page.evaluate(() => localStorage.getItem("mediaTraceLog")).catch(() => null);
		await testInfo.attach("media-trace", { body: log ?? "(no media trace)", contentType: "text/plain" });
	});

	// The cause of tunatale-9k7j, read off its trace (2026-09-27): the mastery
	// line above the player rendered NOTHING until the transcript arrived, then
	// three lines at once, pushing the controls down ~45px. A tap Playwright
	// had aimed at Repeat — and a learner's thumb — landed on Play, which sits
	// directly above it at the same x. Geometry, so it lives here, not in jsdom.
	test("the player does not move when the mastery line arrives", async ({ page, request }) => {
		test.skip(!(await backendAvailable(request)), "Backend not available");
		const cid = await curriculumId(request);
		await stubFullAudio(page);
		let release!: () => void;
		const held = new Promise<void>((resolve) => (release = resolve));
		await page.route("**/api/srs/content/*/transcript", async (route) => {
			await held;
			await route.continue();
		});
		await page.goto(`/c/${cid}`);
		await page.getByTestId("day-1").click();

		const repeat = page.locator(".player-card .sentence-row button[aria-pressed]");
		await expect(repeat).toBeVisible({ timeout: 15000 });
		// Guard: the transcript really is still in flight, or this measures nothing.
		await expect(page.locator(".mastery-placeholder")).toHaveCount(1);
		const before = await repeat.boundingBox();

		release();
		await expect(page.locator(".mastery-placeholder")).toHaveCount(0);
		await expect(page.locator(".mastery-line")).toBeVisible();
		const after = await repeat.boundingBox();
		expect(after?.y, "Repeat moved when the mastery line arrived").toBe(before?.y);
	});

	test("released Repeat does not keep looking engaged after the tap", async ({ page, request }) => {
		test.skip(!(await backendAvailable(request)), "Backend not available");
		const cid = await curriculumId(request);
		await stubFullAudio(page);
		await page.goto(`/c/${cid}`);
		// Proves the emulation took: with a real hover device there is no sticky
		// hover, and this test would pass on the unfixed CSS.
		expect(await page.evaluate(() => matchMedia("(hover: hover)").matches)).toBe(false);
		await page.getByTestId("day-1").click();

		const repeat = page.locator(".player-card .sentence-row button[aria-pressed]");
		await expect(repeat).toBeVisible({ timeout: 15000 });
		const paint = () =>
			repeat.evaluate((el) => {
				const s = getComputedStyle(el);
				return `${s.backgroundColor} / ${s.color}`;
			});
		const idle = await paint();

		// Polled, because background animates (0.15s transition): an immediate
		// read lands mid-fade. Sticky hover never fades back, so the unfixed CSS
		// still fails the final poll at its timeout.
		await repeat.tap();
		await expect(repeat).toHaveAttribute("aria-pressed", "true");
		// Guard: engaged must look different from idle, or the check below is vacuous.
		await expect.poll(paint).not.toBe(idle);

		await repeat.tap();
		await expect(repeat).toHaveAttribute("aria-pressed", "false");
		await expect.poll(paint, { message: "released Repeat still paints as engaged", timeout: 2000 }).toBe(idle);
	});
});
