import { test, expect } from "./fixtures";
import { BACKEND, backendAvailable, seedWithCannedStory } from "./helpers";

// tunatale-h0q3.121, screen row S9 of design-dialogue-runs-2026-12-21.md: the Grade page
// asks how well the learner knows a dialogue. The answer is saved on tap, survives a
// reload, and records no study. Real backend, real plan.
test("grade: how well I know the dialogue is saved on tap, and is no study", async ({ page, request }) => {
  test.skip(!(await backendAvailable(request)), "Backend not available");
  const { lessonId } = await seedWithCannedStory(request, "grade-dialogue-question-e2e");
  const listens = async () =>
    (await (await request.get(`${BACKEND}/api/srs/content/${lessonId}/grade-plan`)).json()).listen_count;
  const before = await listens();

  await page.goto(`/grade/${lessonId}`);
  const choices = page.getByRole("group", { name: "How well do you know this dialogue?" });
  await expect(choices.getByRole("button", { name: /Still learning/ })).toHaveAttribute("aria-pressed", "true");
  const saved = page.waitForResponse((r) => r.request().method() === "PUT" && r.url().includes("/dialogues/"));
  await choices.getByRole("button", { name: /By heart/ }).click();
  expect((await saved).ok()).toBe(true);

  await page.reload();
  await expect(choices.getByRole("button", { name: /By heart/ })).toHaveAttribute("aria-pressed", "true");
  expect(await listens()).toBe(before);
});
