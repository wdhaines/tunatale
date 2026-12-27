/**
 * Tests for /c/[curriculumId] — curriculum view with day picker + pipeline.
 */
import { describe, it, expect, vi, beforeEach } from "vitest";
import { render, fireEvent, waitFor, screen } from "@testing-library/svelte";
import { tick } from "svelte";

const mockGoto = vi.fn();
const mockRefreshAll = vi.fn(() => Promise.resolve());
vi.mock("$app/navigation", () => ({
  goto: (...args: unknown[]) => mockGoto(...args),
  refreshAll: () => mockRefreshAll(),
}));

vi.mock("#lib/api.js", () => ({
  api: {
    getLessonByDay: vi.fn(),
    getCurriculumProgress: vi.fn().mockResolvedValue([]),
    getCurriculumOutline: vi.fn().mockResolvedValue([]),
    getCurriculumDialogues: vi.fn().mockResolvedValue([]),
    getDueCounts: vi.fn().mockResolvedValue({}),
    retryPipelineDay: vi.fn(),
    getStoryPrompt: vi.fn().mockResolvedValue({ system_prompt: "sys", user_prompt: "usr" }),
    importStory: vi.fn(),
    deleteCurriculumDay: vi.fn(),
    deleteCurriculum: vi.fn(),
  },
}));

vi.mock("#lib/stores/listened.svelte.js", () => ({
  listenedStore: {
    has: vi.fn().mockReturnValue(false),
    loaded: vi.fn().mockReturnValue(true),
    failed: vi.fn().mockReturnValue(false),
    refresh: vi.fn(),
  },
}));

vi.mock("#lib/stores/pipeline.svelte.js", () => ({
  pipelineStore: { start: vi.fn(), stop: vi.fn(), status: null, error: "" },
}));

vi.mock("#lib/stores/llmActivity.svelte.js", () => ({
  llmActivityStore: {
    events: [],
    currentLine: "",
    latestSeq: 0,
    refresh: vi.fn(),
    reset: vi.fn(),
  },
}));

vi.mock("#lib/stores/rateLimit.svelte.js", () => ({
  rateLimitStore: {
    status: null,
    probeError: "",
    refresh: vi.fn(),
    probe: vi.fn(),
    set: vi.fn(),
    ensureFresh: vi.fn(),
  },
}));

// The LLM budget chip moved into Lesson tools (Option A): a render here is red.
vi.mock("#lib/components/RateLimitWidget.svelte", () => ({ default: vi.fn() }));

import { api } from "#lib/api.js";
import RateLimitWidget from "#lib/components/RateLimitWidget.svelte";
import { listenedStore } from "#lib/stores/listened.svelte.js";
import { pipelineStore } from "#lib/stores/pipeline.svelte.js";
import Page from "./+page.svelte";

const mockGetLessonByDay = vi.mocked(api.getLessonByDay);
const mockRetryPipelineDay = vi.mocked(api.retryPipelineDay);
const mockPipelineStoreStart = vi.mocked(pipelineStore.start);
const mockPipelineStoreStop = vi.mocked(pipelineStore.stop);
const mockListenedHas = vi.mocked(listenedStore.has);
const mockListenedLoaded = vi.mocked(listenedStore.loaded);
const mockListenedFailed = vi.mocked(listenedStore.failed);

const day = (n: number, position = n) => ({
  day: n,
  position,
  title: `Title ${n}`,
  focus: `focus ${n}`,
  collocations: ["kava"],
  learning_objective: `obj ${n}`,
  story_guidance: "",
  kind: "thematic",
  pattern: "",
  group: "",
  group_title: "",
});

const curriculum = {
  id: "cid-1",
  topic: "Coffee",
  language_code: "sl",
  cefr_level: "A2",
  days: [day(1), day(2), day(3)],
  proposed: null,
};

const manualCurriculum = {
  ...curriculum,
  generation_mode: "manual" as const,
};

beforeEach(() => {
  vi.clearAllMocks();
  mockListenedHas.mockReturnValue(false);
  mockListenedLoaded.mockReturnValue(true);
  mockListenedFailed.mockReturnValue(false);
  Object.defineProperty(pipelineStore, "status", {
    value: null,
    configurable: true,
  });
});

