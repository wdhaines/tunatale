/**
 * Tests for /c/[curriculumId]/l/[lessonId] — lesson view: the collapsed
 * lesson-tools panel (audio render/zip, pipeline integration, source panel,
 * regenerate button + status line).
 *
 * Split from page.test.ts (item 14, Phase B) — see page-test-helpers.ts for
 * the shared #lib/api / pipeline mock factories and fixtures.
 */
import { describe, it, expect, vi, beforeEach } from "vitest";
import { render, fireEvent, waitFor, screen } from "@testing-library/svelte";

const mockGoto = vi.fn();
const mockRefreshAll = vi.fn();
vi.mock("$app/navigation", () => ({
  goto: (...args: unknown[]) => mockGoto(...args),
  refreshAll: () => mockRefreshAll(),
}));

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
import { listenedStore } from "#lib/stores/listened.svelte.js";
import { syncStore } from "#lib/stores/sync.svelte.js";
import { lessonModePref } from "#lib/stores/lessonModePref.svelte.js";
import { pipelineStore } from "#lib/stores/pipeline.svelte.js";
import Page from "./+page.svelte";
import { curriculum, lesson, audio, transcript, stubViewport } from "./page-test-helpers";

const mockGetLessonAudio = vi.mocked(api.getLessonAudio);
const mockGetTranscript = vi.mocked(api.getTranscript);
const mockRegenerateDay = vi.mocked(api.regenerateDay);
const mockReglossLesson = vi.mocked(api.reglossLesson);
const mockGetStorySource = vi.mocked(api.getStorySource);
const mockImportStory = vi.mocked(api.importStory);
const mockDeleteCurriculumDay = vi.mocked(api.deleteCurriculumDay);

beforeEach(() => {
  vi.clearAllMocks();
  localStorage.clear();
  stubViewport(false); // desktop default → Read, unless a test overrides
  lessonModePref.set("read"); // reset the singleton's in-memory state
  localStorage.clear(); // ...without leaving the persisted override set() just wrote
  syncStore.notify(null);
  // Reset the shared pipeline mock's status between tests: it's a plain object,
  // not cleared by vi.clearAllMocks(), and a leaked (esp. failed) record would
  // bleed into the ungated regenStatus / follow-effect of an unrelated test.
  (pipelineStore as unknown as { status: unknown }).status = null;
  // Real listenedStore: clear entries + hydration latch so each test starts
  // "never listened" and hydrate()/seedListened() are free to re-fetch.
  listenedStore.reset();
  // When load supplies no transcript the component fetches it on mount. Default
  // to a pending promise so null-transcript renders sit in the loading state
  // without injecting content; tests that care override this.
  mockGetTranscript.mockReturnValue(new Promise<TranscriptData>(() => {}));
});

/** Open or close Lesson tools; what it shows is asked for once it opens (tunatale-xnv9.19). */
async function toggle(container: Element, open: boolean) {
  const tools = container.querySelector<HTMLDetailsElement>("details.tools-card")!;
  tools.open = open;
  await fireEvent(tools, new Event("toggle"));
}

