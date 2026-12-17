import { describe, it, expect, vi, beforeEach } from "vitest";
import { createPlaybackController } from "../playbackController.svelte";
import type { Cue, LessonAudio } from "#lib/api.js";
import { lessonDrills, readTabs, seekForTab } from "#lib/reading/readTabs.js";
import type { ReadableLesson } from "#lib/api.js";

// tunatale-fyhu items 1 and 4, on the controller the Read tabs drive. Every
// assertion reads audioEl.currentTime / play(): the element is what plays, and
// a test that only checks which method was called passed while ▶ played the
// wrong cue (the instruction and the model share one ref).

function cue(index: number, role: string, target: number | null, sectionType = "affix_drill"): Cue {
  return {
    index,
    start_ms: index * 2000,
    end_ms: index * 2000 + 1500,
    section_index: sectionType === "affix_drill" ? 1 : 0,
    section_type: sectionType,
    phrase_index: index,
    role,
    language_code: "ceb",
    text: role,
    ref: target === null ? { kind: "narration" } : { kind: "drill", target_index: target },
  };
}

// l01p1's shape: the instruction and the model share drill 0's ref.
const drillCues = [
  cue(0, "narrator", null),
  cue(1, "instruction", 0),
  cue(2, "model", 0),
  cue(3, "prompt", 1),
  cue(4, "answer", 1),
];
const instruction = drillCues[1];
const model = drillCues[2];
const nsCues = [
  { ...cue(0, "line", null, "natural_speed"), ref: { kind: "line", target_index: 0 } },
] as Cue[];

const audio: LessonAudio = {
  audio_id: "a1",
  lesson_id: "l1",
  sections: [
    {
      audio_id: "s-ns",
      section_index: 0,
      section_type: "natural_speed",
      title: "Dialogue",
      cues: nsCues,
    },
    {
      audio_id: "s-drill",
      section_index: 1,
      section_type: "affix_drill",
      title: "Drill",
      cues: drillCues,
    },
  ],
  cues: nsCues,
};

function fakeAudio(): HTMLAudioElement {
  const listeners = new Map<string, Set<EventListener>>();
  return {
    currentTime: 0,
    duration: 60,
    paused: true,
    playbackRate: 1,
    src: "",
    volume: 1,
    addEventListener: vi.fn((type: string, h: EventListener) => {
      if (!listeners.has(type)) listeners.set(type, new Set());
      listeners.get(type)!.add(h);
    }),
    removeEventListener: vi.fn((type: string, h: EventListener) => listeners.get(type)?.delete(h)),
    dispatchEvent: vi.fn((e: Event) => {
      for (const h of listeners.get(e.type) ?? []) h(e);
      return true;
    }),
    play: vi.fn(() => Promise.resolve()),
    pause: vi.fn(),
    load: vi.fn(),
  } as unknown as HTMLAudioElement;
}

function storageWith(entries: Record<string, string> = {}): Storage {
  const store = { ...entries };
  return {
    getItem: (k: string) => store[k] ?? null,
    setItem: (k: string, v: string) => void (store[k] = v),
    removeItem: (k: string) => void delete store[k],
    clear: () => {},
    key: () => "",
    length: 0,
  } as unknown as Storage;
}

let el: HTMLAudioElement;
beforeEach(() => {
  el = fakeAudio();
});

function mk(storage = storageWith(), audioUrl: string | null = null) {
  return createPlaybackController({
    createAudio: () => el,
    mediaSession: undefined,
    storage,
    lessonId: "l1",
    lessonTitle: "Lesson 1",
    audioUrl,
    audio,
    sectionUrl: (id: string) => `/api/audio/${id}`,
  });
}
const loaded = () => el.dispatchEvent(new Event("loadedmetadata"));

describe("playCue: a drill's Model ▶ plays the model, not the instruction that shares its ref", () => {
  it("on the drill recording, seeks to the cue's own start and plays", () => {
    const ctrl = mk();
    ctrl.selectTrack("affix_drill");
    loaded();
    ctrl.playCue("affix_drill", model);
    expect(el.currentTime).toBe(model.start_ms / 1000);
    expect(el.currentTime).not.toBe(instruction.start_ms / 1000);
    expect(el.play).toHaveBeenCalled();
  });

  it("from another recording, switches to the drill's and lands on the cue once it loads", () => {
    const ctrl = mk();
    ctrl.selectTrack("natural_speed");
    loaded();
    ctrl.playCue("affix_drill", model);
    expect(ctrl.activeSectionType).toBe("affix_drill");
    loaded();
    expect(el.currentTime).toBe(model.start_ms / 1000);
    expect(el.play).toHaveBeenCalled();
  });
});

