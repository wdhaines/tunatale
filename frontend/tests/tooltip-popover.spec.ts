import { devices } from "@playwright/test";
import { test, expect } from "./fixtures";
import { backendAvailable, BACKEND, readDialogue } from "./helpers";

/**
 * F-17 and F-21 — two defects in the word popover, both reported from a phone on
 * 2026-08-05, both in `Tooltip.svelte`, and deliberately shipped together
 * because F-17's layout change moves the very rect F-21 measures.
 *
 *   F-17  "Tooltip looks right except that it's too narrow and reset wraps."
 *   F-21  "the tooltip pops up behind the div with all the audio UI."
 *
 * ⚠️ BOTH MUST RUN AT COARSE POINTER, and that is not a detail.
 *
 * `playwright.config.ts` declares one project, `devices['Desktop Chrome']`. At a
 * fine pointer `.tt-btn` is 11px/2px 6px; at a coarse pointer the
 * `@media (pointer: coarse)` block takes it to 14px/8px 12px. Measured on a
 * 412px Pixel 7, the four buttons of a word in `learning` state
 * (the grade button / `Ignore` / `Known` / `Reset`) need **301px** against `.tt`'s
 * **280px** content box — so the row wraps and `Reset` lands alone. At the
 * desktop size the same four fit one line and the defect does not exist. A
 * desktop-only oracle would have gone green on a live bug; that is F-12's
 * lesson and the K4 post-mortem, and it is why the emulation guard below is an
 * assertion rather than a comment.
 *
 * Seeding notes:
 *  1. The vocabulary is INVENTED. E2E specs share one backend DB, and SRS items
 *     are keyed per lemma — seeding real Slovene words would hand other specs
 *     items in `learning` state that they never asked for.
 *  2. Words must be TRACKED (a Grade Save, `POST /api/srs/content/{id}/grade`) and then promoted out of
 *     `new` (`POST /items/{id}/state {learning}`). In `new`, `showResetNew` is
 *     false, the popover has only three actions, and they fit one line — the
 *     seed would be vacuous for F-17.
 *  3. The dialogue is long on purpose. F-21 needs a word to sit in the band just
 *     under the sticky player, which cannot happen on a page too short to
 *     scroll (measured: a two-line transcript tops out at scrollY 95).
 */

const TOPIC = "tooltip-popover-e2e";

// Invented tokens — see seeding note 1. The e2e backend runs the `lowercase`
// lemmatizer, so each lemma is just its surface form lowercased.
const WORDS = [
	"zvrkolina",
	"mrgalec",
	"plotvišče",
	"krunžava",
	"šembelj",
	"trlepnica",
	"vogradec",
	"žmirkalo",
];

const LINE = `${WORDS[0]} ${WORDS[1]}, ${WORDS[2]} ${WORDS[3]} ${WORDS[4]}, ${WORDS[5]} ${WORDS[6]} ${WORDS[7]}.`;

const STORY = {
	title: "Tooltip popover",
	key_phrases: [{ phrase: `${WORDS[0]} ${WORDS[1]}`, translation: "placeholder phrase" }],
	scenes: [
		{
			label: "Scene one",
			// Long enough that the page scrolls well past the sticky player — see
			// seeding note 3.
			lines: Array.from({ length: 8 }, (_, i) => ({
				speaker: i % 2 === 0 ? "female-1" : "male-1",
				text: LINE,
				translation: "A placeholder line used only for layout measurement.",
			})),
		},
	],
	dialogue_glosses: WORDS.map((w, i) => ({ word: w, translation: `gloss ${i}` })),
	morphology_focus: [],
};

let seeded: { curriculumId: string } | null = null;

