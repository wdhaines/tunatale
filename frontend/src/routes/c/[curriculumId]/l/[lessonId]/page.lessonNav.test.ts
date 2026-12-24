/**
 * Tests for /c/[curriculumId]/l/[lessonId] — the prev/next lesson links in the
 * player header, fed by a client-side fetch of the curriculum's day→lesson map.
 *
 * See page-test-helpers.ts for the shared #lib/api / pipeline mock factories.
 */
import { describe, it, expect, vi, beforeEach } from "vitest";
import { fireEvent, render, waitFor } from "@testing-library/svelte";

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
import type { DayProgress, TranscriptData } from "#lib/api.js";
import { listenedStore } from "#lib/stores/listened.svelte.js";
import { syncStore } from "#lib/stores/sync.svelte.js";
import { lessonModePref } from "#lib/stores/lessonModePref.svelte.js";
import { pipelineStore } from "#lib/stores/pipeline.svelte.js";
import { READY_MS } from "#lib/lessonKeep.js";
import Page from "./+page.svelte";
import {
  curriculum,
  lesson,
  audio,
  transcript,
  stubViewport,
  openLessonsOnDialogue,
  openLessonsAt,
} from "./page-test-helpers";

const mockGetProgress = vi.mocked(api.getCurriculumProgress);
const mockGetTranscript = vi.mocked(api.getTranscript);

