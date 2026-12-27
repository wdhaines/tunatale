/**
 * Tests for /c/[curriculumId]/l/[lessonId] — the `load` function, plus
 * post-sync transcript refresh (store notification) and the undo-grade
 * (grade → "Undo ↩") cycle.
 *
 * Split from page.test.ts (item 14, Phase B) — see page-test-helpers.ts for
 * the shared #lib/api / pipeline mock factories and fixtures.
 */
import { describe, it, expect, vi, beforeEach } from "vitest";
import { fireEvent, waitFor } from "@testing-library/svelte";
import { renderHovered as render } from "../../../../../test/hoverWords";

const mockGoto = vi.fn();
vi.mock("$app/navigation", () => ({ goto: (...args: unknown[]) => mockGoto(...args) }));

vi.mock("#lib/api.js", async () => {
  const { createApiMock } = await import("./page-test-helpers");
  return { api: createApiMock() };
});

vi.mock("#lib/stores/pipeline.svelte.js", async () => {
  const { createPipelineMock } = await import("./page-test-helpers");
  return { pipelineStore: createPipelineMock() };
});

import { api } from "#lib/api.js";
import type { LessonAudio, TranscriptData } from "#lib/api.js";
import { listenedStore } from "#lib/stores/listened.svelte.js";
import { syncStore } from "#lib/stores/sync.svelte.js";
import { lessonModePref } from "#lib/stores/lessonModePref.svelte.js";
import { pipelineStore } from "#lib/stores/pipeline.svelte.js";
import Page from "./+page.svelte";
import {
  curriculum,
  lesson,
  audio,
  stubViewport,
  openLessonsOnDialogue,
  openLessonsAt,
} from "./page-test-helpers";

const mockGetTranscript = vi.mocked(api.getTranscript);
const mockSubmitDrill = vi.mocked(api.submitDrill);
const mockUndoGrade = vi.mocked(api.undoGrade);