describe("/c/[curriculumId] page", () => {
  it("sets the document title to the curriculum's topic", () => {
    render(Page, { props: { data: { curriculum } } });
    expect(document.title).toBe("Coffee · TunaTale");
  });

  it("falls back to the generic course title when the topic is empty", () => {
    render(Page, { props: { data: { curriculum: { ...curriculum, topic: "" } } } });
    expect(document.title).toBe("Course · TunaTale");
  });

  it("renders curriculum topic and day buttons", () => {
    const { getByText, getByTestId } = render(Page, { props: { data: { curriculum } } });
    expect(getByText("Coffee")).toBeTruthy();
    expect(getByTestId("day-1").textContent).toContain("Title 1");
    expect(getByTestId("day-3").textContent).toContain("Title 3");
  });

  it("shows the committed day count and a link to the planner chat", () => {
    const { getByText, getByRole } = render(Page, {
      props: { data: { curriculum } },
    });
    expect(getByText(/3 days/)).toBeTruthy();
    const planLink = getByRole("link", {
      name: /plan next days/i,
    }) as HTMLAnchorElement;
    expect(planLink.getAttribute("href")).toBe("/c/cid-1/plan");
  });

  it("starts pipeline on mount", async () => {
    render(Page, { props: { data: { curriculum } } });
    await waitFor(() => {
      expect(mockPipelineStoreStart).toHaveBeenCalledWith("cid-1");
    });
  });

  it("ensures rate-limit store is fresh on mount (the activity log reads it)", async () => {
    const { rateLimitStore } = await import("#lib/stores/rateLimit.svelte.js");
    render(Page, { props: { data: { curriculum } } });
    await waitFor(() => {
      expect(vi.mocked(rateLimitStore.ensureFresh)).toHaveBeenCalled();
    });
  });

  it("stops pipeline on destroy", () => {
    const { unmount } = render(Page, { props: { data: { curriculum } } });
    unmount();
    expect(mockPipelineStoreStop).toHaveBeenCalled();
  });

  it("navigates to lesson when pipeline says ready", async () => {
    // Set pipeline status to ready for day 1
    Object.defineProperty(pipelineStore, "status", {
      value: {
        active: false,
        days: [
          {
            day: 1,
            position: 1,
            state: "ready",
            lesson_id: "l1",
            has_audio: true,
            error: null,
            retryable: false,
            detail: null,
          },
        ],
      },
      configurable: true,
    });

    render(Page, { props: { data: { curriculum } } });
    await fireEvent.click(screen.getByTestId("day-1"));
    await waitFor(() => {
      expect(mockGoto).toHaveBeenCalledWith("/c/cid-1/l/l1");
    });
    expect(mockGetLessonByDay).not.toHaveBeenCalled();
  });

  it("calls retry when pipeline says failed", async () => {
    Object.defineProperty(pipelineStore, "status", {
      value: {
        active: true,
        days: [
          {
            day: 2,
            position: 2,
            state: "failed",
            lesson_id: null,
            has_audio: false,
            error: "LLM error",
            retryable: true,
            detail: null,
          },
        ],
      },
      configurable: true,
    });
    mockRetryPipelineDay.mockResolvedValue({ status: "queued" });

    render(Page, { props: { data: { curriculum } } });
    await fireEvent.click(screen.getByTestId("day-2"));
    await waitFor(() => {
      expect(mockRetryPipelineDay).toHaveBeenCalledWith("cid-1", 2);
    });
    // Restarts polling so the retried state shows immediately (a failed
    // pipeline is idle → 10s cadence otherwise): once on mount + once here.
    await waitFor(() => {
      expect(mockPipelineStoreStart).toHaveBeenCalledTimes(2);
    });
  });

  it("no-op for queued/generating/rendering pipeline days", async () => {
    Object.defineProperty(pipelineStore, "status", {
      value: {
        active: true,
        days: [
          {
            day: 3,
            position: 3,
            state: "generating",
            lesson_id: null,
            has_audio: false,
            error: null,
            retryable: true,
            detail: "generating story",
          },
        ],
      },
      configurable: true,
    });

    mockGetLessonByDay.mockRejectedValue(new Error("Not Found"));
    render(Page, { props: { data: { curriculum } } });
    await fireEvent.click(screen.getByTestId("day-3"));
    // Falls through to the cached-lesson check (none here) — no navigation, no retry
    await new Promise((resolve) => setTimeout(resolve, 0));
    expect(mockGoto).not.toHaveBeenCalled();
    expect(mockRetryPipelineDay).not.toHaveBeenCalled();
  });

  it("an in-flight render day with an existing lesson still navigates to it", async () => {
    // Regression: a queued render-only job (lesson exists, audio pending) used
    // to hard no-op the click, locking the user out of a readable lesson.
    Object.defineProperty(pipelineStore, "status", {
      value: {
        active: true,
        days: [
          {
            day: 2,
            position: 2,
            state: "queued",
            lesson_id: null,
            has_audio: false,
            error: null,
            retryable: null,
            detail: null,
          },
        ],
      },
      configurable: true,
    });
    const lesson = {
      id: "l2",
      day: 2,
      title: "Day 2",
      language_code: "sl",
      sections: [],
      key_phrases: [],
    };
    mockGetLessonByDay.mockResolvedValue(lesson);

    render(Page, { props: { data: { curriculum } } });
    await fireEvent.click(screen.getByTestId("day-2"));
    await waitFor(() => {
      expect(mockGetLessonByDay).toHaveBeenCalledWith("cid-1", 2);
      expect(mockGoto).toHaveBeenCalledWith("/c/cid-1/l/l2");
    });
  });

  it("falls back to getLessonByDay when no pipeline state exists", async () => {
    const lesson = {
      id: "l1",
      day: 1,
      title: "Day 1",
      language_code: "sl",
      sections: [],
      key_phrases: [],
    };
    mockGetLessonByDay.mockResolvedValue(lesson);

    render(Page, { props: { data: { curriculum } } });
    await fireEvent.click(screen.getByTestId("day-1"));
    await waitFor(() => {
      expect(mockGetLessonByDay).toHaveBeenCalledWith("cid-1", 1);
      expect(mockGoto).toHaveBeenCalledWith("/c/cid-1/l/l1");
    });
  });

  it("silently ignores when fallback getLessonByDay also fails (pipeline will handle)", async () => {
    mockGetLessonByDay.mockRejectedValue(new Error("Not Found"));

    render(Page, { props: { data: { curriculum } } });
    await fireEvent.click(screen.getByTestId("day-1"));
    await new Promise((resolve) => setTimeout(resolve, 0));
    expect(mockGoto).not.toHaveBeenCalled();
  });

  it("shows error when retry fails", async () => {
    Object.defineProperty(pipelineStore, "status", {
      value: {
        active: true,
        days: [
          {
            day: 1,
            position: 1,
            state: "failed",
            lesson_id: null,
            has_audio: false,
            error: "LLM error",
            retryable: true,
            detail: null,
          },
        ],
      },
      configurable: true,
    });
    mockRetryPipelineDay.mockRejectedValue(new Error("409 Conflict"));

    const { findByText } = render(Page, {
      props: { data: { curriculum } },
    });
    await fireEvent.click(screen.getByTestId("day-1"));
    expect(await findByText("409 Conflict")).toBeTruthy();
  });

  it("shows a non-Error retry rejection as text", async () => {
    Object.defineProperty(pipelineStore, "status", {
      value: {
        active: true,
        days: [
          {
            day: 1,
            position: 1,
            state: "failed",
            lesson_id: null,
            has_audio: false,
            error: "LLM error",
            retryable: true,
            detail: null,
          },
        ],
      },
      configurable: true,
    });
    mockRetryPipelineDay.mockRejectedValue("retry string error");

    const { findByText } = render(Page, {
      props: { data: { curriculum } },
    });
    await fireEvent.click(screen.getByTestId("day-1"));
    expect(await findByText("retry string error")).toBeTruthy();
  });

  it("loads and maps getCurriculumProgress into progress state", async () => {
    const { api: mockApi } = await import("#lib/api.js");
    vi.mocked(mockApi.getCurriculumProgress).mockResolvedValueOnce([
      { day: 1, position: 1, lesson_id: "l1" },
    ]);

    render(Page, { props: { data: { curriculum } } });
    await waitFor(() => {
      expect(mockApi.getCurriculumProgress).toHaveBeenCalledWith("cid-1");
    });
  });

  // The due counts take most of a second; a lesson tapped before that left a poll that
  // nothing stopped, a request every 10 s for the rest of the visit (tunatale-xnv9.19).
  it("left before its counts land, starts no poll behind the learner", async () => {
    let land!: (counts: Record<string, number>) => void;
    vi.mocked(api.getCurriculumProgress).mockResolvedValueOnce([
      { day: 1, position: 1, lesson_id: "l1" },
    ] as never);
    vi.mocked(api.getDueCounts).mockReturnValueOnce(new Promise((r) => (land = r)));
    const { unmount } = render(Page, { props: { data: { curriculum } } });
    await waitFor(() => expect(api.getDueCounts).toHaveBeenCalled());
    unmount();
    land({});
    await new Promise((r) => setTimeout(r, 0));
    expect(mockPipelineStoreStart).not.toHaveBeenCalled();
  });

  it("asks for each lesson's due count at the Grade page's remembered range and badges the day", async () => {
    const { api: mockApi } = await import("#lib/api.js");
    vi.mocked(mockApi.getCurriculumProgress).mockResolvedValueOnce([
      { day: 1, position: 1, lesson_id: "l1" },
      { day: 2, position: 2, lesson_id: "l2" },
    ]);
    vi.mocked(mockApi.getDueCounts).mockResolvedValueOnce({ l1: 5 });

    const { findByTestId } = render(Page, { props: { data: { curriculum } } });

    expect((await findByTestId("due-badge")).textContent).toBe("5");
    expect(mockApi.getDueCounts).toHaveBeenCalledWith(["l1", "l2"], 3);
  });

  it("makes no due-count call when no day has a lesson", async () => {
    const { api: mockApi } = await import("#lib/api.js");
    vi.mocked(mockApi.getDueCounts).mockClear();
    render(Page, { props: { data: { curriculum } } });
    await waitFor(() => expect(mockApi.getCurriculumProgress).toHaveBeenCalled());
    expect(mockApi.getDueCounts).not.toHaveBeenCalled();
  });

  it("a failed due-count call leaves the page up with no badge", async () => {
    const { api: mockApi } = await import("#lib/api.js");
    vi.mocked(mockApi.getCurriculumProgress).mockResolvedValueOnce([
      { day: 1, position: 1, lesson_id: "l1" },
    ]);
    vi.mocked(mockApi.getDueCounts).mockRejectedValueOnce(new Error("down"));
    const { queryByTestId, getByText } = render(Page, { props: { data: { curriculum } } });
    await waitFor(() => expect(mockApi.getDueCounts).toHaveBeenCalled());
    expect(getByText("Coffee")).toBeTruthy();
    expect(queryByTestId("due-badge")).toBeNull();
  });

  it("shows the progress failure alert when getCurriculumProgress fails", async () => {
    const { api: mockApi } = await import("#lib/api.js");
    vi.mocked(mockApi.getCurriculumProgress).mockRejectedValueOnce(new Error("Network error"));

    const { findByRole, queryByRole } = render(Page, { props: { data: { curriculum } } });
    expect((await findByRole("alert")).textContent).toContain(
      "Couldn't load your listening progress, so Next up is hidden.",
    );
    expect(queryByRole("button", { name: /Next up/ })).toBeNull();
  });

  it("renders the LLM activity current line when events exist", async () => {
    const { llmActivityStore } = await import("#lib/stores/llmActivity.svelte.js");
    Object.defineProperty(llmActivityStore, "events", {
      value: [
        {
          seq: 1,
          kind: "pipeline",
          timestamp: 1,
          curriculum_id: "cid-1",
          day: 1,
          position: 1,
          state: "ready",
          message: "done",
        },
      ],
      configurable: true,
    });
    Object.defineProperty(llmActivityStore, "currentLine", {
      value: "current: day 1 ready",
      configurable: true,
    });
    try {
      const { getByText } = render(Page, { props: { data: { curriculum } } });
      expect(getByText("current: day 1 ready")).toBeTruthy();
    } finally {
      Object.defineProperty(llmActivityStore, "events", {
        value: [],
        configurable: true,
      });
      Object.defineProperty(llmActivityStore, "currentLine", {
        value: "",
        configurable: true,
      });
    }
  });

  it("manual-mode: selecting a lesson-less day opens the story panel", async () => {
    mockGetLessonByDay.mockRejectedValue(new Error("Not Found"));

    const { getByText, container } = render(Page, {
      props: { data: { curriculum: manualCurriculum } },
    });
    const btn = screen.getByTestId("day-1");
    await fireEvent.click(btn);
    await waitFor(() => {
      expect(getByText("Copy story prompt")).toBeTruthy();
    });
    expect(container.querySelector("textarea")).toBeTruthy();
  });

  it("manual-mode: completing an import navigates to the new lesson", async () => {
    mockGetLessonByDay.mockRejectedValue(new Error("Not Found"));
    vi.mocked(api.importStory).mockResolvedValue({
      id: "l-new",
      title: "T",
      sections: [],
    });

    const { getByText, container } = render(Page, {
      props: { data: { curriculum: manualCurriculum } },
    });
    const btn = screen.getByTestId("day-1");
    await fireEvent.click(btn);
    await waitFor(() => {
      expect(getByText("Copy story prompt")).toBeTruthy();
    });
    const textarea = container.querySelector("textarea")!;
    await fireEvent.input(textarea, { target: { value: '{"title":"X"}' } });
    const importBtn = container.querySelector('[data-testid="import-btn"]')!;
    await fireEvent.click(importBtn);
    await waitFor(() => {
      expect(mockGoto).toHaveBeenCalledWith("/c/cid-1/l/l-new");
    });
  });

  it("manual-mode: copy button calls getStoryPrompt and writes to clipboard", async () => {
    mockGetLessonByDay.mockRejectedValue(new Error("Not Found"));
    vi.mocked(api.getStoryPrompt).mockResolvedValue({
      system_prompt: "sys",
      user_prompt: "usr",
    });
    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.assign(navigator, { clipboard: { writeText } });

    const { getByText } = render(Page, {
      props: { data: { curriculum: manualCurriculum } },
    });
    await fireEvent.click(screen.getByTestId("day-1"));
    await waitFor(() => {
      expect(getByText("Copy story prompt")).toBeTruthy();
    });

    await fireEvent.click(getByText("Copy story prompt"));

    await waitFor(() => {
      expect(api.getStoryPrompt).toHaveBeenCalledWith("cid-1", 1);
      expect(writeText).toHaveBeenCalledWith("sys\n\nusr");
    });
  });

  it("auto-mode: selecting a lesson-less day renders NO story panel", async () => {
    mockGetLessonByDay.mockRejectedValue(new Error("Not Found"));

    const { container } = render(Page, {
      props: { data: { curriculum } },
    });
    await fireEvent.click(screen.getByTestId("day-1"));
    await tick();
    expect(container.querySelector("textarea")).toBeNull();
  });

  it("manual-mode: deleting a lesson-less day closes the panel and refreshes progress", async () => {
    mockGetLessonByDay.mockRejectedValue(new Error("Not Found"));
    vi.mocked(api.deleteCurriculumDay).mockResolvedValue({
      deleted_day: 1,
      days: 0,
    });

    const { getByText, container } = render(Page, {
      props: { data: { curriculum: manualCurriculum } },
    });
    await fireEvent.click(screen.getByTestId("day-1"));
    await waitFor(() => {
      expect(getByText("Copy story prompt")).toBeTruthy();
    });

    await fireEvent.click(getByText("Delete this day"));
    await fireEvent.click(getByText("Confirm delete"));

    await waitFor(() => {
      expect(api.deleteCurriculumDay).toHaveBeenCalledWith("cid-1", 1);
    });
    // Panel closes (manualStoryDay reset) and progress is refetched (mount + after delete).
    await waitFor(() => {
      expect(container.querySelector("textarea")).toBeNull();
      expect(vi.mocked(api.getCurriculumProgress)).toHaveBeenCalledTimes(2);
    });
  });
});