async function seed(request: import("@playwright/test").APIRequestContext) {
	if (seeded !== null) return seeded;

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
					collocations: [`${WORDS[0]} ${WORDS[1]}`],
					learning_objective: "measure popover layout",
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
	const lesson = await impRes.json();

	const listenRes = await request.post(`${BACKEND}/api/srs/content/${lesson.id ?? lesson.lesson_id}/grade`, {
		data: {},
	});
	if (!listenRes.ok())
		throw new Error(`grade save failed: ${listenRes.status()} ${await listenRes.text()}`);

	// Promote ONLY this spec's own items out of `new` — see seeding notes 1 and 2.
	const itemsRes = await request.get(`${BACKEND}/api/srs/items?limit=10000`);
	if (!itemsRes.ok())
		throw new Error(`items list failed: ${itemsRes.status()} ${await itemsRes.text()}`);
	const mine = ((await itemsRes.json()).items ?? []).filter((i: { text: string }) =>
		WORDS.includes(i.text.toLowerCase()),
	);
	if (mine.length === 0) throw new Error("seed produced no SRS items for this spec's vocabulary");
	for (const item of mine) {
		const res = await request.post(`${BACKEND}/api/srs/items/${item.id}/state`, {
			data: { state: "learning" },
		});
		if (!res.ok()) throw new Error(`promote failed: ${res.status()} ${await res.text()}`);
	}

	seeded = { curriculumId: curriculum.id };
	return seeded;
}

test.describe.configure({ mode: "serial" });