describe("/c/[curriculumId]/l/[lessonId] page", () => {
  describe("lesson tools (collapsed rare actions)", () => {
    const audioWithSections = {
      audio_id: "a1",
      lesson_id: "l1",
      sections: [
        { audio_id: "s1", section_index: 0, section_type: "key_phrases", title: "Key Phrases" },
        {
          audio_id: "s2",
          section_index: 1,
          section_type: "natural_speed",
          title: "Natural Speed",
        },
      ],
    };

    it("tucks Regenerate and Downloads into a closed details", () => {
      const { container } = render(Page, {
        props: { data: { curriculum, lesson, audio: audioWithSections, transcript } },
      });
      const tools = container.querySelector<HTMLDetailsElement>("details.tools-card");
      expect(tools).toBeTruthy();
      expect(tools!.open).toBe(false);
      expect(tools!.textContent).toContain("Regenerate Day 1");
      expect(tools!.textContent).toContain("Download All Sections");
      expect(tools!.textContent).toContain("Key Phrases");
      expect(tools!.textContent).toContain("Natural Speed");
    });

    it("download links point at the zip and per-section audio endpoints", () => {
      const { container } = render(Page, {
        props: { data: { curriculum, lesson, audio: audioWithSections, transcript } },
      });
      const all = container.querySelector<HTMLAnchorElement>(".download-all-btn")!;
      expect(all.getAttribute("href")).toBe("/api/audio/lesson/l1/zip");
      const sections = container.querySelectorAll<HTMLAnchorElement>(".section-dl-btn");
      expect(sections.length).toBe(2);
      expect(sections[0].getAttribute("href")).toBe("/api/audio/s1");
    });

    it("offers no download links when the lesson has no audio", () => {
      const { container, queryByText } = render(Page, {
        props: { data: { curriculum, lesson, audio: null, transcript: null } },
      });
      expect(container.querySelector("details.tools-card")).toBeTruthy();
      expect(queryByText("Download All Sections")).toBeFalsy();
    });

    it("shows a help toggle that reveals the regen explanation on click", async () => {
      const { container, getByText } = render(Page, {
        props: { data: { curriculum, lesson, audio: null, transcript: null } },
      });
      const toggle = container.querySelector<HTMLButtonElement>(".help-toggle")!;
      expect(toggle).toBeTruthy();
      expect(toggle.getAttribute("aria-label")).toBe("What does regenerate do?");
      expect(toggle.getAttribute("aria-expanded")).toBe("false");
      expect(container.querySelector(".help-panel")).toBeFalsy();

      await fireEvent.click(toggle);
      expect(toggle.getAttribute("aria-expanded")).toBe("true");
      expect(getByText(/Regenerating rewrites/)).toBeTruthy();
    });
  });

  // The closed fold's data slowed every lesson's transcript five-fold (tunatale-xnv9.19).
  describe("what the closed tools fold asks for", () => {
    const withSections = {
      audio_id: "a1",
      lesson_id: "l1",
      sections: [
        { audio_id: "s1", section_index: 0, section_type: "key_phrases", title: "Key Phrases" },
      ],
    };
    const other = { ...lesson, id: "l2" };
    const props = (l = lesson, a: unknown = { ...withSections, lesson_id: l.id }) =>
      ({ data: { curriculum, lesson: l, audio: a, transcript } }) as never;
    const asked = () => [
      vi.mocked(pipelineStore.start).mock.calls.length,
      vi.mocked(api.estimateLessonRerender).mock.calls.length,
      vi.mocked(api.getRateLimit).mock.calls.length,
    ];

    it("asks for nothing while it stays closed, on a lesson with audio", () => {
      render(Page, { props: props() });
      expect(asked()).toEqual([0, 0, 0]);
    });

    it("asks once when it opens, and not again when it closes and opens", async () => {
      const { container } = render(Page, { props: props() });
      await toggle(container, true);
      expect(asked()).toEqual([1, 1, 1]);
      await toggle(container, false);
      await toggle(container, true);
      expect(asked()).toEqual([1, 1, 1]);
      expect(pipelineStore.stop).not.toHaveBeenCalled();
    });

    it("left open, asks for the next lesson's price once; closed, for nothing", async () => {
      const { container, rerender } = render(Page, { props: props() });
      await toggle(container, true);
      await rerender(props(other));
      expect(vi.mocked(api.estimateLessonRerender).mock.calls.map(([id]) => id)).toEqual([
        "l1",
        "l2",
      ]);
      await toggle(container, false);
      await rerender(props({ ...lesson, id: "l3" }));
      expect(api.estimateLessonRerender).toHaveBeenCalledTimes(2);
      expect(pipelineStore.stop).toHaveBeenCalled();
    });

    it("follows a render without the fold while the lesson has no audio, asked for once", async () => {
      const { rerender } = render(Page, { props: props(lesson, null) });
      await rerender(props({ ...lesson }, null)); // the same lesson, handed over again
      expect(asked()).toEqual([1, 0, 0]);
    });

    it("goes on following a regeneration after the fold is closed", async () => {
      mockRegenerateDay.mockResolvedValue({ status: "queued" });
      const { container, getByText } = render(Page, { props: props() });
      await fireEvent.click(getByText("Regenerate Day 1"));
      await fireEvent.click(await screen.findByRole("button", { name: "Confirm" }));
      await waitFor(() => expect(mockRegenerateDay).toHaveBeenCalled());
      await toggle(container, false);
      expect(pipelineStore.start).toHaveBeenCalled();
      expect(pipelineStore.stop).not.toHaveBeenCalled();
    });
  });

  describe("pipeline integration", () => {
    it("starts pipeline on mount with curriculum id", () => {
      render(Page, {
        props: { data: { curriculum, lesson, audio: null, transcript: null } },
      });
      expect(pipelineStore.start).toHaveBeenCalledWith("cid-1");
    });

    it("stops pipeline via effect cleanup on unmount", () => {
      const { unmount } = render(Page, {
        props: { data: { curriculum, lesson, audio: null, transcript: null } },
      });
      unmount();
      expect(pipelineStore.stop).toHaveBeenCalled();
    });

    it("shows pipeline state badge when this day is in the pipeline", () => {
      (pipelineStore as any).status = {
        active: true,
        days: [
          {
            day: 1,
            state: "rendering",
            lesson_id: null,
            has_audio: false,
            error: null,
            retryable: null,
            detail: null,
          },
        ],
      };
      const { container } = render(Page, {
        props: { data: { curriculum, lesson, audio: null, transcript: null } },
      });
      expect(container.querySelector(".pipeline-state")?.textContent).toContain("rendering");
    });

    it("does not show pipeline badge when pipeline is inactive", () => {
      (pipelineStore as any).status = { active: false, days: [] };
      const { container } = render(Page, {
        props: { data: { curriculum, lesson, audio: null, transcript: null } },
      });
      expect(container.querySelector(".pipeline-state")).toBeFalsy();
    });

    it("fetches audio when pipeline day is ready and audio is null", async () => {
      mockGetLessonAudio.mockResolvedValue(audio);
      (pipelineStore as any).status = {
        active: true,
        days: [
          {
            day: 1,
            state: "ready",
            has_audio: true,
            lesson_id: null,
            error: null,
            retryable: null,
            detail: null,
          },
        ],
      };
      const { container } = render(Page, {
        props: { data: { curriculum, lesson, audio: null, transcript: null } },
      });
      await waitFor(() => {
        expect(mockGetLessonAudio).toHaveBeenCalledWith("l1");
      });
      await waitFor(() => {
        expect(container.querySelector(".player")).toBeTruthy();
      });
    });

    it("does not refetch audio on repeated ready polls", async () => {
      mockGetLessonAudio.mockResolvedValue(audio);
      (pipelineStore as any).status = {
        active: true,
        days: [
          {
            day: 1,
            state: "ready",
            has_audio: true,
            lesson_id: null,
            error: null,
            retryable: null,
            detail: null,
          },
        ],
      };
      render(Page, {
        props: { data: { curriculum, lesson, audio: null, transcript: null } },
      });
      await waitFor(() => {
        expect(mockGetLessonAudio).toHaveBeenCalledTimes(1);
      });
      // After the fetch resolves, audio is set. The effect could re-run because
      // audio is a tracked dependency — must not call getLessonAudio again.
      await waitFor(() => {
        expect(mockGetLessonAudio).toHaveBeenCalledTimes(1);
      });
    });

    it("does not fetch audio when a different day is in the pipeline", () => {
      (pipelineStore as any).status = {
        active: true,
        days: [
          {
            day: 2,
            state: "ready",
            has_audio: true,
            lesson_id: null,
            error: null,
            retryable: null,
            detail: null,
          },
        ],
      };
      render(Page, {
        props: { data: { curriculum, lesson, audio: null, transcript: null } },
      });
      expect(mockGetLessonAudio).not.toHaveBeenCalled();
    });

    it("surfaces error when getLessonAudio fails", async () => {
      mockGetLessonAudio.mockRejectedValue(new Error("audio fetch failed"));
      (pipelineStore as any).status = {
        active: true,
        days: [
          {
            day: 1,
            state: "ready",
            has_audio: true,
            lesson_id: null,
            error: null,
            retryable: null,
            detail: null,
          },
        ],
      };
      const { findByText } = render(Page, {
        props: { data: { curriculum, lesson, audio: null, transcript: null } },
      });
      expect(await findByText("audio fetch failed")).toBeTruthy();
      expect(mockGetLessonAudio).toHaveBeenCalledTimes(1);
    });

    it("surfaces a non-Error getLessonAudio rejection as text", async () => {
      mockGetLessonAudio.mockRejectedValue("audio string error");
      (pipelineStore as any).status = {
        active: true,
        days: [
          {
            day: 1,
            state: "ready",
            has_audio: true,
            lesson_id: null,
            error: null,
            retryable: null,
            detail: null,
          },
        ],
      };
      const { findByText } = render(Page, {
        props: { data: { curriculum, lesson, audio: null, transcript: null } },
      });
      expect(await findByText("audio string error")).toBeTruthy();
    });
  });

  describe("lesson source panel", () => {
    it("renders a collapsed LessonSourcePanel inside the tools card", () => {
      const { container } = render(Page, {
        props: { data: { curriculum, lesson, audio, transcript } },
      });
      const toolsCard = container.querySelector("details.tools-card");
      expect(toolsCard).toBeTruthy();
      const sourcePanel = toolsCard!.querySelector<HTMLDetailsElement>(
        "details.lesson-source-panel",
      );
      expect(sourcePanel).toBeTruthy();
      expect(sourcePanel!.textContent).toContain("Edit Source");
      expect(sourcePanel!.open).toBe(false);
    });

    it("imports story through LessonSourcePanel and navigates to the new lesson", async () => {
      mockGetStorySource.mockResolvedValue({
        curriculum_id: "cid-1",
        day: 1,
        story: { title: "Kavarna" },
      });
      mockImportStory.mockResolvedValue({
        id: "new-l1",
        title: "Day 1 v2",
        sections: [],
      });

      const { container } = render(Page, {
        props: { data: { curriculum, lesson, audio: null, transcript: null } },
      });

      const sourceSummary = container.querySelector(
        "details.lesson-source-panel summary",
      ) as HTMLElement;
      await fireEvent.click(sourceSummary);

      await waitFor(() => {
        expect(container.querySelector('[data-testid="copy-json"]')).toBeTruthy();
      });

      const textarea = container.querySelector(
        "details.lesson-source-panel textarea",
      ) as HTMLElement;
      await fireEvent.input(textarea, {
        target: { value: JSON.stringify({ title: "Kavarna v2" }) },
      });

      const importBtn = container.querySelector('[data-testid="import-btn"]') as HTMLElement;
      await fireEvent.click(importBtn);

      await waitFor(() => {
        expect(mockGoto).toHaveBeenCalledWith("/c/cid-1/l/new-l1");
      });
    });
  });

  describe("delete day (Lesson tools)", () => {
    it("renders a Delete day N button", () => {
      const { getByText } = render(Page, {
        props: { data: { curriculum, lesson, audio, transcript } },
      });
      expect(getByText("Delete day 1")).toBeTruthy();
    });

    it("labels the buttons by plan position, not by the lesson's day key", async () => {
      // Day 1 was deleted: this lesson is keyed day 3 but is the plan's day 2.
      const gappy = {
        curriculum: {
          ...curriculum,
          days: [
            { ...curriculum.days[0], day: 2, position: 1 },
            { ...curriculum.days[0], day: 3, position: 2 },
          ],
        },
        lesson: { ...lesson, day: 3 },
        audio,
        transcript,
      };
      const { getByText, queryByText } = render(Page, { props: { data: gappy } });
      expect(getByText("Delete day 2")).toBeTruthy();
      expect(getByText("Regenerate Day 2")).toBeTruthy();
      expect(queryByText("Delete day 3")).toBeNull();
    });

    it("falls back to the day key when the day is no longer in the plan", async () => {
      const orphaned = {
        curriculum: { ...curriculum, days: [] },
        lesson: { ...lesson, day: 9 },
        audio,
        transcript,
      };
      const { getByText } = render(Page, { props: { data: orphaned } });
      expect(getByText("Delete day 9")).toBeTruthy();
    });

    it("requires a second click to confirm before deleting", async () => {
      const { getByText } = render(Page, {
        props: { data: { curriculum, lesson, audio, transcript } },
      });
      const btn = getByText("Delete day 1");
      await fireEvent.click(btn);
      expect(getByText("Confirm delete")).toBeTruthy();
      expect(mockDeleteCurriculumDay).not.toHaveBeenCalled();
    });

    it("deletes the day and navigates to the curriculum on the second click", async () => {
      mockDeleteCurriculumDay.mockResolvedValue({ deleted_day: 1, days: 0 });
      const { getByText } = render(Page, {
        props: { data: { curriculum, lesson, audio, transcript } },
      });
      await fireEvent.click(getByText("Delete day 1"));
      await fireEvent.click(getByText("Confirm delete"));

      await waitFor(() => {
        expect(mockDeleteCurriculumDay).toHaveBeenCalledWith("cid-1", 1);
        expect(mockGoto).toHaveBeenCalledWith("/c/cid-1");
      });
    });

    it("resets the confirm state on blur without deleting", async () => {
      const { getByText } = render(Page, {
        props: { data: { curriculum, lesson, audio, transcript } },
      });
      const btn = getByText("Delete day 1");
      await fireEvent.click(btn);
      expect(getByText("Confirm delete")).toBeTruthy();

      await fireEvent.blur(getByText("Confirm delete"));
      expect(getByText("Delete day 1")).toBeTruthy();
      expect(mockDeleteCurriculumDay).not.toHaveBeenCalled();
    });

    it("shows an error and does not navigate when deletion fails", async () => {
      mockDeleteCurriculumDay.mockRejectedValue(new Error("delete failed"));
      const { getByText, findByText } = render(Page, {
        props: { data: { curriculum, lesson, audio, transcript } },
      });
      await fireEvent.click(getByText("Delete day 1"));
      await fireEvent.click(getByText("Confirm delete"));

      expect(await findByText("delete failed")).toBeTruthy();
      expect(mockGoto).not.toHaveBeenCalled();
    });

    it("shows a non-Error deletion rejection as text", async () => {
      mockDeleteCurriculumDay.mockRejectedValue("delete string error");
      const { getByText, findByText } = render(Page, {
        props: { data: { curriculum, lesson, audio, transcript } },
      });
      await fireEvent.click(getByText("Delete day 1"));
      await fireEvent.click(getByText("Confirm delete"));

      expect(await findByText("delete string error")).toBeTruthy();
      expect(mockGoto).not.toHaveBeenCalled();
    });
  });

  describe("regenerate button", () => {
    /** Build a one-day pipeline status for day 1 with the given overrides. */
    function dayStatus(overrides: Record<string, unknown>) {
      return {
        active: true,
        days: [
          {
            day: 1,
            state: "generating",
            lesson_id: null,
            has_audio: false,
            error: null,
            retryable: null,
            detail: null,
            ...overrides,
          },
        ],
      };
    }

    it("renders a Regenerate button", () => {
      const { getByText } = render(Page, {
        props: { data: { curriculum, lesson, audio, transcript } },
      });
      expect(getByText("Regenerate Day 1")).toBeTruthy();
    });

    it("routes regeneration through the pipeline and navigates once the new lesson is ready", async () => {
      mockRegenerateDay.mockResolvedValue({ status: "queued" });
      (pipelineStore as any).status = dayStatus({
        state: "ready",
        lesson_id: "l1-new",
        has_audio: true,
      });

      const { getByText } = render(Page, {
        props: { data: { curriculum, lesson, audio, transcript } },
      });
      await fireEvent.click(getByText("Regenerate Day 1"));
      await fireEvent.click(await screen.findByRole("button", { name: "Confirm" }));

      await waitFor(() => {
        expect(mockRegenerateDay).toHaveBeenCalledWith("cid-1", 1, "WIDER");
        expect(mockGoto).toHaveBeenCalledWith("/c/cid-1/l/l1-new");
      });
    });

    it("does nothing when the confirmation is cancelled", async () => {
      const { getByText } = render(Page, {
        props: { data: { curriculum, lesson, audio, transcript } },
      });
      await fireEvent.click(getByText("Regenerate Day 1"));
      await fireEvent.click(await screen.findByRole("button", { name: "Cancel" }));

      expect(mockRegenerateDay).not.toHaveBeenCalled();
      expect(mockGoto).not.toHaveBeenCalled();
    });

    it("does not navigate while the day is still generating", async () => {
      mockRegenerateDay.mockResolvedValue({ status: "queued" });
      (pipelineStore as any).status = dayStatus({ state: "generating", lesson_id: null });

      const { getByText } = render(Page, {
        props: { data: { curriculum, lesson, audio, transcript } },
      });
      await fireEvent.click(getByText("Regenerate Day 1"));
      await fireEvent.click(await screen.findByRole("button", { name: "Confirm" }));

      await waitFor(() => expect(mockRegenerateDay).toHaveBeenCalled());
      expect(mockGoto).not.toHaveBeenCalled();
    });

    it("does not navigate when the ready lesson id equals the current lesson", async () => {
      mockRegenerateDay.mockResolvedValue({ status: "queued" });
      (pipelineStore as any).status = dayStatus({
        state: "ready",
        lesson_id: "l1",
        has_audio: true,
      });

      const { getByText } = render(Page, {
        props: { data: { curriculum, lesson, audio, transcript } },
      });
      await fireEvent.click(getByText("Regenerate Day 1"));
      await fireEvent.click(await screen.findByRole("button", { name: "Confirm" }));

      await waitFor(() => expect(mockRegenerateDay).toHaveBeenCalled());
      expect(mockGoto).not.toHaveBeenCalled();
    });

    it("does not navigate when the ready record has no lesson id", async () => {
      mockRegenerateDay.mockResolvedValue({ status: "queued" });
      (pipelineStore as any).status = dayStatus({
        state: "ready",
        lesson_id: null,
        has_audio: true,
      });

      const { getByText } = render(Page, {
        props: { data: { curriculum, lesson, audio, transcript } },
      });
      await fireEvent.click(getByText("Regenerate Day 1"));
      await fireEvent.click(await screen.findByRole("button", { name: "Confirm" }));

      await waitFor(() => expect(mockRegenerateDay).toHaveBeenCalled());
      expect(mockGoto).not.toHaveBeenCalled();
    });

    it("does not navigate when there is no pipeline record for the day", async () => {
      mockRegenerateDay.mockResolvedValue({ status: "queued" });
      (pipelineStore as any).status = { active: true, days: [] };

      const { getByText } = render(Page, {
        props: { data: { curriculum, lesson, audio, transcript } },
      });
      await fireEvent.click(getByText("Regenerate Day 1"));
      await fireEvent.click(await screen.findByRole("button", { name: "Confirm" }));

      await waitFor(() => expect(mockRegenerateDay).toHaveBeenCalled());
      expect(mockGoto).not.toHaveBeenCalled();
    });

    it("shows an error and re-enables the button when the regenerate request fails", async () => {
      mockRegenerateDay.mockRejectedValue(new Error("regenerate failed"));

      const { getByText, findByText } = render(Page, {
        props: { data: { curriculum, lesson, audio, transcript } },
      });
      await fireEvent.click(getByText("Regenerate Day 1"));
      await fireEvent.click(await screen.findByRole("button", { name: "Confirm" }));

      expect(await findByText("regenerate failed")).toBeTruthy();
      expect(mockGoto).not.toHaveBeenCalled();
      // Flag cleared → button back to its idle label.
      expect(getByText("Regenerate Day 1")).toBeTruthy();
    });

    it("shows a stringified error when the regenerate request throws a non-Error", async () => {
      mockRegenerateDay.mockRejectedValue("plain regen error");

      const { getByText, findByText } = render(Page, {
        props: { data: { curriculum, lesson, audio, transcript } },
      });
      await fireEvent.click(getByText("Regenerate Day 1"));
      await fireEvent.click(await screen.findByRole("button", { name: "Confirm" }));

      expect(await findByText("plain regen error")).toBeTruthy();
    });

    it("clears the regenerating flag when the day fails", async () => {
      mockRegenerateDay.mockResolvedValue({ status: "queued" });
      (pipelineStore as any).status = dayStatus({
        active: false,
        state: "failed",
        error: "Groq returned 429 Too Many Requests (retry after 37s)",
        retryable: true,
      });

      const { getByText } = render(Page, {
        props: { data: { curriculum, lesson, audio, transcript } },
      });
      await fireEvent.click(getByText("Regenerate Day 1"));
      await fireEvent.click(await screen.findByRole("button", { name: "Confirm" }));

      // Follow-effect resets the flag on failure → button re-enabled, no nav.
      await waitFor(() => expect(mockRegenerateDay).toHaveBeenCalled());
      expect(mockGoto).not.toHaveBeenCalled();
      expect(getByText("Regenerate Day 1")).toBeTruthy();
    });
  });

  describe("regenerate status line", () => {
    function dayStatus(overrides: Record<string, unknown>) {
      return {
        active: true,
        days: [
          {
            day: 1,
            state: "generating",
            lesson_id: null,
            has_audio: false,
            error: null,
            retryable: null,
            detail: null,
            ...overrides,
          },
        ],
      };
    }

    it("shows a colored state pill and the rate-limit detail while regenerating", async () => {
      mockRegenerateDay.mockResolvedValue({ status: "queued" });
      (pipelineStore as any).status = dayStatus({
        state: "rendering",
        detail: "waiting 37s for rate-limit window (attempt 2/4)",
      });

      const { getByText, getByTestId, findByTestId } = render(Page, {
        props: { data: { curriculum, lesson, audio, transcript } },
      });
      await fireEvent.click(getByText("Regenerate Day 1"));
      await fireEvent.click(await screen.findByRole("button", { name: "Confirm" }));

      const status = await findByTestId("regen-status");
      // State renders as a styled pill (not bare text), message alongside it.
      const pill = status.querySelector(".pipeline-state");
      expect(pill?.textContent).toBe("rendering");
      expect(pill?.classList.contains("state-rendering")).toBe(true);
      expect(getByTestId("regen-detail").textContent).toContain(
        "waiting 37s for rate-limit window",
      );
    });

    it("shows the state pill with no detail line when there is no detail while regenerating", async () => {
      mockRegenerateDay.mockResolvedValue({ status: "queued" });
      (pipelineStore as any).status = dayStatus({ state: "generating", detail: null });

      const { getByText, findByTestId, queryByTestId } = render(Page, {
        props: { data: { curriculum, lesson, audio, transcript } },
      });
      await fireEvent.click(getByText("Regenerate Day 1"));
      await fireEvent.click(await screen.findByRole("button", { name: "Confirm" }));

      const status = await findByTestId("regen-status");
      expect(status.querySelector(".pipeline-state")?.textContent).toBe("generating");
      expect(queryByTestId("regen-detail")).toBeNull();
    });

    it("shows a failed pill and the sticky error text when the day has failed", () => {
      (pipelineStore as any).status = dayStatus({
        state: "failed",
        error: "Groq returned HTTP 401",
      });

      const { getByTestId } = render(Page, {
        props: { data: { curriculum, lesson, audio, transcript } },
      });
      const pill = getByTestId("regen-status").querySelector(".pipeline-state");
      expect(pill?.textContent).toBe("failed");
      expect(pill?.classList.contains("state-failed")).toBe(true);
      expect(getByTestId("regen-detail").textContent).toBe(
        "Last regeneration failed: Groq returned HTTP 401",
      );
    });

    it("shows a generic failure message when a failed day carries no error", () => {
      (pipelineStore as any).status = dayStatus({ state: "failed", error: null });

      const { getByTestId } = render(Page, {
        props: { data: { curriculum, lesson, audio, transcript } },
      });
      expect(getByTestId("regen-detail").textContent).toBe(
        "Last regeneration failed: Regeneration failed",
      );
    });

    it("shows no status line for a healthy day when not regenerating", () => {
      (pipelineStore as any).status = dayStatus({
        state: "ready",
        lesson_id: "l1",
        has_audio: true,
      });

      const { queryByTestId } = render(Page, {
        props: { data: { curriculum, lesson, audio, transcript } },
      });
      expect(queryByTestId("regen-status")).toBeNull();
    });
  });
});

