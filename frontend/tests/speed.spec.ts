/**
 * No tap or screen freezes the page (2026-12-25).
 *
 * WHY. Every tap on the lesson page held it for 1.5 s on the owner's phone for three days, with
 * every test green: they ask whether a tap did the right thing, on lessons of two lines, and wait
 * seconds for the answer. Here the lesson and the deck are as big as the owner's biggest and the
 * processor is slowed to a phone's.
 *
 * WHAT IS MEASURED. The longest stretch the page could answer nothing after each action, from the
 * browser's own long-task record. Waiting for the server is not in it: `python -m app.timing_log`
 * times that on the real decks. Each action runs more than once and the quickest counts, because a
 * busy machine only ever adds time and slow code is slow every time.
 *
 * A NEW SCREEN OR CONTROL the learner taps often gets a line here.
 */
import type { APIRequestContext, Page } from "@playwright/test";
import { test, expect } from "./fixtures";
import { BACKEND, backendAvailable, openLessonsOn, resetSRSItems } from "./helpers";

test.use({
  actionTimeout: 10_000,
  viewport: { width: 412, height: 915 },
  hasTouch: true,
  isMobile: true,
  serviceWorkers: "block",
});

/**
 * How long `spin` takes at the speed tested: the owner's laptop slowed 4x, which is about a phone.
 * Fixed in ms and not as a slowdown, because CI's machines are half the laptop's speed: at 4x
 * there, opening the lesson read 719 ms against the laptop's 240 (2026-12-25).
 */
const PHONE_SPIN_MS = 120;
const RUNS = 3;
const SCREEN_RUNS = 2;
const TAP_MS = 200;
/** A screen, or a tap that draws a whole transcript or a long list of rows. */
const SCREEN_MS = 600;

// The owner's longest lesson: 58 lines, 292 words (2026-12-25).
const LINES = 60;
const WORDS_A_LINE = 5;
const DECK = 100;
const DAYS = 50;

/** Distinct made-up words, letters only: babast, bakost, … */
const SYLLABLES = ["ba", "ko", "li", "mu", "se", "ta", "vo", "ri", "na", "pe"];
const word = (i: number) => SYLLABLES[Math.floor(i / 10) % 10] + SYLLABLES[i % 10] + "st";
const words = Array.from({ length: DECK }, (_, i) => word(i));

async function ok<T>(answer: ReturnType<APIRequestContext["post"]>): Promise<T> {
  const res = await answer;
  if (!res.ok()) throw new Error(`${res.url()} ${res.status()} ${await res.text()}`);
  return (await res.json()) as T;
}

/** A long lesson with a new card for each of its words, in a course of many days. */
async function seed(request: APIRequestContext) {
  await resetSRSItems(request);
  const curriculum = await ok<{ id: string }>(
    request.post(`${BACKEND}/api/curriculum/import`, {
      data: {
        topic: "speed-e2e",
        language_code: "sl",
        cefr_level: "A2",
        days: Array.from({ length: DAYS }, (_, i) => ({
          day: i + 1,
          title: `Day ${i + 1}`,
          focus: "speed",
          collocations: [words[i]],
          learning_objective: "speed",
          story_guidance: "speed",
        })),
      },
    }),
  );
  const line = (i: number) =>
    Array.from({ length: WORDS_A_LINE }, (_, k) => words[(i * WORDS_A_LINE + k) % DECK]).join(" ");
  const lesson = await ok<{ id: string }>(
    request.post(`${BACKEND}/api/story/import`, {
      data: {
        curriculum_id: curriculum.id,
        day: 1,
        story: {
          title: "A long lesson",
          key_phrases: [{ phrase: words[0], translation: "word 0" }],
          scenes: [
            {
              label: "A long scene",
              lines: Array.from({ length: LINES }, (_, i) => ({
                speaker: i % 2 ? "male-1" : "female-1",
                text: `${line(i)}.`,
                translation: `Line ${i} in English.`,
              })),
            },
          ],
          dialogue_glosses: words.map((w, i) => ({ word: w, translation: `word ${i}` })),
          morphology_focus: [],
        },
      },
    }),
  );
  const items: number[] = [];
  for (const [i, text] of words.entries()) {
    const item = await ok<{ id: number }>(
      request.post(`${BACKEND}/api/srs/items`, {
        data: { text, translation: `word ${i}`, language_code: "sl", word_count: 1 },
      }),
    );
    items.push(item.id);
  }
  return { curriculumId: curriculum.id, lessonId: lesson.id, items };
}

/** Review four cards in five once, so their words say when they are due again. */
async function reviewMost(request: APIRequestContext, items: number[]) {
  for (const id of items.filter((_, i) => i % 5 !== 0)) {
    await ok(
      request.post(`${BACKEND}/api/srs/items/${id}/direction/recognition/feedback`, {
        data: { rating: "easy" },
      }),
    );
  }
}

