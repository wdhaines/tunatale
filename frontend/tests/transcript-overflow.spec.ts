import { devices } from "@playwright/test";
import { test, expect } from "./fixtures";
import { backendAvailable, BACKEND, popoverButtons, trackApiRequests, openLessonsOn } from "./helpers";

/**
 * The lesson page must not overflow horizontally in Read mode.
 *
 * This is the defect behind a phone report of "the listen preview modal is too
 * wide" (that modal is retired; this guards the lesson page it sat on), and the chain is worth writing down because nothing in it points at
 * the modal:
 *
 *   Every word renders its Tooltip popover into the DOM while CLOSED —
 *   absolutely positioned, `opacity: 0`, `width: max-content`, up to 280px —
 *   and the viewport edge-clamp in Tooltip.svelte only runs when the popover is
 *   OPEN. Closed popovers on words near the right margin therefore hang past
 *   the viewport, and `document.scrollWidth` pins near 495px no matter how
 *   narrow the screen is (measured on real lesson data: 495 at 390px, 495 at
 *   412px, 496 at 432px). (Since tunatale-xnv9.18 a closed popover is not in
 *   the page at all, which the first test pins; the open ones still are.)
 *
 *   Chromium on Android answers document overflow at load with shrink-to-fit:
 *   it picks a page scale that fits the overflowing width onto the glass. A
 *   phone reporting a 432px visual viewport then reports a 515px LAYOUT
 *   viewport, and in a SPA that scale never resets — so one Read view zooms the
 *   whole app out for the rest of the session, and every later width (`94%` of
 *   515 = a 470px modal) is computed against a viewport 19% wider than the
 *   screen.
 *
 * Two things this test has to get right or it passes vacuously:
 *
 *  1. The words must be TRACKED. An untracked word's popover holds a bare
 *     gloss and shrink-wraps to ~50px; only a word with an SRS item grows the
 *     action row (Review / Ignore / Known / Restore) that reaches the 280px
 *     cap. Hence the Grade Save below.
 *  2. The dialogue must WRAP. Words only overhang when they sit near the right
 *     margin, so the lines here are long enough to wrap several times on a
 *     phone.
 *
 * It asserts document scrollWidth rather than any popover's geometry on
 * purpose: the invariant is "the page does not overflow", and it must hold
 * however the popovers are later positioned.
 */

const TOPIC = "transcript-overflow-e2e";

const STORY = {
	title: "Transcript overflow",
	key_phrases: [{ phrase: "dober dan", translation: "good day" }],
	scenes: [
		{
			label: "At the Café",
			lines: [
				{
					speaker: "female-1",
					text: "Dober dan, prosim kavo in enainštirideset evrov, hvala lepa, nasvidenje prosim.",
					translation: "Good day, a coffee please and forty-one euros, thank you, goodbye please.",
				},
				{
					speaker: "male-1",
					text: "Enainštirideset evrov prosim, hvala lepa, dober dan nasvidenje kavo.",
					translation: "Forty-one euros please, thank you, good day goodbye coffee.",
				},
			],
		},
	],
	dialogue_glosses: [
		{ word: "kavo", translation: "coffee" },
		{ word: "evrov", translation: "euros" },
		{ word: "hvala", translation: "thanks" },
		{ word: "nasvidenje", translation: "goodbye" },
		{ word: "enainštirideset", translation: "forty-one" },
		{ word: "lepa", translation: "nice, lovely" },
		{ word: "prosim", translation: "please" },
	],
	morphology_focus: [],
};

let seeded: { curriculumId: string; lessonId: string } | null = null;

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
	const lesson = await impRes.json();

	// Tracked words — see note 1 above. Without this the popovers are gloss-only
	// and far too narrow to overhang anything.
	const listenRes = await request.post(`${BACKEND}/api/srs/content/${lesson.id ?? lesson.lesson_id}/grade`, {
		data: {},
	});
	if (!listenRes.ok())
		throw new Error(`grade save failed: ${listenRes.status()} ${await listenRes.text()}`);

	seeded = { curriculumId: curriculum.id, lessonId: lesson.id ?? lesson.lesson_id };
	return seeded;
}

test.describe.configure({ mode: "serial" });

// These read the dialogue; a lesson's FIRST open is Read on Outline (tunatale-cs3p slice 3).
test.beforeEach(async ({ page }) => openLessonsOn(page));