describe("Next up waits for both loads", () => {
  it("C1 hides Next up while progress is pending", async () => {
    vi.mocked(api.getCurriculumProgress).mockReturnValueOnce(new Promise(() => {}));
    const { queryByRole } = render(Page, { props: { data: { curriculum } } });
    await waitFor(() => expect(api.getCurriculumProgress).toHaveBeenCalled());
    expect(queryByRole("button", { name: /Next up/ })).toBeNull();
  });

  it("C2 hides Next up while listens are not loaded", async () => {
    mockListenedLoaded.mockReturnValue(false);
    const { queryByRole } = render(Page, { props: { data: { curriculum } } });
    await waitFor(() => expect(api.getCurriculumProgress).toHaveBeenCalled());
    await tick();
    expect(queryByRole("button", { name: /Next up/ })).toBeNull();
  });

  it("C3 names the first unlistened day once both loads succeeded", async () => {
    mockListenedHas.mockImplementation((id) => id === "l1");
    vi.mocked(api.getCurriculumProgress).mockResolvedValueOnce([
      { day: 1, position: 1, lesson_id: "l1" },
      { day: 2, position: 2, lesson_id: "l2" },
    ]);
    const { findByRole } = render(Page, { props: { data: { curriculum } } });
    const next = await findByRole("button", { name: /Next up/ });
    expect(next.textContent).toContain("Title 2");
    expect(next.textContent).not.toContain("Title 1");
  });

  it("C4 shows the progress alert when progress rejects", async () => {
    vi.mocked(api.getCurriculumProgress).mockRejectedValueOnce(new Error("Network error"));
    const { findByRole, queryByRole } = render(Page, { props: { data: { curriculum } } });
    expect((await findByRole("alert")).textContent).toContain(
      "Couldn't load your listening progress, so Next up is hidden.",
    );
    expect(queryByRole("button", { name: /Next up/ })).toBeNull();
  });

  it("C5 shows the progress alert when listens failed", async () => {
    mockListenedLoaded.mockReturnValue(false);
    mockListenedFailed.mockReturnValue(true);
    const { findByRole, queryByRole } = render(Page, { props: { data: { curriculum } } });
    expect((await findByRole("alert")).textContent).toContain(
      "Couldn't load your listening progress, so Next up is hidden.",
    );
    expect(queryByRole("button", { name: /Next up/ })).toBeNull();
  });
});