beforeEach(() => {
  openLessonsOnDialogue();
  vi.clearAllMocks();
  localStorage.clear();
  sessionStorage.clear();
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

const d = (day: number, position: number, lesson_id: string): DayProgress => ({
  day,
  position,
  lesson_id,
});

// A track-mode lesson: every section carries its own cue manifest, which is what
// turns on the phase/enunciation model and with it hands-free. The default
// `audio` fixture has no sections at all, so the player would render none of it.
function sectionCue(sectionIndex: number, sectionType: string) {
  return {
    index: 0,
    start_ms: 0,
    end_ms: 800,
    section_index: sectionIndex,
    section_type: sectionType,
    phrase_index: 0,
    role: "speaker",
    language_code: "sl",
    text: "Dober dan",
    ref: { kind: "line" as const, target_index: 0 },
  };
}

const trackAudio = {
  audio_id: "a1",
  lesson_id: "l1",
  sections: [
    {
      audio_id: "s0",
      section_index: 0,
      section_type: "key_phrases",
      title: "Key Phrases",
      cues: [sectionCue(0, "key_phrases")],
    },
    {
      audio_id: "s1",
      section_index: 1,
      section_type: "natural_speed",
      title: "Natural Speed",
      cues: [sectionCue(1, "natural_speed")],
    },
    {
      audio_id: "s2",
      section_index: 2,
      section_type: "slow_speed",
      title: "Slow Speed",
      cues: [sectionCue(2, "slow_speed")],
    },
    {
      audio_id: "s3",
      section_index: 3,
      section_type: "translated",
      title: "Translated",
      cues: [sectionCue(3, "translated")],
    },
    {
      audio_id: "s4",
      section_index: 4,
      section_type: "slow_translated",
      title: "Slow Translated",
      cues: [sectionCue(4, "slow_translated")],
    },
  ],
  cues: [sectionCue(1, "natural_speed")],
};

// Records the element the controller builds with `new Audio()`, which is never
// in the document and so cannot be reached by query.
function captureAudio(): { els: HTMLAudioElement[]; restore: () => void } {
  const els: HTMLAudioElement[] = [];
  const Orig = globalThis.Audio;
  class Recording extends Orig {
    constructor(src?: string) {
      super(src);
      els.push(this);
    }
  }
  globalThis.Audio = Recording as unknown as typeof Audio;
  return {
    els,
    restore: () => {
      globalThis.Audio = Orig;
    },
  };
}

describe("hands-free carries on into the next day", () => {
  // Hands-free runs in Listen only; Read ignores it and keeps the setting
  // (bd tunatale-685k). The file-level reset above leaves the page in Read.
  // Listen: hands-free runs there only. The lesson keeps its own side now (slice 3).
  beforeEach(() => openLessonsAt({ mode: "listen", tab: "outline" }));

  // Seeded so the player opens ON the last pass of the sequence: ending that
  // track is what completes the run.
  function seedOnLastPass() {
    localStorage.setItem("handsFree", "on");
    localStorage.setItem(
      "lessonPlayerSelection",
      JSON.stringify({ phase: "dialogue", enunciation: "natural", english: "l2_first" }),
    );
  }

  it("navigates to the next day and arms the hand-off baton", async () => {
    seedOnLastPass();
    mockGetProgress.mockResolvedValue([d(1, 1, "lid-1"), d(2, 2, "lid-2")]);
    const cap = captureAudio();
    try {
      render(Page, {
        props: { data: { curriculum, lesson, audio: trackAudio, transcript: null } },
      });
      await waitFor(() => expect(cap.els.length).toBeGreaterThan(0));
      expect(mockGoto).not.toHaveBeenCalled();

      cap.els[0].dispatchEvent(new Event("ended"));

      await waitFor(() => expect(mockGoto).toHaveBeenCalledWith("/c/cid-1/l/lid-2"));
      // Without the baton the next page loads paused and on the saved
      // selection — the run would silently die at the lesson boundary.
      expect(sessionStorage.getItem("handsFreeHandoff")).toBe("1");
    } finally {
      cap.restore();
    }
  });

  it("leaves a lesson opened by hand while the map is re-read alone", async () => {
    seedOnLastPass();
    localStorage.setItem("mediaTrace", "on");
    const days = [d(1, 1, "lid-1"), d(2, 2, "lid-2"), d(3, 3, "lid-3")];
    let answer!: () => void;
    mockGetProgress
      .mockResolvedValueOnce(days)
      .mockReturnValue(new Promise((r) => (answer = () => r(days))));
    const cap = captureAudio();
    try {
      const { rerender } = render(Page, {
        props: { data: { curriculum, lesson, audio: trackAudio, transcript: null } },
      });
      await waitFor(() => expect(cap.els.length).toBeGreaterThan(0));
      cap.els[0].dispatchEvent(new Event("ended"));
      await waitFor(() => expect(mockGetProgress).toHaveBeenCalledTimes(2));
      const other = { ...lesson, id: "lid-2", day: 2 };
      await rerender({ data: { curriculum, lesson: other, audio: trackAudio, transcript: null } });
      answer();
      await waitFor(() =>
        expect(
          (JSON.parse(localStorage.getItem("mediaTraceLog") ?? "[]") as string[]).some((l) =>
            l.endsWith(" handoff:left day=1"),
          ),
        ).toBe(true),
      );
      expect(mockGoto).not.toHaveBeenCalled();
      expect(sessionStorage.getItem("handsFreeHandoff")).toBeNull();
    } finally {
      cap.restore();
    }
  });

  // tunatale-yoj4: the day map is fetched once on mount, and a failed fetch
  // left it empty — so the run ended with nowhere to go and said nothing. The
  // map is re-read when the run ends, which is the only moment it matters.
  it("re-reads the day map at the end of the run, so a failed mount fetch still hands off", async () => {
    seedOnLastPass();
    mockGetProgress
      .mockRejectedValueOnce(new Error("offline"))
      .mockResolvedValue([d(1, 1, "lid-1"), d(2, 2, "lid-2")]);
    const cap = captureAudio();
    try {
      render(Page, {
        props: { data: { curriculum, lesson, audio: trackAudio, transcript: null } },
      });
      await waitFor(() => expect(mockGetProgress).toHaveBeenCalledTimes(1));
      await waitFor(() => expect(cap.els.length).toBeGreaterThan(0));

      cap.els[0].dispatchEvent(new Event("ended"));

      await waitFor(() => expect(mockGoto).toHaveBeenCalledWith("/c/cid-1/l/lid-2"));
      expect(sessionStorage.getItem("handsFreeHandoff")).toBe("1");
    } finally {
      cap.restore();
    }
  });

  it("re-reads the day map at the end of the run, so a day added since mount is found", async () => {
    seedOnLastPass();
    mockGetProgress
      .mockResolvedValueOnce([d(1, 1, "lid-1")])
      .mockResolvedValue([d(1, 1, "lid-1"), d(2, 2, "lid-2")]);
    const cap = captureAudio();
    try {
      render(Page, {
        props: { data: { curriculum, lesson, audio: trackAudio, transcript: null } },
      });
      await waitFor(() => expect(mockGetProgress).toHaveBeenCalledTimes(1));
      await waitFor(() => expect(cap.els.length).toBeGreaterThan(0));

      cap.els[0].dispatchEvent(new Event("ended"));

      await waitFor(() => expect(mockGoto).toHaveBeenCalledWith("/c/cid-1/l/lid-2"));
    } finally {
      cap.restore();
    }
  });

  describe("the on-device trace records the hand-off decision", () => {
    const traceLines = () => JSON.parse(localStorage.getItem("mediaTraceLog") ?? "[]") as string[];

    it("records the lesson it hands off to", async () => {
      seedOnLastPass();
      localStorage.setItem("mediaTrace", "on");
      mockGetProgress.mockResolvedValue([d(1, 1, "lid-1"), d(2, 2, "lid-2")]);
      const cap = captureAudio();
      try {
        render(Page, {
          props: { data: { curriculum, lesson, audio: trackAudio, transcript: null } },
        });
        await waitFor(() => expect(cap.els.length).toBeGreaterThan(0));
        cap.els[0].dispatchEvent(new Event("ended"));
        await waitFor(() => expect(mockGoto).toHaveBeenCalled());
        expect(traceLines().some((l) => / handoff:goto to=lid-2( |$)/.test(l))).toBe(true);
      } finally {
        cap.restore();
      }
    });

    it("records a stop on the last day, with how many days it knew", async () => {
      seedOnLastPass();
      localStorage.setItem("mediaTrace", "on");
      mockGetProgress.mockResolvedValue([d(1, 1, "lid-1"), d(2, 2, "lid-2")]);
      const cap = captureAudio();
      try {
        render(Page, {
          props: {
            data: {
              curriculum,
              lesson: { ...lesson, day: 2 },
              audio: trackAudio,
              transcript: null,
            },
          },
        });
        await waitFor(() => expect(cap.els.length).toBeGreaterThan(0));
        cap.els[0].dispatchEvent(new Event("ended"));
        await waitFor(() =>
          expect(traceLines().some((l) => / handoff:none day=2 known=2( |$)/.test(l))).toBe(true),
        );
        expect(mockGoto).not.toHaveBeenCalled();
      } finally {
        cap.restore();
      }
    });

    it("records a refused re-read and then the stop it causes", async () => {
      seedOnLastPass();
      localStorage.setItem("mediaTrace", "on");
      mockGetProgress.mockRejectedValue(Object.assign(new Error("gone"), { status: 404 }));
      const cap = captureAudio();
      try {
        render(Page, {
          props: { data: { curriculum, lesson, audio: trackAudio, transcript: null } },
        });
        await waitFor(() => expect(cap.els.length).toBeGreaterThan(0));
        cap.els[0].dispatchEvent(new Event("ended"));
        await waitFor(() =>
          expect(traceLines().some((l) => / handoff:none day=1 known=0( |$)/.test(l))).toBe(true),
        );
        expect(traceLines().some((l) => l.endsWith(" handoff:map-failed err=Error: gone"))).toBe(
          true,
        );
        expect(mockGoto).not.toHaveBeenCalled();
      } finally {
        cap.restore();
      }
    });
  });

  // tunatale-h0q3.126: with no answer for the list, the run ended in silence.
  describe("the list of lessons gets no answer", () => {
    const noAnswer = new TypeError("Failed to fetch");
    const days = [d(1, 1, "lid-1"), d(2, 2, "lid-2")];
    async function endOfRun() {
      const cap = captureAudio();
      const r = render(Page, {
        props: { data: { curriculum, lesson, audio: trackAudio, transcript: null } },
      });
      await waitFor(() => expect(cap.els.length).toBeGreaterThan(0));
      await waitFor(() => expect(mockGetProgress).toHaveBeenCalledTimes(1));
      cap.els[0].dispatchEvent(new Event("ended"));
      cap.restore();
      return r;
    }

    it("goes by the list the page opened with", async () => {
      seedOnLastPass();
      mockGetProgress.mockResolvedValueOnce(days).mockRejectedValue(noAnswer);
      await endOfRun();
      await waitFor(() => expect(mockGoto).toHaveBeenCalledWith("/c/cid-1/l/lid-2"));
    });

    it("with no list at all it says so, waits, and goes on by itself", async () => {
      seedOnLastPass();
      mockGetProgress.mockRejectedValue(noAnswer);
      const { findByText, queryByText } = await endOfRun();
      expect(
        await findByText("Can’t reach TunaTale. Playing goes on by itself when it’s back."),
      ).toBeTruthy();
      expect(mockGoto).not.toHaveBeenCalled();
      mockGetProgress.mockResolvedValue(days);
      window.dispatchEvent(new Event("online"));
      await waitFor(() => expect(mockGoto).toHaveBeenCalledWith("/c/cid-1/l/lid-2"));
      await waitFor(() => expect(queryByText(/reach TunaTale/)).toBeNull());
    });

    // Review of PR #679, F4: the banner stayed for ever where the run ends.
    it.each([
      ["the last lesson", days.slice(0, 1), "known=1"],
      ["a list that is refused", null, "known=0"],
    ] as const)("%s after the wait: the message goes", async (_name, list, known) => {
      seedOnLastPass();
      localStorage.setItem("mediaTrace", "on");
      mockGetProgress.mockRejectedValue(noAnswer);
      const { findByText, queryByText } = await endOfRun();
      await findByText(/reach TunaTale/);
      if (list) mockGetProgress.mockResolvedValue([...list]);
      else mockGetProgress.mockRejectedValue(Object.assign(new Error("gone"), { status: 404 }));
      window.dispatchEvent(new Event("online"));
      await waitFor(() =>
        expect(localStorage.getItem("mediaTraceLog")).toContain(` handoff:none day=1 ${known}`),
      );
      await waitFor(() => expect(queryByText(/reach TunaTale/)).toBeNull());
      expect(mockGoto).not.toHaveBeenCalled();
    });

    it("a list that lands during the wait ends it, with no word from the browser", async () => {
      seedOnLastPass();
      vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] });
      try {
        let land!: () => void;
        mockGetProgress
          .mockReturnValueOnce(new Promise((r) => (land = () => r(days))))
          .mockRejectedValue(noAnswer);
        const cap = captureAudio();
        const { getByText } = render(Page, {
          props: { data: { curriculum, lesson, audio: trackAudio, transcript: null } },
        });
        cap.restore();
        await vi.advanceTimersByTimeAsync(READY_MS);
        cap.els[0].dispatchEvent(new Event("ended"));
        await vi.advanceTimersByTimeAsync(0);
        expect(getByText(/reach TunaTale/)).toBeTruthy();
        land();
        await vi.advanceTimersByTimeAsync(0);
        expect(mockGoto).toHaveBeenCalledWith("/c/cid-1/l/lid-2");
      } finally {
        vi.useRealTimers();
      }
    });

    it("a page left meanwhile asks no more", async () => {
      seedOnLastPass();
      localStorage.setItem("mediaTrace", "on");
      mockGetProgress.mockRejectedValue(noAnswer);
      const { findByText, unmount } = await endOfRun();
      await findByText(/reach TunaTale/);
      unmount();
      mockGetProgress.mockClear();
      window.dispatchEvent(new Event("online"));
      await waitFor(() =>
        expect(localStorage.getItem("mediaTraceLog")).toContain(" handoff:left day=1"),
      );
      expect(mockGetProgress).not.toHaveBeenCalled();
      expect(mockGoto).not.toHaveBeenCalled();
    });
  });

  it("stops on the LAST day rather than wrapping to day one", async () => {
    seedOnLastPass();
    mockGetProgress.mockResolvedValue([d(1, 1, "lid-1"), d(2, 2, "lid-2")]);
    const cap = captureAudio();
    try {
      render(Page, {
        props: {
          data: { curriculum, lesson: { ...lesson, day: 2 }, audio: trackAudio, transcript: null },
        },
      });
      await waitFor(() => expect(cap.els.length).toBeGreaterThan(0));
      cap.els[0].dispatchEvent(new Event("ended"));
      expect(mockGoto).not.toHaveBeenCalled();
      expect(sessionStorage.getItem("handsFreeHandoff")).toBeNull();
    } finally {
      cap.restore();
    }
  });

  it("hands-free OFF never navigates, however the track ends", async () => {
    localStorage.setItem(
      "lessonPlayerSelection",
      JSON.stringify({ phase: "dialogue", enunciation: "natural", english: "l2_first" }),
    );
    mockGetProgress.mockResolvedValue([d(1, 1, "lid-1"), d(2, 2, "lid-2")]);
    const cap = captureAudio();
    try {
      render(Page, {
        props: { data: { curriculum, lesson, audio: trackAudio, transcript: null } },
      });
      await waitFor(() => expect(cap.els.length).toBeGreaterThan(0));
      cap.els[0].dispatchEvent(new Event("ended"));
      expect(mockGoto).not.toHaveBeenCalled();
    } finally {
      cap.restore();
    }
  });
});