test("lesson page: Read mode never overflows horizontally", async ({ page, request }) => {
	test.skip(!(await backendAvailable(request)), "Backend not available");
	const { curriculumId, lessonId } = await seed(request);

	await page.addInitScript(() => localStorage.setItem("lessonMode", "read"));

	const failures: string[] = [];
	for (const width of [390, 412, 432]) {
		await page.setViewportSize({ width, height: 844 });
		await openLessonsOn(page);
		await page.goto(`/c/${curriculumId}/l/${lessonId}`);
		// The transcript is fetched client-side; without this the measurement
		// lands on an empty page and passes for the wrong reason.
		await expect(page.locator(".tt-wrap").first()).toBeVisible({ timeout: 15000 });

		const r = await page.evaluate(() => {
			const doc = document.documentElement;
			const widest = [...document.querySelectorAll("body *")]
				.map((el) => ({ el, rect: el.getBoundingClientRect() }))
				.filter(({ rect }) => rect.width > 0)
				.sort((a, b) => b.rect.right - a.rect.right)[0];
			return {
				scrollW: doc.scrollWidth,
				clientW: doc.clientWidth,
				words: document.querySelectorAll(".tt-wrap").length,
				popovers: document.querySelectorAll(".tt").length,
				worst: `<${widest.el.tagName.toLowerCase()} class="${widest.el.className}">`.slice(0, 70),
				worstRight: Math.round(widest.rect.right),
			};
		});

		// Guard against a green that only means "nothing rendered".
		expect(r.words, "no transcript words rendered").toBeGreaterThan(5);
		// Nothing is open, so nothing is drawn that could overhang.
		expect(r.popovers, "a closed word has its popover in the page").toBe(0);
		// The words do have wide popovers to draw; without them the 0 above would say nothing.
		expect(Math.max(...(await popoverButtons(page))), "no tracked words").toBeGreaterThan(0);

		if (r.scrollW > r.clientW)
			failures.push(
				`${width}px: page scrolls to ${r.scrollW} (viewport ${r.clientW}); rightmost is ${r.worst} ending at ${r.worstRight}`,
			);
	}

	expect(failures, failures.join("\n")).toEqual([]);
});

/**
 * F-8 — the same invariant, but with a popover OPEN.
 *
 * The test above only ever measures CLOSED popovers. Its header says it asserts
 * document scrollWidth "however the popovers are later positioned", which is the
 * right instinct — but it never enters the open state, so it is vacuous for the
 * open case. A user hit exactly that gap on 2026-08-04: "Word tooltips can
 * trigger sideways scroll if they are towards the right side of the screen."
 *
 * ROOT CAUSE — there are THREE popover states, and only two are held in bounds:
 *
 *   1. closed        — `display: none`. Contributes no width. Fixed by 5c794d6,
 *                      pinned by the test above.
 *   2. click-opened  — `.tt-wrap.open > .tt`. `open === true`, so the JS
 *                      edge-clamp `$effect` runs and nudges it via `shiftX`.
 *   3. HOVER-REVEALED — `@media (hover: hover) { .tt-wrap:hover > .tt }`.
 *                      Displayed at full opacity, but `open` is still FALSE.
 *
 * The clamp is gated on `open`:
 *
 *     $effect(() => { if (!open || !ttEl) { shiftX = 0; return; } … });
 *
 * so state 3 gets `shiftX = 0` — centred on its word (`left: 50%`,
 * `translateX(-50%)`) with no clamp at all, up to 280px wide. A word near the
 * right margin therefore overhangs the viewport whenever the pointer merely
 * rests on it. That is desktop-only, because `@media (hover: hover)` is what
 * opens the hole — matching the user's report exactly.
 *
 * Note this is NOT the scrollbar-width bug it first looks like. `window.innerWidth`
 * vs `documentElement.clientWidth` would explain a few pixels; this explains up
 * to ~140px, and it explains why the fix for the closed case did not help.
 *
 * This asserts the same document-level invariant as the closed test rather than
 * any popover geometry: the fix is free to reposition, flip, or shrink the
 * popover however it likes, so long as the page does not scroll sideways.
 */