// Moved here from home (bd tunatale-e6fq): home lists lessons now, so the
// curriculum's own page is where a curriculum is deleted, as a session's own
// page is where a session is. Same two-click arming as it had on home.
describe("Delete curriculum", () => {
  const mockDeleteCurriculum = vi.mocked(api.deleteCurriculum);
  const renderPage = () => render(Page, { props: { data: { curriculum } } });

  it("offers a Delete button that names the curriculum", () => {
    const { getByRole } = renderPage();
    const button = getByRole("button", { name: "Delete Coffee" });
    expect(button.textContent?.trim()).toBe("Delete");
  });

  it("arms on the first click without deleting", async () => {
    const { getByRole } = renderPage();

    await fireEvent.click(getByRole("button", { name: "Delete Coffee" }));

    const armed = getByRole("button", { name: "Confirm delete Coffee" });
    expect(armed.textContent?.trim()).toBe("Confirm delete");
    expect(mockDeleteCurriculum).not.toHaveBeenCalled();
  });

  it("deletes on the second click and returns home", async () => {
    mockDeleteCurriculum.mockResolvedValue({ deleted: "cid-1" });
    const { getByRole } = renderPage();

    await fireEvent.click(getByRole("button", { name: "Delete Coffee" }));
    await fireEvent.click(getByRole("button", { name: "Confirm delete Coffee" }));

    await waitFor(() => {
      expect(mockDeleteCurriculum).toHaveBeenCalledWith("cid-1");
      expect(mockGoto).toHaveBeenCalledWith("/");
    });
  });

  it("disarms on blur", async () => {
    const { getByRole } = renderPage();

    await fireEvent.click(getByRole("button", { name: "Delete Coffee" }));
    await fireEvent.blur(getByRole("button", { name: "Confirm delete Coffee" }));

    expect(getByRole("button", { name: "Delete Coffee" })).toBeTruthy();
    expect(mockDeleteCurriculum).not.toHaveBeenCalled();
  });

  it("stays on the page and shows the error when the delete fails", async () => {
    mockDeleteCurriculum.mockRejectedValue(new Error("DELETE /api/curriculum/cid-1: Not Found"));
    const { getByRole, findByText } = renderPage();

    await fireEvent.click(getByRole("button", { name: "Delete Coffee" }));
    await fireEvent.click(getByRole("button", { name: "Confirm delete Coffee" }));

    expect(await findByText(/Not Found/)).toBeTruthy();
    expect(mockGoto).not.toHaveBeenCalledWith("/");
    // Re-enabled and disarmed, so the learner can try again.
    expect((getByRole("button", { name: "Delete Coffee" }) as HTMLButtonElement).disabled).toBe(
      false,
    );
  });

  it("shows a stringified error when the delete rejects with a non-Error", async () => {
    mockDeleteCurriculum.mockRejectedValue("nope");
    const { getByRole, findByText } = renderPage();

    await fireEvent.click(getByRole("button", { name: "Delete Coffee" }));
    await fireEvent.click(getByRole("button", { name: "Confirm delete Coffee" }));

    expect(await findByText("nope")).toBeTruthy();
  });

  it("is disabled while the delete is in flight", async () => {
    let finish: (v: { deleted: string }) => void = () => {};
    mockDeleteCurriculum.mockReturnValue(new Promise((resolve) => (finish = resolve)));
    const { getByRole } = renderPage();

    await fireEvent.click(getByRole("button", { name: "Delete Coffee" }));
    await fireEvent.click(getByRole("button", { name: "Confirm delete Coffee" }));

    await waitFor(() =>
      expect((getByRole("button", { name: "Delete Coffee" }) as HTMLButtonElement).disabled).toBe(
        true,
      ),
    );
    finish({ deleted: "cid-1" });
    await waitFor(() => expect(mockGoto).toHaveBeenCalledWith("/"));
  });
});

