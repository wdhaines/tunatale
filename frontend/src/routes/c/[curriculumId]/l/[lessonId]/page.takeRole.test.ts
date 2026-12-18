/**
 * The lesson page on a TAKE A ROLE lesson (bd tunatale-h0q3.110, design row R8):
 * the learner's turns in a dialogue, alone, at the end of a part's block.
 *
 * Its lines are the dialogue lesson's, so it has no story of its own: no
 * transcript and no word counts. And Read never plays a take-a-role track
 * (review R4 of PR #520), so a Read side would be one that cannot play the
 * lesson: it is Listen only, with no Read/Listen switch. Every test starts
 * with Read stored as the lesson's side, because under Listen "forced to
 * Listen" and "left alone" look alike.
 */
import { describe, it, expect, vi, beforeEach } from "vitest";
import { render } from "@testing-library/svelte";

vi.mock("$app/navigation", () => ({ goto: vi.fn() }));

vi.mock("#lib/api.js", async () => {
  const { createApiMock } = await import("./page-test-helpers");
  return { api: createApiMock() };
});

vi.mock("#lib/stores/pipeline.svelte.js", async () => {
  const { createPipelineMock } = await import("./page-test-helpers");
  return { pipelineStore: createPipelineMock() };
});

import { api } from "#lib/api.js";
import type { TranscriptData } from "#lib/api.js";
import { lessonModePref } from "#lib/stores/lessonModePref.svelte.js";
import { listenedStore } from "#lib/stores/listened.svelte.js";
import Page from "./+page.svelte";
import { curriculum, lesson, audio, stubViewport, openLessonsAt } from "./page-test-helpers";

const roleSection = (role: string) => ({
  type: "take_role",
  phrases: [{ text: "Maayong buntag.", role: "prompt", language_code: "ceb", voice_id: "v1" }],
  role,
});

const roleLesson = {
  ...lesson,
  title: "Take a Role: Looking for a Room (Wolff 3, part 1)",
  language_code: "ceb",
  sections: [roleSection("Juan"), roleSection("Maria")],
  key_phrases: [],
  gloss_entry_count: 0,
};

function renderPage(lessonData: typeof lesson) {
  return render(Page, {
    props: { data: { curriculum, lesson: lessonData, audio, transcript: null } },
  });
}

beforeEach(() => {
  vi.clearAllMocks();
  localStorage.clear();
  stubViewport(false);
  lessonModePref.set("read");
  openLessonsAt({ mode: "read", tab: "outline" });
  listenedStore.reset();
  vi.mocked(api.getTranscript).mockReturnValue(new Promise<TranscriptData>(() => {}));
});

describe("a Take a Role lesson", () => {
  it("offers no Read / Listen switch", () => {
    const { queryByRole } = renderPage(roleLesson);
    expect(queryByRole("button", { name: /^Read$/ })).toBeNull();
    expect(queryByRole("button", { name: /^Listen$/ })).toBeNull();
  });

  it("is laid out as Listen though Read is its stored side, with no Read tabs", () => {
    const { container, queryByRole } = renderPage(roleLesson);
    expect(container.querySelector(".player.compact")).toBeNull();
    expect(queryByRole("tab", { name: "Outline" })).toBeNull();
    expect(container.querySelector(".reader-chips")).toBeNull();
  });

  it("leaves out the mastery line and the missing-glosses warning: it has no transcript", () => {
    const { container, queryByText } = renderPage(roleLesson);
    expect(container.querySelector(".mastery-placeholder")).toBeNull();
    expect(container.querySelector(".mastery-line")).toBeNull();
    expect(queryByText(/no hover translations/i)).toBeNull();
  });

  it("control: a dialogue lesson with Read stored opens on Read, with its switch", () => {
    const { container, getByRole } = renderPage(lesson);
    expect(getByRole("button", { name: /^Read$/ })).toBeTruthy();
    expect(container.querySelector(".player.compact")).toBeTruthy();
  });
});