test("lesson page: a HOVER-revealed tooltip near the right margin never overflows", async ({
	page,
	request,
}) => {
	test.skip(!(await backendAvailable(request)), "Backend not available");
	const { curriculumId, lessonId } = await seed(request);

	await page.addInitScript(() => localStorage.setItem("lessonMode", "read"));

	const failures: string[] = [];
	// Phone widths plus desktop widths. The desktop ones are the important
	// addition: they are where a vertical scrollbar exists, and the user's
	// report was from a desktop browser.
	for (const width of [390, 432, 800, 1280]) {
		await page.setViewportSize({ width, height: 700 });
		await page.goto(`/c/${curriculumId}/l/${lessonId}`);
		await expect(page.locator(".tt-wrap").first()).toBeVisible({ timeout: 15000 });

		// Words closest to the right margin are the ones whose popovers have to be
		// clamped; a word mid-line passes trivially and would make this vacuous.
		//
		// Restricted to words that actually HAVE a popover (`.tt` is rendered only
		// when Tooltip's `hasContent` holds — a bare untracked word with no gloss
		// renders none). A contentless word cannot overflow anything.
		//
		// Sweeps the rightmost SEVERAL rather than only the single rightmost: which
		// word lands nearest the margin depends on where the dialogue happens to
		// wrap at each width, so a one-word probe passes or fails by luck of
		// line-breaking. With a sweep, the assertion holds regardless.
		const buttons = await popoverButtons(page);
		const targets = await page.evaluate((buttons) => {
			return [...document.querySelectorAll(".tt-wrap")]
				.map((el, i) => ({ i, right: el.getBoundingClientRect().right, w: el.getBoundingClientRect().width, has: buttons[i] >= 0 }))
				.filter((t) => t.has && t.w > 0)
				.sort((a, b) => b.right - a.right)
				.slice(0, 7)
				.map((t) => ({ index: t.i, right: Math.round(t.right) }));
		}, buttons);
		expect(targets.length, "no words with popovers rendered").toBeGreaterThan(0);

		for (const t of targets) {
			const word = page.locator(".tt-wrap").nth(t.index);
			// Close the previous word's popover first, as the left-margin test
			// below does. A hover-revealed popover stays open while the pointer
			// sits on it, and once a due word's popover grew its four-rating row
			// (tunatale-8jgb) it covered the next target, so its "Hard" button
			// intercepted the hover until the test timed out.
			await page.mouse.move(0, 0);
			await expect
				.poll(() =>
					page.evaluate(
						() =>
							[...document.querySelectorAll(".tt")].filter(
								(el) => getComputedStyle(el).display !== "none",
							).length,
					),
				)
				.toBe(0);
			await word.hover();
			// Guard against measuring a popover that never appeared — that would
			// pass for the same reason the closed-only test does. `.tt` is
			// `display: none` until revealed, so this is a real check that the
			// hover-reveal state was actually entered.
			await expect(word.locator(".tt").first()).toBeVisible({ timeout: 5000 });

			const r = await page.evaluate(() => {
				const doc = document.documentElement;
				const shown = [...document.querySelectorAll(".tt")].filter(
					(el) => getComputedStyle(el).display !== "none",
				);
				const rect = shown[0]?.getBoundingClientRect();
				return {
					scrollW: doc.scrollWidth,
					clientW: doc.clientWidth,
					shownCount: shown.length,
					tipRight: rect ? Math.round(rect.right) : null,
					tipLeft: rect ? Math.round(rect.left) : null,
				};
			});
			expect(r.shownCount, "no popover displayed — measurement would be vacuous").toBeGreaterThan(0);

			if (r.scrollW > r.clientW)
				failures.push(
					`${width}px: page scrolls to ${r.scrollW} (viewport ${r.clientW}, overhang ${
						r.scrollW - r.clientW
					}); hovered word ends at ${t.right}, its popover spans ${r.tipLeft}..${r.tipRight}`,
				);
		}
	}

	expect(failures, failures.join("\n")).toEqual([]);
});