/**
 * A Grade page of DECK rows. Made up, because the cards seeded here were reviewed today and the
 * page leaves those out; the lesson it draws from is the seeded one.
 */
async function longGradePlan(page: Page) {
  await page.route("**/api/srs/content/*/grade-plan*", (route) => {
    const range = new URL(route.request().url()).searchParams.get("range_days");
    return route.fulfill({
      json: {
        studied: true,
        last_studied_at: "2026-12-04T19:00:00+00:00",
        listen_count: 2,
        range_days: range === null ? null : Number(range),
        cards: words.slice(0, range === "0" ? 5 : DECK).map((text, i) => ({
          item_id: i + 1,
          direction: "recognition",
          kind: "word",
          text,
          gloss: `word ${i}`,
          due_at: new Date(Date.now() + i * 3_600_000).toISOString(),
          grade_class: "ahead",
          line_key: null,
          blank_start: null,
          blank_end: null,
          drill: null,
        })),
        later: { recognition: 0, production: 0 },
        waiting_new: 0,
        suggestions: { words: [], contrast: [], drills: [], sentences: [] },
      },
    });
  });
}

/** Slow the page's processor to PHONE_SPIN_MS, whatever this machine is. Returns the slowdown. */
async function slowToPhone(page: Page): Promise<number> {
  const free = await page.evaluate(() => {
    const spin = () => {
      const start = performance.now();
      let x = 0;
      for (let i = 0; i < 3e7; i++) x += Math.sqrt(i);
      return x > 0 ? performance.now() - start : 0;
    };
    return Math.min(...Array.from({ length: 6 }, spin));
  });
  const rate = Math.max(1, PHONE_SPIN_MS / free);
  const cdp = await page.context().newCDPSession(page);
  await cdp.send("Emulation.setCPUThrottlingRate", { rate });
  return rate;
}

/** Keep every long task (over 50 ms) of each document. */
async function recordFreezes(page: Page) {
  await page.addInitScript(() => {
    const w = window as unknown as { freezes: number[] };
    w.freezes = [];
    new PerformanceObserver((list) => {
      for (const e of list.getEntries()) w.freezes.push(Math.round(e.duration));
    }).observe({ type: "longtask", buffered: true });
  });
}

// The cards seeded here use up the day's new cards, and later specs on this worker make their own.
test.afterEach(({ request }) => resetSRSItems(request));

