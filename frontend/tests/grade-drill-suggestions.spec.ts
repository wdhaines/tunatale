import { test, expect } from "./fixtures";
import { BACKEND, backendAvailable, resetSRSItems } from "./helpers";

// tunatale-5i1p.12 (owner, 2026-12-05): a practice lesson's drill cards are New cards
// suggestions on the Grade page: listed before the first Save, on by default, each
// with a toggle, and counted on the Save button. The owner's report was a page that
// read "0 new cards" and then made six.
//
// Real backend, real plan: an exercises-only lesson imported through the story
// route, graded on the real Grade page. Nothing is declined here, so no not-wanted
// mark outlives the run (resetSRSItems clears cards, not marks).

const drill = (model: string, answer: string, english: string) => ({
  kind: "substitution",
  model,
  speaker: "male-1",
  steps: [{ cue: "hun", answer, english }],
});

test.beforeEach(async ({ request }) => {
  if (await backendAvailable(request)) await resetSRSItems(request);
});

test("grade: a practice lesson's drill cards are listed, on, and counted before the first Save", async ({
  page,
  request,
}) => {
  test.skip(!(await backendAvailable(request)), "Backend not available");
  const topic = "e2e grade drill suggestions";
  const curr = await request.post(`${BACKEND}/api/curriculum/import`, {
    data: {
      topic,
      language_code: "sl",
      cefr_level: "A1",
      days: [
        {
          day: 1,
          title: "Practice",
          focus: topic,
          collocations: ["Han er her."],
          learning_objective: "drill",
          story_guidance: "drill",
        },
      ],
    },
  });
  expect(curr.ok(), await curr.text()).toBe(true);
  const story = {
    title: "Practice",
    drills: [
      drill("Han er her.", "Hun er her.", "She is here."),
      drill("Han er der.", "Hun er der.", "She is there."),
    ],
    cards: {
      set: "e2e-grade-drill",
      items: [
        { kind: "drill", drill: 1, role: "male-1" },
        { kind: "drill", drill: 2, role: "male-1" },
      ],
    },
  };
  const imp = await request.post(`${BACKEND}/api/story/import`, {
    data: { curriculum_id: (await curr.json()).id, day: 1, story },
  });
  expect(imp.ok(), await imp.text()).toBe(true);
  const lessonId = (await imp.json()).id;

  await page.goto(`/grade/${lessonId}`);
  await page.getByRole("tab", { name: "New cards · 2" }).click();
  await expect(page.getByRole("heading", { name: "Drill cards" })).toBeVisible();
  const row = (text: string) => page.locator(".add-row", { hasText: text });
  await expect(row("Hun er her.")).toContainText("She is here.");
  await expect(row("Hun er der.")).toContainText("She is there.");
  const save = page.locator("button.save");
  await expect(save).toHaveText("Save · 0 grades · 2 new cards");

  // Turning one off lowers the count; turning it back on restores it.
  await row("Hun er der.").getByRole("button").click();
  await expect(row("Hun er der.").getByRole("button")).toHaveText("Off");
  await expect(save).toHaveText("Save · 0 grades · 1 new card");
  await row("Hun er der.").getByRole("button").click();
  await expect(save).toHaveText("Save · 0 grades · 2 new cards");

  // The Save makes what it promised, and the plan names none after it.
  await save.click();
  await expect(page.getByRole("status")).toHaveText("Saved: 2 new cards · counted as studied");
  const after = await (await request.get(`${BACKEND}/api/srs/content/${lessonId}/grade-plan`)).json();
  expect(after.suggestions.drills).toEqual([]);
});