describe("load function for /c/[curriculumId]", () => {
  it("throws 404 when curriculum is not found", async () => {
    vi.doMock("#lib/api.js", () => ({
      api: {
        getCurriculum: vi.fn().mockRejectedValue(new Error("Not Found")),
      },
    }));
    const { load } = await import("./+page");
    const { api: mockApi } = await import("#lib/api.js");
    vi.mocked(mockApi.getCurriculum).mockRejectedValue(new Error("Not Found"));
    await expect(load({ params: { curriculumId: "nonexistent" } } as never)).rejects.toBeDefined();
  });

  describe("Option A (tunatale-cs3p slice 2)", () => {
    it("loads each day's outline and shows it under the row's title", async () => {
      vi.mocked(api.getCurriculumOutline).mockResolvedValueOnce([
        {
          day: 2,
          parts: ["drill"],
          drills: [
            { kind: "substitution", model: "Dia siya diri.", instruction: "", steps: 11 },
            { kind: "substitution", model: "Nia.", instruction: "", steps: 3 },
          ],
        },
      ]);
      const { getByTestId } = render(Page, { props: { data: { curriculum } } });
      await waitFor(() => expect(getByTestId("day-2").textContent).toContain("2 drills"));
      expect(api.getCurriculumOutline).toHaveBeenCalledWith("cid-1");
    });

    it("says the outlines failed, and Retry brings them", async () => {
      vi.mocked(api.getCurriculumOutline).mockRejectedValueOnce(new Error("Network error"));
      const { getByRole, findByText, queryByText } = render(Page, {
        props: { data: { curriculum } },
      });
      expect(await findByText("Couldn't load what each lesson holds.")).toBeTruthy();
      await fireEvent.click(getByRole("button", { name: "Retry" }));
      await waitFor(() => expect(queryByText("Couldn't load what each lesson holds.")).toBeNull());
    });

    it("Retry on a failed progress asks for the progress and the listens", async () => {
      vi.mocked(api.getCurriculumProgress).mockRejectedValueOnce(new Error("Network error"));
      const { container, getByRole, findByText, queryByText } = render(Page, {
        props: { data: { curriculum } },
      });
      const said = "Couldn't load your listening progress, so Next up is hidden.";
      expect(await findByText(said)).toBeTruthy();
      expect(container.querySelectorAll(".day-btn .sk.still").length).toBeGreaterThan(0);
      expect(container.querySelectorAll(".day-btn > .sk:not(.still)")).toHaveLength(0);
      await fireEvent.click(getByRole("button", { name: "Retry" }));
      await waitFor(() => expect(queryByText(said)).toBeNull());
      expect(container.querySelectorAll(".day-btn > .sk")).toHaveLength(0);
      expect(listenedStore.refresh).toHaveBeenCalledOnce();
    });

    it("puts Next up on top, and it opens that day like its row does", async () => {
      mockGetLessonByDay.mockResolvedValueOnce({ id: "lesson-1" } as never);
      const { findByRole } = render(Page, { props: { data: { curriculum } } });
      const next = await findByRole("button", { name: /Next up/ });
      expect(next.textContent).toContain("Title 1");
      await fireEvent.click(next);
      await waitFor(() => expect(mockGoto).toHaveBeenCalledWith("/c/cid-1/l/lesson-1"));
      expect(mockGetLessonByDay).toHaveBeenCalledWith("cid-1", 1);
    });

    it("no longer carries the LLM budget chip (it lives in Lesson tools)", () => {
      render(Page, { props: { data: { curriculum } } });
      expect(vi.mocked(RateLimitWidget)).not.toHaveBeenCalled();
    });
  });
});