/**
 * F-11 / F-12 — the popover on a COARSE pointer, clamped on BOTH axes.
 *
 * Two defects, one blind spot.
 *
 * F-12, the blind spot: `playwright.config.ts` declares exactly one project,
 * `devices['Desktop Chrome']` — no `hasTouch`, no `isMobile`. Both tests above
 * resize the viewport but never emulate a coarse pointer, so the
 * `@media (pointer: coarse)` block in Tooltip.svelte — which takes `.tt` from
 * `12px`/`4px 8px` to `14px`/`8px 10px` and `.tt-btn` from `11px`/`2px 6px` to
 * `14px`/`8px 12px` — has never been exercised by ANY test. The oracle measured
 * a materially smaller popover than the user's phone renders. That is why K4
 * went green on desktop while the phone kept failing.
 *
 * Measured 2026-08-04 at a 412px viewport:
 *
 *   context                | (pointer: coarse) | (hover: hover) | .tt font/padding
 *   default Playwright     | false             | true           | 12px / 4px 8px
 *   hasTouch + isMobile    | true              | FALSE          | 14px / 8px 10px
 *
 * F-11, the live bug: the positioning `$effect` computes `shiftX` ONLY, the
 * inline style is `translateX(…)` only, and `.tt` is pinned `bottom: 100%` with
 * no flip. So a popover taller than the space above its word renders off the
 * TOP of the viewport and is clipped — the user's screenshot showed only its
 * last button row (`Reset`) surviving. Tall popovers are ordinary:
 * `.tt-actions` is `flex-wrap: wrap`, so a tracked word with several actions
 * takes a second row.
 *
 * ⚠️ WHY THIS CANNOT USE .hover(). Read the `(hover: hover) = false` cell
 * above. At coarse pointer the CSS hover-reveal never applies and the `hovered`
 * flag is inert, so a hovered popover stays `display: none` — a zero-size rect
 * that satisfies every containment assertion VACUOUSLY. Long-press is the only
 * touch opener: `LONG_PRESS_MS = 450`, with a `MOVE_CANCEL_PX = 10` jitter
 * budget. Hence the press-hold-release below, and the explicit visibility guard.
 */
test.describe("coarse pointer (touch phone)", () => {
	// NOT `{ ...devices["Pixel 7"] }`. A device descriptor carries
	// `defaultBrowserType`, and Playwright rejects that inside a describe
	// ("forces a new worker"). Only the emulation fields are spread — these are
	// the ones that flip `(pointer: coarse)`, which is the whole point.
	const PIXEL = devices["Pixel 7"];
	test.use({
		viewport: PIXEL.viewport,
		userAgent: PIXEL.userAgent,
		deviceScaleFactor: PIXEL.deviceScaleFactor,
		isMobile: PIXEL.isMobile,
		hasTouch: PIXEL.hasTouch,
	});

	test("lesson page: a long-pressed tooltip never pushes the page sideways", async ({
		page,
		request,
	}) => {
		test.skip(!(await backendAvailable(request)), "Backend not available");
		const { curriculumId, lessonId } = await seed(request);

	await page.addInitScript(() => localStorage.setItem("lessonMode", "read"));

		const api = trackApiRequests(page);
		await page.goto(`/c/${curriculumId}/l/${lessonId}`);
		// Proves the emulation actually took. If this ever reads `false` the whole
		// test is measuring desktop CSS again and F-12 has silently returned.
		const mq = await page.evaluate(() => ({
			coarse: matchMedia("(pointer: coarse)").matches,
			hoverHover: matchMedia("(hover: hover)").matches,
		}));
		expect(mq.coarse, "pointer is not coarse — this test would measure desktop CSS").toBe(true);
		expect(mq.hoverHover, "(hover: hover) is true — .hover() would open the popover and this test would not be testing the touch path").toBe(false);


		await expect(page.locator(".tt-wrap").first()).toBeVisible({ timeout: 15000 });
		// The presses below go to raw coordinates, so the layout must be final
		// before any box is taken. The first word rendering is not that point:
		// the page's own later fetches still move the transcript. The one that
		// did (tunatale-1l26.11, CI trace of run 34777976750): a lesson
		// review-queue response lands and the transcript layout shifts,
		// causing every word to drop ~25px. A press aimed from a box taken
		// before that lands between two lines and nothing opens — "popover
		// never opened for word 16". Reproduced locally 2/2 by holding that
		// response until after the box was taken.
		await api.settled();

		// Words nearest the right margin are the ones whose popovers must clamp.
		// Sweeping several keeps the result independent of where the dialogue
		// happens to wrap.
		const buttons = await popoverButtons(page);
		const targets = await page.evaluate((buttons) =>
			[...document.querySelectorAll(".tt-wrap")]
				.map((el, i) => {
					const r = el.getBoundingClientRect();
					return { i, right: r.right, w: r.width, has: buttons[i] >= 0 };
				})
				.filter((t) => t.has && t.w > 0)
				.sort((a, b) => b.right - a.right)
				.slice(0, 7)
				.map((t) => ({ index: t.i, right: Math.round(t.right) })),
			buttons,
		);
		expect(targets.length, "no words with popovers rendered").toBeGreaterThan(0);

		const failures: string[] = [];

		for (const t of targets) {
			const box = await page.locator(".tt-wrap").nth(t.index).boundingBox();
			if (!box) continue;

			// Long press — the ONLY touch opener. Held well past LONG_PRESS_MS
			// (450), with no movement between down and up so the MOVE_CANCEL_PX
			// (10) jitter guard cannot cancel it.
			await page.mouse.move(box.x + box.width / 2, box.y + box.height / 2);
			await page.mouse.down();
			await page.waitForTimeout(700);
			await page.mouse.up();
			await page.waitForTimeout(150);

			// Measured GLOBALLY rather than through the word's locator: opening the
			// popover re-renders the transcript and Svelte recreates the spans, so
			// any handle taken before the press is stale afterwards.
			const r = await page.evaluate(() => {
				const doc = document.documentElement;
				const shown = [...document.querySelectorAll(".tt")].filter(
					(el) => getComputedStyle(el).display !== "none",
				);
				const rect = shown[0]?.getBoundingClientRect();
				return {
					shownCount: shown.length,
					left: rect ? Math.round(rect.left) : null,
					right: rect ? Math.round(rect.right) : null,
					vw: window.innerWidth,
					scrollW: doc.scrollWidth,
					clientW: doc.clientWidth,
				};
			});

			// The guard that stops this passing on a popover that never opened: a
			// `display: none` popover has no box and clears every check vacuously.
			expect(r.shownCount, `popover never opened for word ${t.index}`).toBeGreaterThan(0);

			const where = `word ${t.index} (ends at ${t.right}), popover ${r.left}..${r.right}`;
			if (r.scrollW > r.clientW)
				failures.push(
					`${where}: page scrolls sideways to ${r.scrollW} (viewport ${r.clientW}, overhang ${r.scrollW - r.clientW})`,
				);
			if (r.right !== null && r.right > r.vw)
				failures.push(`${where}: popover overhangs the RIGHT by ${r.right - r.vw}px`);
			if (r.left !== null && r.left < 0)
				failures.push(`${where}: popover overhangs the LEFT by ${-r.left}px`);

			// Close before the next probe. NOT a click at a screen corner: Tooltip
			// closes on any outside `pointerdown`, and a blind corner click landed
			// on a nav control and navigated the page away — the next iteration
			// then measured a document collapsed to the viewport height (957 ->
			// 340). A synthetic document-level pointerdown closes it and can hit
			// nothing.
			await page.evaluate(() =>
				document.dispatchEvent(new PointerEvent("pointerdown", { bubbles: true })),
			);
		}

		expect(failures, failures.join("\n")).toEqual([]);
	});
});

