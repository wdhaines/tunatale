import { expect, type APIRequestContext, type Page, type Request } from "@playwright/test";

// Per-worker backend. Playwright evaluates this module inside the worker
// process, so TEST_PARALLEL_INDEX is set — worker 0 → :8001, worker 1 → :8003.
// Must stay in lockstep with PORTS.backend() in ./fixtures and with the
// webServer entries in playwright.config.ts.
export const BACKEND = `http://localhost:${8001 + 2 * Number(process.env.TEST_PARALLEL_INDEX ?? 0)}`;

export async function backendAvailable(request: APIRequestContext): Promise<boolean> {
  return (await request.get(`${BACKEND}/api/health`)).ok();
}

export async function seedSRSItems(
  request: APIRequestContext,
  items: Array<{ text: string; translation: string; language_code?: string; word_count?: number }>,
): Promise<void> {
  for (const item of items) {
    const res = await request.post(`${BACKEND}/api/srs/items`, {
      data: { language_code: "sl", word_count: 1, ...item },
    });
    if (!res.ok() && res.status() !== 409)
      throw new Error(`seed failed: ${res.status()} ${await res.text()}`);
  }
}

/**
 * Wipes ALL SRS items from the calling worker's OWN test DB — each worker has
 * its own backend/DB since tunatale-5od (see BACKEND above), so this never
 * touches the other worker's data. Used by specs whose assertions depend on a
 * known item count (e.g., review-flow asserts "Done for today" after exactly N
 * reviews). Specs sharing a worker still run in sequence, so a spec can still
 * inherit earlier seeds from its own worker's DB — hence the `beforeEach`
 * reset where counts matter.
 */
export async function resetSRSItems(request: APIRequestContext): Promise<void> {
  const res = await request.get(`${BACKEND}/api/srs/items?limit=10000`);
  if (!res.ok()) return;
  const data = await res.json();
  const ids: number[] = (data.items ?? []).map((i: { id: number }) => i.id);
  if (ids.length === 0) return;
  await request.post(`${BACKEND}/api/srs/items/bulk-delete`, {
    data: { ids },
  });
}

/**
 * A card set's name for one run. Deleting a drill card marks it not wanted (tunatale-h0q3.117) and
 * `resetSRSItems` deletes cards, not marks, so a set reused by the next run would have its drill cards Off.
 */
export const cardSet = (name: string): string => `${name}-${Date.now()}`;

/**
 * Byte-identical copy of what POST /api/curriculum/generate produces for
 * topic="ordering coffee" with the Slovene cassettes — must stay byte-identical
 * so the e2e.json story cassette hash keeps hitting.
 */
const SL_DAY_CAPTURE = {
  day: 1,
  title: "Kavarna",
  focus: "ordering coffee",
  collocations: [
    "Želim kavo",
    "Kako kavo imate?",
    "Kavno pivo, prosim",
    "Želim vročo kavo",
    "Koliko stane?",
    "Ali imate sladko kavo?",
  ],
  learning_objective: "to order a coffee in a café",
  story_guidance: "You are a tourist in Ljubljana and you want to order a coffee in a local café",
};

/**
 * Canonical minimal story (matches backend test_api.py::TestLessonAuthoringEndpoints._story).
 * No LLM needed — used by seedWithCannedStory for cassette-free seeding.
 */
export const CANNED_STORY = {
  title: "Ordering Coffee",
  key_phrases: [{ phrase: "dober dan", translation: "good day" }],
  scenes: [
    {
      label: "At the Café",
      lines: [
        { speaker: "female-1", text: "Dober dan!", translation: "Good day!" },
        { speaker: "male-1", text: "Prosim kavo.", translation: "A coffee please." },
      ],
    },
  ],
  dialogue_glosses: [{ word: "kavo", translation: "coffee" }],
  morphology_focus: [],
};

/** One curriculum day for an e2e-specific topic (no cassette dependency). */
function makeDay(topic: string) {
  return {
    day: 1,
    title: "Day 1",
    focus: topic,
    collocations: ["dober dan"],
    learning_objective: "greet and order",
    story_guidance: `Practice ordering ${topic}`,
  };
}

/**
 * Seed a curriculum + lesson via direct imports (no LLM) so the test avoids
 * consuming the shared e2e.json cassette. Topic must be unique per spec to
 * prevent cross-spec data collisions.
 */
export async function seedWithCannedStory(
  request: APIRequestContext,
  topic: string,
): Promise<{ curriculumId: string; lessonId: string }> {
  const currRes = await request.post(`${BACKEND}/api/curriculum/import`, {
    data: {
      topic,
      language_code: "sl",
      cefr_level: "A2",
      days: [makeDay(topic)],
    },
  });
  if (!currRes.ok())
    throw new Error(`curriculum import failed: ${currRes.status()} ${await currRes.text()}`);
  const curriculum = await currRes.json();

  const impRes = await request.post(`${BACKEND}/api/story/import`, {
    data: { curriculum_id: curriculum.id, day: 1, story: CANNED_STORY },
  });
  if (!impRes.ok())
    throw new Error(`story import failed: ${impRes.status()} ${await impRes.text()}`);
  const { id: lessonId } = await impRes.json();
  return { curriculumId: curriculum.id, lessonId };
}