describe("review coverage readout (bd tunatale-37xv)", () => {
  function renderWith(
    reviewFields: Partial<{ review_requested: string[]; review_used: string[] }>,
  ) {
    return render(Page, {
      props: {
        data: { curriculum, lesson: { ...lesson, ...reviewFields }, audio, transcript },
      },
    });
  }

  it("names the words the story reused, not just a count", () => {
    // These are the words the learner is closest to forgetting. Seeing them
    // named is itself a review; a bare "9 of 12" throws that away.
    const { getByTestId } = renderWith({
      review_requested: ["oppføre", "uansett", "derimot"],
      review_used: ["oppføre", "derimot"],
    });
    const readout = getByTestId("review-coverage").textContent ?? "";
    expect(readout).toMatch(/2 of 3/);
    expect(readout).toContain("oppføre");
    expect(readout).toContain("derimot");
  });

  it("says nothing at all when nothing was requested", () => {
    // Most lessons early in a curriculum request nothing, and an imported lesson
    // with no recorded request is UNMEASURABLE (bd tunatale-g4c9) rather than
    // bad. Rendering "0 of 0" on those would put a permanent zero on the page.
    const { queryByTestId } = renderWith({ review_requested: [], review_used: [] });
    expect(queryByTestId("review-coverage")).toBeNull();
  });

  it("survives a lesson saved before the meter existed", () => {
    const { queryByTestId } = renderWith({});
    expect(queryByTestId("review-coverage")).toBeNull();
  });

  it("counts a missing review_used as none reused", () => {
    const { getByTestId } = renderWith({ review_requested: ["a", "b"] });
    expect(getByTestId("review-coverage").textContent ?? "").toMatch(/0 of 2/);
  });

  it("does not style a low number as a failure", async () => {
    // At NATURAL pressure the prompt tells the model that using none of them is
    // a correct answer — measured live, 1 of 12. Reading this as a grade would
    // push a user toward INSISTENT for entirely the wrong reason.
    const { getByTestId } = renderWith({
      review_requested: ["a", "b", "c", "d"],
      review_used: ["a"],
    });
    const el = getByTestId("review-coverage");
    expect(el.className).not.toMatch(/error|warn|danger|bad/i);
    expect(el.textContent ?? "").not.toMatch(/only|failed|missed|poor/i);
  });
});