describe("the transcript's ▶ buttons across a lesson-to-lesson navigation", () => {
  // The day pager and the hands-free hand-off both swap `data` on the SAME page
  // component, so the reader's {#key audio.audio_id} builds the next lesson's
  // player BEFORE it tears the previous one down. The outgoing player's cleanup
  // used to null the bound controller unconditionally — after the incoming one
  // had set it — and the transcript, handed null, hid every ▶ until a reload.
  // Each lesson needs its own audio ids: an unchanged key would swap nothing.
  function audioFor(n: number) {
    return {
      ...trackAudio,
      audio_id: `a${n}`,
      lesson_id: `l${n}`,
      sections: trackAudio.sections.map((s) => ({
        ...s,
        audio_id: `l${n}-${s.audio_id}`,
        cues: s.cues.map((c) =>
          s.section_type === "key_phrases"
            ? { ...c, ref: { kind: "key_phrase" as const, target_index: 0 } }
            : c,
        ),
      })),
    };
  }

  it("keeps the ▶ on the lesson navigated to", async () => {
    openLessonsAt({ mode: "read", tab: "key_phrases" }); // these read the key phrases
    mockGetProgress.mockResolvedValue([d(1, 1, "l1"), d(2, 2, "l2")]);
    const cap = captureAudio();
    try {
      const { container, rerender } = render(Page, {
        props: { data: { curriculum, lesson, audio: audioFor(1), transcript } },
      });
      await waitFor(() => expect(container.querySelectorAll(".seek-btn").length).toBe(1));
      const playersBefore = cap.els.length;

      await rerender({
        data: {
          curriculum,
          lesson: { ...lesson, id: "l2", day: 2 },
          audio: audioFor(2),
          transcript: { ...transcript, lesson_id: "l2" },
        },
      });

      // The premise: a second player really was built, so the first one's
      // cleanup has run. Without this the assertion below passes on a page
      // that never swapped.
      await waitFor(() => expect(cap.els.length).toBeGreaterThan(playersBefore));
      await waitFor(() => expect(container.querySelectorAll(".seek-btn").length).toBe(1));
    } finally {
      cap.restore();
    }
  });

  // The other half: the player no longer releases the binding itself, so when
  // one goes away with nothing replacing it the reader must, or the transcript
  // keeps offering ▶ against a destroyed controller.
  it("drops the ▶ when the lesson navigated to has no audio", async () => {
    openLessonsAt({ mode: "read", tab: "key_phrases" }); // these read the key phrases
    mockGetProgress.mockResolvedValue([d(1, 1, "l1"), d(2, 2, "l2")]);
    const { container, rerender } = render(Page, {
      props: { data: { curriculum, lesson, audio: audioFor(1), transcript } },
    });
    await waitFor(() => expect(container.querySelectorAll(".seek-btn").length).toBe(1));

    await rerender({
      data: {
        curriculum,
        lesson: { ...lesson, id: "l2", day: 2 },
        audio: null,
        transcript: { ...transcript, lesson_id: "l2" },
      },
    });

    await waitFor(() => expect(container.querySelector(".player")).toBeNull());
    // The key phrase is still listed — only its ▶ is gone.
    expect(container.querySelectorAll(".key-phrases-list li").length).toBe(1);
    expect(container.querySelectorAll(".seek-btn").length).toBe(0);
  });
});