/**
 * F (2026-08-15 user report): a popover on a word near the LEFT edge gets cut
 * off rather than nudged right; the right margin behaves.
 *
 * Why every test above is blind to it, in one sentence: they all assert
 * `document.scrollWidth - clientWidth`, and `.transcript-wrapper` answers with
 * `overflow-x: clip` — content clipped by an ancestor NEVER extends the
 * document's scroll width, so a CLIPPED popover satisfies an overflow
 * assertion perfectly. An overflow test cannot catch a clipping bug in either
 * direction.
 *
 * ROOT CAUSE (measured, tunatale-s8d control): the clamp in Tooltip.svelte
 * measures against the VIEWPORT, while the paint boundary is the WRAPPER.
 * Measured literals at a 390px viewport: wrapper content box starts at x=37
 * (padding 0, border 0), but the left-edge clamp parks the popover at x=8 —
 * 29px of it outside the wrapper's clip edge, painted off. Same at 800px
 * (wrapper 71, popover 8). The wrapper is inset SYMMETRICALLY (37px both
 * sides at 390px, 71px both sides at 800px), so the right margin carries the
 * identical latent overhang — it just has no visibility assertion anywhere to
 * catch it either.
 *
 * So this asserts what the others cannot: the DISPLAYED popover's own rect
 * against the WRAPPER's content box, both edges.
 */