describe("a lesson that lost its glosses says so", () => {
  // The gloss pass degrades silently by design — it keeps an expensive story
  // rather than 502ing — so a lesson that ships with zero hover translations
  // must say so on the page, not just in a log line.
  //
  // 0 and null are NOT the same and must not render the same: null/absent means
  // a lesson stored before the count existed, and claiming its glosses are
  // missing would be a fabrication about every old lesson in the store.

  function withCount(n: number | null) {
    return {
      curriculum,
      lesson: { ...lesson, gloss_entry_count: n },
      audio: null,
      transcript,
    };
  }

  it("shows a notice when the count is a measured zero", () => {
    const { getByText } = render(Page, { props: { data: withCount(0) } });
    expect(getByText(/no hover translations/i)).toBeTruthy();
  });

  it("says nothing when the count was never measured", () => {
    const { queryByText } = render(Page, { props: { data: withCount(null) } });
    expect(queryByText(/no hover translations/i)).toBeNull();
  });

  it("says nothing when the glosses are present", () => {
    const { queryByText } = render(Page, { props: { data: withCount(237) } });
    expect(queryByText(/no hover translations/i)).toBeNull();
  });

  // A drill-only lesson (a Wolff practice lesson, a grammar lesson) has no
  // dialogue, so the gloss pass has nothing to gloss and the import stores a
  // count of 0. That zero is "nothing to gloss", not "the pass came back empty":
  // on 2026-11-24 every banner on the live Cebuano instance (19 lessons) was this
  // case, and its "Restore glosses" button offered an LLM call with no input.
  const drillSection = {
    type: "affix_drill",
    phrases: [{ text: "Nia siya dinhi.", role: "answer", language_code: "ceb", voice_id: "v1" }],
  };

  it("says nothing on a drill-only lesson, which has no dialogue to gloss", () => {
    const drillOnly = {
      ...lesson,
      sections: [drillSection],
      key_phrases: [],
      gloss_entry_count: 0,
    };
    const { queryByText } = render(Page, {
      props: { data: { curriculum, lesson: drillOnly, audio: null, transcript } },
    });
    expect(queryByText(/no hover translations/i)).toBeNull();
  });

  it("still warns on a story lesson that ends with a drill and lost its glosses", () => {
    // The guard is "drill ONLY", not "has a drill": a story that ends in a drill
    // has dialogue, so its measured zero is a real loss.
    const storyWithDrill = {
      ...lesson,
      sections: [...lesson.sections, drillSection],
      gloss_entry_count: 0,
    };
    const { getByText } = render(Page, {
      props: { data: { curriculum, lesson: storyWithDrill, audio: null, transcript } },
    });
    expect(getByText(/no hover translations/i)).toBeTruthy();
  });

  it("says nothing when the count field is absent entirely", () => {
    // A lesson stored before the count existed carries no field at all — the
    // page fixture's default. It must render exactly like null: no fabrication.
    const { queryByText } = render(Page, {
      props: { data: { curriculum, lesson, audio: null, transcript } },
    });
    expect(queryByText(/no hover translations/i)).toBeNull();
  });
});