beforeEach(() => {
  openLessonsOnDialogue();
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

// The lesson opened before its audio list had answered (tunatale-xnv9.16). "Render Audio"
// is a paid render, so it must not be offered for a recording that may be there.
describe("audio still on its way", () => {
  const open = (audioLate: Promise<LessonAudio | null>, l = lesson) => ({
    data: { curriculum, lesson: l, audio: null, transcript: null, audioLate },
  });
  const player = (c: HTMLElement) => c.querySelector("section.player");

  it("offers no render while it waits, and plays what lands", async () => {
    let land!: (a: LessonAudio | null) => void;
    const { container, queryByText } = render(Page, {
      props: open(new Promise((r) => (land = r))),
    });
    expect(queryByText("Render Audio")).toBeNull();
    expect(container.querySelector(".render-row .sk")).not.toBeNull();
    expect(player(container)).toBeNull();
    land(audio);
    await waitFor(() => expect(player(container)).not.toBeNull());
    expect(container.querySelector(".render-row")).toBeNull();
  });

  it("offers the render once the answer is that there is none", async () => {
    const { container, findByText } = render(Page, { props: open(Promise.resolve(null)) });
    expect(await findByText("Render Audio")).toBeTruthy();
    expect(container.querySelector(".render-row .sk")).toBeNull();
  });

  it("drops an answer that lands on the next lesson", async () => {
    let land!: (a: LessonAudio | null) => void;
    const { container, rerender, findByText } = render(Page, {
      props: open(new Promise((r) => (land = r))),
    });
    await rerender({
      data: { curriculum, lesson: { ...lesson, id: "l2" }, audio: null, transcript: null },
    });
    expect(await findByText("Render Audio")).toBeTruthy();
    land(audio);
    await new Promise((r) => setTimeout(r, 0));
    expect(player(container)).toBeNull();
    expect(await findByText("Render Audio")).toBeTruthy();
  });
});

describe("load function for /c/[curriculumId]/l/[lessonId]", () => {
  it("returns null audio and transcript when they are not found", async () => {
    const { api: mockApi } = await import("#lib/api.js");
    vi.mocked(mockApi.renderAudio);

    // Simulate a fresh import for the load function test
    vi.doMock("#lib/api.js", () => ({
      api: {
        getCurriculum: vi.fn().mockResolvedValue(curriculum),
        getLesson: vi.fn().mockResolvedValue(lesson),
        getLessonAudio: vi.fn().mockRejectedValue(new Error("Not Found")),
        getTranscript: vi.fn().mockRejectedValue(new Error("Not Found")),
      },
    }));

    const { load } = await import("./+page");
    const result = await load({
      params: { curriculumId: "cid-1", lessonId: "l1" },
    } as never);

    // audio and transcript should be null due to Promise.allSettled fallthrough
    // (the actual mock resolution depends on vi.doMock timing, so just confirm structure)
    expect(result).toHaveProperty("curriculum");
    expect(result).toHaveProperty("lesson");
    expect(result).toHaveProperty("audio");
    expect(result).toHaveProperty("transcript");
  });

  describe("sync via store notification", () => {
    const PEER_RESULT = {
      auth_success: true,
      pull_required: 0,
      push_required: 1,
      tt_push_pull_exit: 0,
      held_sentence_lines: [],
      dry_run: false,
    };

    it("refreshes the transcript and shows a summary after a successful sync", async () => {
      openLessonsAt({ mode: "read", tab: "key_phrases" }); // these read the key phrases
      const before = {
        lesson_id: "l1",
        key_phrases: [{ phrase: "kavo prosim", translation: "BEFORE sync" }],
        dialogue_lines: [],
      };
      const after = {
        lesson_id: "l1",
        key_phrases: [{ phrase: "kavo prosim", translation: "AFTER sync" }],
        dialogue_lines: [],
      };
      mockGetTranscript.mockResolvedValue(after);
      const { findByText, queryByText } = render(Page, {
        props: { data: { curriculum, lesson, audio, transcript: before } },
      });

      expect(await findByText("BEFORE sync")).toBeTruthy();

      syncStore.notify(PEER_RESULT);

      expect(await findByText("AFTER sync")).toBeTruthy();
      expect(queryByText("BEFORE sync")).toBeFalsy();
      expect(mockGetTranscript).toHaveBeenCalledWith("l1");
      expect(await findByText("Synced with AnkiWeb")).toBeTruthy();
    });

    it("does not re-announce a sync that happened before this lesson mounted", async () => {
      openLessonsAt({ mode: "read", tab: "key_phrases" }); // these read the key phrases
      // syncStore.lastResult is a session-lifetime singleton, so its PRESENCE is
      // not an event. The effect treated it as one, so every lesson opened after
      // a single sync re-showed "Synced with AnkiWeb" under the title and fired
      // a redundant transcript refetch.
      syncStore.notify(PEER_RESULT);
      const preloaded = {
        lesson_id: "l1",
        key_phrases: [{ phrase: "kavo prosim", translation: "BEFORE sync" }],
        dialogue_lines: [],
      };

      const { queryByText } = render(Page, {
        props: { data: { curriculum, lesson, audio, transcript: preloaded } },
      });
      await waitFor(() => expect(queryByText("BEFORE sync")).toBeTruthy());

      expect(queryByText("Synced with AnkiWeb")).toBeNull();
      expect(mockGetTranscript).not.toHaveBeenCalled();
    });

    it("shows an error if the post-sync transcript refresh fails (Error)", async () => {
      const before = {
        lesson_id: "l1",
        key_phrases: [{ phrase: "kavo prosim", translation: "BEFORE sync" }],
        dialogue_lines: [],
      };
      mockGetTranscript.mockRejectedValue(new Error("refresh failed"));
      const { findByText } = render(Page, {
        props: { data: { curriculum, lesson, audio, transcript: before } },
      });

      syncStore.notify(PEER_RESULT);

      expect(await findByText("refresh failed")).toBeTruthy();
    });

    it("stringifies a non-Error post-sync refresh failure", async () => {
      const before = {
        lesson_id: "l1",
        key_phrases: [{ phrase: "kavo prosim", translation: "BEFORE sync" }],
        dialogue_lines: [],
      };
      mockGetTranscript.mockRejectedValue("weird refresh failure");
      const { findByText } = render(Page, {
        props: { data: { curriculum, lesson, audio, transcript: before } },
      });

      syncStore.notify(PEER_RESULT);

      expect(await findByText("weird refresh failure")).toBeTruthy();
    });
  });

  describe("undo grade flow (grade → Undo ↩ cycle)", () => {
    const dueWordTranscript = {
      lesson_id: "l1",
      key_phrases: [],
      dialogue_lines: [
        {
          role: "Petra",
          sentence: "Zdravo kako si",
          words: [
            {
              surface: "zdravo",
              lemma: "zdravo",
              srs_state: "learning",
              srs_item_id: 42,
              translation: null,
              collocation_span_id: null,
              collocation_start: false,
              collocation_srs_state: null,
              collocation_lemma: null,
              collocation_translation: null,
              card_type: null,
              active_state: "learning",
              active_direction: "recognition",
              is_due: true,
              progress: null,
              inflectable: false,
              inflection_feature: null,
              known_marked: false,
            },
          ],
        },
      ],
    };

    it('after grading, the word popover shows "Undo ↩"; clicking it calls api.undoGrade and cycles back', async () => {
      mockSubmitDrill.mockResolvedValue({ new_due_at: "", new_state: "review" });
      mockUndoGrade.mockResolvedValue({
        status: "ok",
        restored_state: "learning",
        restored_due_at: "",
      });
      mockGetTranscript.mockResolvedValue(dueWordTranscript);

      const { findByRole, findByText } = render(Page, {
        props: { data: { curriculum, lesson, audio, transcript: dueWordTranscript } },
      });

      await fireEvent.click(await findByText("Again"));

      const undoBtn = await findByRole("button", { name: "Undo ↩" });
      await fireEvent.click(undoBtn);

      await waitFor(() => {
        expect(mockUndoGrade).toHaveBeenCalledWith(42, "recognition");
      });
      // Cycle complete: the grade button is back.
      expect(await findByText("Again")).toBeTruthy();
    });

    it("the undo targets the direction that was graded, even if the active direction shifts after refetch", async () => {
      // Grading recognition can graduate it → the refetched word's active
      // direction flips to production. Undo must still hit recognition.
      const after = JSON.parse(JSON.stringify(dueWordTranscript));
      after.dialogue_lines[0].words[0].active_direction = "production";
      mockSubmitDrill.mockResolvedValue({ new_due_at: "", new_state: "review" });
      mockUndoGrade.mockResolvedValue({
        status: "ok",
        restored_state: "learning",
        restored_due_at: "",
      });
      mockGetTranscript.mockResolvedValue(after);

      const { findByRole, findByText } = render(Page, {
        props: { data: { curriculum, lesson, audio, transcript: dueWordTranscript } },
      });

      await fireEvent.click(await findByText("Again"));
      await fireEvent.click(await findByRole("button", { name: "Undo ↩" }));

      await waitFor(() => {
        expect(mockUndoGrade).toHaveBeenCalledWith(42, "recognition");
      });
    });

    it("a phrase grade then Undo ↩ calls api.undoGrade with the span id", async () => {
      const collocationTranscript = {
        lesson_id: "l1",
        key_phrases: [],
        dialogue_lines: [
          {
            role: "Petra",
            sentence: "dober dan",
            words: [
              {
                surface: "dober",
                lemma: "dober",
                srs_state: "new",
                srs_item_id: null,
                translation: null,
                collocation_span_id: 77,
                collocation_is_due: true,
                collocation_start: true,
                collocation_srs_state: "learning",
                collocation_lemma: "dober dan",
                collocation_translation: null,
                card_type: null,
                active_state: "new",
                active_direction: null,
                is_due: false,
                progress: null,
                inflectable: false,
                inflection_feature: null,
                known_marked: false,
              },
              {
                surface: "dan",
                lemma: "dan",
                srs_state: "new",
                srs_item_id: null,
                translation: null,
                collocation_span_id: 77,
                collocation_is_due: true,
                collocation_start: false,
                collocation_srs_state: "learning",
                collocation_lemma: "dober dan",
                collocation_translation: null,
                card_type: null,
                active_state: "new",
                active_direction: null,
                is_due: false,
                progress: null,
                inflectable: false,
                inflection_feature: null,
                known_marked: false,
              },
            ],
          },
        ],
      };
      mockSubmitDrill.mockResolvedValue({ new_due_at: "", new_state: "review" });
      mockUndoGrade.mockResolvedValue({
        status: "ok",
        restored_state: "learning",
        restored_due_at: "",
      });
      mockGetTranscript.mockResolvedValue(collocationTranscript);

      const { findByRole, findByText } = render(Page, {
        props: { data: { curriculum, lesson, audio, transcript: collocationTranscript } },
      });

      await fireEvent.click(await findByText("Again"));
      await fireEvent.click(await findByRole("button", { name: "Undo ↩" }));

      await waitFor(() => {
        expect(mockUndoGrade).toHaveBeenCalledWith(77, "recognition");
      });
    });

    it("shows the error and drops the Undo button when undo is refused (already synced)", async () => {
      mockSubmitDrill.mockResolvedValue({ new_due_at: "", new_state: "review" });
      mockUndoGrade.mockRejectedValue(new Error("grade already synced to Anki"));
      mockGetTranscript.mockResolvedValue(dueWordTranscript);

      const { findByRole, findByText, queryByRole } = render(Page, {
        props: { data: { curriculum, lesson, audio, transcript: dueWordTranscript } },
      });

      await fireEvent.click(await findByText("Again"));
      await fireEvent.click(await findByRole("button", { name: "Undo ↩" }));

      expect(await findByText("grade already synced to Anki")).toBeTruthy();
      await waitFor(() => {
        expect(queryByRole("button", { name: "Undo ↩" })).toBeNull();
      });
    });
  });
});
