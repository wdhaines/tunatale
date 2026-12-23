import { readFileSync } from "node:fs";
import { devices, type Page } from "@playwright/test";
import { test, expect } from "./fixtures";
import { BACKEND, backendAvailable, readDialogue, resetSRSItems, seedSRSItems } from "./helpers";

/**
 * The verb chart opens over the lesson or the Review card and closes back to the same place
 * (tunatale-v7c4.4). A real browser: jsdom has no history traversal, scrolling or layout.
 *
 * The e2e backend has no Cebuano, so the chart is served from the committed file and the one
 * field a Cebuano word or card would carry (the chart place; the verb forms' link, in the words
 * of ceb/chart_links.py::href) is added to the real payloads.
 */
const CHART = readFileSync(
  new URL("../../backend/app/plugins/languages/ceb/data/verb_chart.json", import.meta.url),
  "utf-8",
);
const HREF = "/reference/verb-chart?row=circumstance-an&affix=-an&affix=gi-%E2%80%A6-an";

const PIXEL = devices["Pixel 7"];
test.use({
  viewport: PIXEL.viewport,
  userAgent: PIXEL.userAgent,
  deviceScaleFactor: PIXEL.deviceScaleFactor,
  isMobile: PIXEL.isMobile,
  hasTouch: PIXEL.hasTouch,
});

// The last test's grade makes the page read the queue again, and a test that ends inside that read
// used to fail with "Response has been disposed" (CI run 51424816536).
test.afterEach(({ page }) => page.unrouteAll({ behavior: "ignoreErrors" }));

const serveChart = (page: Page) =>
  page.route("**/api/reference/verb-chart", (route) =>
    route.fulfill({ contentType: "application/json", body: CHART }),
  );

const dialogOf = (page: Page) => page.getByRole("dialog", { name: "The verb chart" });

/** The overlay on a phone: inside the screen, its x and the marked row both in view. */
async function expectOpenAtRow(page: Page, row: string) {
  const dialog = dialogOf(page);
  await expect(dialog).toBeVisible({ timeout: 10000 });
  await expect(dialog.locator(`section.card[data-row="${row}"]`)).toBeInViewport();
  await expect(dialog.getByRole("button", { name: "Close" })).toBeInViewport({ ratio: 1 });
  const wide = await dialog.evaluate((el) => {
    const r = el.getBoundingClientRect();
    return [r.left >= 0, r.right <= innerWidth, r.top >= 0, r.bottom <= innerHeight];
  });
  expect(wide).toEqual([true, true, true, true]);
}

