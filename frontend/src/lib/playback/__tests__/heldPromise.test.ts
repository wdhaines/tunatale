/**
 * An outside pause while a recording loads (review of PR 680, F1). The other tests' `play()` never
 * rejects, so they cannot see what the browser does with the one that was pending.
 */
import { describe, expect, it, vi } from "vitest";
import { createPlaybackController } from "../playbackController.svelte";
import type { KeepAlive } from "../keepAlive";
import type { Cue, LessonAudio } from "#lib/api.js";

// As a browser does it: pause() queues ONE task that sends "pause" and then rejects the play() still pending.
const cue = {
  index: 0,
  start_ms: 0,
  end_ms: 1000,
  section_index: 0,
  section_type: "natural_speed",
  phrase_index: 0,
  role: "female-1",
  language_code: "no",
  text: "God dag",
  ref: { kind: "line", target_index: 0 },
} as Cue;
const audio = {
  audio_id: "a",
  lesson_id: "l",
  cues: [cue],
  sections: ["natural_speed", "slow_speed"].map((t, i) => ({
    audio_id: t,
    section_index: i,
    section_type: t,
    title: t,
    cues: [{ ...cue, section_type: t, section_index: i }],
  })),
} as unknown as LessonAudio;
const task = () => new Promise((r) => setTimeout(r, 0));

function make() {
  let refuse: ((e: Error) => void) | null = null;
  const el = Object.assign(new EventTarget(), {
    currentTime: 0,
    duration: 100,
    paused: true,
    ended: false,
    seeking: false,
    playbackRate: 1,
    src: "",
    error: null,
    play: vi.fn(() => {
      el.paused = false;
      el.dispatchEvent(new Event("play"));
      return new Promise<void>((_, no) => (refuse = no));
    }),
    pause: vi.fn(() => {
      if (el.paused) return;
      el.paused = true;
      const no = refuse;
      setTimeout(() => {
        el.dispatchEvent(new Event("pause"));
        no?.(new Error("AbortError"));
      }, 0);
    }),
  });
  let tell: (on: boolean) => void = () => {};
  const keepAlive = {
    start: vi.fn(),
    stop: vi.fn(),
    destroy: vi.fn(),
    reportTo: vi.fn(),
    onOutside: (f: (on: boolean) => void) => (tell = f),
  } as unknown as KeepAlive;
  const store: Record<string, string> = {};
  const ctrl = createPlaybackController({
    createAudio: () => el as unknown as HTMLAudioElement,
    keepAlive,
    mediaSession: undefined,
    storage: {
      getItem: (k: string) => store[k] ?? null,
      setItem: (k: string, v: string) => (store[k] = v),
    } as unknown as Storage,
    lessonId: "l",
    audioUrl: null,
    audio,
    sectionUrl: (id: string) => id,
  });
  return { ctrl, el, keepAlive, outside: (on: boolean) => tell(on) };
}

describe("an outside pause during a load keeps the silent sound's claim, so its end is heard", () => {
  it("a recording that lands between pause() and its event", async () => {
    const { ctrl, el, keepAlive, outside } = make();
    ctrl.selectTrack("slow_speed", null, true);
    ctrl.play();
    outside(false);
    el.dispatchEvent(new Event("loadedmetadata"));
    await task();
    await task();
    expect(keepAlive.stop).not.toHaveBeenCalled();
  });
  it("a recording with no track change behind it", async () => {
    const { ctrl, keepAlive, outside } = make();
    ctrl.play();
    outside(false);
    await task();
    await task();
    expect(keepAlive.stop).not.toHaveBeenCalled();
  });
  it("control: still loading after a track change", async () => {
    const { ctrl, keepAlive, outside } = make();
    ctrl.selectTrack("slow_speed", null, true);
    ctrl.play();
    outside(false);
    await task();
    await task();
    expect(keepAlive.stop).not.toHaveBeenCalled();
  });
});