test("lesson page: a HOVER-revealed tooltip near the left margin never leaves the transcript wrapper", async ({
	page,
	request,
}) => {
	test.skip(!(await backendAvailable(request)), "Backend not available");
	const { curriculumId, lessonId } = await seed(request);

	await page.addInitScript(() => localStorage.setItem("lessonMode", "read"));

	const failures: string[] = [];
	for (const width of [390, 432, 800, 1280]) {
		await page.setViewportSize({ width, height: 700 });
		await page.goto(`/c/${curriculumId}/l/${lessonId}`);
		await expect(page.locator(".tt-wrap").first()).toBeVisible({ timeout: 15000 });

		// Words closest to the LEFT margin are the ones whose popovers have to
		// survive the left clip edge — mirror image of the right-margin sweeps
		// above, for the same reason (which word lands nearest depends on where
		// the dialogue wraps at each width).
		//
		// Scoped to `.transcript-wrapper .tt-wrap`, not every tooltip on the
		// page: the mastery-segment chips in +page.svelte also render Tooltips
		// OUTSIDE the wrapper, where the viewport clamp is correct (no ancestor
		// clips them) — asserting wrapper containment on those would demand an
		// invariant their layout never needed.
		const buttons = await popoverButtons(page, ".transcript-wrapper .tt-wrap");
		const targets = await page.evaluate(
			(buttons) =>
				[...document.querySelectorAll(".transcript-wrapper .tt-wrap")]
					.map((el, i) => ({
						i,
						left: el.getBoundingClientRect().left,
						w: el.getBoundingClientRect().width,
						has: buttons[i] >= 0,
					}))
					.filter((t) => t.has && t.w > 0)
					.sort((a, b) => a.left - b.left)
					.slice(0, 7)
					.map((t) => ({ index: t.i, left: Math.round(t.left) })),
			buttons,
		);
		expect(targets.length, "no words with popovers rendered").toBeGreaterThan(0);

		for (const t of targets) {
			// Same scoped selector as the sweep above: the mastery chips in the
			// player header also render .tt-wrap and precede the transcript in
			// DOM order, so a GLOBAL nth() would hover a different element than
			// the one whose rect this loop collected.
			const word = page.locator(".transcript-wrapper .tt-wrap").nth(t.index);
			// Close the previous word's popover first. The targets are the
			// leftmost words, i.e. stacked row starts, and a hover-revealed popover
			// stays open while the pointer sits on it — once the popover grew its
			// two "Understand / Produce" lines (tunatale-yh47.6) it reached the row
			// below on CI's Linux metrics, and its `.tt-side` intercepted the next
			// hover. Parking the pointer off the transcript makes each measurement
			// about one popover, and also keeps `shown[0]` below unambiguous.
			await page.mouse.move(0, 0);
			await expect
				.poll(() =>
					page.evaluate(
						() =>
							[...document.querySelectorAll(".tt")].filter(
								(el) => getComputedStyle(el).display !== "none",
							).length,
					),
				)
				.toBe(0);
			await word.hover();
			await expect(word.locator(".tt").first()).toBeVisible({ timeout: 5000 });

			const r = await page.evaluate(() => {
				const shown = [...document.querySelectorAll(".tt")].filter(
					(el) => getComputedStyle(el).display !== "none",
				);
				const rect = shown[0]?.getBoundingClientRect();
				const wrapEl = document.querySelector(".transcript-wrapper")!;
				const wr = wrapEl.getBoundingClientRect();
				const cs = getComputedStyle(wrapEl);
				return {
					shownCount: shown.length,
					tipLeft: rect ? Math.round(rect.left * 100) / 100 : null,
					tipRight: rect ? Math.round(rect.right * 100) / 100 : null,
					wrapperContentLeft:
						Math.round(
							(wr.left +
								parseFloat(cs.paddingLeft) +
								parseFloat(cs.borderLeftWidth)) *
								100,
						) / 100,
					wrapperContentRight:
						Math.round(
							(wr.right -
								parseFloat(cs.paddingRight) -
								parseFloat(cs.borderRightWidth)) *
								100,
						) / 100,
				};
			});
			expect(r.shownCount, "no popover displayed — measurement would be vacuous").toBeGreaterThan(0);

			if (r.tipLeft !== null && r.tipLeft < r.wrapperContentLeft)
				failures.push(
					`${width}px word ${t.index} (starts at ${t.left}): popover left ${r.tipLeft} is OUTSIDE the wrapper's clip edge at ${r.wrapperContentLeft}`,
				);
			if (r.tipRight !== null && r.tipRight > r.wrapperContentRight)
				failures.push(
					`${width}px word ${t.index} (starts at ${t.left}): popover right ${r.tipRight} is OUTSIDE the wrapper's clip edge at ${r.wrapperContentRight}`,
				);
		}
	}

	expect(failures, failures.join("\n")).toEqual([]);
});
