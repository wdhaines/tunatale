/**
 * The Hands-free chip's pass chooser (bd tunatale-i3ds).
 */
import { describe, it, expect, vi, afterAll, afterEach, beforeAll, beforeEach } from "vitest";
import { render, fireEvent } from "@testing-library/svelte";
import { tick } from "svelte";

import PillSyncHarness from "../../test/PillSyncHarness.svelte";
import { handsFreePassesPref } from "#lib/stores/handsFreePref.svelte.js";
import type { Cue, LessonAudio } from "#lib/api.js";
import type { PlaybackController } from "#lib/playback/playbackController.svelte.js";

const { wakeSync } = vi.hoisted(() => ({
  wakeSync: vi.fn((_enabled: boolean) => Promise.resolve()),
}));

vi.mock("#lib/voice/wakeLock.js", () => ({
  createWakeLock: () => ({
    sync: (enabled: boolean) => wakeSync(enabled),
    release: vi.fn(() => Promise.resolve()),
  }),
}));

vi.mock("#lib/api.js", () => ({
  api: {
    audioUrl: vi.fn((id: string) => `/api/audio/${id}`),
    audioZipUrl: vi.fn((lessonId: string) => `/api/audio/lesson/${lessonId}/zip`),
  },
}));

vi.mock("#lib/sw/prefetch.js", () => ({
  maybePrefetchLesson: vi.fn(() => Promise.resolve()),
}));

beforeAll(() => {
  vi.spyOn(HTMLAudioElement.prototype, "play").mockImplementation(function (
    this: HTMLAudioElement,
  ) {
    this.dispatchEvent(new Event("play"));
    return Promise.resolve();
  });
  vi.spyOn(HTMLAudioElement.prototype, "pause").mockImplementation(function (
    this: HTMLAudioElement,
  ) {
    this.dispatchEvent(new Event("pause"));
  });
  Object.defineProperty(HTMLAudioElement.prototype, "currentTime", {
    get() {
      return (this as Record<string, unknown>).__tt_currentTime ?? 0;
    },
    set(v: number) {
      (this as Record<string, unknown>).__tt_currentTime = v;
      this.dispatchEvent(new Event("timeupdate"));
    },
    configurable: true,
  });
});

// tunatale-i3ds: long-press the Hands-free chip to choose which passes it
// plays. Tap still cycles Off -> On -> Repeat.
const OFF_KEY = "handsFreePassesOff";

beforeEach(() => {
  localStorage.clear();
  sessionStorage.clear();
  handsFreePassesPref.init();
});

afterEach(() => {
  vi.useRealTimers();
});

function cue(sectionIndex: number, sectionType: string, kind: "key_phrase" | "line"): Cue {
  return {
    index: 0,
    start_ms: 0,
    end_ms: 800,
    section_index: sectionIndex,
    section_type: sectionType,
    phrase_index: 0,
    role: "speaker",
    language_code: "no",
    text: "God morgen",
    ref: { kind, target_index: 0 },
  };
}

const SECTIONS = ["key_phrases", "natural_speed", "slow_speed", "translated"];
const audio: LessonAudio = {
  audio_id: "a1",
  lesson_id: "l1",
  sections: SECTIONS.map((type, i) => ({
    audio_id: `s${i + 1}`,
    section_index: i,
    section_type: type,
    title: type,
    cues: [cue(i, type, type === "key_phrases" ? "key_phrase" : "line")],
  })),
  cues: [cue(0, "key_phrases", "key_phrase")],
};

// The controller builds its element with `new Audio()`, never in the document;
// recording it at construction is how a test reaches its `ended`.
const created: HTMLAudioElement[] = [];
const OrigAudio = globalThis.Audio;
beforeAll(() => {
  globalThis.Audio = class extends OrigAudio {
    constructor(src?: string) {
      super(src);
      created.push(this);
    }
  } as unknown as typeof Audio;
});
afterAll(() => {
  globalThis.Audio = OrigAudio;
});
const ended = () => created.at(-1)!.dispatchEvent(new Event("ended"));