export async function seedCurriculumWithLesson(
  request: APIRequestContext,
  opts: { topic: string },
): Promise<{ curriculumId: string; lessonId: string }> {
  const currRes = await request.post(`${BACKEND}/api/curriculum/import`, {
    data: {
      topic: opts.topic,
      language_code: "sl",
      cefr_level: "A2",
      days: [SL_DAY_CAPTURE],
    },
  });
  if (!currRes.ok())
    throw new Error(`curriculum import failed: ${currRes.status()} ${await currRes.text()}`);
  const curriculum = await currRes.json();

  const storyRes = await request.post(`${BACKEND}/api/story/generate`, {
    data: { curriculum_id: curriculum.id, day: 1 },
  });
  if (!storyRes.ok())
    throw new Error(`story generate failed: ${storyRes.status()} ${await storyRes.text()}`);
  const story = await storyRes.json();

  return { curriculumId: curriculum.id, lessonId: story.id };
}

/**
 * Counts the page's in-flight `/api/` requests, so a test can wait for an SPA
 * page's own background loads to finish (tunatale-1l26.8).
 *
 * NOT `page.waitForLoadState('networkidle')`: that is a lifecycle state of the
 * DOCUMENT, reached once per document load. Sign-in reaches `/` by a
 * client-side navigation, so no new document exists and the state was already
 * reached on /login. The wait returns at once whatever is pending. Measured: it
 * returned in under 1ms with `/api/curriculum` in flight, which is also what
 * tunatale-vnf.17's `networkidle_ms=1` probe was actually seeing.
 *
 * Attach BEFORE the navigation whose requests matter: a request that started
 * before `track` was called is never counted.
 */
export function trackApiRequests(page: Page) {
  let inflight = 0;
  let lastChange = Date.now();
  const isApi = (r: Request) => new URL(r.url()).pathname.startsWith("/api/");
  page.on("request", (r) => {
    if (isApi(r)) {
      inflight++;
      lastChange = Date.now();
    }
  });
  const settle = (r: Request) => {
    if (isApi(r)) {
      inflight--;
      lastChange = Date.now();
    }
  };
  page.on("requestfinished", settle);
  page.on("requestfailed", settle);
  return {
    /** Resolves once no `/api/` request is pending and none has started or ended for `quietMs`. */
    async settled(quietMs = 500): Promise<void> {
      await expect
        .poll(() => inflight === 0 && Date.now() - lastChange >= quietMs, {
          message: "the page's own /api/ requests never settled",
        })
        .toBe(true);
    },
  };
}

/**
 * Open the lesson a test navigates to on *side* unless one is stored for it
 * (tunatale-cs3p slice 3). A lesson's FIRST open is Read on the Outline tab;
 * specs about the transcript start on its Dialogue tab instead, and specs about
 * Listen's layout on Listen. Runs before the app on every document, reading the
 * lesson id from the URL, so it needs no id up front.
 */
export async function openLessonsOn(
  page: Page,
  side: { mode: "read" | "listen"; tab: string } = { mode: "read", tab: "dialogue" },
): Promise<void> {
  await page.addInitScript((s) => {
    const m = location.pathname.match(/\/l\/([^/]+)/);
    if (!m) return;
    const sides = JSON.parse(localStorage.getItem("lessonSide") || "{}");
    if (!sides[m[1]]) {
      sides[m[1]] = s;
      localStorage.setItem("lessonSide", JSON.stringify(sides));
    }
  }, side);
}

/**
 * Switch an open lesson to Read and its Dialogue tab, for specs that click
 * through from the curriculum page (where openLessonsOn's init script never
 * sees a lesson URL). Read opens on the Outline tab the first time.
 */
export async function readDialogue(page: Page): Promise<void> {
  await page.getByRole("button", { name: "Read", exact: true }).click();
  await page.getByRole("tab", { name: "Dialogue" }).click();
}

/** A silent mono 8 kHz 8-bit WAV, long enough to seek around in. */
function silentWav(seconds: number): Buffer {
  const rate = 8000;
  const n = rate * seconds;
  const b = Buffer.alloc(44 + n, 0x80);
  b.write("RIFF", 0);
  b.writeUInt32LE(36 + n, 4);
  b.write("WAVE", 8);
  b.write("fmt ", 12);
  b.writeUInt32LE(16, 16);
  b.writeUInt16LE(1, 20); // PCM
  b.writeUInt16LE(1, 22); // mono
  b.writeUInt32LE(rate, 24);
  b.writeUInt32LE(rate, 28); // byte rate
  b.writeUInt16LE(1, 32); // block align
  b.writeUInt16LE(8, 34); // bits
  b.write("data", 36);
  b.writeUInt32LE(n, 40);
  return b;
}

