/**
 * The lesson page in a dialogues-only run (tunatale-h0q3.120): where a finished
 * dialogue hands off to, and what ends the run.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import { fireEvent, render, screen, waitFor } from "@testing-library/svelte";

const mockGoto = vi.fn();
vi.mock("$app/navigation", () => ({ goto: (...args: unknown[]) => mockGoto(...args) }));

vi.mock("#lib/api.js", async () => {
  const { createApiMock } = await import("./page-test-helpers");
  return { api: { ...createApiMock(), getCurriculumDialogues: vi.fn() } };
});

vi.mock("#lib/lessonKeep.js", async (real) => ({
  ...(await real<typeof import("#lib/lessonKeep.js")>()),
  downloadAhead: vi.fn(async () => {}),
}));

vi.mock("#lib/stores/pipeline.svelte.js", async () => {
  const { createPipelineMock } = await import("./page-test-helpers");
  return { pipelineStore: createPipelineMock() };
});

import { api } from "#lib/api.js";
import type { CurriculumDialogue, TranscriptData } from "#lib/api.js";
import { listenedStore } from "#lib/stores/listened.svelte.js";
import { dialogueRun } from "#lib/stores/dialogueRun.svelte.js";
import { syncStore } from "#lib/stores/sync.svelte.js";
import { lessonModePref } from "#lib/stores/lessonModePref.svelte.js";
import { pipelineStore } from "#lib/stores/pipeline.svelte.js";
import { handsFreePref, type HandsFreeMode } from "#lib/stores/handsFreePref.svelte.js";
import { downloadAhead, openLesson } from "#lib/lessonKeep.js";
import Page from "./+page.svelte";
import {
  curriculum,
  lesson,
  stubViewport,
  openLessonsOnDialogue,
  openLessonsAt,
} from "./page-test-helpers";

const mockGetProgress = vi.mocked(api.getCurriculumProgress);
const mockDialogues = vi.mocked(api.getCurriculumDialogues);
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

const dialogue = (day: number, over: Partial<CurriculumDialogue> = {}): CurriculumDialogue => ({
  day,
  lesson_id: `lid-${day}`,
  title: `Dialogue ${day}`,
  learned: true,
  familiarity: "learning",
  seconds: { natural: 1, enunciated: 1, english: 1 },
  ...over,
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

// Lesson "lid-1" is day 1 of the course, open on Listen.
const here = { ...lesson, id: "lid-1" };
const traceLines = () => JSON.parse(localStorage.getItem("mediaTraceLog") ?? "[]") as string[];

async function mount(
  run: { round: number; day: number } | null,
  dialogues: CurriculumDialogue[],
  mode: HandsFreeMode = "on",
) {
  localStorage.setItem("mediaTrace", "on");
  localStorage.setItem("handsFree", mode);
  handsFreePref.init();
  mockDialogues.mockResolvedValue(dialogues);
  dialogueRun.reset();
  await dialogueRun.load("cid-1");
  if (run) dialogueRun.start("cid-1", run);
  const cap = captureAudio();
  const r = render(Page, {
    props: { data: { curriculum, lesson: here, audio: trackAudio, transcript: null } },
  });
  await waitFor(() => expect(cap.els.length).toBeGreaterThan(0));
  cap.restore();
  const el = cap.els[0];
  const playing = () => el.src.split("/").pop();
  const play = () => el.dispatchEvent(new Event("play"));
  const endPass = () => el.dispatchEvent(new Event("ended"));
  return {
    ...r,
    el,
    playing,
    play,
    endPass,
    line: () => r.container.querySelector(".run b")?.textContent,
  };
}
const endAll = (m: { endPass: () => void }) => [1, 2, 3].forEach(() => m.endPass());

describe("a dialogues-only run", () => {
  beforeEach(() => openLessonsAt({ mode: "listen", tab: "outline" }));

  it("hands off to the run's next dialogue, not to the next day", async () => {
    mockGetProgress.mockResolvedValue([{ day: 2, position: 2, lesson_id: "drill" }]);
    const m = await mount({ round: 0, day: 1 }, [dialogue(1), dialogue(3)]);
    expect(m.line()).toBe("Dialogues · 1 of 2");
    expect(m.playing()).toBe("s1");
    endAll(m);
    await waitFor(() => expect(mockGoto).toHaveBeenCalledWith("/c/cid-1/l/lid-3"));
    expect(sessionStorage.getItem("handsFreeHandoff")).toBe("1");
    expect(dialogueRun.get("cid-1")).toMatchObject({ active: true, round: 0, day: 3 });
    expect(traceLines().some((l) => l.endsWith(" handoff:goto to=lid-3 run round=0 day=3"))).toBe(
      true,
    );
    // Still this dialogue's line until the next page is up.
    expect(m.line()).toBe("Dialogues · 1 of 2");
  });

  it("S5 the only dialogue plays again in place", async () => {
    const m = await mount({ round: 0, day: 1 }, [dialogue(1)]);
    endAll(m);
    expect(m.playing()).toBe("s3");
    await waitFor(() => expect(m.playing()).toBe("s1"));
    expect(mockGoto).not.toHaveBeenCalled();
    expect(dialogueRun.get("cid-1").round).toBe(1);
    endAll(m);
    await waitFor(() => expect(dialogueRun.get("cid-1").round).toBe(2));
  });

  it("a dialogue corrected while it played is opened anew", async () => {
    const m = await mount({ round: 0, day: 1 }, [dialogue(1)]);
    mockDialogues.mockResolvedValue([dialogue(1, { lesson_id: "corrected" })]);
    endAll(m);
    await waitFor(() => expect(mockGoto).toHaveBeenCalledWith("/c/cid-1/l/corrected"));
  });

  it("stops, and the trace says so, when nothing is left to play", async () => {
    const m = await mount({ round: 0, day: 1 }, [dialogue(1, { familiarity: "by_heart" })]);
    endAll(m);
    await waitFor(() =>
      expect(traceLines().some((l) => l.endsWith(" handoff:none run round=0 day=1"))).toBe(true),
    );
    expect(mockGoto).not.toHaveBeenCalled();
  });

  it("S7 Play everything ends it, and what plays goes on to the next day", async () => {
    mockGetProgress.mockResolvedValue([
      { day: 1, position: 1, lesson_id: "lid-1" },
      { day: 2, position: 2, lesson_id: "drill" },
    ]);
    const m = await mount({ round: 0, day: 1 }, [dialogue(1), dialogue(3)]);
    await fireEvent.click(screen.getByRole("button", { name: "Play everything" }));
    expect(m.line()).toBeUndefined();
    expect(m.playing()).toBe("s1");
    expect(dialogueRun.get("cid-1").active).toBe(false);
    endAll(m);
    await waitFor(() => expect(mockGoto).toHaveBeenCalledWith("/c/cid-1/l/drill"));
  });

  it("S7 a lesson opened by hand is not in it, and ends it", async () => {
    const m = await mount({ round: 0, day: 3 }, [dialogue(1), dialogue(3)]);
    expect(m.line()).toBeUndefined();
    expect(dialogueRun.get("cid-1")).toMatchObject({ active: false, day: 3 });
  });

  // Review F3: the learner can move on while the hand-off waits for the list (up to 5 s).
  describe("moved on while the hand-off waits", () => {
    async function waiting() {
      const m = await mount({ round: 0, day: 1 }, [dialogue(1), dialogue(3)]);
      let answer!: () => void;
      const list = new Promise<CurriculumDialogue[]>((r) => {
        answer = () => r([dialogue(1), dialogue(3)]);
      });
      mockDialogues.mockReturnValue(list);
      endAll(m);
      const left = () =>
        waitFor(() =>
          expect(traceLines().some((l) => l.endsWith(" handoff:left run round=0 day=1"))).toBe(
            true,
          ),
        );
      return { ...m, answer, left };
    }

    it("another lesson opened by hand stays open", async () => {
      const m = await waiting();
      await m.rerender({
        data: {
          curriculum,
          lesson: { ...here, id: "lid-9", day: 9 },
          audio: trackAudio,
          transcript: null,
        },
      });
      m.answer();
      await m.left();
      expect(mockGoto).not.toHaveBeenCalled();
      expect(sessionStorage.getItem("handsFreeHandoff")).toBeNull();
      expect(dialogueRun.get("cid-1")).toMatchObject({ active: false, day: 1 });
    });

    it("Play everything ends the run for good", async () => {
      const m = await waiting();
      await fireEvent.click(screen.getByRole("button", { name: "Play everything" }));
      m.answer();
      await m.left();
      expect(mockGoto).not.toHaveBeenCalled();
    });

    it("a page left for good opens nothing", async () => {
      const m = await waiting();
      m.unmount();
      m.answer();
      await m.left();
      expect(mockGoto).not.toHaveBeenCalled();
    });
  });

  // tunatale-h0q3.124: with no network a hand-off opened "404 Curriculum not found".
  describe("the next lesson cannot open for want of a network", () => {
    const mockLesson = vi.mocked(api.getLesson);
    const message = () => screen.queryByText(/Can.t reach TunaTale/);
    const online = () => window.dispatchEvent(new Event("online"));
    const progress = [
      { day: 1, position: 1, lesson_id: "lid-1" },
      { day: 2, position: 2, lesson_id: "drill" },
    ];
    afterEach(async () => {
      mockLesson.mockResolvedValue(lesson as never);
      // goto is a stub here, so nothing has opened with what the hand-off left for it.
      await openLesson("cid-1", "lid-3");
      await openLesson("cid-1", "drill");
    });
    async function stuck(run: { round: number; day: number } | null, passes: number) {
      mockGetProgress.mockResolvedValue(progress as never);
      const m = await mount(run, [dialogue(1), dialogue(3)]);
      mockLesson.mockRejectedValue(new TypeError("Failed to fetch"));
      for (let i = 0; i < passes; i++) m.endPass();
      await waitFor(() => expect(message()).toBeTruthy());
      expect(mockGoto).not.toHaveBeenCalled();
      return m;
    }

    it.each([
      ["the run's next dialogue", { round: 0, day: 1 }, "/c/cid-1/l/lid-3", 3],
      ["the next day", null, "/c/cid-1/l/drill", 4],
    ] as const)("stays here, says so, and goes on to %s by itself", async (_n, run, to, passes) => {
      await stuck(run, passes);
      // A reload while it waits is still this dialogue of the run.
      if (run) expect(dialogueRun.get("cid-1").day).toBe(1);
      expect(sessionStorage.getItem("handsFreeHandoff")).toBeNull();
      online(); // back, but the server does not answer yet
      await new Promise((r) => setTimeout(r, 10));
      expect(mockGoto).not.toHaveBeenCalled();
      mockLesson.mockResolvedValue(lesson as never);
      online();
      await waitFor(() => expect(mockGoto).toHaveBeenCalledWith(to));
      await waitFor(() => expect(message()).toBeNull());
      expect(sessionStorage.getItem("handsFreeHandoff")).toBe("1");
      expect(traceLines().filter((l) => l.includes(" handoff:no-network to=")).length).toBe(1);
    });

    it.each([
      ["the run's", { round: 0, day: 1 }, 3],
      ["the course's", null, 4],
    ] as const)("playing this lesson again calls off %s hand-off", async (_n, run, passes) => {
      const m = await stuck(run, passes);
      m.play();
      await waitFor(() => expect(message()).toBeNull());
      mockLesson.mockResolvedValue(lesson as never);
      online();
      await waitFor(() =>
        expect(traceLines().some((l) => l.includes(" handoff:left "))).toBe(true),
      );
      expect(mockGoto).not.toHaveBeenCalled();
    });

    // Pause, or the car's sound going, let the next lesson start out loud later.
    it.each([
      ["the run's", { round: 0, day: 1 }, 3],
      ["the course's", null, 4],
    ] as const)("a pause calls off %s hand-off", async (_n, run, passes) => {
      const m = await stuck(run, passes);
      m.el.dispatchEvent(new Event("loadedmetadata"));
      m.el.dispatchEvent(new Event("pause"));
      await waitFor(() => expect(message()).toBeNull());
      mockLesson.mockResolvedValue(lesson as never);
      online();
      await waitFor(() =>
        expect(traceLines().some((l) => l.includes(" handoff:left "))).toBe(true),
      );
      expect(mockGoto).not.toHaveBeenCalled();
      // Nothing is left behind for that lesson, should it be opened by hand.
      mockLesson.mockClear();
      await openLesson("cid-1", run ? "lid-3" : "drill");
      expect(mockLesson).toHaveBeenCalledTimes(1);
    });

    // Review of PR #679, F4: forward again during the wait, and the run goes no further.
    it.each([
      ["nothing is left to play", dialogue(1, { familiarity: "by_heart" })],
      ["only this dialogue is left", dialogue(1)],
    ])("the message goes when %s", async (_name, left) => {
      const m = await stuck({ round: 0, day: 1 }, 3);
      mockDialogues.mockResolvedValue([left]);
      m.endPass();
      await waitFor(() => expect(message()).toBeNull());
      expect(mockGoto).not.toHaveBeenCalled();
    });

    it("the page that opens takes the answers the hand-off waited for", async () => {
      await stuck({ round: 0, day: 1 }, 3);
      mockLesson.mockResolvedValue(lesson as never);
      online();
      await waitFor(() => expect(mockGoto).toHaveBeenCalled());
      mockLesson.mockClear();
      expect((await openLesson("cid-1", "lid-3")).lesson).toEqual(lesson);
      expect(mockLesson).not.toHaveBeenCalled();
    });

    // tunatale-h0q3.128
    it("a pass that did not load says so too, and plays when the server has it", async () => {
      const m = await mount({ round: 0, day: 1 }, [dialogue(1), dialogue(3)]);
      const play = vi.spyOn(m.el, "play").mockResolvedValue(undefined);
      m.play();
      m.el.dispatchEvent(new Event("error"));
      await waitFor(() => expect(message()).toBeTruthy());
      vi.stubGlobal("fetch", async () => new Response("sound"));
      online();
      await waitFor(() => expect(message()).toBeNull());
      expect(play).toHaveBeenCalled();
      vi.unstubAllGlobals();
    });

    it("Play everything calls it off", async () => {
      await stuck({ round: 0, day: 1 }, 3);
      await fireEvent.click(screen.getByRole("button", { name: "Play everything" }));
      expect(message()).toBeNull();
      online();
      await waitFor(() =>
        expect(traceLines().some((l) => l.endsWith(" handoff:left run round=0 day=1"))).toBe(true),
      );
      expect(message()).toBeNull();
      expect(mockGoto).not.toHaveBeenCalled();
    });

    it("says nothing when this lesson plays again before the server failed to answer", async () => {
      mockGetProgress.mockResolvedValue(progress as never);
      const m = await mount({ round: 0, day: 1 }, [dialogue(1), dialogue(3)]);
      let fail!: () => void;
      mockLesson.mockClear();
      mockLesson.mockReturnValue(
        new Promise((_, no) => (fail = () => no(new TypeError("Failed to fetch")))) as never,
      );
      for (let i = 0; i < 3; i++) m.endPass();
      await waitFor(() => expect(mockLesson).toHaveBeenCalled());
      m.play();
      await new Promise((r) => setTimeout(r, 0));
      fail();
      await waitFor(() =>
        expect(traceLines().some((l) => l.endsWith(" handoff:left run round=0 day=1"))).toBe(true),
      );
      expect(message()).toBeNull();
      expect(mockGoto).not.toHaveBeenCalled();
    });
  });

  // tunatale-h0q3.125: with only what has played on the device, a signal lost
  // mid-lesson stalled the passes still to come.
  describe("downloads ahead while hands-free plays", () => {
    const ahead = vi.mocked(downloadAhead);
    const progress = [
      { day: 1, position: 1, lesson_id: "lid-1" },
      { day: 2, position: 2, lesson_id: "drill" },
    ];
    it.each([
      ["the run's next dialogue", { round: 0, day: 1 }, "on", [true, "lid-3"]],
      ["the next day", null, "on", [false, "drill"]],
      ["this lesson alone on Repeat", null, "repeat", [false, null]],
    ] as const)("%s", async (_name, run, mode, [inRun, next]) => {
      mockGetProgress.mockResolvedValue(progress as never);
      const m = await mount(run, [dialogue(1), dialogue(3)], mode);
      expect(ahead).not.toHaveBeenCalled();
      m.play();
      await waitFor(() =>
        expect(ahead).toHaveBeenLastCalledWith("cid-1", trackAudio, inRun, next, "natural_speed"),
      );
      // Each pass tries again what the last one could not fetch, and starts from itself.
      m.endPass();
      await waitFor(() =>
        expect(ahead).toHaveBeenLastCalledWith("cid-1", trackAudio, inRun, next, "slow_speed"),
      );
    });

    it("the only dialogue of a run has no other to fetch", async () => {
      const m = await mount({ round: 0, day: 1 }, [dialogue(1)]);
      m.play();
      await waitFor(() =>
        expect(ahead).toHaveBeenCalledWith("cid-1", trackAudio, true, null, "natural_speed"),
      );
    });

    it("the last lesson of a course has none either", async () => {
      mockGetProgress.mockResolvedValue([progress[0]] as never);
      const m = await mount(null, []);
      m.play();
      await waitFor(() =>
        expect(ahead).toHaveBeenCalledWith("cid-1", trackAudio, false, null, "natural_speed"),
      );
    });

    it("nothing when hands-free is off", async () => {
      const m = await mount(null, [], "off");
      m.play();
      await new Promise((r) => setTimeout(r, 20));
      expect(ahead).not.toHaveBeenCalled();
    });
  });

  // The player keeps its silent sound playing until the page's promise settles, so the
  // phone does not drop the media session between lessons (tunatale-74yt).
  it.each([
    ["the run's next dialogue", { round: 0, day: 1 }, "/c/cid-1/l/lid-3", 3],
    ["the next day", null, "/c/cid-1/l/drill", 4],
  ] as const)("keeps the sound alive until %s is up", async (_name, run, to, passes) => {
    mockGetProgress.mockResolvedValue([
      { day: 1, position: 1, lesson_id: "lid-1" },
      { day: 2, position: 2, lesson_id: "drill" },
    ]);
    let arrived!: () => void;
    mockGoto.mockReturnValueOnce(new Promise<void>((r) => (arrived = r)));
    const pause = vi.mocked(HTMLMediaElement.prototype.pause);
    const silent = () =>
      pause.mock.contexts.filter((el) => (el as HTMLAudioElement).src.startsWith("blob:")).length;
    const m = await mount(run, [dialogue(1), dialogue(3)]);
    m.play(); // the silent sound starts with the player
    for (let i = 0; i < passes; i++) m.endPass();
    await waitFor(() => expect(mockGoto).toHaveBeenCalledWith(to));
    pause.mockClear();
    await new Promise((r) => setTimeout(r, 20));
    expect(silent()).toBe(0);
    arrived();
    await waitFor(() => expect(silent()).toBe(1));
  });

  it("Read shows no line, and its Section ▶ goes on to the next day", async () => {
    openLessonsAt({ mode: "read", tab: "dialogue" });
    mockGetProgress.mockResolvedValue([
      { day: 1, position: 1, lesson_id: "lid-1" },
      { day: 2, position: 2, lesson_id: "drill" },
    ]);
    const m = await mount({ round: 0, day: 1 }, [dialogue(1), dialogue(3)]);
    expect(m.line()).toBeUndefined();
    const skip = screen.getByRole("button", { name: "Next section" });
    for (let i = 0; i < 4; i++) await fireEvent.click(skip);
    await waitFor(() => expect(mockGoto).toHaveBeenCalledWith("/c/cid-1/l/drill"));
  });
});