describe("the document title", () => {
  it("leads with the lesson's title", () => {
    render(Page, { props: { data: { curriculum, lesson, audio, transcript: null } } });
    expect(document.title).toBe("Day 1: Coffee · TunaTale");
  });

  it("falls back to the generic lesson title when the title is empty", () => {
    render(Page, {
      props: { data: { curriculum, lesson: { ...lesson, title: "" }, audio, transcript: null } },
    });
    expect(document.title).toBe("Lesson · TunaTale");
  });
});

describe("prev/next lesson links in the player header", () => {
  it("renders both neighbours with the correct hrefs", async () => {
    mockGetProgress.mockResolvedValue([d(1, 1, "lid-1"), d(2, 2, "lid-2"), d(3, 3, "lid-3")]);

    const { findByText } = render(Page, {
      props: { data: { curriculum, lesson: { ...lesson, day: 2 }, audio, transcript: null } },
    });

    const prev = await findByText("← Day 1");
    expect(prev.getAttribute("href")).toBe("/c/cid-1/l/lid-1");
    const next = await findByText("Day 3 →");
    expect(next.getAttribute("href")).toBe("/c/cid-1/l/lid-3");
  });

  // Review of PR #679, F3: an answer after READY_MS was thrown away, so the pager said it
  // could not load and the next lesson was not fetched ahead.
  it("takes the list whenever it lands", async () => {
    vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] });
    try {
      mockGetProgress.mockReturnValue(
        new Promise((r) => setTimeout(() => r([d(1, 1, "lid-1"), d(2, 2, "lid-2")]), 7000)),
      );
      const { queryByText } = render(Page, {
        props: { data: { curriculum, lesson, audio, transcript: null } },
      });
      await vi.advanceTimersByTimeAsync(READY_MS);
      expect(queryByText("Day 2 →")).toBeNull();
      await vi.advanceTimersByTimeAsync(7000 - READY_MS);
      expect(queryByText("Day 2 →")?.getAttribute("href")).toBe("/c/cid-1/l/lid-2");
      expect(queryByText(/Couldn.t load the next lesson/)).toBeNull();
    } finally {
      vi.useRealTimers();
    }
  });

  it("renders only the next link on the first lesson", async () => {
    mockGetProgress.mockResolvedValue([d(1, 1, "lid-1"), d(2, 2, "lid-2")]);

    const { findByText, container } = render(Page, {
      props: { data: { curriculum, lesson, audio, transcript: null } },
    });

    const next = await findByText("Day 2 →");
    expect(next.getAttribute("href")).toBe("/c/cid-1/l/lid-2");
    await waitFor(() => {
      const links = container.querySelectorAll(".pager-link");
      expect(links.length).toBe(1);
      expect(links[0].getAttribute("href")).toBe("/c/cid-1/l/lid-2");
    });
  });

  it("renders only the previous link on the last lesson", async () => {
    mockGetProgress.mockResolvedValue([d(1, 1, "lid-1"), d(2, 2, "lid-2")]);

    const { findByText, container } = render(Page, {
      props: { data: { curriculum, lesson: { ...lesson, day: 2 }, audio, transcript: null } },
    });

    const prev = await findByText("← Day 1");
    expect(prev.getAttribute("href")).toBe("/c/cid-1/l/lid-1");
    await waitFor(() => {
      const links = container.querySelectorAll(".pager-link");
      expect(links.length).toBe(1);
      expect(links[0].getAttribute("href")).toBe("/c/cid-1/l/lid-1");
    });
  });

  it("orders neighbours by position, not by array order", async () => {
    mockGetProgress.mockResolvedValue([d(3, 3, "lid-3"), d(1, 1, "lid-1"), d(2, 2, "lid-2")]);

    const { findByText } = render(Page, {
      props: { data: { curriculum, lesson: { ...lesson, day: 2 }, audio, transcript: null } },
    });

    const prev = await findByText("← Day 1");
    expect(prev.getAttribute("href")).toBe("/c/cid-1/l/lid-1");
    const next = await findByText("Day 3 →");
    expect(next.getAttribute("href")).toBe("/c/cid-1/l/lid-3");
  });

  it("renders no nav links when the current day is absent from the progress response", async () => {
    mockGetProgress.mockResolvedValue([d(1, 1, "lid-1"), d(3, 3, "lid-3")]);

    const { container } = render(Page, {
      props: { data: { curriculum, lesson: { ...lesson, day: 2 }, audio, transcript: null } },
    });

    await waitFor(() => expect(mockGetProgress).toHaveBeenCalled());
    await waitFor(() => {
      expect(container.querySelector(".pager-link")).toBeNull();
    });
    // The whole band is gone, not merely empty: an empty <nav> would still cost
    // a grid row and its gap between the breadcrumb and the title.
    expect(container.querySelector(".pager-band")).toBeNull();
  });

  it("a failed getCurriculumProgress costs only the day links, and Retry brings them", async () => {
    mockGetProgress.mockRejectedValue(new Error("progress fetch failed"));

    const { findByText, getByRole, queryByText, container } = render(Page, {
      props: { data: { curriculum, lesson, audio, transcript: null } },
    });

    // The lesson still renders — the failed side fetch must not blank the page.
    expect(await findByText("Day 1: Coffee")).toBeTruthy();
    await waitFor(() => expect(mockGetProgress).toHaveBeenCalled());
    await waitFor(() => {
      expect(container.querySelector(".pager-link")).toBeNull();
    });
    expect(container.querySelector(".pager-band")).toBeNull();
    expect(queryByText("progress fetch failed")).toBeNull();
    expect(await findByText("Couldn't load the next lesson.")).toBeTruthy();
    mockGetProgress.mockResolvedValue([
      { day: 1, lesson_id: "l1" },
      { day: 2, lesson_id: "l2" },
    ] as never);
    await fireEvent.click(getByRole("button", { name: "Retry" }));
    await waitFor(() => expect(container.querySelector(".pager-link")).toBeTruthy());
  });

  it("keeps the Read/Listen toggle level with the title, below the day pager", async () => {
    openLessonsAt({ mode: "listen", tab: "outline" }); // Listen keeps all four bands; on Read the stats move into Outline (slice 3)
    mockGetProgress.mockResolvedValue([d(1, 1, "lid-1"), d(2, 2, "lid-2")]);
    const word = {
      lemma: "zdravo",
      active_state: "known",
      progress: 1.0,
      surface: "zdravo",
      srs_state: "known",
      srs_item_id: 1,
      translation: null,
      collocation_span_id: null,
      collocation_start: false,
      collocation_srs_state: null,
      collocation_lemma: null,
      collocation_translation: null,
      card_type: "vocab",
      active_direction: null,
      is_due: false,
      inflectable: false,
      inflection_feature: null,
      known_marked: false,
      recognition_state: "known",
      recognition_is_due: false,
    };
    const masteryTranscript = {
      lesson_id: "l1",
      key_phrases: [],
      dialogue_lines: [{ role: "A", sentence: "zdravo", words: [word] }],
    };

    const { container, getByRole, findByText } = render(Page, {
      props: { data: { curriculum, lesson, audio, transcript: masteryTranscript } },
    });

    expect(getByRole("button", { name: "Read" })).toBeTruthy();
    expect(getByRole("button", { name: "Listen" })).toBeTruthy();
    await findByText("Day 2 →");

    // Four stacked bands: curriculum link + day pager, title+toggle, stats.
    // jsdom does no layout, so "level with the title" is expressed as sibling
    // order in the header grid — the real geometry is pinned by
    // tests/lesson-header-layout.spec.ts.
    //
    // The full-width bands are wrapped in .header-band by LessonReader. That
    // wrapper is what lets this page span the grid WITHOUT a :global() rule
    // reaching across the component boundary — Svelte cannot verify such a rule
    // statically and reports it as dead CSS.
    const header = container.querySelector(".player-header")!;
    const children = Array.from(header.children);
    const idx = (sel: string) => children.findIndex((el) => el.matches(sel));

    expect(idx(".header-band")).toBe(0);
    expect(children[0].querySelector(".breadcrumb")).toBeTruthy();
    expect(children[0].querySelector(".pager-band")).toBeTruthy();
    expect(idx(".player-title-area")).toBe(1);
    expect(idx(".mode-row")).toBe(2);
    expect(children[2].querySelector(".toggle-pill")).toBeTruthy();
    expect(children[3].querySelector(".mastery-line")).toBeTruthy();
    // The breadcrumb moved OUT of the title column to become its own band.
    expect(container.querySelector(".player-title-area .breadcrumb")).toBeNull();
  });
});