test("no tap or screen freezes the page, on a long lesson at a phone's speed", async ({
  page,
  request,
}) => {
  test.setTimeout(120_000);
  test.skip(!(await backendAvailable(request)), "Backend not available");
  const { curriculumId, lessonId, items } = await seed(request);
  await recordFreezes(page);
  await openLessonsOn(page);
  const longest = new Map<string, { ms: number; budget: number }>();

  /** Run *act*, wait until the page has been still, and return the longest freeze it caused. */
  async function freezeOf(name: string, act: () => Promise<unknown>, opensDocument = false) {
    if (!opensDocument)
      await page.evaluate(
        () => void ((window as unknown as { freezes: number[] }).freezes.length = 0),
      );
    // Named, because a tap frozen past the action timeout fails here and not at the end.
    await test.step(name, act);
    await page.waitForTimeout(100);
    return page.evaluate(() =>
      Math.max(0, ...(window as unknown as { freezes: number[] }).freezes),
    );
  }
  async function measure(name: string, budget: number, runs: Array<() => Promise<number>>) {
    const ms: number[] = [];
    for (const run of runs) ms.push(await run());
    longest.set(name, { ms: Math.min(...ms), budget });
  }
  const taps = (name: string, act: () => Promise<unknown>) =>
    measure(
      name,
      TAP_MS,
      Array.from({ length: RUNS }, () => () => freezeOf(name, act)),
    );
  /** *there* and *back* in turn, each measured. */
  async function pair(
    a: string,
    there: () => Promise<unknown>,
    b: string,
    back: () => Promise<unknown>,
    backBudget = TAP_MS,
  ) {
    const ms: [number[], number[]] = [[], []];
    for (let i = 0; i < RUNS; i++) {
      ms[0].push(await freezeOf(a, there));
      ms[1].push(await freezeOf(b, back));
    }
    longest.set(a, { ms: Math.min(...ms[0]), budget: TAP_MS });
    longest.set(b, { ms: Math.min(...ms[1]), budget: backBudget });
  }
  const screen = (name: string, path: string, ready: () => Promise<unknown>) =>
    measure(
      name,
      SCREEN_MS,
      Array.from(
        { length: SCREEN_RUNS },
        () => () =>
          freezeOf(
            name,
            async () => {
              await page.goto(path);
              await ready();
            },
            true,
          ),
      ),
    );

  const rate = await slowToPhone(page);

  // ── Review, before the day's new cards are used up ──
  await screen("open Review", "/review", () =>
    expect(page.getByRole("button", { name: "Show" })).toBeVisible(),
  );
  await pair(
    "show a card",
    () => page.getByRole("button", { name: "Show" }).tap(),
    "grade a card",
    async () => {
      await page.getByRole("button", { name: "Easy" }).tap();
      await expect(page.getByRole("button", { name: "Show" })).toBeVisible();
    },
  );

  await reviewMost(request, items);
  await screen("open Lessons", "/", () =>
    expect(page.getByText("speed-e2e").first()).toBeVisible(),
  );
  await screen("open the course", `/c/${curriculumId}`, () =>
    expect(page.getByTestId(`day-${DAYS}`)).toBeVisible(),
  );

  // ── The lesson, Read ──
  const reader = page.locator(".dialogue-words [data-word-index]");
  await screen("open the lesson", `/c/${curriculumId}/l/${lessonId}`, () =>
    expect(reader).toHaveCount(LINES * WORDS_A_LINE),
  );
  // A popover is drawn when it is opened: 300 hidden ones were half of the page (tunatale-xnv9.18).
  await expect(page.locator(".tt")).toHaveCount(0);

  const open = page.locator(".tt-wrap.open > .tt");
  await pair(
    "open a word",
    async () => {
      await reader.nth(6).tap();
      // The premise: the words were reviewed, so a popover says when its word is due again.
      await expect(open).toContainText(/ · in \d+d/);
    },
    "tap away from a word",
    async () => {
      await page.locator(".dialogue-head").tap({ position: { x: 300, y: 5 } });
      await expect(open).toHaveCount(0);
    },
  );
  await taps("English chip", () => page.getByTestId("reader-english-chip").tap());
  await taps("Recall chip", () => page.getByTestId("reader-recall-chip").tap());
  await pair(
    "Key phrases tab",
    () => page.getByRole("tab", { name: "Key phrases" }).tap(),
    "Dialogue tab",
    async () => {
      await page.getByRole("tab", { name: "Dialogue" }).tap();
      await expect(reader.first()).toBeVisible();
    },
    SCREEN_MS,
  );
  await pair(
    "Listen",
    () => page.getByRole("button", { name: "Listen", exact: true }).tap(),
    "Read",
    async () => {
      await page.getByRole("button", { name: "Read", exact: true }).tap();
      await expect(reader.first()).toBeVisible();
    },
    SCREEN_MS,
  );

  // ── Grade ──
  await longGradePlan(page);
  await screen("open Grade", `/grade/${lessonId}`, () =>
    expect(page.locator(".row[data-row-text]").first()).toBeVisible(),
  );

  const rows = page.locator(".row[data-row-text]");
  await pair(
    "show only the cards due now",
    async () => {
      await page.locator('[data-range="0"]').tap();
      await expect(rows).toHaveCount(5);
    },
    "show every card",
    async () => {
      await page.locator('[data-range="all"]').tap();
      await expect(rows).toHaveCount(DECK);
    },
    SCREEN_MS,
  );
  let row = 0;
  await pair(
    "show a meaning",
    () => rows.nth(row).locator(".gloss").tap(),
    "mark a grade",
    () => rows.nth(row++).getByRole("button", { name: "Good" }).tap(),
  );

  // ── Cards ──
  await screen("open Cards", "/cards", () =>
    expect(page.locator("[data-item-id]").first()).toBeVisible(),
  );
  await pair(
    "open a card's menu",
    () => page.locator(".actions-trigger").first().tap(),
    "close it",
    () => page.locator(".actions-trigger").first().tap(),
  );

  await screen("open Settings", "/settings", () =>
    expect(page.getByRole("heading", { level: 1 })).toBeVisible(),
  );

  // The premise: a freeze is seen. One run through `evaluate` alone is not recorded, so a timer starts it.
  const seen = await freezeOf("a freeze of 120 ms", () =>
    page.evaluate(
      () =>
        new Promise<void>((done) =>
          setTimeout(() => {
            const start = performance.now();
            while (performance.now() - start < 120);
            done();
          }, 0),
        ),
    ),
  );
  expect(seen).toBeGreaterThanOrEqual(100);

  // The ranking to profile from; under 50 ms the browser records nothing, so it reads 0.
  const ranked = [...longest].sort((a, b) => b[1].ms - a[1].ms);
  console.log(
    `Longest freeze in ms, slowed ${rate.toFixed(1)}x:`,
    ranked.map(([name, { ms }]) => `${name} ${ms}`).join(", "),
  );
  const tooSlow = [...longest].filter(([, { ms, budget }]) => ms > budget);
  expect(
    tooSlow.map(
      ([name, { ms, budget }]) => `${name}: the page froze for ${ms} ms, at most ${budget} allowed`,
    ),
  ).toEqual([]);
});