test("reader: a word's verb chart opens over the lesson and closes to the same line", async ({
  page,
  request,
}) => {
  test.skip(!(await backendAvailable(request)), "Backend not available");
  const curr = await request.post(`${BACKEND}/api/curriculum/import`, {
    data: {
      topic: "verb-chart-overlay-e2e",
      language_code: "sl",
      cefr_level: "A2",
      days: [
        {
          day: 1,
          title: "Day 1",
          focus: "chart",
          collocations: ["brunkel vastri"],
          learning_objective: "chart",
          story_guidance: "chart",
        },
      ],
    },
  });
  expect(curr.ok(), await curr.text()).toBe(true);
  const { id } = await curr.json();
  const imp = await request.post(`${BACKEND}/api/story/import`, {
    data: {
      curriculum_id: id,
      day: 1,
      story: {
        title: "Verb chart overlay",
        key_phrases: [{ phrase: "brunkel vastri", translation: "placeholder" }],
        scenes: [
          {
            label: "Scene one",
            // Long enough to scroll: the place kept is a scrolled one.
            lines: Array.from({ length: 24 }, (_, i) => ({
              speaker: i % 2 ? "male-1" : "female-1",
              text: `Brunkel vastri domplik ${i}.`,
              translation: "A placeholder line.",
            })),
          },
        ],
        dialogue_glosses: ["brunkel", "vastri", "domplik"].map((word) => ({ word, translation: word })),
        morphology_focus: [],
      },
    },
  });
  expect(imp.ok(), await imp.text()).toBe(true);

  await serveChart(page);
  await page.route("**/api/srs/content/*/transcript*", async (route) => {
    const response = await route.fetch();
    const body = JSON.stringify(await response.json(), (_key, v) =>
      v && typeof v === "object" && v.surface?.toLowerCase() === "domplik"
        ? { ...v, chart: { row: "circumstance-an", affixes: ["-an", "gi-…-an"], label: "place, -an" } }
        : v,
    );
    await route.fulfill({ response, body });
  });

  await page.goto(`/c/${id}`);
  await page.getByTestId("day-1").click();
  await readDialogue(page);
  const word = page.locator(".tt-wrap", { hasText: "domplik" }).nth(14);
  await word.scrollIntoViewIfNeeded();
  await word.evaluate((el) => el.scrollIntoView({ block: "center" }));

  /** Long-press, the touch opener (450 ms), then the popover's chart link. */
  async function openChart() {
    const box = (await word.boundingBox())!;
    await page.mouse.move(box.x + box.width / 2, box.y + box.height / 2);
    await page.mouse.down();
    await page.waitForTimeout(600);
    await page.mouse.up();
    await page.getByRole("link", { name: "Verb chart ›" }).click();
  }
  const place = () =>
    page.evaluate(() => ({ url: location.href, y: Math.round(scrollY), mark: "ttMark" in window }));
  // A mark on the window dies with the document: the lesson, and so its audio, is never reloaded.
  await page.evaluate(() => Object.assign(window, { ttMark: 1 }));
  const before = await place();
  expect(before.y, "the page is not scrolled, so keeping its place would prove nothing").toBeGreaterThan(200);
  const closed = async () => {
    await expect(dialogOf(page)).toHaveCount(0);
    expect(await place()).toEqual(before);
    await expect(word).toBeInViewport();
  };

  await openChart();
  await expectOpenAtRow(page, "circumstance-an");
  expect(await place()).toEqual(before);
  // A jump inside the chart stays in the chart.
  await dialogOf(page).locator('.jump.narrow a[href="#card-group-agent"]').click();
  await expect(dialogOf(page).locator("#card-group-agent")).toBeInViewport();
  await dialogOf(page).getByRole("button", { name: "Close" }).dblclick();
  await closed();

  await openChart();
  await expectOpenAtRow(page, "circumstance-an");
  await page.goBack(); // the phone's Back
  await closed();
});

test("review: a card's verb forms open the chart over the card, and no key grades it", async ({
  page,
  request,
}) => {
  test.skip(!(await backendAvailable(request)), "Backend not available");
  await resetSRSItems(request);
  await seedSRSItems(request, [{ text: "brunkel", translation: "placeholder" }]);
  await serveChart(page);
  await page.route("**/api/srs/review-queue*", async (route) => {
    const response = await route.fetch();
    const body = await response.json();
    for (const item of body.queue) {
      item.extras = [
        {
          label: "Verb forms",
          tier: "summary",
          html: `<a href="${HREF.replaceAll("&", "&amp;")}">-an/gi-an</a>`,
        },
      ];
    }
    await route.fulfill({ response, json: body });
  });
  const grades: string[] = [];
  page.on("request", (r) => {
    if (r.method() === "POST" && /\/api\/srs\/.*(feedback|grade|review)/.test(r.url())) grades.push(r.url());
  });

  await page.goto("/review");
  await page.getByRole("button", { name: "Show" }).click();
  const link = page.locator(".drill-card a", { hasText: "-an/gi-an" });
  await link.click();
  await expectOpenAtRow(page, "circumstance-an");
  await expect(page).toHaveURL(/\/review$/);
  for (const key of ["1", "2", "3", "4", " "]) await page.keyboard.press(key);
  await page.keyboard.press("Escape");
  await expect(dialogOf(page)).toHaveCount(0);
  await expect(page).toHaveURL(/\/review$/);
  await expect(link).toBeVisible();
  expect(grades).toEqual([]);

  // The control: with the chart gone the same key grades the card, so the silence above meant something.
  await page.keyboard.press("3");
  await expect.poll(() => grades.length).toBe(1);
});
