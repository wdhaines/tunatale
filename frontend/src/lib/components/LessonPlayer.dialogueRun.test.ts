/**
 * The player in a dialogues-only run (tunatale-h0q3.120).
 */
import { describe, it, expect, vi, afterAll, beforeAll, beforeEach } from "vitest";
import { render, fireEvent } from "@testing-library/svelte";
import { tick } from "svelte";

import PillSyncHarness from "../../test/PillSyncHarness.svelte";
import { handsFreePassesPref, handsFreePref } from "#lib/stores/handsFreePref.svelte.js";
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

const OFF_KEY = "handsFreePassesOff";

beforeEach(() => {
  localStorage.clear();
  sessionStorage.clear();
  handsFreePassesPref.init();
  handsFreePref.init();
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

const SECTIONS = ["key_phrases", "natural_speed", "slow_speed", "translated", "take_role"];
const audio: LessonAudio = {
  audio_id: "a1",
  lesson_id: "l1",
  sections: SECTIONS.map((type, i) => ({
    audio_id: `s${i + 1}`,
    section_index: i,
    section_type: type,
    title: type,
    role: type === "take_role" ? "female-1" : null,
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
// The keep-alive builds an element too, on a blob: URL.
const el = () => created.filter((a) => !a.src.startsWith("blob:")).at(-1)!;
const ended = () => el().dispatchEvent(new Event("ended"));

const src = () => el().src.split("/").pop();
const played = () => vi.mocked(HTMLAudioElement.prototype.play).mock.contexts.includes(el());

async function mount({ handedOff = true, compact = false } = {}) {
  if (handedOff) handsFreePref.armHandoff();
  vi.mocked(HTMLAudioElement.prototype.play).mockClear();
  const onSequenceEnd = vi.fn();
  let ctrl!: PlaybackController;
  const props = {
    audio,
    onController: (c: PlaybackController) => (ctrl = c),
    onSequenceEnd,
    compact,
    inDialogueRun: true,
  };
  const r = render(PillSyncHarness, { props });
  await tick();
  return { ...r, props, onSequenceEnd, ctrl: () => ctrl };
}

describe("a lesson the run arrives at", () => {
  it("plays from the first dialogue pass, not the key phrases", async () => {
    handsFreePref.set("on");
    await mount();
    expect(src()).toBe("s2");
    expect(played()).toBe(true);
  });

  it("S8 with natural off, plays from enunciated", async () => {
    localStorage.setItem(OFF_KEY, "natural");
    handsFreePassesPref.init();
    handsFreePref.set("on");
    await mount();
    expect(src()).toBe("s3");
  });

  it("a device with only Take a Role on plays all three dialogue passes", async () => {
    localStorage.setItem(OFF_KEY, "natural,enunciated,english");
    handsFreePassesPref.init();
    handsFreePref.set("on");
    const { onSequenceEnd } = await mount();
    const order = [src()];
    for (let i = 0; i < 2; i++) {
      ended();
      order.push(src());
    }
    ended();
    expect(order).toEqual(["s2", "s3", "s4"]);
    expect(onSequenceEnd).toHaveBeenCalledTimes(1);
  });

  it("opens there but stays paused with hands-free off", async () => {
    localStorage.setItem(
      "lessonPlayerSelection",
      JSON.stringify({ phase: "key_phrases", enunciation: "natural", english: "off" }),
    );
    handsFreePref.set("off");
    await mount();
    expect(src()).toBe("s2");
    expect(played()).toBe(false);
  });

  it("the pass chooser offers the dialogue's passes, and no note on the key phrases", async () => {
    handsFreePref.set("on");
    const { container } = await mount();
    await fireEvent.contextMenu(container.querySelector(".hands-free-toggle")!);
    const popover = container.querySelector(".hands-free-passes")!;
    expect([...popover.querySelectorAll("label")].map((l) => l.textContent!.trim())).toEqual([
      "Natural",
      "Enunciated",
      "English",
    ]);
    expect(popover.textContent).not.toContain("Key phrases");
  });
});

describe("a reload in the run", () => {
  it("keeps the pass it was on, paused", async () => {
    handsFreePref.set("on");
    localStorage.setItem("tt-resume-l1", JSON.stringify({ section: "slow_speed", position: 12 }));
    await mount({ handedOff: false });
    expect(src()).toBe("s3");
    expect(played()).toBe(false);
  });

  it("with no place saved, opens at the first dialogue pass", async () => {
    handsFreePref.set("on");
    localStorage.setItem(
      "lessonPlayerSelection",
      JSON.stringify({ phase: "key_phrases", enunciation: "natural", english: "off" }),
    );
    await mount({ handedOff: false });
    expect(src()).toBe("s2");
    expect(played()).toBe(false);
  });
});

it("on Read the sequence is the full one, as ever", async () => {
  handsFreePref.set("on");
  const { ctrl, onSequenceEnd } = await mount({ handedOff: false, compact: true });
  ctrl().selectTrack("translated");
  ctrl().nextSectionAction();
  expect(onSequenceEnd).not.toHaveBeenCalled();
  expect(src()).toBe("s5");
});