/** Serve a silent recording at *url*, with Range support: Chromium cannot seek in media served whole. */
export async function serveWav(
  page: Page,
  url: string,
  seconds: number,
  /** Answer nothing until this settles: a recording still loading (tunatale-fyhu). */
  hold: Promise<void> = Promise.resolve(),
): Promise<void> {
  const wav = silentWav(seconds);
  await page.route(url, async (route) => {
    await hold;
    const range = /bytes=(\d+)-(\d*)/.exec(route.request().headers()["range"] ?? "");
    if (!range)
      return route.fulfill({
        status: 200,
        contentType: "audio/wav",
        body: wav,
        headers: { "Accept-Ranges": "bytes" },
      });
    const start = Number(range[1]);
    const end = range[2] ? Math.min(Number(range[2]), wav.length - 1) : wav.length - 1;
    return route.fulfill({
      status: 206,
      contentType: "audio/wav",
      body: wav.subarray(start, end + 1),
      headers: { "Accept-Ranges": "bytes", "Content-Range": `bytes ${start}-${end}/${wav.length}` },
    });
  });
}

/**
 * WCAG contrast of every element matching `selector`, in the theme given: the
 * text colour against the element's own background (or its nearest painted
 * ancestor's). The browser resolves the colours, including the UA default a
 * <mark> falls back to when the app sets a background and no colour (qcj3:
 * black on the dark theme's brown, 1.84).
 */
export async function textContrast(
  page: Page,
  selector: string,
  theme: "light" | "dark",
): Promise<number[]> {
  await page.evaluate((t) => {
    document.documentElement.dataset.theme = t;
    document.documentElement.style.colorScheme = t;
  }, theme);
  return page.locator(selector).evaluateAll((els) => {
    const rgb = (s: string) => {
      // color-mix() computes to color(srgb r g b / a), channels 0..1 (the TT Sentence card's bubble).
      const srgb = s.match(/color\(srgb ([^)]+)\)/);
      if (srgb) {
        const [r, g, b, a = "1"] = srgb[1].split(/[ /]+/).filter(Boolean);
        return { c: [r, g, b].map((v) => Number(v) * 255), a: Number(a) };
      }
      const m = s.match(/rgba?\(([^)]+)\)/);
      if (!m) throw new Error(`unparsed colour ${s}`);
      const [r, g, b, a = "1"] = m[1].split(/[ ,/]+/).filter(Boolean);
      return { c: [r, g, b].map(Number), a: Number(a) };
    };
    const lum = ([r, g, b]: number[]) => {
      const lin = (v: number) => {
        const x = v / 255;
        return x <= 0.03928 ? x / 12.92 : ((x + 0.055) / 1.055) ** 2.4;
      };
      return 0.2126 * lin(r) + 0.7152 * lin(g) + 0.0722 * lin(b);
    };
    return els.map((el) => {
      let bgEl: Element | null = el;
      let bg = rgb(getComputedStyle(el).backgroundColor);
      while (bg.a === 0 && bgEl.parentElement) {
        bgEl = bgEl.parentElement;
        bg = rgb(getComputedStyle(bgEl).backgroundColor);
      }
      const [l1, l2] = [lum(rgb(getComputedStyle(el).color).c), lum(bg.c)].sort((x, y) => y - x);
      return (l1 + 0.05) / (l2 + 0.05);
    });
  });
}

/**
 * For each `.tt-wrap` under *selector*, in DOM order: how many buttons its popover holds, or -1
 * when it has none. A popover is in the page only while its word is open, hovered or focused
 * (tunatale-xnv9.18), so this has every word draw its own, counts, and lets them go. None is
 * displayed meanwhile: the CSS shows one only under a real pointer.
 */
export async function popoverButtons(page: Page, selector = ".tt-wrap"): Promise<number[]> {
  const counts = await page.evaluate(async (wraps) => {
    const words = [...document.querySelectorAll(wraps)];
    const frame = () => new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r)));
    const tell = (type: string) => words.forEach((w) => w.dispatchEvent(new PointerEvent(type)));
    tell("pointerenter");
    await frame();
    const held = words.map((w) =>
      w.querySelector(".tt") ? w.querySelectorAll(".tt-btn, .grade-btn").length : -1,
    );
    tell("pointerleave");
    await frame();
    return held;
  }, selector);
  await expect(page.locator(`${selector} > .tt`), "a popover outlived its word's hover").toHaveCount(0);
  return counts;
}