function mount() {
  let ctrl!: PlaybackController;
  const r = render(PillSyncHarness, {
    props: {
      audio,
      onController: (c: PlaybackController) => {
        ctrl = c;
      },
    },
  });
  const chip = () => r.container.querySelector<HTMLButtonElement>(".hands-free-toggle")!;
  const popover = () => r.container.querySelector<HTMLElement>(".hands-free-passes");
  const box = (name: string) =>
    [...r.container.querySelectorAll<HTMLInputElement>(".hands-free-passes input")].find(
      (i) => i.closest("label")!.textContent!.trim() === name,
    )!;
  return {
    ...r,
    chip,
    popover,
    box,
    get ctrl() {
      return ctrl;
    },
  };
}

async function longPress(el: HTMLElement) {
  vi.useFakeTimers();
  await fireEvent.pointerDown(el, { button: 0 });
  vi.advanceTimersByTime(450);
  await fireEvent.pointerUp(el, { button: 0 });
  await fireEvent.click(el);
  vi.useRealTimers();
  await tick();
}

describe("Hands-free chip: choosing the passes (i3ds)", () => {
  it("a long-press opens the popover and leaves the mode unchanged", async () => {
    const m = mount();
    await tick();
    expect(m.chip().getAttribute("aria-pressed")).toBe("false");
    await longPress(m.chip());
    expect(m.popover()).not.toBeNull();
    expect(m.popover()!.textContent).toContain("Hands-free plays");
    expect(m.popover()!.textContent).toContain("Key phrases and the drill always play.");
    expect(m.chip().getAttribute("aria-pressed")).toBe("false");
    expect(localStorage.getItem("handsFree")).toBeNull();
  });

  it("a short press is still a tap: it cycles the mode and opens nothing", async () => {
    const m = mount();
    await tick();
    vi.useFakeTimers();
    await fireEvent.pointerDown(m.chip(), { button: 0 });
    vi.advanceTimersByTime(200);
    await fireEvent.pointerUp(m.chip(), { button: 0 });
    await fireEvent.click(m.chip());
    vi.advanceTimersByTime(1000);
    vi.useRealTimers();
    await tick();
    expect(m.popover()).toBeNull();
    expect(m.chip().getAttribute("aria-pressed")).toBe("true");
  });

  it("a press that drags past finger jitter is not a long-press", async () => {
    const m = mount();
    await tick();
    vi.useFakeTimers();
    await fireEvent.pointerDown(m.chip(), { button: 0, clientX: 10, clientY: 10 });
    await fireEvent.pointerMove(m.chip(), { clientX: 13, clientY: 12 }); // jitter: still pressing
    await fireEvent.pointerMove(m.chip(), { clientX: 40, clientY: 10 }); // a drag: cancelled
    vi.advanceTimersByTime(1000);
    vi.useRealTimers();
    await tick();
    expect(m.popover()).toBeNull();
  });

  it("jitter alone does not cancel the long-press", async () => {
    const m = mount();
    await tick();
    vi.useFakeTimers();
    await fireEvent.pointerDown(m.chip(), { button: 0, clientX: 10, clientY: 10 });
    await fireEvent.pointerMove(m.chip(), { clientX: 13, clientY: 12 });
    vi.advanceTimersByTime(450);
    vi.useRealTimers();
    await tick();
    expect(m.popover()).not.toBeNull();
  });

  it("a pointer move with no press pending changes nothing", async () => {
    const m = mount();
    await tick();
    await fireEvent.pointerMove(m.chip(), { clientX: 99, clientY: 99 });
    expect(m.popover()).toBeNull();
  });

  it("a right-button press never starts a long-press", async () => {
    const m = mount();
    await tick();
    vi.useFakeTimers();
    await fireEvent.pointerDown(m.chip(), { button: 2 });
    vi.advanceTimersByTime(1000);
    vi.useRealTimers();
    await tick();
    expect(m.popover()).toBeNull();
  });

  it("contextmenu opens it (right-click, the ContextMenu key) and is not left to the browser", async () => {
    const m = mount();
    await tick();
    const ev = new MouseEvent("contextmenu", { bubbles: true, cancelable: true });
    m.chip().dispatchEvent(ev);
    await tick();
    expect(ev.defaultPrevented).toBe(true);
    expect(m.popover()).not.toBeNull();
    expect(m.chip().getAttribute("aria-pressed")).toBe("false");
  });

  it("Esc closes it and focus returns to the chip", async () => {
    const m = mount();
    await tick();
    await fireEvent.contextMenu(m.chip());
    await fireEvent.keyDown(document, { key: "Escape" });
    await tick();
    expect(m.popover()).toBeNull();
    expect(document.activeElement).toBe(m.chip());
  });

  it("a pointerdown outside closes it; one inside does not", async () => {
    const m = mount();
    await tick();
    await fireEvent.contextMenu(m.chip());
    await fireEvent.pointerDown(m.popover()!);
    await tick();
    expect(m.popover()).not.toBeNull();
    await fireEvent.pointerDown(document.body);
    await tick();
    expect(m.popover()).toBeNull();
  });

  it("the three rows are Natural, Enunciated and English, all on by default", async () => {
    const m = mount();
    await tick();
    await fireEvent.contextMenu(m.chip());
    for (const name of ["Natural", "Enunciated", "English"]) {
      expect(m.box(name).checked).toBe(true);
      expect(m.box(name).disabled).toBe(false);
    }
    expect(m.popover()!.textContent).not.toContain("At least one stays on.");
  });

  it("the last pass left on is disabled, with 'At least one stays on.'", async () => {
    localStorage.setItem(OFF_KEY, "natural,english,role");
    handsFreePassesPref.init();
    const m = mount();
    await tick();
    await fireEvent.contextMenu(m.chip());
    expect(m.box("Enunciated").checked).toBe(true);
    expect(m.box("Enunciated").disabled).toBe(true);
    expect(m.box("Natural").disabled).toBe(false);
    expect(m.popover()!.textContent).toContain("At least one stays on.");
  });

  it("a change event that would turn the last pass off is refused, and the box snaps back", async () => {
    localStorage.setItem(OFF_KEY, "natural,english,role");
    handsFreePassesPref.init();
    const m = mount();
    await tick();
    await fireEvent.contextMenu(m.chip());
    const last = m.box("Enunciated");
    last.checked = false;
    await fireEvent.change(last);
    expect(last.checked).toBe(true);
    expect(localStorage.getItem(OFF_KEY)).toBe("natural,english,role");
  });

  it("the dot shows iff a pass is off, and the chip's title names it", async () => {
    const m = mount();
    await tick();
    expect(m.chip().querySelector(".passes-dot")).toBeNull();
    await fireEvent.contextMenu(m.chip());
    await fireEvent.click(m.box("Enunciated"));
    await tick();
    expect(m.box("Enunciated").checked).toBe(false);
    expect(localStorage.getItem(OFF_KEY)).toBe("enunciated");
    const dot = m.chip().querySelector(".passes-dot");
    expect(dot).not.toBeNull();
    expect(dot!.getAttribute("aria-hidden")).toBe("true");
    expect(m.chip().title).toContain("Off: Enunciated");
    await fireEvent.click(m.box("Enunciated"));
    await tick();
    expect(m.chip().querySelector(".passes-dot")).toBeNull();
    expect(m.chip().title).not.toContain("Off:");
  });

  it("a stored choice reaches the controller: hands-free steps over the pass", async () => {
    localStorage.setItem(OFF_KEY, "enunciated");
    localStorage.setItem("handsFree", "on");
    handsFreePassesPref.init();
    const m = mount();
    await tick();
    m.ctrl.selectTrack("natural_speed");
    await tick();
    ended();
    await tick();
    expect(m.ctrl.activeSectionType).toBe("translated");
  });

  it("a box ticked in the popover reaches the controller", async () => {
    localStorage.setItem("handsFree", "on");
    const m = mount();
    await tick();
    await fireEvent.contextMenu(m.chip());
    await fireEvent.click(m.box("English"));
    await tick();
    m.ctrl.selectTrack("slow_speed");
    await tick();
    ended();
    await tick();
    // English off and nothing after it: the run is over, still on slow_speed.
    expect(m.ctrl.activeSectionType).toBe("slow_speed");
  });
});