test.describe("word popover (coarse pointer)", () => {
	// NOT `{ ...devices["Pixel 7"] }` — a device descriptor carries
	// `defaultBrowserType`, which Playwright rejects inside a describe ("forces a
	// new worker"). Only the emulation fields are spread; those are the ones that
	// flip `(pointer: coarse)`, which is the entire point. Pattern copied from
	// `transcript-overflow.spec.ts`.
	const PIXEL = devices["Pixel 7"];
	test.use({
		viewport: PIXEL.viewport,
		userAgent: PIXEL.userAgent,
		deviceScaleFactor: PIXEL.deviceScaleFactor,
		isMobile: PIXEL.isMobile,
		hasTouch: PIXEL.hasTouch,
	});

	async function openRead(page: import("@playwright/test").Page, curriculumId: string) {
		await page.goto(`/c/${curriculumId}`);
		// Proves the emulation took. If this ever reads false the spec is measuring
		// desktop CSS, where neither defect reproduces (see the header).
		const mq = await page.evaluate(() => ({
			coarse: matchMedia("(pointer: coarse)").matches,
			hoverHover: matchMedia("(hover: hover)").matches,
		}));
		expect(mq.coarse, "pointer is not coarse — this spec would measure desktop CSS").toBe(true);
		expect(
			mq.hoverHover,
			"(hover: hover) is true — .hover() would open the popover and the touch path would go untested",
		).toBe(false);

		await page.getByTestId("day-1").click();
		await expect(page.getByRole("button", { name: "Render Audio" })).toBeVisible({
			timeout: 15000,
		});
		await readDialogue(page);
		await expect(page.locator(".tt-wrap").first()).toBeVisible({ timeout: 15000 });
	}

	/** Long-press is the ONLY touch opener: LONG_PRESS_MS = 450, jitter budget
	 *  MOVE_CANCEL_PX = 10. Held well past both, with no movement in between. */
	async function longPress(page: import("@playwright/test").Page, index: number) {
		const target = page.locator(".tt-wrap").nth(index);
		// The press is by viewport coordinates, so an off-screen or covered word
		// is pressed as nothing and reads as "popover never opened": a clean
		// negative. That is how PR #425 first failed on CI (the word was at
		// y=758 in a 720px viewport). Bring it on screen (a no-op when it already
		// is), then refuse to press unless the point lands on the word itself.
		await target.scrollIntoViewIfNeeded();
		const box = await target.boundingBox();
		if (!box) return false;
		const x = box.x + box.width / 2;
		const y = box.y + box.height / 2;
		const hit = await target.evaluate(
			(el, [px, py]) => {
				const at = document.elementFromPoint(px, py);
				return at !== null && el.contains(at) ? "" : `${at?.tagName ?? "nothing"}.${at?.className ?? ""}`;
			},
			[x, y],
		);
		if (hit) throw new Error(`long-press point (${x}, ${y}) lands on ${hit}, not on word ${index}`);
		await page.mouse.move(x, y);
		await page.mouse.down();
		await page.waitForTimeout(700);
		await page.mouse.up();
		await page.waitForTimeout(150);
		return true;
	}

	/** Closes via a synthetic document-level pointerdown. NOT a click at a screen
	 *  corner — a blind corner click landed on a nav control and navigated away
	 *  mid-sweep (recorded in transcript-overflow.spec.ts). */
	async function closePopover(page: import("@playwright/test").Page) {
		await page.evaluate(() =>
			document.dispatchEvent(new PointerEvent("pointerdown", { bubbles: true })),
		);
	}

	/** The open popover's ACTION-row buttons (`.tt-actions`), grouped into visual
	 *  lines. `shown: 0` when no popover is displayed, so a caller can tell
	 *  "nothing to measure" from "measured and fine". The four ratings live in
	 *  their own `.grade-popover` row (GradeButtons) (bd tunatale-8jgb) and are measured separately —
	 *  they are deliberately never part of the wrapping action row. */
	async function measureActionLines(page: import("@playwright/test").Page) {
		return page.evaluate(() => {
			const tip = [...document.querySelectorAll(".tt")].find(
				(el) => getComputedStyle(el).display !== "none",
			);
			if (!tip)
				return { shown: 0, labels: [] as string[], lines: [] as Array<{ n: number; w: number }> };
			// Group the buttons into visual lines by their top edge. Rounded to
			// 2px: wrapped lines differ by a full row height, so no real grouping
			// is at risk, while sub-pixel layout noise cannot split one line in two.
			const byTop = new Map<number, DOMRect[]>();
			const buttons = [...tip.querySelectorAll(".tt-actions .tt-btn")];
			for (const b of buttons) {
				const rect = b.getBoundingClientRect();
				const key = Math.round(rect.top / 2) * 2;
				(byTop.get(key) ?? byTop.set(key, []).get(key)!).push(rect);
			}
			const lines = [...byTop.entries()]
				.sort((a, b) => a[0] - b[0])
				.map(([, rects]) => ({
					n: rects.length,
					w: Math.round(
						Math.max(...rects.map((x) => x.right)) - Math.min(...rects.map((x) => x.left)),
					),
				}));
			return { shown: 1, labels: buttons.map((b) => (b.textContent ?? "").trim()), lines };
		});
	}

	/**
	 * F-17 — the action row must not leave a short stub line.
	 *
	 * ⚠️ The assertion is deliberately NOT "the row fits on one line", "max-width
	 * is Npx", or "there are two columns". All three pin a mechanism. What the
	 * user saw was a ragged row: three buttons across the top and a lone `Reset`
	 * occupying a quarter of the width below them. So the oracle measures the
	 * ragged-ness — every wrapped line must reach at least 90% of the widest
	 * line's extent — and any layout that achieves it passes: an even grid,
	 * stretched flex items, or a cap wide enough that nothing wraps at all.
	 *
	 * Measured on `main` at 412px: line 1 spans 10..240 (230px), line 2 is
	 * `Reset` alone at 10..73 (63px) — a ratio of 0.27.
	 *
	 * Since bd tunatale-8jgb the grade button is the ratings row (its own
	 * `.grade-popover`, `flex-wrap: nowrap`), and the utilities hide behind "More…".
	 * So the row that can still wrap raggedly is the EXPANDED `.tt-actions`
	 * row — this test opens "More…" first and measures that row alone.
	 */
	test("F-17: the popover's action row never leaves a short stub line", async ({
		page,
		request,
	}) => {
		test.skip(!(await backendAvailable(request)), "Backend not available");
		const { curriculumId } = await seed(request);
		await openRead(page, curriculumId);

		// Words carrying the ratings row are the ones with a full action set. A
		// word with two actions passes trivially and would make this vacuous.
		const targets = await page.evaluate(() =>
			[...document.querySelectorAll(".tt-wrap")]
				.map((el, i) => ({ i, btns: el.querySelectorAll(".tt-btn, .grade-btn").length }))
				.filter((t) => t.btns >= 4)
				.slice(0, 4)
				.map((t) => t.i),
		);
		expect(
			targets.length,
			"no word rendered the full rating set — the seed is not due and this test would be vacuous",
		).toBeGreaterThan(0);

		const failures: string[] = [];

		for (const index of targets) {
			if (!(await longPress(page, index))) continue;

			// Expand the utilities so the action row is at its longest. Absent when
			// the word has fewer than two utilities (nothing was collapsed).
			const more = page.locator(".tt:visible").getByRole("button", { name: "More…" });
			if (await more.count()) await more.tap();

			const r = await measureActionLines(page);

			// A `display: none` popover has no boxes and clears every check vacuously.
			expect(r.shown, `popover never opened for word ${index}`).toBe(1);
			expect(r.lines.length, `no action buttons measured for word ${index}`).toBeGreaterThan(0);

			const widest = Math.max(...r.lines.map((l) => l.w));
			for (const line of r.lines) {
				if (line.w < widest * 0.9)
					failures.push(
						`word ${index}: action row is ragged — a line of ${line.n} button(s) spans ${line.w}px against the widest line's ${widest}px (${Math.round(
							(line.w / widest) * 100,
						)}%); lines were ${JSON.stringify(r.lines)}`,
					);
			}

			await closePopover(page);
		}

		expect(failures, failures.join("\n")).toEqual([]);
	});

	/**
	 * bd tunatale-v7c4.2 — a switched label inside the popover shows its English
	 * while held, and the button under the finger does nothing. The bubble must be
	 * PAINTED above the popover, which only the engine can say.
	 */
	test("v7c4.2: holding a switched button shows its English and changes no card", async ({
		page,
		request,
	}) => {
		test.skip(!(await backendAvailable(request)), "Backend not available");
		const { curriculumId } = await seed(request);
		const messages = { "tooltip.known": "Nahibal-an", "tooltip.more": "Uban pa…" };
		await page.route("**/api/ui-catalog", (route) =>
			route.fulfill({ json: { locale: "ceb", messages } }),
		);
		await page.route("**/api/ui-catalog/switched", (route) =>
			route.fulfill({ json: { keys: Object.keys(messages) } }),
		);
		const changed: string[] = [];
		page.on("request", (r) => {
			if (r.method() !== "GET" && r.url().includes("/api/srs/items/")) changed.push(r.url());
		});
		await openRead(page, curriculumId);
		expect(await longPress(page, 0)).toBe(true);
		const tip = page.locator(".tt:visible");
		const more = tip.getByRole("button", { name: "Uban pa…" });
		if (await more.count()) await more.tap();

		const known = tip.getByRole("button", { name: "Nahibal-an", exact: true });
		const box = (await known.boundingBox())!;
		await page.mouse.move(box.x + box.width / 2, box.y + box.height / 2);
		await page.mouse.down();
		const bubble = page.locator("[data-label-reveal]");
		await expect(bubble).toHaveText("Known");
		const onTop = await bubble.evaluate((el) => {
			el.style.pointerEvents = "auto"; // so the hit test can see it
			const r = el.getBoundingClientRect();
			return document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2) === el;
		});
		expect(onTop, "the bubble is painted under the popover").toBe(true);
		if (process.env.TT_SHOT) await page.screenshot({ path: process.env.TT_SHOT });
		await page.mouse.up();
		await expect(bubble).toHaveCount(0);
		await expect(known).toBeVisible();
		expect(changed).toEqual([]);
	});

	/**
	 * bd tunatale-dvdm.5 — a revealed production cloze offers the review queue's
	 * four ratings. Since bd tunatale-8jgb they render in their OWN `.grade-popover`
	 * row (`flex-wrap: nowrap`, above `.tt-actions`), so they can never wrap into
	 * a stub — the row is one line or it overflows, and the row's box is measured
	 * here. The word's utility actions collapse behind "More…" beneath it.
	 *
	 * No extra seeding: `POST /items/{id}/state {learning}` moves BOTH directions
	 * to learning, due today, so this spec's words are already production-due and
	 * blur as soon as the reader setting is on.
	 */
	test("dvdm.5: a revealed production cloze's four ratings hold one clean row", async ({
		page,
		request,
	}) => {
		test.skip(!(await backendAvailable(request)), "Backend not available");
		const { curriculumId } = await seed(request);
		await page.addInitScript(() => localStorage.setItem("readerProduction", "on"));
		await openRead(page, curriculumId);

		const index = await page.evaluate(() =>
			[...document.querySelectorAll(".tt-wrap")].findIndex((el) => el.querySelector(".word-blurred")),
		);
		expect(
			index,
			"no word is blurred — the seed is not production-due or the setting did not take, and this test would be vacuous",
		).toBeGreaterThanOrEqual(0);

		// Tap reveals (and grades nothing); the long-press then opens the popover.
		await page.locator(".tt-wrap").nth(index).locator(".word").click();
		await expect(page.locator(".tt-wrap").nth(index).locator(".word-blurred")).toHaveCount(0);
		expect(await longPress(page, index)).toBe(true);

		const r = await page.evaluate(() => {
			const tip = [...document.querySelectorAll(".tt")].find(
				(el) => getComputedStyle(el).display !== "none",
			);
			if (!tip) return { shown: 0, labels: [] as string[], tops: [] as number[] };
			const rate = tip.querySelector(".grade-popover");
			const buttons = rate ? [...rate.querySelectorAll(".grade-btn")] : [];
			const rects = buttons.map((b) => b.getBoundingClientRect());
			return {
				shown: 1,
				labels: buttons.map((b) => (b.textContent ?? "").trim()),
				tops: rects.map((x) => Math.round(x.top / 2) * 2),
				rateInside: !!(
					rate &&
					(rate as HTMLElement).getBoundingClientRect().right <= tip.getBoundingClientRect().right
				),
			};
		});
		expect(r.shown, "popover never opened for the revealed word").toBe(1);
		expect(r.labels).toEqual(["Again", "Hard", "Good", "Easy"]);
		// All four ratings share one row, and it stays inside the popover.
		expect(new Set(r.tops).size).toBe(1);
		expect(r.rateInside, "the ratings row overflows the popover").toBe(true);

		// Each rating is PAINTED the review card's colour for it. The cascade is
		// the engine's verdict: a class on the button proves nothing if another
		// rule outranks it, which is what `.tt-btn:hover` did to the first
		// version of these colours. So read the computed colour, at rest and
		// under the pointer, against the token resolved by the same engine.
		const tokenOf = { Again: "--color-danger", Hard: "--color-warning", Good: "--color-success", Easy: "--color-primary" };
		const wanted = await page.evaluate((tokens) => {
			const probe = document.createElement("span");
			document.body.append(probe);
			const out: Record<string, string> = {};
			for (const [label, token] of Object.entries(tokens)) {
				probe.style.backgroundColor = `var(${token})`;
				out[label] = getComputedStyle(probe).backgroundColor;
			}
			probe.remove();
			return out;
		}, tokenOf);
		expect(new Set(Object.values(wanted)).size, `tokens did not resolve: ${JSON.stringify(wanted)}`).toBe(4);
		const tip = page.locator(".tt-wrap").nth(index).locator(".tt");
		for (const label of Object.keys(tokenOf)) {
			const button = tip.getByRole("button", { name: label, exact: true });
			const paint = () => button.evaluate((el) => getComputedStyle(el).backgroundColor);
			expect(await paint(), `${label} at rest`).toBe(wanted[label]);
			await button.hover();
			expect(await paint(), `${label} under the pointer`).toBe(wanted[label]);
		}
	});

	/**
	 * bd tunatale-8jgb — at 320px the four ratings must fit their own row, and
	 * the popover must not push the page sideways. `.grade-popover` is
	 * `flex-wrap: nowrap` on purpose: a wrapped rating row is worse than a
	 * slightly narrower button, so the row's job is to FIT, and these are the
	 * three numbers the browser computes for that.
	 *
	 * Runs at 320px — the narrowest screen the product supports — with touch on,
	 * which is where `@media (pointer: coarse)` widens `.grade-btn` to 8px/10px and
	 * pushes the row closest to the content box's edge.
	 */
	test("8jgb: at 320px the four ratings fit one row without overflowing", async ({
		page,
		request,
	}) => {
		test.skip(!(await backendAvailable(request)), "Backend not available");
		const { curriculumId } = await seed(request);
		await page.setViewportSize({ width: 320, height: 720 });
		await openRead(page, curriculumId);

		// The seed promotes its words to LEARNING, which is due today — the reader's
		// due path, and the only one that shows the ratings row.
		const index = await page.evaluate(() =>
			[...document.querySelectorAll(".tt-wrap")].findIndex((el) => !!el.querySelector(".word-due")),
		);
		expect(
			index,
			"no due word on screen — the seed is not due and this test would be vacuous",
		).toBeGreaterThanOrEqual(0);
		expect(await longPress(page, index), "long-press target not found").toBe(true);

		const measure = () =>
			page.evaluate(() => {
				const root = document.documentElement;
				const tip = [...document.querySelectorAll(".tt")].find(
					(el) => getComputedStyle(el).display !== "none",
				);
				const rate = tip?.querySelector(".grade-popover") as HTMLElement | null;
				const rects = rate
					? [...rate.querySelectorAll(".grade-btn")].map((b) => b.getBoundingClientRect())
					: [];
				const tipRect = tip?.getBoundingClientRect() ?? null;
				return {
					shown: tip ? 1 : 0,
					pageOverflow: root.scrollWidth - root.clientWidth,
					rateOverflow: rate ? rate.scrollWidth - rate.clientWidth : 0,
					tops: rects.map((r) => Math.round(r.top)),
					lastRight: rects.length ? Math.round(rects[rects.length - 1].right) : 0,
					tipRight: tipRect ? Math.round(tipRect.right) : 0,
				};
			});

		const r = await measure();
		expect(r.shown, "popover never opened").toBe(1);
		// 1. The document gains no horizontal scroll from the open popover.
		expect(r.pageOverflow, "the page itself scrolls sideways").toBe(0);
		// 2. The rating row fits its own content box.
		expect(r.rateOverflow, "the rating row overflows its box").toBeLessThanOrEqual(0);
		// 3. The four ratings share one row and stay inside the popover.
		expect(new Set(r.tops).size, "the ratings wrapped onto more than one row").toBe(1);
		expect(r.lastRight, "the last rating extends past the popover's right edge").
			toBeLessThanOrEqual(r.tipRight);

		// Expanding the utilities must not reintroduce the horizontal scroll.
		await page.locator(".tt:visible").getByRole("button", { name: "More…" }).tap();
		const after = await measure();
		expect(after.pageOverflow, "the page scrolls sideways after expanding More…").toBe(0);
	});

	/**
	 * F-21 — an open popover must render ABOVE the sticky audio player.
	 *
	 * ⚠️ This asserts OCCLUSION, not `z-index: 30`. Pinning the number passes on a
	 * page where an ancestor stacking context still buries the popover — the fix
	 * would be present, correct, and inert, which is the exact shape of F-8. So
	 * the probe is `elementFromPoint` at a spot where the two rects genuinely
	 * overlap, and the overlap itself is asserted first: without it the hit test
	 * lands on empty page and passes for the wrong reason.
	 */
	test("F-21: an open popover renders above the sticky audio player", async ({ page, request }) => {
		test.skip(!(await backendAvailable(request)), "Backend not available");
		const { curriculumId } = await seed(request);
		await openRead(page, curriculumId);

		// Scroll until a word sits in the band just below the player. The popover
		// opens ABOVE its word (`.tt` is `bottom: 100%`), so only a word in that
		// band produces a popover whose rect crosses the player's.
		const index = await page.evaluate(() => {
			const wraps = [...document.querySelectorAll(".tt-wrap")];
			for (let step = 0; step < 60; step++) {
				const player = document.querySelector(".player-card")!.getBoundingClientRect();
				for (let i = 0; i < wraps.length; i++) {
					const r = wraps[i].getBoundingClientRect();
					if (
						wraps[i].querySelector(".tt") &&
						r.width > 0 &&
						r.top > player.bottom + 20 &&
						r.top < player.bottom + 120
					)
						return i;
				}
				window.scrollBy(0, 40);
			}
			return -1;
		});
		expect(
			index,
			"no word could be scrolled into the band below the player — the overlap this test needs never formed",
		).toBeGreaterThanOrEqual(0);

		expect(await longPress(page, index)).toBe(true);

		const r = await page.evaluate(() => {
			const tip = [...document.querySelectorAll(".tt")].find(
				(el) => getComputedStyle(el).display !== "none",
			);
			const player = document.querySelector(".player-card");
			if (!tip || !player) return { shown: 0 };
			const tr = tip.getBoundingClientRect();
			const pr = player.getBoundingClientRect();
			const top = Math.max(tr.top, pr.top);
			const bottom = Math.min(tr.bottom, pr.bottom);
			const left = Math.max(tr.left, pr.left, 0);
			const right = Math.min(tr.right, pr.right, window.innerWidth);
			const x = Math.round((left + right) / 2);
			const y = Math.round((top + bottom) / 2);
			const hit = bottom > top && right > left ? document.elementFromPoint(x, y) : null;
			return {
				shown: 1,
				overlapH: Math.round(bottom - top),
				overlapW: Math.round(right - left),
				probe: { x, y },
				hitInTip: hit ? tip.contains(hit) : false,
				hit: hit ? `${hit.tagName.toLowerCase()}.${String(hit.className).slice(0, 60)}` : null,
			};
		});

		expect(r.shown, "popover never opened").toBe(1);
		expect(r.overlapH ?? 0, "popover and player do not overlap — the hit test would be vacuous").
			toBeGreaterThan(8);
		expect(r.overlapW ?? 0, "popover and player do not overlap — the hit test would be vacuous").
			toBeGreaterThan(8);
		expect(
			r.hitInTip,
			`the player occludes the popover: elementFromPoint(${r.probe?.x}, ${r.probe?.y}) inside the overlap resolved to ${r.hit}`,
		).toBe(true);
	});

	/**
	 * bd tunatale-nvbm — a LONG-PRESS-opened popover must stay inside the
	 * transcript's clip edge, on both sides.
	 *
	 * `.transcript-wrapper` is `overflow-x: clip`, so a popover placed past its
	 * content box is painted off, not scrolled to. Measured before the fix at
	 * this width: a left-edge word's popover sat at x=0 against a clip edge at
	 * x=37, cutting the gloss and the first action button.
	 *
	 * Why the existing guard (transcript-overflow.spec.ts, "a HOVER-revealed
	 * tooltip near the left margin never leaves the transcript wrapper") could
	 * not see it: that one runs at a FINE pointer, where the hover reveal is
	 * displayed and the clamp measures a real box. At a coarse pointer the hover
	 * reveal is `display: none`; the clamp ran on an all-zero rect when the
	 * finger went down, then ran again when the long-press opened the popover and
	 * measured a rect that already carried the first run's shift.
	 *
	 * Scoped to words INSIDE the wrapper: the mastery chips above it also render
	 * `.tt-wrap`, and for those the viewport is the right boundary.
	 */
	test("nvbm: a long-press popover on an edge word stays inside the transcript's clip edge", async ({
		page,
		request,
	}) => {
		test.skip(!(await backendAvailable(request)), "Backend not available");
		const { curriculumId } = await seed(request);
		await openRead(page, curriculumId);

		// The words nearest each margin, by GLOBAL `.tt-wrap` index (what
		// `longPress` takes), limited to ones a pointer can actually reach now.
		const targets = await page.evaluate(() => {
			const all = [...document.querySelectorAll(".tt-wrap")];
			const reachable = all
				.map((el, i) => ({ el, i, r: el.getBoundingClientRect() }))
				.filter(({ el, r }) => {
					if (!el.closest(".transcript-wrapper") || !el.querySelector(".tt-btn") || r.width === 0)
						return false;
					const hit = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
					return hit !== null && el.contains(hit);
				});
			const byLeft = [...reachable].sort((a, b) => a.r.left - b.r.left);
			const byRight = [...reachable].sort((a, b) => b.r.right - a.r.right);
			return [...new Set([...byLeft.slice(0, 3), ...byRight.slice(0, 3)].map((t) => t.i))];
		});
		expect(targets.length, "no reachable transcript word has a popover").toBeGreaterThan(0);

		const failures: string[] = [];
		for (const index of targets) {
			expect(await longPress(page, index)).toBe(true);
			const r = await page.evaluate(() => {
				const tip = [...document.querySelectorAll(".tt")].find(
					(el) => getComputedStyle(el).display !== "none",
				);
				const wrapper = document.querySelector(".transcript-wrapper")!;
				const wr = wrapper.getBoundingClientRect();
				const cs = getComputedStyle(wrapper);
				const tr = tip?.getBoundingClientRect();
				return {
					shown: tip ? 1 : 0,
					tipLeft: tr ? Math.round(tr.left * 100) / 100 : 0,
					tipRight: tr ? Math.round(tr.right * 100) / 100 : 0,
					clipLeft: wr.left + parseFloat(cs.paddingLeft) + parseFloat(cs.borderLeftWidth),
					clipRight: wr.right - parseFloat(cs.paddingRight) - parseFloat(cs.borderRightWidth),
				};
			});
			// A `display: none` popover has no box and would clear both checks vacuously.
			expect(r.shown, `popover never opened for word ${index}`).toBe(1);
			if (r.tipLeft < r.clipLeft)
				failures.push(`word ${index}: popover left ${r.tipLeft} is outside the clip edge at ${r.clipLeft}`);
			if (r.tipRight > r.clipRight)
				failures.push(`word ${index}: popover right ${r.tipRight} is outside the clip edge at ${r.clipRight}`);
			await closePopover(page);
		}

		expect(failures, failures.join("\n")).toEqual([]);
	});

	/**
	 * ceuc — the lesson's gloss leads and a disagreeing card is named beneath it.
	 *
	 * The live case was Norwegian `gang`: the card says "hall", every lesson line
	 * means "time", and the popover showed "hall". The words here are tracked by
	 * a listen, which mints each card FROM its gloss, so card and gloss agree
	 * until this test edits one card — which is also why it runs last.
	 *
	 * ⚠️ The row check is the half jsdom cannot make: `.tt-card-translation` is a
	 * span, and without `display: block` it runs on after the gloss as one line
	 * ("gloss 7 card: a different sense"), which reads as a single translation.
	 */
	test("ceuc: the lesson gloss leads and the card's disagreeing translation sits on its own row", async ({
		page,
		request,
	}) => {
		test.skip(!(await backendAvailable(request)), "Backend not available");
		const { curriculumId } = await seed(request);

		const itemsRes = await request.get(`${BACKEND}/api/srs/items?limit=10000`);
		const item = ((await itemsRes.json()).items ?? []).find(
			(i: { text: string }) => i.text.toLowerCase() === WORDS[7],
		);
		expect(item, `no SRS item for ${WORDS[7]}`).toBeTruthy();
		const patch = await request.patch(`${BACKEND}/api/srs/items/${item.id}`, {
			data: { text: item.text, translation: "a different sense" },
		});
		expect(patch.ok(), `patch failed: ${patch.status()}`).toBe(true);

		await openRead(page, curriculumId);
		// Found by its text, not by position: the key phrase is ONE `.tt-wrap`
		// around two words that each have their own, so indices are not word
		// positions (index 7 is WORDS[6]).
		const index = await page.evaluate(
			(target) =>
				[...document.querySelectorAll(".tt-wrap")].findIndex(
					(el) => !el.querySelector(".tt-wrap") && (el.querySelector(".word")?.textContent ?? "").includes(target),
				),
			WORDS[7],
		);
		expect(index, `no reader word for ${WORDS[7]}`).toBeGreaterThanOrEqual(0);
		expect(await longPress(page, index), "long-press target not found").toBe(true);

		const r = await page.evaluate(() => {
			const tip = [...document.querySelectorAll(".tt")].find(
				(el) => getComputedStyle(el).display !== "none",
			);
			const gloss = tip?.querySelector(".tt-translation");
			const card = tip?.querySelector(".tt-card-translation");
			const tr = tip?.getBoundingClientRect();
			const gr = gloss?.getBoundingClientRect();
			const cr = card?.getBoundingClientRect();
			return {
				shown: tip ? 1 : 0,
				gloss: gloss?.textContent ?? null,
				card: card?.textContent ?? null,
				glossBottom: gr?.bottom ?? 0,
				cardTop: cr?.top ?? 0,
				cardInside: !!(tr && cr && cr.left >= tr.left && cr.right <= tr.right && cr.bottom <= tr.bottom),
			};
		});
		expect(r.shown, "popover never opened").toBe(1);
		expect(r.gloss).toBe("gloss 7");
		expect(r.card).toBe("card: a different sense");
		expect(r.cardTop, "the card line shares a row with the gloss").toBeGreaterThanOrEqual(r.glossBottom - 1);
		expect(r.cardInside, "the card line overflows the popover").toBe(true);
	});
});
