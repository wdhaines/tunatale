/**
 * The controller in a dialogues-only run (tunatale-h0q3.120): the same moves
 * (the end of a track, Section ▶/◀, Repeat) over the three dialogue passes only.
 */
import { describe, it, expect, vi, beforeEach } from "vitest";
import { createPlaybackController } from "../playbackController.svelte";
import type { LessonAudio } from "#lib/api.js";

const ALL = [
  "key_phrases",
  "natural_speed",
  "slow_speed",
  "translated",
  "take_role",
  "affix_drill",
];

const lesson = (types = ALL): LessonAudio => ({
  audio_id: "full",
  lesson_id: "l1",
  cues: null,
  sections: types.map((type, i) => ({
    audio_id: type,
    section_index: i,
    section_type: type,
    title: type,
    cues: [
      {
        index: 0,
        start_ms: 0,
        end_ms: 60_000,
        section_index: i,
        section_type: type,
        phrase_index: 0,
        role: "female-1",
        language_code: "ceb",
        text: "Oo.",
        ref: { kind: "line", target_index: 0 },
      },
    ],
  })),
});

let el: HTMLAudioElement;
let onHandsFreeEnd: ReturnType<typeof vi.fn<() => void>>;

beforeEach(() => {
  localStorage.clear();
  el = new Audio();
  Object.defineProperty(el, "duration", { value: 60, configurable: true });
  let at = 0;
  Object.defineProperty(el, "currentTime", {
    get: () => at,
    set: (v: number) => {
      at = v;
    },
  });
  vi.spyOn(el, "play").mockImplementation(() => {
    el.dispatchEvent(new Event("play"));
    return Promise.resolve();
  });
  vi.spyOn(el, "pause").mockImplementation(() => undefined);
  onHandsFreeEnd = vi.fn<() => void>();
});

function controller(audio = lesson()) {
  const ctrl = createPlaybackController({
    createAudio: () => el,
    keepAlive: {
      start: vi.fn(),
      stop: vi.fn(),
      destroy: vi.fn(),
      reportTo: vi.fn(),
      onOutside: vi.fn(),
    },
    lessonId: "l1",
    audioUrl: null,
    audio,
    onHandsFreeEnd,
  });
  ctrl.setHandsFree(true);
  ctrl.setDialogueRun(true);
  return ctrl;
}
const loaded = () => el.dispatchEvent(new Event("loadedmetadata"));
const ended = () => el.dispatchEvent(new Event("ended"));

describe("a dialogues-only run", () => {
  it("plays the three dialogue passes, then hands off past the role and the drill", () => {
    const ctrl = controller();
    ctrl.selectTrack("natural_speed");
    const played = [ctrl.activeSectionType];
    for (let i = 0; i < 2; i++) {
      ended();
      played.push(ctrl.activeSectionType);
    }
    expect(played).toEqual(["natural_speed", "slow_speed", "translated"]);
    ended();
    expect(onHandsFreeEnd).toHaveBeenCalledTimes(1);
    expect(ctrl.activeSectionType).toBe("translated");
  });

  it("Section ▶ on the last pass hands off", () => {
    const ctrl = controller();
    ctrl.selectTrack("translated");
    ctrl.nextSectionAction();
    expect(onHandsFreeEnd).toHaveBeenCalledTimes(1);
  });

  it("key phrases tapped by hand play, and the run goes on after them", () => {
    const ctrl = controller();
    ctrl.selectTrack("key_phrases");
    ended();
    expect(ctrl.activeSectionType).toBe("natural_speed");
  });

  it.each(["take_role", "affix_drill"])("%s tapped by hand plays, then the run goes on", (type) => {
    const ctrl = controller();
    ctrl.selectTrack(type);
    ended();
    expect(onHandsFreeEnd).toHaveBeenCalledTimes(1);
  });

  it("Repeat goes back to the first dialogue pass that is on, never to key phrases", () => {
    const ctrl = controller();
    ctrl.setRepeatLesson(true);
    ctrl.setSkippedPasses(["natural_speed"]);
    ctrl.selectTrack("translated");
    ended();
    expect(ctrl.activeSectionType).toBe("slow_speed");
    expect(onHandsFreeEnd).not.toHaveBeenCalled();
  });

  it("ending the run leaves what is playing alone, and the full sequence goes on from there", () => {
    const ctrl = controller();
    ctrl.selectTrack("translated");
    const src = el.src;
    vi.mocked(el.play).mockClear();
    ctrl.setDialogueRun(false);
    expect(el.src).toBe(src);
    expect(el.play).not.toHaveBeenCalled();
    ended();
    expect(ctrl.activeSectionType).toBe("take_role");
  });
});

describe("restartSequence", () => {
  it("plays the first pass from its start, not from the place saved in it", () => {
    // Heard to the end last round: resuming there would end the dialogue at once.
    localStorage.setItem(
      "tt-resume-l1",
      JSON.stringify({ section: "natural_speed", position: 59.9 }),
    );
    const ctrl = controller();
    ctrl.restartSequence();
    loaded();
    expect(ctrl.activeSectionType).toBe("natural_speed");
    expect(el.currentTime).toBe(0);
    expect(el.play).toHaveBeenCalled();
  });

  it("can open there without playing", () => {
    const ctrl = controller();
    ctrl.restartSequence(false);
    loaded();
    expect(ctrl.activeSectionType).toBe("natural_speed");
    expect(el.play).not.toHaveBeenCalled();
  });

  it("does nothing on a lesson with no pass to play", () => {
    const ctrl = controller(lesson(["affix_drill"]));
    ctrl.restartSequence();
    expect(el.play).not.toHaveBeenCalled();
  });
});