describe("repairing a lesson that lost its glosses", () => {
  // The repair action appears only when there is something to repair — a
  // measured zero. It must NOT appear for a lesson that was never measured
  // (null/absent), because offering to "restore" glosses nobody established
  // were missing invites a pointless LLM call on every pre-existing lesson.

  function withCount(n: number | null) {
    return {
      curriculum,
      lesson: { ...lesson, gloss_entry_count: n },
      audio: null,
      transcript,
    };
  }

  it("offers the repair when the count is a measured zero", () => {
    const { getByRole } = render(Page, { props: { data: withCount(0) } });
    expect(getByRole("button", { name: /restore glosses/i })).toBeTruthy();
  });

  it("offers it IN a warning banner, not tucked into the tools card", () => {
    // 2026-09-29: the notice was a muted grey line under the title and the fix
    // lived in the collapsed tools card, so a lesson could go a month with no
    // hovers unnoticed. One shared banner (the LLM-failure one's look) carries
    // both the message and the repair.
    const { getByRole, container } = render(Page, { props: { data: withCount(0) } });
    const banner = getByRole("status");
    expect(banner.classList.contains("banner-warning")).toBe(true);
    expect(banner.textContent).toMatch(/no hover translations/i);
    expect(banner.contains(getByRole("button", { name: /restore glosses/i }))).toBe(true);
    expect(container.querySelector(".tools-card")!.textContent).not.toMatch(/restore glosses/i);
  });

  it("does not offer it when the count was never measured", () => {
    const { queryByRole } = render(Page, { props: { data: withCount(null) } });
    expect(queryByRole("button", { name: /restore glosses/i })).toBeNull();
  });

  it("does not offer it when the glosses are present", () => {
    const { queryByRole } = render(Page, { props: { data: withCount(237) } });
    expect(queryByRole("button", { name: /restore glosses/i })).toBeNull();
  });

  it("re-glosses THIS lesson, without rewriting its dialogue", async () => {
    mockReglossLesson.mockResolvedValue({ id: "l1", gloss_entry_count: 237, warnings: [] });
    const { getByRole } = render(Page, { props: { data: withCount(0) } });

    await fireEvent.click(getByRole("button", { name: /restore glosses/i }));

    expect(mockReglossLesson).toHaveBeenCalledWith("l1");
    // The distinction that matters: a rewrite would replace the text the user
    // already has, which is not what "my hovers are missing" asks for.
    expect(mockRegenerateDay).not.toHaveBeenCalled();
    // And the transcript is re-read so the newly glossed dialogue shows up.
    await waitFor(() => expect(mockGetTranscript).toHaveBeenCalledWith("l1"));
  });

  it("shows the in-flight label and disables the button while re-glossing", async () => {
    let release!: (value: { id: string; gloss_entry_count: number; warnings: string[] }) => void;
    mockReglossLesson.mockReturnValue(
      new Promise<{ id: string; gloss_entry_count: number; warnings: string[] }>((resolve) => {
        release = resolve;
      }),
    );
    mockGetTranscript.mockResolvedValue(transcript);
    const { getByRole } = render(Page, { props: { data: withCount(0) } });

    await fireEvent.click(getByRole("button", { name: /restore glosses/i }));

    // In flight: the label swaps to "Restoring…" and the button locks.
    await waitFor(() => expect(getByRole("button", { name: /restoring/i })).toBeTruthy());
    expect((getByRole("button", { name: /restoring/i }) as HTMLButtonElement).disabled).toBe(true);

    release({ id: "l1", gloss_entry_count: 237, warnings: [] });
    // Back to idle ("Restore glosses", enabled) once the repair lands.
    await waitFor(() => {
      const button = getByRole("button", { name: /restore glosses/i }) as HTMLButtonElement;
      expect(button).toBeTruthy();
      expect(button.disabled).toBe(false);
    });
  });

  it("survives the transcript refetch failing after a successful re-gloss", async () => {
    // Two independent calls: the repair succeeded and is persisted server-side,
    // so a failed refetch must not surface as a failed repair. The page keeps
    // rendering with no transcript rather than throwing.
    mockReglossLesson.mockResolvedValue({ id: "l1", gloss_entry_count: 237, warnings: [] });
    mockGetTranscript.mockRejectedValue(new Error("transcript 500"));
    const { getByRole, queryByText } = render(Page, { props: { data: withCount(0) } });

    await fireEvent.click(getByRole("button", { name: /restore glosses/i }));

    await waitFor(() => expect(mockReglossLesson).toHaveBeenCalledWith("l1"));
    expect(queryByText("transcript 500")).toBeNull();
  });

  it("surfaces a failure instead of silently leaving the lesson unglossed", async () => {
    // The whole epic is about a gloss loss that reported nothing. A repair that
    // fails quietly would be the same bug wearing a button.
    mockReglossLesson.mockRejectedValue(new Error("Groq is rate limited"));
    const { getByRole, findByText } = render(Page, { props: { data: withCount(0) } });

    await fireEvent.click(getByRole("button", { name: /restore glosses/i }));

    expect(await findByText("Groq is rate limited")).toBeTruthy();
    // Flag cleared → button back to its idle label, ready for a retry.
    await waitFor(() => expect(getByRole("button", { name: /restore glosses/i })).toBeTruthy());
  });

  it("surfaces a non-Error regloss rejection as text", async () => {
    mockReglossLesson.mockRejectedValue("regloss string error");
    const { getByRole, findByText } = render(Page, { props: { data: withCount(0) } });

    await fireEvent.click(getByRole("button", { name: /restore glosses/i }));

    expect(await findByText("regloss string error")).toBeTruthy();
  });
});