describe("a drill ▶ tapped while its recording is still loading (review of PR #528, F2)", () => {
  it("plays once loaded, from the cue tapped, the track having just been selected", () => {
    const ctrl = mk();
    ctrl.selectTrack("affix_drill");
    ctrl.playCue("affix_drill", model);
    loaded();
    expect(el.currentTime).toBe(model.start_ms / 1000);
    expect(el.play).toHaveBeenCalled();
  });

  it("plays once loaded on a one-file lesson too, where no track swap is pending", () => {
    const ctrl = mk(storageWith(), "/api/audio/a1"); // on natural_speed, its one file loading
    ctrl.playCue("natural_speed", { ...nsCues[0], start_ms: 4000 });
    loaded();
    expect(el.currentTime).toBe(4);
    expect(el.play).toHaveBeenCalledTimes(1);
  });

  it("does not play when a track change came between the tap and the load", () => {
    const ctrl = mk(storageWith(), "/api/audio/a1");
    ctrl.playCue("natural_speed", { ...nsCues[0], start_ms: 4000 });
    ctrl.selectTrack("affix_drill");
    loaded();
    expect(el.play).not.toHaveBeenCalled();
  });
});

describe("a seek made before the recording has loaded survives the load", () => {
  it("is not overwritten by the lesson's saved place", () => {
    const ctrl = mk(
      storageWith({ "tt-resume-l1": JSON.stringify({ section: "affix_drill", position: 1 }) }),
    );
    ctrl.selectTrack("affix_drill");
    ctrl.seekToCue(drillCues[3]);
    loaded();
    expect(el.currentTime).toBe(6);
  });

  it("on a one-file lesson, with no track swap, is not overwritten by the saved place either", () => {
    const ctrl = mk(
      storageWith({ "tt-resume-l1": JSON.stringify({ section: null, position: 1 }) }),
      "/api/audio/a1",
    );
    ctrl.seekTo(9);
    loaded();
    expect(el.currentTime).toBe(9);
    expect(ctrl.currentTime).toBe(9);
  });

  it("is not overwritten by the track swap's own seek", () => {
    const ctrl = mk();
    ctrl.selectTrack("affix_drill");
    ctrl.seekTo(8);
    loaded();
    expect(el.currentTime).toBe(8);
  });

  it("is dropped by a later track change, which picks its own place", () => {
    const ctrl = mk();
    ctrl.selectTrack("affix_drill");
    ctrl.seekTo(8);
    ctrl.selectTrack("natural_speed");
    loaded();
    expect(el.currentTime).toBe(0);
  });

  it("once loaded, a seek is applied at once and a later load does not replay it", () => {
    const ctrl = mk();
    ctrl.selectTrack("affix_drill");
    loaded();
    ctrl.seekTo(8);
    expect(el.currentTime).toBe(8);
    el.currentTime = 3;
    loaded();
    expect(el.currentTime).toBe(3);
  });
});

// tunatale-h0q3.16 S3: live days 13 and 14 open with a question drill, whose
// instruction is narration, and every narration cue shares one ref.
describe("a drill tab tapped from the dialogue", () => {
  const questions = [
    { ...cue(0, "narrator", null), language_code: "en" },
    { ...cue(1, "narrator", null), language_code: "en" },
    cue(2, "prompt", 0),
    cue(3, "answer", 0),
    { ...cue(4, "narrator", null), language_code: "en" },
    cue(5, "prompt", 1),
    cue(6, "answer", 1),
  ];
  const withQuestions: LessonAudio = {
    ...audio,
    sections: [audio.sections[0], { ...audio.sections[1], cues: questions }],
  };
  const lesson = { key_phrases: [], sections: [], drill: null } as unknown as ReadableLesson;

  it.each([false, true])("lands on that drill's own first cue; playing stays %s", (playing) => {
    const ctrl = createPlaybackController({
      createAudio: () => el,
      mediaSession: undefined,
      storage: storageWith(),
      lessonId: "l1",
      lessonTitle: "Lesson 1",
      audioUrl: null,
      audio: withQuestions,
      sectionUrl: (id: string) => `/api/audio/${id}`,
    });
    ctrl.selectTrack("natural_speed");
    loaded();
    if (playing) el.dispatchEvent(new Event("play"));
    const tab = readTabs(lesson, lessonDrills(withQuestions)).find((x) => x.id === "drill-2")!;
    seekForTab(tab, ctrl, withQuestions);
    loaded();
    expect(ctrl.activeSectionType).toBe("affix_drill");
    expect(el.currentTime).toBe(questions[4].start_ms / 1000);
    expect(el.play).toHaveBeenCalledTimes(playing ? 1 : 0);
  });
});
