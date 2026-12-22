import { test, expect } from "./fixtures";
import { BACKEND, backendAvailable, cardSet, resetSRSItems } from "./helpers";

// tunatale-5i1p.12 (owner, 2026-12-05): a practice lesson's drill cards are New cards
// suggestions on the Grade page: listed before the first Save, on by default, each
// with a toggle, and counted on the Save button. The owner's report was a page that
// read "0 new cards" and then made six.
//
// Real backend, real plan: an exercises-only lesson imported through the story
// route, graded on the real Grade page. Its card set is this run's own: a deleted
// drill card leaves a not-wanted mark (tunatale-h0q3.117).
//
// tunatale-h0q3.116 (owner, 2026-12-21): with nothing to grade there are no tabs; each
// row says what its drill asks, and a saved lesson says where its cards went.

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
      { ...drill("Han er her.", "Hun er her.", "She is here."), instruction: "Swap the pronoun." },
      drill("Han er der.", "Hun er der.", "She is there."),
    ],
    cards: {
      set: cardSet("e2e-grade-drill"),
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
  await expect(page.getByText("Nothing to grade yet. This lesson's new cards:")).toBeVisible();
  await expect(page.getByRole("tab")).toHaveCount(0);
  const row = (text: string) => page.locator(".drill-row", { hasText: text });
  await expect(row("Hun er her.")).toContainText("Swap the pronoun.");
  await expect(row("Hun er her.")).toContainText("Han er her. + hun");
  await expect(row("Hun er der.")).toContainText("Say it with the new word.");
  const save = page.locator("button.save");
  await expect(save).toHaveText("Save · 2 new cards");

  // Turning one off lowers the count; turning it back on restores it.
  await row("Hun er der.").getByRole("button").click();
  await expect(row("Hun er der.").getByRole("button")).toHaveText("Off");
  await expect(save).toHaveText("Save · 1 new card");
  await row("Hun er der.").getByRole("button").click();
  await expect(save).toHaveText("Save · 2 new cards");

  // The Save makes what it promised, and the plan names none after it.
  await save.click();
  await expect(page.getByRole("status")).toHaveText("Saved: 2 new cards · counted as studied");
  await expect(
    page.getByText("Nothing to grade yet. 2 cards from this lesson start in Review."),
  ).toBeVisible();
  await expect(save).toHaveText("Save");
  const after = await (await request.get(`${BACKEND}/api/srs/content/${lessonId}/grade-plan`)).json();
  expect(after.suggestions.drills).toEqual([]);
});