// Re-render audio from the tools (bd tunatale-9paa). The component's own
// behaviour is pinned in RerenderAudio.test.ts; these pin the page's side: it is
// offered only when there is audio to re-render, it names THIS lesson, and the
// new audio and its cues replace the old ones on screen.
describe("re-render audio in the lesson tools", () => {
  const rendered = (sectionAudioId: string) => ({
    audio_id: "a1",
    lesson_id: "l1",
    sections: [
      {
        audio_id: sectionAudioId,
        section_index: 0,
        section_type: "key_phrases",
        title: "Key Phrases",
      },
      { audio_id: "s2", section_index: 1, section_type: "natural_speed", title: "Natural Speed" },
    ],
  });
  const mockEstimate = vi.mocked(api.estimateLessonRerender);
  const mockRerender = vi.mocked(api.rerenderLesson);

  it("offers the lesson's sections and prices the whole lesson", async () => {
    render(Page, { props: { data: { curriculum, lesson, audio: rendered("s1"), transcript } } });
    await toggle(document.body, true);

    expect(screen.getByRole("checkbox", { name: "Key Phrases" })).toBeTruthy();
    expect(screen.getByRole("checkbox", { name: "Natural Speed" })).toBeTruthy();
    await waitFor(() => expect(mockEstimate).toHaveBeenCalledWith("l1", null));
  });

  it("is not offered before the lesson has audio: Render Audio is the way in", async () => {
    render(Page, { props: { data: { curriculum, lesson, audio: null, transcript: null } } });
    await toggle(document.body, true);

    expect(screen.queryByText("Re-render audio")).toBeNull();
    expect(mockEstimate).not.toHaveBeenCalled();
  });

  it("re-renders the chosen sections, then shows the new audio and its cues", async () => {
    mockRerender.mockResolvedValue(rendered("s9") as never);
    const fresh = { ...transcript, lesson_id: "l1" } as TranscriptData;
    mockGetTranscript.mockResolvedValue(fresh);
    const { container } = render(Page, {
      props: { data: { curriculum, lesson, audio: rendered("s1"), transcript } },
    });
    await toggle(container, true);

    await fireEvent.click(screen.getByRole("checkbox", { name: "Key Phrases" }));
    await fireEvent.click(screen.getByRole("button", { name: /re-render 1 section/i }));

    expect(mockRerender).toHaveBeenCalledWith("l1", ["natural_speed"]);
    // The downloads follow the new rows: s1 was replaced by s9.
    await waitFor(() =>
      expect(
        container.querySelector<HTMLAnchorElement>(".section-dl-btn")!.getAttribute("href"),
      ).toBe("/api/audio/s9"),
    );
    // Cue timings moved with the re-rendered section, so the transcript is re-read.
    expect(mockGetTranscript).toHaveBeenCalledWith("l1");
  });

  it("a render that lands after navigating to another lesson does not paint over it", async () => {
    let finish!: (a: never) => void;
    mockRerender.mockReturnValue(new Promise((r) => (finish = r)));
    const { container, rerender } = render(Page, {
      props: { data: { curriculum, lesson, audio: rendered("s1"), transcript } },
    });
    await toggle(container, true);
    await fireEvent.click(screen.getByRole("button", { name: /re-render all sections/i }));

    const lessonB = { ...lesson, id: "l2", title: "Day 2: Fish", day: 2 };
    const audioB = { ...rendered("b1"), lesson_id: "l2" };
    await rerender({ data: { curriculum, lesson: lessonB, audio: audioB, transcript } });
    finish(rendered("s9") as never);
    await new Promise((r) => setTimeout(r, 0));

    expect(
      container.querySelector<HTMLAnchorElement>(".section-dl-btn")!.getAttribute("href"),
    ).toBe("/api/audio/b1");
    expect(mockGetTranscript).not.toHaveBeenCalledWith("l1");
  });

  it("a failed transcript re-read still shows the new audio", async () => {
    mockRerender.mockResolvedValue(rendered("s9") as never);
    mockGetTranscript.mockRejectedValue(new Error("offline"));
    const { container } = render(Page, {
      props: { data: { curriculum, lesson, audio: rendered("s1"), transcript } },
    });

    await toggle(container, true);
    await fireEvent.click(screen.getByRole("button", { name: /re-render all sections/i }));

    await waitFor(() =>
      expect(
        container.querySelector<HTMLAnchorElement>(".section-dl-btn")!.getAttribute("href"),
      ).toBe("/api/audio/s9"),
    );
  });
});
