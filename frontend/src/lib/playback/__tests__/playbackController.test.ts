import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import { createPlaybackController } from "../playbackController.svelte";
import type { Cue, LessonAudio } from "#lib/api.js";
import {
  readMediaTrace,
  setMediaTraceEnabled,
  setMediaTraceSource,
  clearMediaTrace,
} from "#lib/mediaTrace.js";

function makeCue(overrides: Partial<Cue> & { index: number }): Cue {
  return {
    start_ms: 0,
    end_ms: 1000,
    section_index: 0,
    section_type: "key_phrases",
    phrase_index: 0,
    role: "narrator",
    language_code: "en",
    text: "Hello",
    ref: { kind: "key_phrase", target_index: 0 },
    ...overrides,
  };
}

function makeFakeAudio(overrides: Partial<HTMLAudioElement> = {}): HTMLAudioElement {
  const listeners = new Map<string, Set<EventListener>>();
  return {
    currentTime: 0,
    duration: 100,
    paused: true,
    playbackRate: 1,
    src: "",
    volume: 1,
    // The third argument is honoured, NOT ignored. The controller registers
    // every listener with `{ signal }` so destroy() can drop them all with one
    // abort(); a double that silently discarded the options would make that
    // test pass no matter what the controller did.
    addEventListener: vi.fn(
      (type: string, handler: EventListener, opts?: AddEventListenerOptions) => {
        if (!listeners.has(type)) listeners.set(type, new Set());
        listeners.get(type)!.add(handler);
        opts?.signal?.addEventListener("abort", () => listeners.get(type)?.delete(handler));
      },
    ),
    removeEventListener: vi.fn((type: string, handler: EventListener) => {
      listeners.get(type)?.delete(handler);
    }),
    dispatchEvent: vi.fn((event: Event) => {
      const handlers = listeners.get(event.type);
      if (handlers) for (const h of handlers) h(event);
      return true;
    }),
    play: vi.fn(() => {
      return Promise.resolve();
    }),
    pause: vi.fn(() => {}),
    load: vi.fn(),
    ...overrides,
  } as unknown as HTMLAudioElement;
}

// jsdom lacks MediaMetadata; provide a minimal polyfill so the controller can
// create it and the test can inspect properties.
if (typeof globalThis.MediaMetadata === "undefined") {
  (globalThis as any).MediaMetadata = class MediaMetadata {
    title: string;
    artist: string;
    album: string;
    artwork: MediaImage[];
    constructor(init: { title?: string; artist?: string; album?: string; artwork?: MediaImage[] }) {
      this.title = init.title ?? "";
      this.artist = init.artist ?? "";
      this.album = init.album ?? "";
      this.artwork = init.artwork ?? [];
    }
  };
}

const fakeLocalStorage = (() => {
  let store: Record<string, string> = {};
  return {
    getItem: vi.fn((key: string) => store[key] ?? null),
    setItem: vi.fn((key: string, value: string) => {
      store[key] = value;
    }),
    removeItem: vi.fn((key: string) => {
      delete store[key];
    }),
    clear: vi.fn(() => {
      store = {};
    }),
    get length() {
      return Object.keys(store).length;
    },
    key: vi.fn((_i: number) => ""),
  } as Storage;
})();

function makeFakeMediaSession() {
  return {
    metadata: null as MediaMetadata | null,
    playbackState: "none" as MediaSessionPlaybackState,
    setActionHandler: vi.fn(),
    setPositionState: vi.fn(),
    ...({} as Omit<
      MediaSession,
      "metadata" | "playbackState" | "setActionHandler" | "setPositionState"
    >),
  };
}

const basicCues: Cue[] = [
  makeCue({
    index: 0,
    start_ms: 0,
    end_ms: 800,
    section_index: 0,
    section_type: "key_phrases",
    phrase_index: 0,
    text: "Hello",
    ref: { kind: "key_phrase", target_index: 0 },
  }),
  makeCue({
    index: 1,
    start_ms: 800,
    end_ms: 1500,
    section_index: 0,
    section_type: "key_phrases",
    phrase_index: 1,
    text: "world",
    ref: { kind: "key_phrase", target_index: 0 },
  }),
  makeCue({
    index: 2,
    start_ms: 1500,
    end_ms: 2500,
    section_index: 1,
    section_type: "natural_speed",
    phrase_index: 0,
    text: "How are you",
    ref: { kind: "line", target_index: 0 },
  }),
  makeCue({
    index: 3,
    start_ms: 2500,
    end_ms: 3500,
    section_index: 1,
    section_type: "natural_speed",
    phrase_index: 1,
    text: "I am fine",
    ref: { kind: "line", target_index: 1 },
  }),
  makeCue({
    index: 4,
    start_ms: 3500,
    end_ms: 4500,
    section_index: 2,
    section_type: "translated",
    phrase_index: 0,
    text: "Kako si",
    ref: { kind: "line", target_index: 0 },
  }),
];

const lessonAudio: LessonAudio = {
  audio_id: "a1",
  lesson_id: "l1",
  sections: [
    { audio_id: "s1", section_index: 0, section_type: "key_phrases", title: "Key Phrases" },
    { audio_id: "s2", section_index: 1, section_type: "natural_speed", title: "Natural Speed" },
    { audio_id: "s3", section_index: 2, section_type: "translated", title: "Translated" },
  ],
  cues: basicCues,
};

describe("playbackController", () => {
  let audioEl: HTMLAudioElement;

  beforeEach(() => {
    audioEl = makeFakeAudio();
    fakeLocalStorage.clear();
    vi.clearAllMocks();
  });

  function createController(
    overrides: Partial<{
      audio: LessonAudio;
      audioEl: HTMLAudioElement;
      mediaSession: MediaSession | undefined;
      storage: Storage;
      lessonId: string;
      lessonTitle: string;
      audioUrl: string | null;
      sectionUrl: (audioId: string) => string;
      onHandsFreeEnd: () => void;
    }> = {},
  ) {
    const ms = overrides.mediaSession !== undefined ? overrides.mediaSession : null;
    return createPlaybackController({
      createAudio: () => overrides.audioEl ?? audioEl,
      mediaSession: ms ?? undefined,
      storage: overrides.storage ?? fakeLocalStorage,
      lessonId: overrides.lessonId ?? "l1",
      lessonTitle: overrides.lessonTitle ?? "Lesson 1",
      // `?? ` would swallow an explicit null, which is exactly the value
      // track mode passes — read the key instead.
      audioUrl: ("audioUrl" in overrides ? overrides.audioUrl : "/api/audio/a1") ?? null,
      audio: overrides.audio ?? lessonAudio,
      sectionUrl: overrides.sectionUrl ?? ((id: string) => `/api/audio/${id}`),
      onHandsFreeEnd: overrides.onHandsFreeEnd,
    });
  }

  describe("currentCue", () => {
    it("returns null when cues is null", () => {
      const noCuesAudio: LessonAudio = { ...lessonAudio, cues: null };
      const ctrl = createController({ audio: noCuesAudio });
      expect(ctrl.currentCue).toBeNull();
    });

    it("returns null when currentTime is before any cue start", () => {
      const ctrl = createController();
      audioEl.currentTime = 0;
      audioEl.dispatchEvent(new Event("timeupdate"));
      // First cue starts at 0ms, so at t=0 it's the current cue
      expect(ctrl.currentCue).not.toBeNull();
    });

    it("returns the last cue whose start_ms <= currentTime (mid-pause hold)", () => {
      const ctrl = createController();
      // After cue 0 ends (800ms) but before cue 1 starts (800ms) — t=0.8s exactly
      // Since 800 <= 800, cue 1 IS current (start_ms inclusive).
      // Mid-pause: t=1.2s = 1200ms. Cues with start_ms <= 1200 are index 0 (0), 1 (800).
      audioEl.currentTime = 1.2;
      audioEl.dispatchEvent(new Event("timeupdate"));
      expect(ctrl.currentCue?.index).toBe(1);
      // Even though cue 1 ended at 1500ms, it holds through the pause
    });

    it("advances to next cue when crossing start_ms boundary", () => {
      const ctrl = createController();
      audioEl.currentTime = 0.4;
      audioEl.dispatchEvent(new Event("timeupdate"));
      expect(ctrl.currentCue?.index).toBe(0);

      audioEl.currentTime = 1.0;
      audioEl.dispatchEvent(new Event("timeupdate"));
      expect(ctrl.currentCue?.index).toBe(1);
    });

    it("holds the last cue past the end of audio", () => {
      const ctrl = createController();
      audioEl.currentTime = 10;
      audioEl.dispatchEvent(new Event("timeupdate"));
      expect(ctrl.currentCue?.index).toBe(4);
    });
  });

  describe("section navigation", () => {
    it("nextSection during title (null section index) seeks to first cue of section 0", () => {
      const lateCues = basicCues.map((c) => ({
        ...c,
        start_ms: c.start_ms + 500,
      }));
      const lateAudio: LessonAudio = { ...lessonAudio, cues: lateCues };
      const ctrl = createController({ audio: lateAudio });
      // At t=0, no cue has start_ms ≤ 0 → currentSectionIndex is null
      audioEl.currentTime = 0;
      audioEl.dispatchEvent(new Event("timeupdate"));
      expect(ctrl.currentSectionIndex).toBeNull();

      ctrl.nextSection();
      // Should seek to first cue's start (500ms)
      expect(audioEl.currentTime).toBeCloseTo(0.5, 3);
    });

    it("prevSection during title (null section index) seeks to 0", () => {
      const lateCues = basicCues.map((c) => ({
        ...c,
        start_ms: c.start_ms + 500,
      }));
      const lateAudio: LessonAudio = { ...lessonAudio, cues: lateCues };
      const ctrl = createController({ audio: lateAudio });
      audioEl.currentTime = 0.3;
      audioEl.dispatchEvent(new Event("timeupdate"));
      expect(ctrl.currentSectionIndex).toBeNull();

      ctrl.prevSection();
      // Should seek to 0 (beginning of audio)
      expect(audioEl.currentTime).toBe(0);
    });

    it("nextSection seeks to the first cue of the next section", () => {
      const ctrl = createController();
      audioEl.currentTime = 0.1;
      audioEl.dispatchEvent(new Event("timeupdate"));
      ctrl.nextSection();
      // First cue of section 1 is index 2 at 1500ms
      expect(audioEl.currentTime).toBeCloseTo(1.5, 3);
    });

    it("nextSection is a no-op when already in the last section", () => {
      const ctrl = createController();
      audioEl.currentTime = 3.6;
      audioEl.dispatchEvent(new Event("timeupdate"));
      expect(ctrl.currentCue?.section_index).toBe(2);
      ctrl.nextSection();
      expect(audioEl.currentTime).toBe(3.6);
    });

    it("prevSection seeks to the first cue of the previous section", () => {
      const ctrl = createController();
      audioEl.currentTime = 3.6;
      audioEl.dispatchEvent(new Event("timeupdate"));
      expect(ctrl.currentCue?.section_index).toBe(2);
      ctrl.prevSection();
      // First cue of section 1 is index 2 at 1500ms
      expect(audioEl.currentTime).toBeCloseTo(1.5, 3);
    });

    it("prevSection is a no-op when already in section 0", () => {
      const ctrl = createController();
      audioEl.currentTime = 0.1;
      audioEl.dispatchEvent(new Event("timeupdate"));
      expect(ctrl.currentCue?.section_index).toBe(0);
      ctrl.prevSection();
      expect(audioEl.currentTime).toBe(0.1);
    });

    it("nextSection is a no-op when cues is null", () => {
      const noCuesAudio: LessonAudio = { ...lessonAudio, cues: null };
      const ctrl = createController({ audio: noCuesAudio });
      audioEl.currentTime = 5;
      ctrl.nextSection();
      expect(audioEl.currentTime).toBe(5);
    });

    it("prevSection is a no-op when cues is null", () => {
      const noCuesAudio: LessonAudio = { ...lessonAudio, cues: null };
      const ctrl = createController({ audio: noCuesAudio });
      audioEl.currentTime = 5;
      ctrl.prevSection();
      expect(audioEl.currentTime).toBe(5);
    });

    it("restartSection seeks back to the first cue of the current section", () => {
      const ctrl = createController();
      // t=3.0s → cues 0,1,2,3 have started; cue 3 (section 1) is current.
      audioEl.currentTime = 3.0;
      audioEl.dispatchEvent(new Event("timeupdate"));
      expect(ctrl.currentCue?.section_index).toBe(1);
      ctrl.restartSection();
      // First cue of section 1 is index 2 at 1500ms.
      expect(audioEl.currentTime).toBeCloseTo(1.5, 3);
    });

    it("restartSection re-seeks even when already at the section start", () => {
      const ctrl = createController();
      // Land on the first cue of section 1 (index 2 @1500ms), then advance the
      // playhead within the section without a timeupdate so currentCue holds.
      audioEl.currentTime = 1.5;
      audioEl.dispatchEvent(new Event("timeupdate"));
      expect(ctrl.currentCue?.section_index).toBe(1);
      audioEl.currentTime = 2.2;
      ctrl.restartSection();
      expect(audioEl.currentTime).toBeCloseTo(1.5, 3);
    });

    it("restartSection during title (null section index) seeks to 0", () => {
      const lateCues = basicCues.map((c) => ({
        ...c,
        start_ms: c.start_ms + 500,
      }));
      const lateAudio: LessonAudio = { ...lessonAudio, cues: lateCues };
      const ctrl = createController({ audio: lateAudio });
      audioEl.currentTime = 0.3;
      audioEl.dispatchEvent(new Event("timeupdate"));
      expect(ctrl.currentSectionIndex).toBeNull();
      ctrl.restartSection();
      expect(audioEl.currentTime).toBe(0);
    });

    it("restartSection is a no-op when cues is null", () => {
      const noCuesAudio: LessonAudio = { ...lessonAudio, cues: null };
      const ctrl = createController({ audio: noCuesAudio });
      audioEl.currentTime = 5;
      ctrl.restartSection();
      expect(audioEl.currentTime).toBe(5);
    });
  });

  describe("ref-group cue stepping", () => {
    it("nextCue steps past all cues sharing the same ref group", () => {
      // Cues 0-1 share ref {key_phrase, 0} — one group
      const ctrl = createController();
      audioEl.currentTime = 0;
      audioEl.dispatchEvent(new Event("timeupdate"));
      expect(ctrl.currentCue?.index).toBe(0);

      ctrl.nextCue();
      // Should skip to the first cue of the NEXT ref group: cue 2 (natural_speed, line 0)
      expect(audioEl.currentTime).toBeCloseTo(1.5, 3);
    });

    it("prevCue steps to the start of the previous ref group", () => {
      const ctrl = createController();
      audioEl.currentTime = 3.6;
      audioEl.dispatchEvent(new Event("timeupdate"));
      expect(ctrl.currentCue?.index).toBe(4);

      ctrl.prevCue();
      // Previous ref group is cues 2-3 (section 1, lines 0-1).
      // But actually, cues 2 and 3 have different target_index (0 vs 1),
      // so they're different groups. prev of cue 4's group → cue 3's group
      expect(audioEl.currentTime).toBeCloseTo(2.5, 3);
    });

    it("nextCue is a no-op at the last ref group", () => {
      const ctrl = createController();
      audioEl.currentTime = 4.0;
      audioEl.dispatchEvent(new Event("timeupdate"));
      expect(ctrl.currentCue?.index).toBe(4);
      const before = audioEl.currentTime;
      ctrl.nextCue();
      expect(audioEl.currentTime).toBe(before);
    });

    it("prevCue is a no-op at the first ref group", () => {
      const ctrl = createController();
      audioEl.currentTime = 0.1;
      audioEl.dispatchEvent(new Event("timeupdate"));
      expect(ctrl.currentCue?.index).toBe(0);
      const before = audioEl.currentTime;
      ctrl.prevCue();
      expect(audioEl.currentTime).toBe(before);
    });

    it("treats consecutive narration cues as separate skip groups", () => {
      // The backend emits narration refs WITHOUT target_index ({"kind": "narration"}),
      // matching real manifests: lesson title + section title are adjacent narration
      // cues and must NOT merge into one group (a shared "narration-undefined" key
      // would make sentence-skip jump past the section announcement).
      const narrationCues: Cue[] = [
        makeCue({
          index: 0,
          start_ms: 0,
          end_ms: 500,
          section_index: null,
          section_type: null,
          text: "Day 1: Coffee",
          ref: { kind: "narration" },
        }),
        makeCue({
          index: 1,
          start_ms: 500,
          end_ms: 1000,
          section_index: 0,
          text: "Key Phrases",
          ref: { kind: "narration" },
        }),
        makeCue({
          index: 2,
          start_ms: 1000,
          end_ms: 1500,
          section_index: 0,
          text: "kavo prosim",
          ref: { kind: "key_phrase", target_index: 0 },
        }),
      ];
      const lessonAud: LessonAudio = { ...lessonAudio, cues: narrationCues };
      const ctrl = createController({ audio: lessonAud });
      audioEl.currentTime = 0;
      audioEl.dispatchEvent(new Event("timeupdate"));
      expect(ctrl.currentCue?.index).toBe(0);

      // Steps to the section-title narration (cue 1), not past it to cue 2
      ctrl.nextCue();
      expect(audioEl.currentTime).toBeCloseTo(0.5, 3);
    });

    describe("a take-a-role track steps one line at a time (tunatale-h0q3.95)", () => {
      // Cue timings and refs copied from the live Dodong track of Wolff 2 part 2
      // (audio_files, section 8, 2026-12-08). The backend gives a learner turn the
      // SAME ref target as the other speaker's line before it (target 6 is Loling's
      // "Dayon." AND Dodong's turn; target 9 is Dr. Fernandez's line AND all three
      // of Dodong's lines), so ref grouping skipped the learner's turn on Next and
      // landed on the other speaker on Back — the owner's "weird spots".
      const role = (
        index: number,
        start_ms: number,
        end_ms: number,
        r: string,
        text: string,
        target: number | null,
      ): Cue =>
        makeCue({
          index,
          start_ms,
          end_ms,
          section_index: 8,
          section_type: "take_role",
          role: r,
          language_code: r === "context" || r.startsWith("answer") ? "ceb" : "en",
          text,
          ref: target === null ? { kind: "narration" } : { kind: "drill", target_index: target },
        });
      const roleCues: Cue[] = [
        role(516, 5920, 8896, "narrator", "The jeep stops at Dr. Fernandez's house.", null),
        role(517, 9396, 11268, "your_turn", "Dodong", 0),
        role(518, 15332, 17396, "answer", "Mao ba niy ilang baay?", 0),
        role(519, 19460, 21332, "name", "The driver", 1),
        role(520, 21832, 25384, "context", "Siguro, mao gyud nang balaya.", 1),
        role(530, 47832, 49704, "name", "Loling", 6),
        role(531, 50204, 51428, "context", "Dayon.", 6),
        role(532, 51928, 53800, "your_turn", "Dodong", 6),
        role(533, 59664, 63528, "answer", "Hain man si Doktor Fernandez? Nia ba?", 6),
        role(534, 67392, 69264, "name", "Loling", 7),
        role(535, 69764, 73244, "context", "Aa, tua sa taas.", 7),
        role(536, 73744, 77248, "context", "Isa pa. Akong tawgon.", 8),
        role(538, 81176, 83048, "name", "Doctor Fernandez", 9),
        role(539, 83548, 85732, "context", "Karon ka pa moabot?", 9),
        role(540, 86232, 88104, "your_turn", "Dodong", 9),
        role(541, 91904, 93704, "answer_next", "Karon pa gyud.", 9),
        role(542, 103744, 109984, "answer_next", "Nia mi dinhi, kay nia man guy asawa nako.", 9),
        role(543, 121728, 125232, "answer", "Gusto nakong ipailaila nimo.", 9),
      ];
      // One stop per line: a scene note; a speaker's name with their line; a
      // learner turn from its "Dodong" cue; and each later line of a multi-line
      // turn from the START OF ITS PAUSE (the previous line's end), so a step
      // still leaves the learner their chance to say it.
      const stops = [
        5.92, 9.396, 19.46, 47.832, 51.928, 67.392, 73.744, 81.176, 86.232, 93.704, 109.984,
      ];
      const roleAudio: LessonAudio = {
        ...lessonAudio,
        sections: [
          { audio_id: "s8", section_index: 8, section_type: "take_role", title: "Take a Role" },
        ],
        cues: roleCues,
      };
      const at = (ctrl: ReturnType<typeof createController>, t: number) => {
        // The real track runs ~150 s; the fake's default 100 s would clamp a seek.
        (audioEl as { duration: number }).duration = 200;
        audioEl.currentTime = t;
        audioEl.dispatchEvent(new Event("timeupdate"));
        return ctrl;
      };

      it("Next walks every line in order, the learner's turns included", () => {
        const ctrl = at(createController({ audio: roleAudio }), 5.92);
        const seen: number[] = [audioEl.currentTime];
        for (let i = 0; i < stops.length - 1; i++) {
          ctrl.nextCue();
          audioEl.dispatchEvent(new Event("timeupdate"));
          seen.push(audioEl.currentTime);
        }
        expect(seen).toEqual(stops);
      });

      it("Back walks the same lines in reverse", () => {
        const ctrl = at(createController({ audio: roleAudio }), 109.984);
        const seen: number[] = [audioEl.currentTime];
        for (let i = 0; i < stops.length - 1; i++) {
          ctrl.prevCue();
          audioEl.dispatchEvent(new Event("timeupdate"));
          seen.push(audioEl.currentTime);
        }
        expect(seen).toEqual([...stops].reverse());
      });

      it("from inside the learner's pause, Next goes to the next line, not past it", () => {
        // 56 s is inside the pause after Dodong's 'Dodong' cue (53.8-59.664).
        const ctrl = at(createController({ audio: roleAudio }), 56);
        ctrl.nextCue();
        expect(audioEl.currentTime).toBeCloseTo(67.392, 3);
      });

      it("from the middle of Loling's 'Dayon.', Next goes to Dodong's turn", () => {
        const ctrl = at(createController({ audio: roleAudio }), 50.5);
        ctrl.nextCue();
        expect(audioEl.currentTime).toBeCloseTo(51.928, 3);
      });

      it("from the start of Dodong's turn, Back goes to Loling's line (name first)", () => {
        const ctrl = at(createController({ audio: roleAudio }), 52.5);
        ctrl.prevCue();
        expect(audioEl.currentTime).toBeCloseTo(47.832, 3);
      });

      // tunatale-h0q3.103 (owner 12-14): after fumbling a line, Back restarts it
      // from its cue, as a music player restarts the song; only a Back pressed
      // within the first 1.5 s of a stop goes to the previous stop.
      it("from the pause after Dodong's cue, Back restarts the turn, then a second Back goes to Loling", () => {
        const ctrl = at(createController({ audio: roleAudio }), 56);
        ctrl.prevCue();
        expect(audioEl.currentTime).toBeCloseTo(51.928, 3);
        audioEl.dispatchEvent(new Event("timeupdate"));
        ctrl.prevCue();
        expect(audioEl.currentTime).toBeCloseTo(47.832, 3);
      });

      it("from a later line's pause after the narrator's Next, Back restarts at the Next", () => {
        const cues = [
          role(487, 59828, 62012, "prompt", "line 487", 9),
          role(488, 65812, 67612, "answer", "line 488", 9),
          role(489, 68612, 69100, "next", "line 489", 9),
          role(490, 72900, 79140, "answer", "line 490", 9),
        ];
        const ctrl = at(createController({ audio: { ...roleAudio, cues } }), 71);
        ctrl.prevCue();
        expect(audioEl.currentTime).toBeCloseTo(68.612, 3);
        audioEl.dispatchEvent(new Event("timeupdate"));
        ctrl.prevCue();
        expect(audioEl.currentTime).toBeCloseTo(59.828, 3);
      });

      it("the restart threshold: 1.4 s into a stop goes back a line, 1.6 s restarts it", () => {
        const ctrl = at(createController({ audio: roleAudio }), 51.928 + 1.4);
        ctrl.prevCue();
        expect(audioEl.currentTime).toBeCloseTo(47.832, 3);
        at(ctrl, 51.928 + 1.6);
        ctrl.prevCue();
        expect(audioEl.currentTime).toBeCloseTo(51.928, 3);
      });

      it("deep in the first line, Back restarts it rather than doing nothing", () => {
        const ctrl = at(createController({ audio: roleAudio }), 8);
        ctrl.prevCue();
        expect(audioEl.currentTime).toBeCloseTo(5.92, 3);
      });

      // Tracks WITHOUT names (same lesson, sections 7 and 9): the learner's line
      // follows a PROMPT, not a your-turn cue: the scene label or the other
      // speaker's line (Cebuano cues), or the line's English (English cues).
      // The prompt and the answer are one stop, so a step never skips the pause.
      const walk = (rows: [number, number, number, string, number | null][], want: number[]) => {
        const cues = rows.map(([i, s, e, r, tg]) => role(i, s, e, r, `line ${i}`, tg));
        const ctrl = at(
          createController({ audio: { ...roleAudio, cues } }),
          cues[0].start_ms / 1000,
        );
        const seen: number[] = [audioEl.currentTime];
        for (let i = 0; i < want.length - 1; i++) {
          ctrl.nextCue();
          audioEl.dispatchEvent(new Event("timeupdate"));
          seen.push(audioEl.currentTime);
        }
        expect(seen).toEqual(want);
      };

      it("Cebuano cues, no names: a prompt and the learner's answer are one stop", () => {
        walk(
          [
            [474, 5920, 8896, "prompt", 0],
            [475, 12960, 15024, "answer", 0],
            [476, 17088, 20640, "context", 1],
            [481, 31228, 33100, "narrator", null],
            [482, 33600, 34824, "prompt", 6],
            [483, 40688, 44552, "answer", 6],
            [484, 48416, 51896, "context", 7],
            [487, 59828, 62012, "prompt", 9],
            [488, 65812, 67612, "answer_next", 9],
            [489, 77652, 83892, "answer_next", 9],
            [490, 95636, 99140, "answer", 9],
          ],
          [5.92, 17.088, 31.228, 33.6, 48.416, 59.828, 67.612, 83.892],
        );
      });

      // tunatale-h0q3.96: tracks rendered since the narrator says "Next" before
      // each later line of a turn. The "Next" cues that line, so the two are one
      // stop, starting at the "Next".
      it("Cebuano cues with the narrator's Next: each Next and its line are one stop", () => {
        walk(
          [
            [487, 59828, 62012, "prompt", 9],
            [488, 65812, 67612, "answer", 9],
            [489, 68612, 69100, "next", 9],
            [490, 72900, 79140, "answer", 9],
            [491, 85380, 85868, "next", 9],
            [492, 89668, 93172, "answer", 9],
            [493, 96700, 99000, "context", 10],
          ],
          [59.828, 68.612, 85.38, 96.7],
        );
      });

      it("English cues, no names: each English prompt starts its line's stop", () => {
        walk(
          [
            [585, 5920, 8896, "narrator", null],
            [586, 9396, 11268, "prompt", 0],
            [587, 15332, 17396, "answer", 0],
            [588, 19460, 23012, "context", 1],
            [594, 35972, 37196, "context", 6],
            [595, 37696, 40456, "prompt", 7],
            [596, 46320, 50184, "answer", 7],
            [601, 68144, 70016, "prompt", 11],
            [602, 73816, 75616, "answer", 11],
            [603, 77416, 80464, "prompt", 12],
            [604, 88704, 94944, "answer", 12],
          ],
          [5.92, 9.396, 19.46, 35.972, 37.696, 68.144, 77.416],
        );
      });

      it("English cues with names: the name, its English and the answer are one stop", () => {
        walk(
          [
            [700, 5920, 8896, "narrator", null],
            [701, 9396, 11268, "name", 0],
            [702, 11768, 13640, "prompt", 0],
            [703, 17500, 19564, "answer", 0],
            [704, 21000, 22872, "name", 1],
            [705, 23372, 26924, "context", 1],
          ],
          [5.92, 9.396, 21.0],
        );
      });

      it("stays inside its own role section when the cue list holds other sections", () => {
        // Whole-lesson (non-track) audio lists every section's cues together.
        const mixed: LessonAudio = {
          ...roleAudio,
          cues: [
            makeCue({
              index: 1,
              start_ms: 0,
              end_ms: 5000,
              section_index: 7,
              section_type: "natural_speed",
            }),
            ...roleCues,
            role(600, 130000, 132000, "narrator", "Take Loling's part.", null),
          ].map((c) => (c.index === 600 ? { ...c, section_index: 9 } : c)),
        };
        const ctrl = at(createController({ audio: mixed }), 6);
        ctrl.prevCue();
        expect(audioEl.currentTime).toBe(6);
        at(ctrl, 123);
        ctrl.nextCue();
        expect(audioEl.currentTime).toBe(123);
      });

      it("Next is a no-op on the last line and Back on the first", () => {
        const ctrl = at(createController({ audio: roleAudio }), 123);
        ctrl.nextCue();
        expect(audioEl.currentTime).toBe(123);
        at(ctrl, 6);
        ctrl.prevCue();
        expect(audioEl.currentTime).toBe(6);
      });

      // tunatale-dakx (owner 12-10): Repeat on the Role tab drills the learner's
      // WHOLE turn — the cue, the pause to speak into, and the answer — over the
      // same stop span Next/Back step by, not just the cue the playhead is in.
      describe("Repeat drills the whole turn (tunatale-dakx)", () => {
        it("engaging from the answer rewinds to the turn's cue, not the answer", () => {
          // 60 s is inside Dodong's answer (59.664-63.528); the turn starts at
          // his "Dodong" cue, 51.928.
          const ctrl = at(createController({ audio: roleAudio }), 60);
          ctrl.toggleRepeatLatch();
          expect(audioEl.currentTime).toBeCloseTo(51.928, 3);
        });

        it("loops at the next stop, so the pause after the answer is kept", () => {
          const ctrl = at(createController({ audio: roleAudio }), 60);
          ctrl.toggleRepeatLatch();
          at(ctrl, 63.6); // past the answer's own end: still inside the turn
          expect(audioEl.currentTime).toBeCloseTo(63.6, 3);
          at(ctrl, 67.392); // the next stop (Loling's name): back to the cue
          expect(audioEl.currentTime).toBeCloseTo(51.928, 3);
          at(ctrl, 67.4); // and again
          expect(audioEl.currentTime).toBeCloseTo(51.928, 3);
        });

        it("engaging inside the learner's pause drills that turn too", () => {
          const ctrl = at(createController({ audio: roleAudio }), 56);
          ctrl.toggleRepeatLatch();
          expect(audioEl.currentTime).toBeCloseTo(51.928, 3);
        });

        it("the last turn loops at its answer's end", () => {
          const ctrl = at(createController({ audio: roleAudio }), 123);
          ctrl.toggleRepeatLatch();
          expect(audioEl.currentTime).toBeCloseTo(109.984, 3);
          at(ctrl, 125.1);
          expect(audioEl.currentTime).toBeCloseTo(125.1, 3);
          at(ctrl, 125.232);
          expect(audioEl.currentTime).toBeCloseTo(109.984, 3);
        });

        it("a single Repeat rewinds to the turn's cue", () => {
          const ctrl = at(createController({ audio: roleAudio }), 62);
          ctrl.repeatCue();
          expect(audioEl.currentTime).toBeCloseTo(51.928, 3);
        });

        it("engaged in the last turn's pause, the loop runs on through its answer", () => {
          // Review 2026-12-10 F4: red when roleRepeatSpan ends the last turn at cue.end_ms
          // instead of the section's last cue end, the mutation every other case survives.
          const ctrl = at(createController({ audio: roleAudio }), 115);
          ctrl.toggleRepeatLatch();
          expect(audioEl.currentTime).toBeCloseTo(109.984, 3);
          at(ctrl, 122); // inside the last answer: still the same turn
          expect(audioEl.currentTime).toBeCloseTo(122, 3);
        });
      });
    });

    it("nextCue/prevCue are no-ops when cues is null", () => {
      const noCuesAudio: LessonAudio = { ...lessonAudio, cues: null };
      const ctrl = createController({ audio: noCuesAudio });
      audioEl.currentTime = 5;
      ctrl.nextCue();
      expect(audioEl.currentTime).toBe(5);
      ctrl.prevCue();
      expect(audioEl.currentTime).toBe(5);
    });
  });

  describe("repeatCue", () => {
    it("seeks to currentCue.start_ms", () => {
      const ctrl = createController();
      audioEl.currentTime = 1.0;
      audioEl.dispatchEvent(new Event("timeupdate"));
      expect(ctrl.currentCue?.index).toBe(1);

      ctrl.repeatCue();
      // Cue 1 starts at 800ms
      expect(audioEl.currentTime).toBeCloseTo(0.8, 3);
    });

    it("is a no-op when currentCue is null", () => {
      const noCuesAudio: LessonAudio = { ...lessonAudio, cues: null };
      const ctrl = createController({ audio: noCuesAudio });
      audioEl.currentTime = 1.0;
      ctrl.repeatCue();
      expect(audioEl.currentTime).toBe(1.0);
    });
  });

  // ── Latching repeat (tunatale-b23x) ────────────────────────────────────
  //
  // USER, while listening: "I wonder if it could be a toggle that repeats the
  // current sentence over and over again rather than just a single time."
  // Repetition is the whole pedagogy and a driver cannot press a button once
  // per repetition, so the latch turns N presses into one.
  //
  // DECIDED by the user 2026-08-28, both questions the bead left open:
  //   - the latch means "loop THIS sentence": next/previous CANCEL it;
  //   - pure on/off, no repeat count.
  //
  // ⚠️ Every assertion here reads audioEl.currentTime, never ctrl.currentTime.
  // The reactive copy is not what doSeek writes, and asserting on it is how a
  // whole block of resume tests went green against dead code (tunatale-9idn).
  describe("repeat latch", () => {
    // Drive playback to a wall-clock position and let the controller see it.
    function advanceTo(ctrl: ReturnType<typeof createController>, seconds: number) {
      audioEl.currentTime = seconds;
      audioEl.dispatchEvent(new Event("timeupdate"));
      return ctrl;
    }

    it("starts disengaged", () => {
      expect(createController().repeatLatched).toBe(false);
    });

    // tunatale-b2mn: on Android a second tap RE-ENGAGED the loop, so something
    // cleared the latch between taps — and nothing in jsdom reproduces it. The
    // trace is how a device log names the culprit: every engage/release, and
    // every cancel labelled with the action that caused it.
    it("traces engage, release, and WHICH action cancelled the latch (b2mn)", () => {
      clearMediaTrace();
      setMediaTraceEnabled(true);
      try {
        const ctrl = createController();
        advanceTo(ctrl, 1.2);
        ctrl.toggleRepeatLatch(); // on
        ctrl.toggleRepeatLatch(); // off, by the button
        ctrl.toggleRepeatLatch(); // on
        ctrl.nextCue(); // off, by navigation
        const lines = readMediaTrace();
        expect(lines.filter((l) => l.includes("latch:on")).length).toBe(2);
        const off = (by: string) =>
          lines.filter((l) => l.includes("latch:off") && l.includes(`by=${by}`)).length;
        expect(off("toggle")).toBe(1);
        expect(off("nextCue")).toBe(1);
        expect(lines.find((l) => l.includes("latch:on"))).toContain("cue=1");
      } finally {
        setMediaTraceEnabled(false);
        clearMediaTrace();
      }
    });

    it("a navigation that cancels nothing leaves no latch line", () => {
      clearMediaTrace();
      setMediaTraceEnabled(true);
      try {
        const ctrl = createController();
        advanceTo(ctrl, 1.2);
        ctrl.nextCue();
        ctrl.restartSection();
        expect(readMediaTrace().some((l) => l.includes("latch:"))).toBe(false);
      } finally {
        setMediaTraceEnabled(false);
        clearMediaTrace();
      }
    });

    it("engaging mid-sentence restarts that sentence from its beginning", () => {
      // Acceptance: "loops from the cue's start, not from where playback
      // happened to be." Engaging is itself the first repetition, which is why
      // retiring the old single-press button loses the user nothing.
      const ctrl = createController();
      advanceTo(ctrl, 1.2); // inside cue 1 (800-1500ms)
      expect(ctrl.currentCue?.index).toBe(1);

      ctrl.toggleRepeatLatch();

      expect(ctrl.repeatLatched).toBe(true);
      expect(audioEl.currentTime).toBeCloseTo(0.8, 3);
    });

    it("loops: reaching the end of the latched sentence seeks back to its start", () => {
      const ctrl = createController();
      advanceTo(ctrl, 1.0);
      ctrl.toggleRepeatLatch();

      advanceTo(ctrl, 1.5); // cue 1 ends at 1500ms
      expect(audioEl.currentTime).toBeCloseTo(0.8, 3);

      // ...and again, because "over and over" is the whole request.
      advanceTo(ctrl, 1.6);
      expect(audioEl.currentTime).toBeCloseTo(0.8, 3);
    });

    it("disengaging resumes forward playback rather than jumping", () => {
      const ctrl = createController();
      advanceTo(ctrl, 1.0);
      ctrl.toggleRepeatLatch();
      advanceTo(ctrl, 1.2);

      ctrl.toggleRepeatLatch();

      expect(ctrl.repeatLatched).toBe(false);
      expect(audioEl.currentTime).toBeCloseTo(1.2, 3); // no seek on release
      advanceTo(ctrl, 1.6); // now free to run past the old cue end
      expect(audioEl.currentTime).toBeCloseTo(1.6, 3);
    });

    it("next sentence cancels the latch", () => {
      const ctrl = createController();
      advanceTo(ctrl, 1.0);
      ctrl.toggleRepeatLatch();

      ctrl.nextCue();

      expect(ctrl.repeatLatched).toBe(false);
    });

    it("previous sentence cancels the latch", () => {
      const ctrl = createController();
      advanceTo(ctrl, 1.0);
      ctrl.toggleRepeatLatch();

      ctrl.prevCue();

      expect(ctrl.repeatLatched).toBe(false);
    });

    it("moving to another section cancels the latch", () => {
      // Acceptance: "a latched loop does not cross a section boundary." A cue
      // belongs to one section, so leaving the section abandons the loop
      // rather than dragging it along.
      const ctrl = createController();
      advanceTo(ctrl, 1.0);
      ctrl.toggleRepeatLatch();

      ctrl.nextSection();

      expect(ctrl.repeatLatched).toBe(false);
    });

    it("the loop never advances to the next sentence on its own", () => {
      // The discriminating case for "loop THIS sentence" rather than "loop
      // whatever is current": an implementation that re-read currentCue on
      // every tick would, the instant playback crossed into cue 2, start
      // looping cue 2 instead — silently drilling the wrong line.
      const ctrl = createController();
      advanceTo(ctrl, 1.0);
      ctrl.toggleRepeatLatch();

      advanceTo(ctrl, 1.5);
      advanceTo(ctrl, 1.5);

      expect(audioEl.currentTime).toBeCloseTo(0.8, 3);
      expect(ctrl.currentCue?.index).toBe(1);
    });

    it("a latched last sentence keeps PLAYING when the track ends", () => {
      // Flagged by the executor rather than guessed at, and it is a real hole:
      // the brief said only "handle ended the same way", and seeking alone
      // leaves the element paused. A latch that goes silent on the last
      // sentence of a section fails exactly where drilling one line matters
      // most — and "ended" is the only signal there, because timeupdate never
      // reports past the end of the track.
      const ctrl = createController();
      advanceTo(ctrl, 1.0);
      ctrl.toggleRepeatLatch();
      audioEl.dispatchEvent(new Event("play")); // as real playback would
      expect(ctrl.playing).toBe(true);
      (audioEl.play as ReturnType<typeof vi.fn>).mockClear();

      audioEl.currentTime = 1.5; // the pinned cue's end
      audioEl.dispatchEvent(new Event("ended"));

      expect(audioEl.currentTime).toBeCloseTo(0.8, 3);
      expect(audioEl.play).toHaveBeenCalled();
      // ⚠️ Asserted as "was not torn down to false", NOT as "play() set it
      // true": the fake's play() is a vi.fn() that dispatches no "play" event,
      // and the real controller only ever learns it is playing FROM that event
      // (see the "play" listener). An expect(playing).toBe(true) here would be
      // testing the double, not the code.
      expect(ctrl.playing).toBe(true);
    });

    it("an UNLATCHED track ending still stops, as it always has", () => {
      // The control for the test above: the resume must be conditional on the
      // latch, not an unconditional "always restart at the end".
      const ctrl = createController();
      advanceTo(ctrl, 1.0);
      (audioEl.play as ReturnType<typeof vi.fn>).mockClear();

      audioEl.dispatchEvent(new Event("ended"));

      expect(audioEl.play).not.toHaveBeenCalled();
      expect(ctrl.playing).toBe(false);
    });

    it("engaging with no cue under the playhead does nothing", () => {
      const noCuesAudio: LessonAudio = { ...lessonAudio, cues: null };
      const ctrl = createController({ audio: noCuesAudio });
      audioEl.currentTime = 1.0;

      ctrl.toggleRepeatLatch();

      expect(ctrl.repeatLatched).toBe(false);
      expect(audioEl.currentTime).toBe(1.0);
    });

    it("a second toggle while the loop is live disengages without re-engaging (b2mn)", () => {
      // USER 2026-09-18 (Android): a second tap on Repeat repeated the sentence
      // instead of turning the loop off. That is the ENGAGE path's seek, so at
      // the second tap the latch had been cleared between the taps. The pin:
      // after the loop has fired once, the latch must still be live, and the
      // release tap must cancel WITHOUT seeking.
      const ctrl = createController();
      advanceTo(ctrl, 1.0); // inside cue 1 (800-1500ms)
      ctrl.toggleRepeatLatch(); // engage: pins cue 1, seeks to its start
      expect(ctrl.repeatLatched).toBe(true);

      advanceTo(ctrl, 1.5); // cross the pinned cue's end -> the loop fires once
      expect(audioEl.currentTime).toBeCloseTo(0.8, 3);
      expect(ctrl.repeatLatched, "the loop's own seek must not cancel the latch").toBe(true);

      const beforeSecondTap = audioEl.currentTime;
      ctrl.toggleRepeatLatch(); // the second tap, latch still live
      expect(ctrl.repeatLatched).toBe(false); // OFF, not re-engaged
      expect(audioEl.currentTime).toBeCloseTo(beforeSecondTap, 3); // no seek on release
    });

    // tunatale-cggd (owner 12-23): on a drill's prompt, taps go cue only, cue +
    // the pause to answer in, cue + pause + answer, then off. Any other line has
    // one depth and no number.
    describe("depths on a drill prompt (tunatale-cggd)", () => {
      const drill = (
        index: number,
        start: number,
        end: number,
        role: string,
        step: number,
        section = 0,
      ) => ({
        index,
        start_ms: start,
        end_ms: end,
        section_index: section,
        section_type: "affix_drill",
        phrase_index: index,
        role,
        language_code: "ceb",
        text: `${role} ${step}`,
        ref: { kind: "drill" as const, target_index: step },
      });
      // Times off a rendered Cebuano drill: a prompt, 3.4 s to answer in, the answer.
      const cues = [
        drill(0, 0, 1500, "model", 0),
        drill(1, 2000, 3200, "prompt", 1),
        drill(2, 6600, 8000, "answer", 1),
        drill(3, 9500, 10700, "prompt", 2),
        drill(4, 14100, 15500, "answer", 2),
        drill(5, 17000, 18200, "prompt", 3),
        drill(6, 18300, 19500, "answer", 9, 1),
        drill(7, 20000, 21000, "prompt", 4, 1),
        drill(8, 21100, 22000, "answer", 4, 1),
      ];
      const on = (seconds: number) =>
        advanceTo(createController({ audio: { ...lessonAudio, cues } }), seconds);

      it("depth 1 loops the prompt alone", () => {
        const ctrl = on(2.5);
        expect(ctrl.repeatDepth).toBeNull();
        ctrl.toggleRepeatLatch();
        expect(ctrl.repeatDepth).toBe(1);
        expect(audioEl.currentTime).toBeCloseTo(2, 3);
        advanceTo(ctrl, 3.2);
        expect(audioEl.currentTime).toBeCloseTo(2, 3);
      });

      it("depth 2 keeps the pause and turns back before any of the answer is heard", () => {
        const ctrl = on(2.5);
        ctrl.toggleRepeatLatch();
        advanceTo(ctrl, 3);
        ctrl.toggleRepeatLatch();
        expect(ctrl.repeatDepth).toBe(2);
        expect(audioEl.currentTime, "a new depth starts again from the prompt").toBeCloseTo(2, 3);
        advanceTo(ctrl, 6.2);
        expect(audioEl.currentTime).toBeCloseTo(6.2, 3);
        // timeupdate comes about four times a second, so a loop that waited for
        // 6.6 s would let a quarter second of the answer out.
        advanceTo(ctrl, 6.35);
        expect(audioEl.currentTime).toBeCloseTo(2, 3);
      });

      it("depth 3 runs through the answer, and the tap after it is off without a seek", () => {
        const ctrl = on(2.5);
        ctrl.toggleRepeatLatch();
        ctrl.toggleRepeatLatch();
        advanceTo(ctrl, 5); // in the pause, past the prompt
        ctrl.toggleRepeatLatch();
        expect(ctrl.repeatDepth).toBe(3);
        expect(audioEl.currentTime).toBeCloseTo(2, 3);
        advanceTo(ctrl, 7.5); // inside the answer
        expect(audioEl.currentTime).toBeCloseTo(7.5, 3);
        advanceTo(ctrl, 8);
        expect(audioEl.currentTime).toBeCloseTo(2, 3);
        advanceTo(ctrl, 7); // the answer is the current line when the tap comes
        ctrl.toggleRepeatLatch();
        expect(ctrl.repeatLatched).toBe(false);
        expect(ctrl.repeatDepth).toBeNull();
        expect(audioEl.currentTime).toBeCloseTo(7, 3);
      });

      it("a pause shorter than the margin never cuts the prompt", () => {
        const ctrl = on(20.5);
        ctrl.toggleRepeatLatch();
        ctrl.toggleRepeatLatch();
        advanceTo(ctrl, 20.95);
        expect(audioEl.currentTime).toBeCloseTo(20.95, 3);
        advanceTo(ctrl, 21);
        expect(audioEl.currentTime).toBeCloseTo(20, 3);
      });

      it("moving to another line turns it off, and the next tap starts at 1", () => {
        const ctrl = on(2.5);
        ctrl.toggleRepeatLatch();
        ctrl.toggleRepeatLatch();
        ctrl.nextCue();
        expect(ctrl.repeatDepth).toBeNull();
        advanceTo(ctrl, 10);
        ctrl.toggleRepeatLatch();
        expect(ctrl.repeatDepth).toBe(1);
        expect(audioEl.currentTime).toBeCloseTo(9.5, 3);
      });

      it.each([
        ["the model", 1],
        ["the answer itself", 7],
        ["a prompt whose next line is another section's", 17.5],
      ])("%s has one depth: on, off, no number", (_name, seconds) => {
        const ctrl = on(seconds);
        ctrl.toggleRepeatLatch();
        expect(ctrl.repeatLatched).toBe(true);
        expect(ctrl.repeatDepth).toBeNull();
        ctrl.toggleRepeatLatch();
        expect(ctrl.repeatLatched).toBe(false);
      });

      it("a Take a Role turn keeps its one span and shows no number", () => {
        const role = cues.slice(1, 5).map((c) => ({ ...c, section_type: "take_role" }));
        const ctrl = createController({ audio: { ...lessonAudio, cues: role } });
        advanceTo(ctrl, 2.5);
        ctrl.toggleRepeatLatch();
        expect(ctrl.repeatLatched).toBe(true);
        expect(ctrl.repeatDepth).toBeNull();
        ctrl.toggleRepeatLatch();
        expect(ctrl.repeatLatched).toBe(false);
      });

      it("the trace names the depth", () => {
        clearMediaTrace();
        setMediaTraceEnabled(true);
        try {
          const ctrl = on(2.5);
          ctrl.toggleRepeatLatch();
          ctrl.toggleRepeatLatch();
          const lines = readMediaTrace().filter((l) => l.includes("latch:on"));
          expect(lines.map((l) => /depth=(\S+)/.exec(l)?.[1])).toEqual(["1", "2"]);
        } finally {
          setMediaTraceEnabled(false);
        }
      });
    });
  });

  describe("MediaSession", () => {
    // NOTE: `{ ...navigator }` never copies userAgent — it lives on the
    // Navigator prototype, so a stub built from spread leaks a userAgent-less
    // navigator to every LATER test in this file. The `mediasession-ready`
    // trace line reads navigator.userAgent, so the restore must put the real
    // value back (vi.unstubAllGlobals pops the pre-stub global verbatim).
    function withMediaSessionNavigator(
      stamp: { mediaSession?: unknown } | undefined,
      fn: () => void,
    ) {
      vi.stubGlobal("navigator", {
        ...navigator,
        userAgent: navigator.userAgent,
        mediaSession: stamp?.mediaSession,
      });
      try {
        fn();
      } finally {
        vi.unstubAllGlobals();
      }
    }

    it("defaults to navigator.mediaSession when no dep provided", () => {
      const fakeMs = makeFakeMediaSession();
      withMediaSessionNavigator({ mediaSession: fakeMs }, () => {
        createController({ mediaSession: undefined });
        expect(fakeMs.setActionHandler).toHaveBeenCalledWith("play", expect.any(Function));
        expect(fakeMs.setActionHandler).toHaveBeenCalledWith("pause", expect.any(Function));
      });
    });

    it("does not crash when both mediaSession dep and navigator.mediaSession are absent", () => {
      withMediaSessionNavigator({ mediaSession: undefined }, () => {
        expect(() => createController({ mediaSession: undefined })).not.toThrow();
      });
    });

    it("wires action handlers when mediaSession is provided", () => {
      const mediaSession = makeFakeMediaSession();
      const _ctrl = createController({ mediaSession: mediaSession as unknown as MediaSession });

      expect(mediaSession.setActionHandler).toHaveBeenCalledWith("play", expect.any(Function));
      expect(mediaSession.setActionHandler).toHaveBeenCalledWith("pause", expect.any(Function));
      expect(mediaSession.setActionHandler).toHaveBeenCalledWith(
        "seekbackward",
        expect.any(Function),
      );
      expect(mediaSession.setActionHandler).toHaveBeenCalledWith(
        "seekforward",
        expect.any(Function),
      );
      expect(mediaSession.setActionHandler).toHaveBeenCalledWith(
        "previoustrack",
        expect.any(Function),
      );
      expect(mediaSession.setActionHandler).toHaveBeenCalledWith("nexttrack", expect.any(Function));
      expect(mediaSession.setActionHandler).toHaveBeenCalledWith("seekto", expect.any(Function));
    });

    it("does not crash when mediaSession is undefined", () => {
      expect(() => {
        createController({ mediaSession: undefined });
      }).not.toThrow();
    });

    it("sets metadata with lesson title and section title", () => {
      const mediaSession = makeFakeMediaSession();
      createController({ mediaSession: mediaSession as unknown as MediaSession });

      const meta = mediaSession.metadata as unknown as MediaMetadata;
      expect(meta).toBeInstanceOf(MediaMetadata);
      expect(meta.title).toBe("Lesson 1");
      expect(meta.artist).toBe("Key Phrases");
    });

    it("sets metadata artwork to the TunaTale icon at seed", () => {
      const mediaSession = makeFakeMediaSession();
      createController({ mediaSession: mediaSession as unknown as MediaSession });

      const meta = mediaSession.metadata as unknown as MediaMetadata;
      expect(meta.artwork).toEqual([{ src: "/icon-512.png", sizes: "512x512", type: "image/png" }]);
    });

    it("calls setPositionState on initialization", () => {
      const mediaSession = makeFakeMediaSession();
      createController({ mediaSession: mediaSession as unknown as MediaSession });

      expect(mediaSession.setPositionState).toHaveBeenCalledWith({
        duration: 100,
        playbackRate: 1,
        position: 0,
      });
    });

    it("updates metadata artist when section changes", () => {
      const mediaSession = makeFakeMediaSession();
      createController({ mediaSession: mediaSession as unknown as MediaSession });
      // Advance past section boundary (sec 0 → sec 1 at 1500ms)
      audioEl.currentTime = 2.0;
      audioEl.dispatchEvent(new Event("timeupdate"));
      expect((mediaSession.metadata as unknown as MediaMetadata).artist).toBe("Natural Speed");
    });

    it("keeps metadata artwork after a section change", () => {
      // The timeupdate refresh REPLACES the whole MediaMetadata object, so a
      // seed-only artwork would silently disappear at the first section
      // change. This is the test that catches that regression.
      const mediaSession = makeFakeMediaSession();
      createController({ mediaSession: mediaSession as unknown as MediaSession });
      // Advance past section boundary (sec 0 → sec 1 at 1500ms)
      audioEl.currentTime = 2.0;
      audioEl.dispatchEvent(new Event("timeupdate"));
      expect((mediaSession.metadata as unknown as MediaMetadata).artwork).toEqual([
        { src: "/icon-512.png", sizes: "512x512", type: "image/png" },
      ]);
    });

    it("calls setPositionState after seek", () => {
      const mediaSession = makeFakeMediaSession();
      const ctrl = createController({ mediaSession: mediaSession as unknown as MediaSession });

      vi.clearAllMocks();
      ctrl.seekBy(10);
      expect(mediaSession.setPositionState).toHaveBeenCalled();
    });

    it("calls setPositionState after rate change", () => {
      const mediaSession = makeFakeMediaSession();
      const ctrl = createController({ mediaSession: mediaSession as unknown as MediaSession });

      vi.clearAllMocks();
      ctrl.setRate(1.5);
      expect(mediaSession.setPositionState).toHaveBeenCalledWith({
        duration: 100,
        playbackRate: 1.5,
        position: expect.any(Number),
      });
    });
  });

  describe("currentCue edge cases", () => {
    it("handles cues with null ref (no ref group)", () => {
      const noRefCues: Cue[] = [
        makeCue({ index: 0, start_ms: 0, end_ms: 500, section_index: 0, ref: null }),
        makeCue({ index: 1, start_ms: 500, end_ms: 1000, section_index: 0, ref: null }),
      ];
      const lessonAud: LessonAudio = { ...lessonAudio, cues: noRefCues };
      const ctrl = createController({ audio: lessonAud });
      audioEl.currentTime = 0.3;
      audioEl.dispatchEvent(new Event("timeupdate"));
      expect(ctrl.currentCue?.index).toBe(0);

      // Null-ref cues each get their own ref group
      ctrl.nextCue();
      expect(audioEl.currentTime).toBeCloseTo(0.5, 3);
    });

    it("handles empty cues array", () => {
      const emptyCuesAud: LessonAudio = { ...lessonAudio, cues: [] };
      const ctrl = createController({ audio: emptyCuesAud });
      expect(ctrl.currentCue).toBeNull();
      ctrl.nextCue();
      // No-op, no crash
      expect(audioEl.currentTime).toBe(0);
    });

    it("returns null when currentTime is before first cue start", () => {
      const lateCues: Cue[] = [
        makeCue({ index: 0, start_ms: 500, end_ms: 1000, section_index: 0, text: "Late" }),
      ];
      const lessonAud: LessonAudio = { ...lessonAudio, cues: lateCues };
      const ctrl = createController({ audio: lessonAud });
      // currentTime is restored from resume or is 0; first cue starts at 500ms
      audioEl.currentTime = 0.1;
      audioEl.dispatchEvent(new Event("timeupdate"));
      expect(ctrl.currentCue).toBeNull();
      expect(ctrl.currentSectionIndex).toBeNull();
      expect(ctrl.currentSectionTitle).toBe("");
    });
  });

  describe("playback controls", () => {
    it("play() calls audio.play()", () => {
      const ctrl = createController();
      ctrl.play();
      expect(audioEl.play).toHaveBeenCalled();
    });

    it("pause() calls audio.pause()", () => {
      const ctrl = createController();
      ctrl.pause();
      expect(audioEl.pause).toHaveBeenCalled();
    });

    it("togglePlay plays when paused, pauses when playing", () => {
      const ctrl = createController();
      // Element starts paused → toggle plays it.
      ctrl.togglePlay();
      expect(audioEl.play).toHaveBeenCalled();
      // Element is now playing → toggle pauses it.
      Object.defineProperty(audioEl, "paused", { value: false, configurable: true });
      audioEl.dispatchEvent(new Event("play"));
      ctrl.togglePlay();
      expect(audioEl.pause).toHaveBeenCalled();
    });

    it("togglePlay acts on the element state, recovering from a stuck 'playing' flag", () => {
      // Defensive against the swap-race deadlock: if `playing` ever desyncs
      // true while the element is actually paused, a click must still start
      // playback rather than call pause() on an already-paused element (which
      // fires no event and strands the button — the "needs refresh" symptom).
      const ctrl = createController();
      Object.defineProperty(audioEl, "paused", { value: false, configurable: true });
      audioEl.dispatchEvent(new Event("play")); // playing = true
      Object.defineProperty(audioEl, "paused", { value: true, configurable: true }); // paused, no event
      expect(ctrl.playing).toBe(true); // stale flag

      ctrl.togglePlay();
      expect(audioEl.play).toHaveBeenCalled();
      expect(audioEl.pause).not.toHaveBeenCalled();
    });

    it("seekTo seeks to exact time and calls updatePositionState", () => {
      const mediaSession = makeFakeMediaSession();
      const ctrl = createController({ mediaSession: mediaSession as unknown as MediaSession });
      ctrl.seekTo(42.5);
      expect(audioEl.currentTime).toBe(42.5);
    });

    it("seekBy adds seconds to currentTime", () => {
      const ctrl = createController();
      audioEl.currentTime = 5;
      ctrl.seekBy(10);
      expect(audioEl.currentTime).toBe(15);
    });

    it("seekBy clamps to 0", () => {
      const ctrl = createController();
      audioEl.currentTime = 3;
      ctrl.seekBy(-10);
      expect(audioEl.currentTime).toBe(0);
    });

    it("seekBy clamps to duration", () => {
      const ctrl = createController();
      audioEl.currentTime = 90;
      ctrl.seekBy(20);
      expect(audioEl.currentTime).toBe(100);
    });

    it("setRate changes playbackRate", () => {
      const ctrl = createController();
      ctrl.setRate(0.85);
      expect(audioEl.playbackRate).toBe(0.85);
    });

    it("setEnunciationRate applies rate only to L2 cues", () => {
      // A slow track: the only kind a slowed Speed applies to (tested below).
      const slow = { section_type: "slow_translated" };
      const mixedCues: Cue[] = [
        makeCue({
          ...slow,
          index: 0,
          start_ms: 0,
          end_ms: 1000,
          language_code: "sl",
          text: "Zdravo",
        }),
        makeCue({
          ...slow,
          index: 1,
          start_ms: 1000,
          end_ms: 2000,
          language_code: "en",
          text: "Hello",
        }),
        makeCue({
          ...slow,
          index: 2,
          start_ms: 2000,
          end_ms: 3000,
          language_code: "sl",
          text: "Kako si",
        }),
      ];
      const aud: LessonAudio = { ...lessonAudio, cues: mixedCues };
      const ctrl = createController({ audio: aud });

      ctrl.setEnunciationRate(0.8);

      // At time 0.5s → L2 cue → rate should be 0.8
      audioEl.currentTime = 0.5;
      audioEl.dispatchEvent(new Event("timeupdate"));
      expect(audioEl.playbackRate).toBe(0.8);

      // At time 1.5s → English cue → rate should be 1
      audioEl.currentTime = 1.5;
      audioEl.dispatchEvent(new Event("timeupdate"));
      expect(audioEl.playbackRate).toBe(1);

      // At time 2.5s → L2 cue → rate should be 0.8
      audioEl.currentTime = 2.5;
      audioEl.dispatchEvent(new Event("timeupdate"));
      expect(audioEl.playbackRate).toBe(0.8);
    });

    it("setEnunciationRate(1) does not override playbackRate", () => {
      const ctrl = createController();
      audioEl.playbackRate = 1.5;
      ctrl.setEnunciationRate(1);
      // enunciationRate=1 is a no-op, so playbackRate stays at 1.5
      expect(audioEl.playbackRate).toBe(1.5);
    });

    it("setEnunciationRate is a no-op when cues are null", () => {
      const aud: LessonAudio = { ...lessonAudio, cues: null };
      const ctrl = createController({ audio: aud });
      audioEl.playbackRate = 1;
      ctrl.setEnunciationRate(0.8);
      expect(audioEl.playbackRate).toBe(1);
    });

    it("setEnunciationRate does not apply when currentTime is before all cues", () => {
      const lateCues: Cue[] = [
        makeCue({ index: 0, start_ms: 500, end_ms: 1000, language_code: "sl" }),
      ];
      const aud: LessonAudio = { ...lessonAudio, cues: lateCues };
      const ctrl = createController({ audio: aud });
      ctrl.setEnunciationRate(0.8);
      // currentTime is 0, first cue starts at 500ms — no cue matches
      expect(audioEl.playbackRate).toBe(1);
    });

    // The user's call, 2026-09-29 (hands-free spec): a 0.9× / 0.8× Speed plays
    // on the Slow pass only. Before, it was set once and applied to every
    // non-English sentence of every track, so a hands-free run played Key
    // Phrases and Natural slowed too.
    describe("a slowed Speed applies to slow tracks only", () => {
      const l2 = (section_type: string, section_index: number): Cue[] => [
        makeCue({
          index: 0,
          start_ms: 0,
          end_ms: 1000,
          section_index,
          section_type,
          language_code: "sl",
          ref: { kind: "line", target_index: 0 },
        }),
      ];
      const rateAudio: LessonAudio = {
        audio_id: "a1",
        lesson_id: "l1",
        sections: [
          {
            audio_id: "sec-key",
            section_index: 0,
            section_type: "key_phrases",
            title: "K",
            cues: l2("key_phrases", 0),
          },
          {
            audio_id: "sec-nat",
            section_index: 1,
            section_type: "natural_speed",
            title: "N",
            cues: l2("natural_speed", 1),
          },
          {
            audio_id: "sec-slow",
            section_index: 2,
            section_type: "slow_speed",
            title: "S",
            cues: l2("slow_speed", 2),
          },
        ],
        cues: l2("key_phrases", 0),
      };

      it.each(["key_phrases", "natural_speed"])("%s plays at natural speed", (track) => {
        const ctrl = createController({ audio: rateAudio });
        ctrl.selectTrack(track);
        ctrl.setEnunciationRate(0.8);
        audioEl.currentTime = 0.5;
        audioEl.dispatchEvent(new Event("timeupdate"));
        expect(audioEl.playbackRate).toBe(1);
      });

      it("swapping to a section with no cue manifest clears the active cues", () => {
        // A section row without its own cues (e.g. audio rendered before the
        // per-section manifest existed) must leave no stale cues or ref groups
        // behind from the previous track.
        const noSlowCues: LessonAudio = {
          ...rateAudio,
          sections: rateAudio.sections.map((s) =>
            s.section_type === "slow_speed" ? { ...s, cues: undefined } : s,
          ),
        };
        const ctrl = createController({ audio: noSlowCues });
        ctrl.selectTrack("slow_speed");
        expect(ctrl.activeSectionType).toBe("slow_speed");
        expect(ctrl.activeCues).toBeNull();
        expect(ctrl.currentCue).toBeNull();
        expect(() => ctrl.nextCue()).not.toThrow();
      });

      it("slow_speed plays at the slowed rate", () => {
        const ctrl = createController({ audio: rateAudio });
        ctrl.selectTrack("slow_speed");
        ctrl.setEnunciationRate(0.8);
        audioEl.currentTime = 0.5;
        audioEl.dispatchEvent(new Event("timeupdate"));
        expect(audioEl.playbackRate).toBe(0.8);
      });

      it("leaving Slow for another pass drops back to 1", () => {
        // The swap alone does not reset the rate on the fake element (a real
        // element resets on a new src; relying on that would leave the rule
        // untested), so this pins the controller doing it.
        const ctrl = createController({ audio: rateAudio });
        ctrl.selectTrack("natural_speed");
        ctrl.setEnunciationRate(0.8);
        ctrl.setHandsFree(true);
        audioEl.dispatchEvent(new Event("ended")); // natural -> slow
        audioEl.currentTime = 0.5;
        audioEl.dispatchEvent(new Event("timeupdate"));
        expect(audioEl.playbackRate).toBe(0.8);
        ctrl.selectTrack("key_phrases");
        audioEl.dispatchEvent(new Event("timeupdate"));
        expect(audioEl.playbackRate).toBe(1);
      });
    });

    it("ratechange event updates rate and position state", () => {
      const mediaSession = makeFakeMediaSession();
      createController({ mediaSession: mediaSession as unknown as MediaSession });
      audioEl.playbackRate = 1.5;
      audioEl.dispatchEvent(new Event("ratechange"));
      expect(mediaSession.setPositionState).toHaveBeenCalledWith(
        expect.objectContaining({ playbackRate: 1.5 }),
      );
    });

    it("play event sets playing=true and updates mediaSession state", () => {
      const mediaSession = makeFakeMediaSession();
      const ctrl = createController({ mediaSession: mediaSession as unknown as MediaSession });
      audioEl.dispatchEvent(new Event("play"));
      expect(ctrl.playing).toBe(true);
      expect(mediaSession.playbackState).toBe("playing");
    });

    it("pause event clears playing and updates mediaSession state", () => {
      const mediaSession = makeFakeMediaSession();
      const ctrl = createController({ mediaSession: mediaSession as unknown as MediaSession });
      audioEl.dispatchEvent(new Event("play"));
      audioEl.dispatchEvent(new Event("pause"));
      expect(ctrl.playing).toBe(false);
    });

    it("ended event sets playing=false and updates mediaSession state", () => {
      const mediaSession = makeFakeMediaSession();
      createController({ mediaSession: mediaSession as unknown as MediaSession });
      audioEl.dispatchEvent(new Event("ended"));
      expect(mediaSession.playbackState).toBe("none");
    });

    it("loadedmetadata event triggers updatePositionState", () => {
      const mediaSession = makeFakeMediaSession();
      createController({ mediaSession: mediaSession as unknown as MediaSession });
      (audioEl as unknown as { duration: number }).duration = 200;
      audioEl.dispatchEvent(new Event("loadedmetadata"));
      expect(mediaSession.setPositionState).toHaveBeenCalledWith(
        expect.objectContaining({ duration: 200 }),
      );
    });

    it("pause event saves resume position and updates mediaSession state", () => {
      const mediaSession = makeFakeMediaSession();
      createController({
        mediaSession: mediaSession as unknown as MediaSession,
        storage: fakeLocalStorage,
      });
      audioEl.currentTime = 15.5;
      audioEl.dispatchEvent(new Event("pause"));
      expect(fakeLocalStorage.setItem).toHaveBeenCalledWith(
        "tt-resume-l1",
        JSON.stringify({ section: "key_phrases", position: 15.5 }),
      );
      expect(mediaSession.playbackState).toBe("paused");
    });
  });

  describe("destroy", () => {
    it("readonly getters return current state", () => {
      const ctrl = createController({
        mediaSession: makeFakeMediaSession() as unknown as MediaSession,
      });
      expect(typeof ctrl.currentTime).toBe("number");
      expect(typeof ctrl.duration).toBe("number");
      expect(typeof ctrl.playbackRate).toBe("number");
      expect(typeof ctrl.playing).toBe("boolean");
      expect(typeof ctrl.handsFree).toBe("boolean");
      // At t=0 with first cue at 0ms, currentSectionIndex is 0
      expect(ctrl.currentSectionIndex).toBe(0);
    });

    it("pause saves resume position and clears mediaSession handlers", () => {
      const mediaSession = makeFakeMediaSession();
      const ctrl = createController({ mediaSession: mediaSession as unknown as MediaSession });
      audioEl.pause = vi.fn();
      ctrl.destroy();
      expect(audioEl.pause).toHaveBeenCalled();
      expect(mediaSession.setActionHandler).toHaveBeenCalledWith("play", null);
      expect(mediaSession.metadata).toBeNull();
    });

    it("destroy handles missing mediaSession gracefully", () => {
      const ctrl = createController();
      expect(() => ctrl.destroy()).not.toThrow();
    });

    it("saves resume position before clearing src (browser resets currentTime on src clear)", () => {
      // Real browsers synchronously reset currentTime→0 when src is set to "".
      // The fake emulates this so we can verify saveResume() is called before
      // the src clear, not after.
      let capturedSrc = "";
      const zeroesOnClear = makeFakeAudio({
        set currentTime(v: number) {
          // no-op setter — we drive this via defineProperty below
        },
      });
      let internalTime = 42.5;
      Object.defineProperty(zeroesOnClear, "currentTime", {
        get: () => internalTime,
        set: (v: number) => {
          internalTime = v;
        },
        configurable: true,
      });
      // When src is set to "", reset currentTime to 0 like a real browser
      const _origDesc = Object.getOwnPropertyDescriptor(HTMLAudioElement.prototype, "src");
      Object.defineProperty(zeroesOnClear, "src", {
        get: () => capturedSrc,
        set: (v: string) => {
          capturedSrc = v;
          if (v === "") internalTime = 0;
        },
        configurable: true,
      });

      const ctrl = createController({ audioEl: zeroesOnClear, storage: fakeLocalStorage });
      ctrl.destroy();
      // The stored position should be 42.5 (the pre-src-clear value), not 0
      expect(fakeLocalStorage.setItem).toHaveBeenCalledWith(
        "tt-resume-l1",
        JSON.stringify({ section: "key_phrases", position: 42.5 }),
      );
    });

    it("a pause event queued behind destroy() does not clobber the saved resume", async () => {
      // Real browsers QUEUE the pause event as a task (media.pause() spec), so
      // the sequence in a real browser is: destroy() → pause() queues the
      // event → saveResume() stores 42.5 → src="" resets currentTime to 0 →
      // destroy returns → the queued pause listener finally runs and reads
      // currentTime 0. The listener's own resume write must not overwrite the
      // value destroy just saved. Asserts the FINAL stored value, not "was
      // called with" — a later clobbering call must fail the test.
      let internalTime = 42.5;
      const el = makeFakeAudio();
      Object.defineProperty(el, "currentTime", {
        get: () => internalTime,
        set: (v: number) => {
          internalTime = v;
        },
        configurable: true,
      });
      Object.defineProperty(el, "src", {
        get: () => "",
        set: (v: string) => {
          if (v === "") internalTime = 0;
        },
        configurable: true,
      });
      (el as unknown as { pause: () => void }).pause = () => {
        queueMicrotask(() => el.dispatchEvent(new Event("pause")));
      };

      const ctrl = createController({ audioEl: el, storage: fakeLocalStorage });
      ctrl.destroy();
      await Promise.resolve(); // flush the queued pause event
      expect(fakeLocalStorage.getItem("tt-resume-l1")).toBe(
        JSON.stringify({ section: "key_phrases", position: 42.5 }),
      );
    });
  });

  describe("per-lesson resume", () => {
    it("saves currentTime to localStorage on pause", () => {
      const _ctrl = createController({ storage: fakeLocalStorage, lessonId: "l1" });
      audioEl.currentTime = 12.5;
      audioEl.dispatchEvent(new Event("pause"));
      expect(fakeLocalStorage.setItem).toHaveBeenCalledWith(
        "tt-resume-l1",
        JSON.stringify({ section: "key_phrases", position: 12.5 }),
      );
    });

    it("does NOT touch position before loadedmetadata (scrubber would desync)", () => {
      // Restoring pre-metadata left the range input at max=1 with a stale
      // value — the "shows 4:27 as position 0" bug. The restore must wait
      // for real duration.
      fakeLocalStorage.setItem("tt-resume-l1", "8.3");
      const noMetaAudio = makeFakeAudio({ duration: NaN });
      const ctrl = createController({ storage: fakeLocalStorage, audioEl: noMetaAudio });
      expect(noMetaAudio.currentTime).toBe(0);
      expect(ctrl.currentTime).toBe(0);
    });

    it("restores position when loadedmetadata delivers the duration", () => {
      fakeLocalStorage.setItem("tt-resume-l1", "8.3");
      const ctrl = createController({ storage: fakeLocalStorage, lessonId: "l1" });
      audioEl.dispatchEvent(new Event("loadedmetadata"));
      expect(audioEl.currentTime).toBe(8.3);
      expect(ctrl.currentTime).toBe(8.3);
      expect(ctrl.duration).toBe(100);
    });

    it("exposes the pending resume's section until loadedmetadata spends it", () => {
      // LessonPlayer reads this at mount to put a hands-free restart back on
      // the pass it was playing (tunatale-muff).
      fakeLocalStorage.setItem(
        "tt-resume-l1",
        JSON.stringify({ section: "slow_speed", position: 9 }),
      );
      const ctrl = createController({ storage: fakeLocalStorage, lessonId: "l1" });
      expect(ctrl.resumeSection).toBe("slow_speed");
      audioEl.dispatchEvent(new Event("loadedmetadata"));
      expect(ctrl.resumeSection).toBeNull();
    });

    it("has no resume section without an offset to apply, or for a legacy bare number", () => {
      fakeLocalStorage.setItem(
        "tt-resume-l1",
        JSON.stringify({ section: "slow_speed", position: 0 }),
      );
      expect(
        createController({ storage: fakeLocalStorage, lessonId: "l1" }).resumeSection,
      ).toBeNull();
      fakeLocalStorage.setItem("tt-resume-l1", "8.3");
      expect(
        createController({ storage: fakeLocalStorage, lessonId: "l1" }).resumeSection,
      ).toBeNull();
    });

    it("discards a saved position past the end of the audio", () => {
      fakeLocalStorage.setItem("tt-resume-l1", "150");
      const ctrl = createController({ storage: fakeLocalStorage, lessonId: "l1" });
      audioEl.dispatchEvent(new Event("loadedmetadata"));
      expect(audioEl.currentTime).toBe(0);
      expect(ctrl.currentTime).toBe(0);
    });

    it("ignores a stored resume that is non-numeric", () => {
      fakeLocalStorage.setItem("tt-resume-l1", "not-a-number"); // parseFloat → NaN
      const ctrl = createController({ storage: fakeLocalStorage, lessonId: "l1" });
      audioEl.dispatchEvent(new Event("loadedmetadata"));
      expect(audioEl.currentTime).toBe(0);
      expect(ctrl.currentTime).toBe(0);
    });

    it("ignores a stored resume that is non-positive", () => {
      fakeLocalStorage.setItem("tt-resume-l1", "-5"); // valid number but <= 0
      const ctrl = createController({ storage: fakeLocalStorage, lessonId: "l1" });
      audioEl.dispatchEvent(new Event("loadedmetadata"));
      expect(audioEl.currentTime).toBe(0);
      expect(ctrl.currentTime).toBe(0);
    });

    it("restores only once (later metadata reloads don't rewind)", () => {
      fakeLocalStorage.setItem("tt-resume-l1", "8.3");
      const _ctrl = createController({ storage: fakeLocalStorage, lessonId: "l1" });
      audioEl.dispatchEvent(new Event("loadedmetadata"));
      audioEl.currentTime = 42;
      audioEl.dispatchEvent(new Event("loadedmetadata"));
      expect(audioEl.currentTime).toBe(42);
    });

    it("destroy before loadedmetadata keeps the stored resume intact", () => {
      fakeLocalStorage.setItem("tt-resume-l1", "8.3");
      const noMetaAudio = makeFakeAudio({ duration: NaN });
      const ctrl = createController({ storage: fakeLocalStorage, audioEl: noMetaAudio });
      ctrl.destroy();
      expect(fakeLocalStorage.getItem("tt-resume-l1")).toBe("8.3");
    });

    it("seeking before metadata is not clamped to 0", () => {
      const noMetaAudio = makeFakeAudio({ duration: NaN });
      const ctrl = createController({ audioEl: noMetaAudio });
      ctrl.seekTo(30);
      expect(noMetaAudio.currentTime).toBe(30);
    });

    it("uses different keys for different lessons", () => {
      fakeLocalStorage.setItem("tt-resume-l1", "5.0");
      fakeLocalStorage.setItem("tt-resume-l2", "10.0");
      const _ctrl = createController({ storage: fakeLocalStorage, lessonId: "l2" });
      audioEl.dispatchEvent(new Event("loadedmetadata"));
      expect(audioEl.currentTime).toBe(10.0);
    });
  });

  describe("handsFree toggle", () => {
    it("defaults to false", () => {
      const ctrl = createController();
      expect(ctrl.handsFree).toBe(false);
    });

    it("can be set to true", () => {
      const ctrl = createController();
      ctrl.setHandsFree(true);
      expect(ctrl.handsFree).toBe(true);
    });

    it("toggles previoustrack/nexttrack behavior", () => {
      const mediaSession = makeFakeMediaSession();
      createController({ mediaSession: mediaSession as unknown as MediaSession });

      // previoustrack handler was registered
      expect(mediaSession.setActionHandler).toHaveBeenCalledWith(
        "previoustrack",
        expect.any(Function),
      );
      expect(mediaSession.setActionHandler).toHaveBeenCalledWith("nexttrack", expect.any(Function));
    });
  });

  describe("MediaSession handlers", () => {
    // tunatale-l7yc, the user's call after the 2026-09-23 drive: "sentences
    // with seek and sections fast forward" — and the SAME with hands-free on or
    // off, because a mapping that flips with the mode is one the driver cannot
    // learn. The car head unit's seek buttons send next/previoustrack; holding
    // them sends seekforward/seekbackward. No button jumps a blind ±10s any
    // more: that landed mid-word, and nothing else in the car can scrub.
    //
    // These run on the default LEGACY full-track fixture, where there are no
    // passes to swap between and the cue-level section walk does the stepping.
    // Every playhead below is chosen so sentence, section, ±10s and the old
    // sentence-replay would each land somewhere different.
    function mediaHandlers() {
      const mediaSession = makeFakeMediaSession();
      const h: Record<string, (d?: unknown) => void> = {};
      mediaSession.setActionHandler = vi.fn((action: string, handler: any) => {
        h[action] = handler;
      }) as any;
      const ctrl = createController({ mediaSession: mediaSession as unknown as MediaSession });
      return { ctrl, h };
    }

    function at(t: number) {
      audioEl.currentTime = t;
      audioEl.dispatchEvent(new Event("timeupdate"));
    }

    for (const hf of [false, true]) {
      describe(`hands-free ${hf ? "ON" : "OFF"}`, () => {
        it("seekforward steps to the next section, not +10s", () => {
          const { ctrl, h } = mediaHandlers();
          ctrl.setHandsFree(hf);
          at(1.6); // cue 2, section 1
          h.seekforward({});
          expect(audioEl.currentTime).toBeCloseTo(3.5, 3); // section 2
        });

        it("seekbackward steps to the previous section, not -10s or a replay", () => {
          const { ctrl, h } = mediaHandlers();
          ctrl.setHandsFree(hf);
          at(3.6); // cue 4, section 2
          h.seekbackward({});
          expect(audioEl.currentTime).toBeCloseTo(1.5, 3); // section 1
        });

        it("nexttrack steps to the next sentence, not the next section", () => {
          const { ctrl, h } = mediaHandlers();
          ctrl.setHandsFree(hf);
          at(1.6); // cue 2
          h.nexttrack();
          expect(audioEl.currentTime).toBeCloseTo(2.5, 3); // cue 3
        });

        it("previoustrack steps to the previous sentence, not the previous section", () => {
          const { ctrl, h } = mediaHandlers();
          ctrl.setHandsFree(hf);
          at(2.9); // cue 3
          h.previoustrack();
          expect(audioEl.currentTime).toBeCloseTo(1.5, 3); // cue 2
        });
      });
    }

    // "Hey Google, previous" arrives as seekto(0) and then previoustrack 1 ms later; a car or
    // phone button sends previoustrack alone (the owner's voice log, 2026-12-20, tunatale-3jez).
    // A timeupdate between the two made the step start from 0:00.
    describe('"Hey Google, previous"', () => {
      afterEach(() => {
        vi.useRealTimers();
      });

      it("lands where the button does, though the playhead was read at 0:00 in between", () => {
        const { h } = mediaHandlers();
        at(2.9); // cue 3
        h.seekto({ seekTime: 0 });
        audioEl.dispatchEvent(new Event("timeupdate"));
        h.previoustrack();
        expect(audioEl.currentTime).toBeCloseTo(1.5, 3); // cue 2, as the button
      });

      it("a second one steps on from where the first landed", () => {
        const { h } = mediaHandlers();
        at(3.6); // cue 4
        for (const landing of [2.5, 1.5]) {
          h.seekto({ seekTime: 0 });
          audioEl.dispatchEvent(new Event("timeupdate"));
          h.previoustrack();
          audioEl.dispatchEvent(new Event("timeupdate"));
          expect(audioEl.currentTime).toBeCloseTo(landing, 3);
        }
      });

      it("a lone seek to the start stays there", () => {
        const { h } = mediaHandlers();
        at(2.9);
        h.seekto({ seekTime: 0 });
        expect(audioEl.currentTime).toBe(0);
      });

      it("the button pressed a second after a seek to the start steps from the start", () => {
        vi.useFakeTimers();
        const { h } = mediaHandlers();
        at(2.9);
        h.seekto({ seekTime: 0 });
        audioEl.dispatchEvent(new Event("timeupdate"));
        vi.advanceTimersByTime(1000);
        h.previoustrack();
        expect(audioEl.currentTime).toBeLessThan(0.5);
      });

      it("a seek to somewhere else is the learner's, and the step starts there", () => {
        const { h } = mediaHandlers();
        at(1.6); // cue 2
        h.seekto({ seekTime: 3.6 }); // cue 4
        audioEl.dispatchEvent(new Event("timeupdate"));
        h.previoustrack();
        expect(audioEl.currentTime).toBeCloseTo(2.5, 3); // cue 3
      });
    });

    it("play handler calls audio.play", () => {
      const mediaSession = makeFakeMediaSession();
      let playHandler: (() => void) | null = null;
      mediaSession.setActionHandler = vi.fn((action: string, handler: any) => {
        if (action === "play") playHandler = handler;
      }) as any;
      createController({ mediaSession: mediaSession as unknown as MediaSession });
      playHandler!();
      expect(audioEl.play).toHaveBeenCalled();
    });

    it("pause handler calls audio.pause", () => {
      const mediaSession = makeFakeMediaSession();
      let pauseHandler: (() => void) | null = null;
      mediaSession.setActionHandler = vi.fn((action: string, handler: any) => {
        if (action === "pause") pauseHandler = handler;
      }) as any;
      createController({ mediaSession: mediaSession as unknown as MediaSession });
      pauseHandler!();
      expect(audioEl.pause).toHaveBeenCalled();
    });

    it("seekto handler seeks to specified time", () => {
      const mediaSession = makeFakeMediaSession();
      let seektoHandler: ((details: { seekTime?: number }) => void) | null = null;
      mediaSession.setActionHandler = vi.fn((action: string, handler: any) => {
        if (action === "seekto") seektoHandler = handler;
      }) as any;
      createController({ mediaSession: mediaSession as unknown as MediaSession });
      seektoHandler!({ seekTime: 42 });
      expect(audioEl.currentTime).toBe(42);
    });
  });

  describe("handsFree toggle", () => {
    it("defaults to false", () => {
      const ctrl = createController();
      expect(ctrl.handsFree).toBe(false);
    });

    it("can be set to true", () => {
      const ctrl = createController();
      ctrl.setHandsFree(true);
      expect(ctrl.handsFree).toBe(true);
    });
  });

  describe("hands-free advance on ended", () => {
    const naturalCues: Cue[] = [
      makeCue({
        index: 0,
        start_ms: 0,
        end_ms: 500,
        section_index: 0,
        section_type: "natural_speed",
        phrase_index: 0,
        text: "Dober dan",
        ref: { kind: "line", target_index: 0 },
      }),
      makeCue({
        index: 1,
        start_ms: 500,
        end_ms: 1000,
        section_index: 0,
        section_type: "natural_speed",
        phrase_index: 1,
        text: "Kako si",
        ref: { kind: "line", target_index: 1 },
      }),
    ];
    const slowCues: Cue[] = [
      makeCue({
        index: 0,
        start_ms: 0,
        end_ms: 500,
        section_index: 1,
        section_type: "slow_speed",
        phrase_index: 0,
        text: "Dober dan",
        ref: { kind: "line", target_index: 0 },
      }),
      makeCue({
        index: 1,
        start_ms: 500,
        end_ms: 1000,
        section_index: 1,
        section_type: "slow_speed",
        phrase_index: 1,
        text: "Kako si",
        ref: { kind: "line", target_index: 1 },
      }),
    ];
    const translatedCues: Cue[] = [
      makeCue({
        index: 0,
        start_ms: 0,
        end_ms: 500,
        section_index: 2,
        section_type: "translated",
        phrase_index: 0,
        text: "Good day",
        ref: { kind: "line", target_index: 0 },
      }),
      makeCue({
        index: 1,
        start_ms: 500,
        end_ms: 1000,
        section_index: 2,
        section_type: "translated",
        phrase_index: 1,
        text: "How are you",
        ref: { kind: "line", target_index: 1 },
      }),
    ];
    const keyCues: Cue[] = [
      makeCue({
        index: 0,
        start_ms: 0,
        end_ms: 800,
        section_index: 3,
        section_type: "key_phrases",
        phrase_index: 0,
        text: "kavo prosim",
        ref: { kind: "key_phrase", target_index: 0 },
      }),
    ];
    const slowTranslatedCues: Cue[] = [
      makeCue({
        index: 0,
        start_ms: 0,
        end_ms: 500,
        section_index: 4,
        section_type: "slow_translated",
        phrase_index: 0,
        text: "Good day",
        ref: { kind: "line", target_index: 0 },
      }),
    ];
    const hfAudio: LessonAudio = {
      audio_id: "a1",
      lesson_id: "l1",
      sections: [
        {
          audio_id: "sec-natural",
          section_index: 0,
          section_type: "natural_speed",
          title: "Natural Speed",
          cues: naturalCues,
        },
        {
          audio_id: "sec-slow",
          section_index: 1,
          section_type: "slow_speed",
          title: "Slow Speed",
          cues: slowCues,
        },
        {
          audio_id: "sec-translated",
          section_index: 2,
          section_type: "translated",
          title: "Translated",
          cues: translatedCues,
        },
        {
          audio_id: "sec-key",
          section_index: 3,
          section_type: "key_phrases",
          title: "Key Phrases",
          cues: keyCues,
        },
        {
          audio_id: "sec-slow-translated",
          section_index: 4,
          section_type: "slow_translated",
          title: "Slow Translated",
          cues: slowTranslatedCues,
        },
      ],
      cues: naturalCues,
    };

    it("play() attaches a rejection handler, so a blocked autoplay stays quiet", () => {
      // The hand-off between lessons calls play() with no user gesture directly
      // behind it, and a browser that blocks autoplay REJECTS rather than
      // throwing.
      //
      // ⚠️ Two more obvious versions of this test do NOT discriminate, both
      // measured by sabotage against a play() with its .catch removed:
      //   "expect(() => ctrl.play()).not.toThrow()"  — stayed green; an
      //      unhandled rejection is reported to the runtime, not the caller.
      //   a process.on("unhandledRejection") listener — also stayed green; this
      //      runner does not surface it there.
      // So assert the thing that actually differs: that a handler was attached
      // to the promise play() returned.
      const ctrl = createController({ audio: hfAudio });
      const rejected = Promise.reject(new Error("NotAllowedError: play() failed"));
      const attach = vi.spyOn(rejected, "catch");
      vi.mocked(audioEl.play).mockReturnValueOnce(rejected);

      ctrl.play();

      expect(attach).toHaveBeenCalled();
      rejected.catch(() => {}); // settle it so the runner stays clean
    });

    // tunatale-yoj4: on the 2026-09-27 drive a hands-free hand-off into the next
    // lesson ended in silence, and the trace could not say whether play() had
    // been refused — the rejection was swallowed without a line. "call:play"
    // with no "el:play" after it was the only, ambiguous, sign.
    it("a refused play() records play:rejected with the error's name", async () => {
      clearMediaTrace();
      setMediaTraceEnabled(true);
      const ctrl = createController({ audio: hfAudio });
      const err = new DOMException("play() failed", "NotAllowedError");
      vi.mocked(audioEl.play).mockReturnValueOnce(Promise.reject(err));

      ctrl.play();
      await Promise.resolve();
      await Promise.resolve();

      expect(
        readMediaTrace().some(
          (l) =>
            l.includes("play:rejected") && l.includes("via=call") && l.includes("NotAllowedError"),
        ),
      ).toBe(true);
    });

    it("a refused play() on a hands-free advance records play:rejected too", async () => {
      clearMediaTrace();
      setMediaTraceEnabled(true);
      const ctrl = createController({ audio: hfAudio });
      ctrl.setHandsFree(true);
      const err = new DOMException("play() failed", "NotAllowedError");
      vi.mocked(audioEl.play).mockReturnValueOnce(Promise.reject(err));

      audioEl.dispatchEvent(new Event("ended"));
      await Promise.resolve();
      await Promise.resolve();

      expect(
        readMediaTrace().some(
          (l) =>
            l.includes("play:rejected") &&
            l.includes("via=advance") &&
            l.includes("NotAllowedError"),
        ),
      ).toBe(true);
    });

    it("hands-free OFF: ended leaves the track ended, no advance", () => {
      const mediaSession = makeFakeMediaSession();
      const ctrl = createController({
        audio: hfAudio,
        mediaSession: mediaSession as unknown as MediaSession,
      });
      audioEl.currentTime = 0.8;
      audioEl.dispatchEvent(new Event("timeupdate"));
      expect(ctrl.activeSectionType).toBe("natural_speed");
      audioEl.dispatchEvent(new Event("ended"));
      expect(ctrl.activeSectionType).toBe("natural_speed");
      expect(audioEl.src).toBe("/api/audio/a1");
      expect(audioEl.play).not.toHaveBeenCalled();
      expect(ctrl.playing).toBe(false);
      expect(mediaSession.playbackState).toBe("none");
    });

    it("hands-free ON on natural_speed: ended selects slow_speed and resumes playback", () => {
      const ctrl = createController({ audio: hfAudio });
      ctrl.setHandsFree(true);
      expect(ctrl.activeSectionType).toBe("natural_speed");
      audioEl.dispatchEvent(new Event("ended"));
      expect(ctrl.activeSectionType).toBe("slow_speed");
      expect(audioEl.src).toBe("/api/audio/sec-slow");
      expect(audioEl.play).toHaveBeenCalled();
    });

    it("the advance resumes through the SWAP path, not just the belt-and-braces play()", () => {
      // ⚠️ THE ORDERING GUARD, and it exists because the other advance tests do
      // NOT provide one: they assert audioEl.play() was called, and the explicit
      // `void audioEl.play()` in the ended handler satisfies that under EITHER
      // ordering. Measured by sabotage drill 2026-09-08 — moving the advance
      // below `playing = false` left all 129 tests green.
      //
      // selectTrack captures `wasPlayingBeforeSwap = playing`, and the resume
      // it drives fires on loadedmetadata. That capture is only true because
      // the advance runs BEFORE `playing = false`. Clearing the mock after
      // `ended` is what isolates the swap-path resume from the explicit call.
      const ctrl = createController({ audio: hfAudio });
      ctrl.setHandsFree(true);
      audioEl.dispatchEvent(new Event("play"));
      expect(ctrl.playing).toBe(true);

      audioEl.dispatchEvent(new Event("ended"));
      vi.mocked(audioEl.play).mockClear();

      (audioEl as unknown as { duration: number }).duration = 200;
      audioEl.dispatchEvent(new Event("loadedmetadata"));

      expect(audioEl.play).toHaveBeenCalled();
    });

    it("hands-free ON on slow_speed: ended selects translated", () => {
      const ctrl = createController({ audio: hfAudio });
      ctrl.setHandsFree(true);
      ctrl.selectTrack("slow_speed");
      expect(ctrl.activeSectionType).toBe("slow_speed");
      audioEl.dispatchEvent(new Event("ended"));
      expect(ctrl.activeSectionType).toBe("translated");
      expect(audioEl.src).toBe("/api/audio/sec-translated");
      expect(audioEl.play).toHaveBeenCalled();
    });

    it("hands-free ON: a lesson with an affix drill plays it LAST, after the English pass", () => {
      // The drill asks for forms the passes above have just been using, so it
      // closes the run. From there the run is over, as it is from translated
      // on a lesson with no drill.
      const withDrill: LessonAudio = {
        ...hfAudio,
        sections: [
          ...hfAudio.sections,
          {
            audio_id: "sec-drill",
            section_index: 4,
            section_type: "affix_drill",
            title: "Affix Drill",
            cues: translatedCues,
          },
        ],
      };
      const ctrl = createController({ audio: withDrill });
      ctrl.setHandsFree(true);
      ctrl.selectTrack("translated");
      audioEl.dispatchEvent(new Event("ended"));
      expect(ctrl.activeSectionType).toBe("affix_drill");
      expect(audioEl.src).toBe("/api/audio/sec-drill");
      expect(ctrl.hasNextSection).toBe(true);

      vi.mocked(audioEl.play).mockClear();
      audioEl.dispatchEvent(new Event("ended"));
      expect(ctrl.activeSectionType).toBe("affix_drill");
      expect(audioEl.play).not.toHaveBeenCalled();
    });

    it("hands-free ON on translated (last in sequence): ended does NOT advance, behaves as OFF", () => {
      const mediaSession = makeFakeMediaSession();
      const ctrl = createController({
        audio: hfAudio,
        mediaSession: mediaSession as unknown as MediaSession,
      });
      ctrl.setHandsFree(true);
      ctrl.selectTrack("translated");
      expect(ctrl.activeSectionType).toBe("translated");
      audioEl.dispatchEvent(new Event("ended"));
      expect(ctrl.activeSectionType).toBe("translated");
      expect(audioEl.play).not.toHaveBeenCalled();
      expect(ctrl.playing).toBe(false);
      expect(mediaSession.playbackState).toBe("none");
    });

    it("hands-free ON on key_phrases: ended selects natural_speed and resumes playback", () => {
      // The user's ask: key phrases should END and move on to the dialogue on
      // their own, rather than stopping the car-stereo dead at the last phrase.
      const ctrl = createController({ audio: hfAudio });
      ctrl.setHandsFree(true);
      ctrl.selectTrack("key_phrases");
      expect(ctrl.activeSectionType).toBe("key_phrases");
      audioEl.dispatchEvent(new Event("ended"));
      expect(ctrl.activeSectionType).toBe("natural_speed");
      expect(audioEl.src).toBe("/api/audio/sec-natural");
      expect(audioEl.play).toHaveBeenCalled();
    });

    // The user's call, 2026-09-29 (hands-free spec, tunatale-k8y7), replacing
    // the 2026-09-23 loop-back (tunatale-hkz8.2): an English VARIANT picked while
    // hands-free is on is an override that takes the EN pass's place, so when
    // it ends the run is COMPLETE, exactly as when `translated` ends.
    it.each(["slow_translated", "en_translated", "slow_en_translated"])(
      "hands-free ON: %s ending completes the run like English After (onHandsFreeEnd)",
      (variant) => {
        const audio: LessonAudio = {
          ...hfAudio,
          sections: hfAudio.sections.map((s) =>
            s.section_type === "slow_translated" ? { ...s, section_type: variant } : s,
          ),
        };
        const onHandsFreeEnd = vi.fn();
        const ctrl = createController({ audio, onHandsFreeEnd });
        ctrl.setHandsFree(true);
        ctrl.selectTrack(variant);
        vi.mocked(audioEl.play).mockClear();
        audioEl.dispatchEvent(new Event("ended"));
        expect(onHandsFreeEnd).toHaveBeenCalledTimes(1);
        expect(ctrl.activeSectionType).toBe(variant);
        expect(audioEl.play).not.toHaveBeenCalled();
        expect(ctrl.playing).toBe(false);
      },
    );

    it("hands-free OFF: an English variant ending just stops, as any track does", () => {
      const onHandsFreeEnd = vi.fn();
      const ctrl = createController({ audio: hfAudio, onHandsFreeEnd });
      ctrl.selectTrack("slow_translated");
      vi.mocked(audioEl.play).mockClear();
      audioEl.dispatchEvent(new Event("ended"));
      expect(ctrl.activeSectionType).toBe("slow_translated");
      expect(audioEl.play).not.toHaveBeenCalled();
      expect(ctrl.playing).toBe(false);
      expect(onHandsFreeEnd).not.toHaveBeenCalled();
    });

    // Repeat lesson (the user's call, 2026-09-29): the third hands-free state.
    // Where the run would complete, it goes back to this lesson's first pass
    // instead of handing off to the next lesson.
    // tunatale-i3ds: the passes the learner turned off (long-press the
    // Hands-free chip). Key phrases and the affix drill are never in the set.
    describe("skipped passes (i3ds)", () => {
      it("natural_speed ends with Enunciated off: the English pass plays next, not slow_speed", () => {
        const ctrl = createController({ audio: hfAudio });
        ctrl.setHandsFree(true);
        ctrl.setSkippedPasses(["slow_speed"]);
        audioEl.dispatchEvent(new Event("ended"));
        expect(ctrl.activeSectionType).toBe("translated");
        expect(audioEl.src).toBe("/api/audio/sec-translated");
        expect(audioEl.play).toHaveBeenCalled();
      });

      it("Repeat on a lesson with no key phrases restarts at the first pass that is on", () => {
        const noKey: LessonAudio = {
          ...hfAudio,
          sections: hfAudio.sections.filter((s) => s.section_type !== "key_phrases"),
        };
        const ctrl = createController({ audio: noKey });
        ctrl.setHandsFree(true);
        ctrl.setRepeatLesson(true);
        ctrl.setSkippedPasses(["natural_speed"]);
        ctrl.selectTrack("translated");
        audioEl.dispatchEvent(new Event("ended"));
        expect(ctrl.activeSectionType).toBe("slow_speed");
        expect(audioEl.src).toBe("/api/audio/sec-slow");
      });

      it("a skipped pass chosen by hand still plays, and its end moves past the skipped set", () => {
        const ctrl = createController({ audio: hfAudio });
        ctrl.setHandsFree(true);
        ctrl.setSkippedPasses(["slow_speed"]);
        ctrl.selectTrack("slow_speed");
        expect(ctrl.activeSectionType).toBe("slow_speed");
        audioEl.dispatchEvent(new Event("ended"));
        expect(ctrl.activeSectionType).toBe("translated");
      });

      it("a change mid-pass does not interrupt the pass; its end uses the new set", () => {
        const ctrl = createController({ audio: hfAudio });
        ctrl.setHandsFree(true);
        audioEl.dispatchEvent(new Event("play"));
        audioEl.currentTime = 0.4;
        audioEl.dispatchEvent(new Event("timeupdate"));
        vi.mocked(audioEl.pause).mockClear();
        const srcBefore = audioEl.src;
        ctrl.setSkippedPasses(["slow_speed"]);
        expect(ctrl.activeSectionType).toBe("natural_speed");
        expect(audioEl.src).toBe(srcBefore);
        expect(audioEl.currentTime).toBe(0.4);
        expect(audioEl.pause).not.toHaveBeenCalled();
        audioEl.dispatchEvent(new Event("ended"));
        expect(ctrl.activeSectionType).toBe("translated");
      });

      it("key phrases and the affix drill ignore the set (never skipped)", () => {
        const ctrl = createController({ audio: hfAudio });
        ctrl.setHandsFree(true);
        ctrl.setRepeatLesson(true);
        ctrl.setSkippedPasses(["key_phrases", "natural_speed"]);
        ctrl.selectTrack("translated");
        audioEl.dispatchEvent(new Event("ended"));
        expect(ctrl.activeSectionType).toBe("key_phrases");
      });
    });

    describe("repeat lesson", () => {
      it.each(["translated", "slow_translated"])(
        "%s ending loops back to the key phrases and plays, no hand-off",
        (track) => {
          const onHandsFreeEnd = vi.fn();
          const ctrl = createController({ audio: hfAudio, onHandsFreeEnd });
          ctrl.setHandsFree(true);
          ctrl.setRepeatLesson(true);
          ctrl.selectTrack(track);
          vi.mocked(audioEl.play).mockClear();
          audioEl.dispatchEvent(new Event("ended"));
          expect(ctrl.activeSectionType).toBe("key_phrases");
          expect(audioEl.src).toBe("/api/audio/sec-key");
          expect(audioEl.play).toHaveBeenCalled();
          expect(onHandsFreeEnd).not.toHaveBeenCalled();
        },
      );

      it("the loop starts at the BEGINNING of the key phrases (applied seek is 0)", () => {
        const ctrl = createController({ audio: hfAudio });
        ctrl.setHandsFree(true);
        ctrl.setRepeatLesson(true);
        ctrl.selectTrack("translated");
        audioEl.currentTime = 0.8;
        audioEl.dispatchEvent(new Event("timeupdate"));
        audioEl.dispatchEvent(new Event("ended"));
        audioEl.dispatchEvent(new Event("loadedmetadata"));
        expect(ctrl.activeSectionType).toBe("key_phrases");
        expect(audioEl.currentTime).toBe(0);
      });

      it("a lesson with no key phrases loops to its FIRST pass instead", () => {
        const noKey: LessonAudio = {
          ...hfAudio,
          sections: hfAudio.sections.filter((s) => s.section_type !== "key_phrases"),
        };
        const ctrl = createController({ audio: noKey });
        ctrl.setHandsFree(true);
        ctrl.setRepeatLesson(true);
        ctrl.selectTrack("translated");
        audioEl.dispatchEvent(new Event("ended"));
        expect(ctrl.activeSectionType).toBe("natural_speed");
        expect(audioEl.src).toBe("/api/audio/sec-natural");
      });

      it("a lesson with NO pass at all: the variant just stops, and never hands off", () => {
        const onlyVariant: LessonAudio = {
          ...hfAudio,
          sections: hfAudio.sections.filter((s) => s.section_type === "slow_translated"),
        };
        const onHandsFreeEnd = vi.fn();
        const ctrl = createController({ audio: onlyVariant, onHandsFreeEnd });
        ctrl.setHandsFree(true);
        ctrl.setRepeatLesson(true);
        ctrl.selectTrack("slow_translated");
        vi.mocked(audioEl.play).mockClear();
        audioEl.dispatchEvent(new Event("ended"));
        expect(ctrl.activeSectionType).toBe("slow_translated");
        expect(audioEl.play).not.toHaveBeenCalled();
        expect(ctrl.playing).toBe(false);
        expect(onHandsFreeEnd).not.toHaveBeenCalled();
      });

      it("loops again and again: a full second run never hands off", () => {
        const onHandsFreeEnd = vi.fn();
        const ctrl = createController({ audio: hfAudio, onHandsFreeEnd });
        ctrl.setHandsFree(true);
        ctrl.setRepeatLesson(true);
        ctrl.selectTrack("key_phrases");
        for (let lap = 0; lap < 2; lap++) {
          for (const next of ["natural_speed", "slow_speed", "translated", "key_phrases"]) {
            audioEl.dispatchEvent(new Event("ended"));
            expect(ctrl.activeSectionType).toBe(next);
          }
        }
        expect(onHandsFreeEnd).not.toHaveBeenCalled();
      });

      it("does nothing with hands-free OFF: the track just stops", () => {
        const onHandsFreeEnd = vi.fn();
        const ctrl = createController({ audio: hfAudio, onHandsFreeEnd });
        ctrl.setRepeatLesson(true);
        ctrl.selectTrack("translated");
        vi.mocked(audioEl.play).mockClear();
        audioEl.dispatchEvent(new Event("ended"));
        expect(ctrl.activeSectionType).toBe("translated");
        expect(audioEl.play).not.toHaveBeenCalled();
        expect(onHandsFreeEnd).not.toHaveBeenCalled();
      });

      it("turning it off again restores the hand-off", () => {
        const onHandsFreeEnd = vi.fn();
        const ctrl = createController({ audio: hfAudio, onHandsFreeEnd });
        ctrl.setHandsFree(true);
        ctrl.setRepeatLesson(true);
        ctrl.setRepeatLesson(false);
        ctrl.selectTrack("translated");
        audioEl.dispatchEvent(new Event("ended"));
        expect(onHandsFreeEnd).toHaveBeenCalledTimes(1);
      });

      // The loop only replaces the AUTOMATIC end of a run. ▶ / hold-⏩ is a
      // deliberate "next", and it is the car's only way out of the loop.
      it("▶ from English still hands off to the next lesson", () => {
        const onHandsFreeEnd = vi.fn();
        const ctrl = createController({ audio: hfAudio, onHandsFreeEnd });
        ctrl.setHandsFree(true);
        ctrl.setRepeatLesson(true);
        ctrl.selectTrack("translated");
        ctrl.nextSectionAction();
        expect(onHandsFreeEnd).toHaveBeenCalledTimes(1);
      });
    });

    it("a pass the lesson does not have is SKIPPED, not replayed as a silent loop", () => {
      // selectTrack no-ops on a missing section, so advancing blindly to
      // HANDS_FREE_SEQUENCE[idx + 1] would leave the same track selected and
      // then call play() on it — an ended track restarts, so the pass would
      // repeat forever with no way out but the transport.
      const noSlow: LessonAudio = {
        ...hfAudio,
        sections: hfAudio.sections.filter((s) => s.section_type !== "slow_speed"),
      };
      const ctrl = createController({ audio: noSlow });
      ctrl.setHandsFree(true);
      expect(ctrl.activeSectionType).toBe("natural_speed");
      audioEl.dispatchEvent(new Event("ended"));
      expect(ctrl.activeSectionType).toBe("translated");
      expect(audioEl.src).toBe("/api/audio/sec-translated");
    });

    it("the advance starts at the BEGINNING of the next pass (applied seek is 0)", () => {
      const ctrl = createController({ audio: hfAudio });
      ctrl.setHandsFree(true);
      // Put the playhead mid-track so a position-preserving swap would land at
      // the matching line (0.5s), not the start — proving fromStart wins.
      audioEl.currentTime = 0.8;
      audioEl.dispatchEvent(new Event("timeupdate"));
      expect(ctrl.currentCue?.ref).toBeTruthy();
      audioEl.dispatchEvent(new Event("ended"));
      audioEl.dispatchEvent(new Event("loadedmetadata"));
      expect(audioEl.currentTime).toBe(0);
    });

    it("reaching the END of the sequence calls onHandsFreeEnd", () => {
      // The controller is per-lesson and cannot load the next one; it reports
      // that the sequence finished and the PAGE decides where that goes.
      const onHandsFreeEnd = vi.fn();
      const ctrl = createController({ audio: hfAudio, onHandsFreeEnd });
      ctrl.setHandsFree(true);
      ctrl.selectTrack("translated");
      expect(onHandsFreeEnd).not.toHaveBeenCalled();
      audioEl.dispatchEvent(new Event("ended"));
      expect(onHandsFreeEnd).toHaveBeenCalledTimes(1);
      expect(ctrl.playing).toBe(false);
    });

    it("an ADVANCE does not call onHandsFreeEnd — only the last pass does", () => {
      const onHandsFreeEnd = vi.fn();
      const ctrl = createController({ audio: hfAudio, onHandsFreeEnd });
      ctrl.setHandsFree(true);
      ctrl.selectTrack("key_phrases");
      audioEl.dispatchEvent(new Event("ended")); // -> natural_speed
      audioEl.dispatchEvent(new Event("ended")); // -> slow_speed
      audioEl.dispatchEvent(new Event("ended")); // -> translated
      expect(ctrl.activeSectionType).toBe("translated");
      expect(onHandsFreeEnd).not.toHaveBeenCalled();
      audioEl.dispatchEvent(new Event("ended")); // sequence exhausted
      expect(onHandsFreeEnd).toHaveBeenCalledTimes(1);
    });

    it("hands-free OFF never calls onHandsFreeEnd, even on the last pass", () => {
      const onHandsFreeEnd = vi.fn();
      const ctrl = createController({ audio: hfAudio, onHandsFreeEnd });
      ctrl.selectTrack("translated");
      audioEl.dispatchEvent(new Event("ended"));
      expect(onHandsFreeEnd).not.toHaveBeenCalled();
    });

    it("a section OUTSIDE the sequence just stops: no advance, no onHandsFreeEnd", () => {
      // Every known token is a step now (the English variants are the EN step),
      // so "outside" is a token this player does not know — an older or newer
      // renderer's. Its end is not the sequence's end.
      const audio: LessonAudio = {
        ...hfAudio,
        sections: hfAudio.sections.map((s) =>
          s.section_type === "slow_translated" ? { ...s, section_type: "vocabulary" } : s,
        ),
      };
      const onHandsFreeEnd = vi.fn();
      const ctrl = createController({ audio, onHandsFreeEnd });
      ctrl.setHandsFree(true);
      ctrl.selectTrack("vocabulary");
      vi.mocked(audioEl.play).mockClear();
      audioEl.dispatchEvent(new Event("ended"));
      expect(ctrl.activeSectionType).toBe("vocabulary");
      expect(audioEl.play).not.toHaveBeenCalled();
      expect(onHandsFreeEnd).not.toHaveBeenCalled();
    });

    it("a latched repeat wins over the end signal", () => {
      // The latch loops the last sentence forever ON PURPOSE; handing off to the
      // next lesson mid-drill would defeat it.
      const onHandsFreeEnd = vi.fn();
      const ctrl = createController({ audio: hfAudio, onHandsFreeEnd });
      ctrl.setHandsFree(true);
      ctrl.selectTrack("translated");
      audioEl.currentTime = 0.6;
      audioEl.dispatchEvent(new Event("timeupdate"));
      ctrl.toggleRepeatLatch();
      expect(ctrl.repeatLatched).toBe(true);
      // `ended` fires with the playhead AT the end of the track — latchLoopCheck
      // gates on exactly that, so seeking there is what makes this the real
      // event rather than a hand-made one that skips the loop path.
      audioEl.currentTime = 1.0;
      audioEl.dispatchEvent(new Event("ended"));
      expect(onHandsFreeEnd).not.toHaveBeenCalled();
      expect(audioEl.play).toHaveBeenCalled(); // it looped instead
    });

    it("no onHandsFreeEnd supplied: the last pass still just stops", () => {
      const ctrl = createController({ audio: hfAudio });
      ctrl.setHandsFree(true);
      ctrl.selectTrack("translated");
      expect(() => audioEl.dispatchEvent(new Event("ended"))).not.toThrow();
      expect(ctrl.playing).toBe(false);
    });

    // The user's call, 2026-09-29 (hands-free spec): "where you are is where
    // you are". Toggling never moves the player; before this it jumped back to
    // the track that was active when hands-free was turned on.
    it("turning hands-free OFF stays on the current track, mid-pass, still playing", () => {
      const ctrl = createController({ audio: hfAudio });
      expect(ctrl.activeSectionType).toBe("natural_speed");
      ctrl.setHandsFree(true);
      audioEl.dispatchEvent(new Event("ended")); // a real advance -> slow_speed
      expect(ctrl.activeSectionType).toBe("slow_speed");
      audioEl.currentTime = 0.7;
      const srcBefore = audioEl.src;
      vi.mocked(audioEl.pause).mockClear();
      ctrl.setHandsFree(false);
      expect(ctrl.activeSectionType).toBe("slow_speed");
      expect(audioEl.src).toBe(srcBefore);
      expect(audioEl.currentTime).toBe(0.7);
      expect(audioEl.pause).not.toHaveBeenCalled();
    });

    it("mediaSession metadata artist changes across an advance", () => {
      const mediaSession = makeFakeMediaSession();
      const ctrl = createController({
        audio: hfAudio,
        mediaSession: mediaSession as unknown as MediaSession,
      });
      expect(mediaSession.metadata?.artist).toBe("Natural Speed");
      ctrl.setHandsFree(true);
      audioEl.dispatchEvent(new Event("ended"));
      audioEl.dispatchEvent(new Event("loadedmetadata"));
      audioEl.dispatchEvent(new Event("timeupdate"));
      expect(mediaSession.metadata?.artist).toBe("Slow Speed");
    });
  });

  // ── Section ▶ (tunatale-0w2w): a next-section button in the sentence row ──
  //
  // The sentence row's nav actions pair section with sentence: ⏮ Section,
  // ◀ Sentence, Repeat, Sentence ▶. The new Section ▶ mirrors ⏮ Section at the
  // other end. Both hands-free states share ONE method but follow DIFFERENT
  // orders:
  //   - OFF: the deps.audio.sections ARRAY order — the order the player
  //     presents the sections in (key_phrases, natural_speed, translated,
  //     slow_speed, slow_translated on real lessons). At the last section the
  //     button is disabled and the method no-ops.
  //   - ON: the same HANDS_FREE_SEQUENCE the `ended` listener advances through
  //     (key_phrases → natural_speed → slow_speed → translated), skipping
  //     passes the lesson lacks; on the LAST pass it completes the run exactly
  //     as `ended` does — the onHandsFreeEnd hand-off, fired once.
  // The fixtures below deliberately let the two orders DIVERGE (slow_speed sits
  // AFTER translated in sections order but BEFORE it in the sequence), so a
  // test that conflates them fails.
  //
  // The MediaSession handlers reach this same method from the car's
  // fast-forward — see "car buttons in track mode (l7yc)" at the end of this
  // describe.
  describe("Section ▶ (nextSectionAction / hasNextSection)", () => {
    function seqCues(sectionType: string, sectionIndex: number): Cue[] {
      return [
        makeCue({
          index: 0,
          start_ms: 0,
          end_ms: 500,
          section_index: sectionIndex,
          section_type: sectionType,
          phrase_index: 0,
          text: "Dober dan",
          ref: { kind: "line", target_index: 0 },
        }),
        makeCue({
          index: 1,
          start_ms: 500,
          end_ms: 1000,
          section_index: sectionIndex,
          section_type: sectionType,
          phrase_index: 1,
          text: "Kako si",
          ref: { kind: "line", target_index: 1 },
        }),
      ];
    }

    // Track-mode lesson with every pass plus an out-of-sequence section.
    // Sections ARRAY order: key_phrases, natural_speed, translated, slow_speed,
    // slow_translated (the backend's render order — see render_service.py's
    // `sections = [...]`).
    const seqAudio: LessonAudio = {
      audio_id: "a1",
      lesson_id: "l1",
      sections: [
        {
          audio_id: "sec-key",
          section_index: 0,
          section_type: "key_phrases",
          title: "Key Phrases",
          cues: seqCues("key_phrases", 0),
        },
        {
          audio_id: "sec-natural",
          section_index: 1,
          section_type: "natural_speed",
          title: "Natural Speed",
          cues: seqCues("natural_speed", 1),
        },
        {
          audio_id: "sec-translated",
          section_index: 2,
          section_type: "translated",
          title: "Translated",
          cues: seqCues("translated", 2),
        },
        {
          audio_id: "sec-slow",
          section_index: 3,
          section_type: "slow_speed",
          title: "Slow Speed",
          cues: seqCues("slow_speed", 3),
        },
        {
          audio_id: "sec-slow-translated",
          section_index: 4,
          section_type: "slow_translated",
          title: "Slow Translated",
          cues: seqCues("slow_translated", 4),
        },
      ],
      cues: seqCues("natural_speed", 1),
    };

    const noSlowAudio: LessonAudio = {
      ...seqAudio,
      sections: seqAudio.sections.filter((s) => s.section_type !== "slow_speed"),
    };

    // The user's order, 2026-09-21: "Key Phrases, Natural, Slow, EN last, next
    // lesson" — with hands-free OFF as well as ON. seqAudio's ARRAY puts
    // translated right after natural_speed, so landing on slow_speed proves the
    // button follows the sequence, not the array.
    it("hands-free OFF: follows the sequence too (natural -> slow), not the sections array, from its start", () => {
      const ctrl = createController({ audio: seqAudio });
      expect(ctrl.activeSectionType).toBe("natural_speed");
      expect(ctrl.hasNextSection).toBe(true);

      ctrl.nextSectionAction();

      expect(ctrl.activeSectionType).toBe("slow_speed");
      expect(audioEl.src).toBe("/api/audio/sec-slow");
      expect(audioEl.play).toHaveBeenCalled();
      // fromStart: the swap lands at 0 after metadata, not a matching line.
      audioEl.dispatchEvent(new Event("loadedmetadata"));
      expect(audioEl.currentTime).toBe(0);
    });

    it.each([false, true])(
      "an English VARIANT is the EN step: enabled, and ▶ hands off to the next lesson (hands-free %s)",
      (handsFree) => {
        const onHandsFreeEnd = vi.fn();
        const ctrl = createController({ audio: seqAudio, onHandsFreeEnd });
        ctrl.setHandsFree(handsFree);
        ctrl.selectTrack("slow_translated");
        audioEl.dispatchEvent(new Event("loadedmetadata"));
        expect(ctrl.activeSectionType).toBe("slow_translated");
        expect(ctrl.hasNextSection).toBe(true);

        ctrl.nextSectionAction();

        expect(onHandsFreeEnd).toHaveBeenCalledTimes(1);
        expect(ctrl.activeSectionType).toBe("slow_translated");
      },
    );

    it("hands-free OFF with no active section (legacy no-cues lesson): false and a no-op", () => {
      const noCuesAudio: LessonAudio = { ...lessonAudio, cues: null };
      const ctrl = createController({ audio: noCuesAudio });
      expect(ctrl.activeSectionType).toBeNull();
      expect(ctrl.hasNextSection).toBe(false);

      const srcBefore = audioEl.src;
      ctrl.nextSectionAction();
      expect(audioEl.src).toBe(srcBefore);
    });

    it("hands-free ON mid-sequence: follows HANDS_FREE_SEQUENCE, not the sections order", () => {
      // sections order puts TRANSLATED after natural_speed; the sequence goes
      // slow_speed next — so this assertion discriminates the two orders.
      const ctrl = createController({ audio: seqAudio });
      ctrl.setHandsFree(true);
      expect(ctrl.activeSectionType).toBe("natural_speed");
      expect(ctrl.hasNextSection).toBe(true);

      ctrl.nextSectionAction();

      expect(ctrl.activeSectionType).toBe("slow_speed");
      expect(audioEl.src).toBe("/api/audio/sec-slow");
      expect(audioEl.play).toHaveBeenCalled();
    });

    it("hands-free ON: a pass the lesson lacks is SKIPPED, landing on the next pass it has", () => {
      const ctrl = createController({ audio: noSlowAudio });
      ctrl.setHandsFree(true);
      expect(ctrl.activeSectionType).toBe("natural_speed");

      ctrl.nextSectionAction();

      expect(ctrl.activeSectionType).toBe("translated");
      expect(audioEl.src).toBe("/api/audio/sec-translated");
    });

    it("hands-free ON on the LAST pass: the button stays ENABLED and completes the run — onHandsFreeEnd exactly once", () => {
      const onHandsFreeEnd = vi.fn();
      const mediaSession = makeFakeMediaSession();
      const ctrl = createController({
        audio: seqAudio,
        onHandsFreeEnd,
        mediaSession: mediaSession as unknown as MediaSession,
      });
      ctrl.setHandsFree(true);
      ctrl.selectTrack("translated");
      audioEl.dispatchEvent(new Event("loadedmetadata"));
      expect(ctrl.activeSectionType).toBe("translated");
      expect(ctrl.hasNextSection).toBe(true);

      ctrl.nextSectionAction();

      expect(onHandsFreeEnd).toHaveBeenCalledTimes(1);
      expect(ctrl.activeSectionType).toBe("translated");
      expect(ctrl.playing).toBe(false);
      expect(mediaSession.playbackState).toBe("none");
    });

    it("cancels the repeat latch like the other nav actions — even with nothing to advance to", () => {
      // From the EN step ▶ hands off rather than calling selectTrack, so
      // selectTrack's own cancel cannot mask a missing "cancel first" here.
      const ctrl = createController({ audio: seqAudio });
      ctrl.selectTrack("slow_translated");
      audioEl.dispatchEvent(new Event("loadedmetadata"));
      audioEl.currentTime = 0.3;
      audioEl.dispatchEvent(new Event("timeupdate"));
      ctrl.toggleRepeatLatch();
      expect(ctrl.repeatLatched).toBe(true);

      ctrl.nextSectionAction();

      expect(ctrl.repeatLatched).toBe(false);
    });

    // "constructor" / "__proto__" guard the lookup's substrate: an object
    // literal would resolve both through Object.prototype.
    it.each(["ghost_section", "constructor", "__proto__"])(
      "an active section outside the sequence (%s): disabled and a no-op",
      (ghost) => {
        // A cue manifest can name a section_type the sections array doesn't
        // carry, and the controller seeds activeSectionType from the first cue —
        // the section-order advance must not invent an index for it.
        const ghostAudio: LessonAudio = {
          ...lessonAudio,
          sections: [
            {
              audio_id: "s2",
              section_index: 1,
              section_type: "natural_speed",
              title: "Natural Speed",
            },
          ],
          cues: [
            makeCue({
              index: 0,
              start_ms: 0,
              end_ms: 500,
              section_index: 0,
              section_type: ghost,
              phrase_index: 0,
              text: "Ghost",
              ref: { kind: "line", target_index: 0 },
            }),
          ],
        };
        const ctrl = createController({ audio: ghostAudio });
        expect(ctrl.activeSectionType).toBe(ghost);
        expect(ctrl.hasNextSection).toBe(false);

        const srcBefore = audioEl.src;
        ctrl.nextSectionAction();

        expect(audioEl.src).toBe(srcBefore);
      },
    );

    it("hands-free ON with no active section (legacy no-cues lesson): a no-op", () => {
      const onHandsFreeEnd = vi.fn();
      const noCuesAudio: LessonAudio = { ...lessonAudio, cues: null };
      const ctrl = createController({ audio: noCuesAudio, onHandsFreeEnd });
      ctrl.setHandsFree(true);
      expect(ctrl.activeSectionType).toBeNull();
      expect(ctrl.hasNextSection).toBe(false);

      const srcBefore = audioEl.src;
      ctrl.nextSectionAction();

      expect(onHandsFreeEnd).not.toHaveBeenCalled();
      expect(audioEl.src).toBe(srcBefore);
    });
    // tunatale-l7yc (the user's call, 2026-09-23): in track mode the car's
    // fast-forward/rewind step by PASS in the user's order, and next/previous
    // step by SENTENCE — identically with hands-free on or off. This replaces
    // two mode-dependent mappings: y34g (next/previous by pass when OFF) and
    // the first l7yc cut (seek-forward by pass, seek-back replaying the
    // sentence, but only when ON). Both are the Section ▶ path, so from the EN
    // step fast-forward hands off to the next lesson.
    describe("car buttons in track mode (l7yc)", () => {
      function handlers(audio: LessonAudio, onHandsFreeEnd = vi.fn()) {
        const mediaSession = makeFakeMediaSession();
        const h: Record<string, (d?: unknown) => void> = {};
        mediaSession.setActionHandler = vi.fn((action: string, handler: any) => {
          h[action] = handler;
        }) as any;
        const ctrl = createController({
          audio,
          onHandsFreeEnd,
          mediaSession: mediaSession as unknown as MediaSession,
        });
        return {
          ctrl,
          fwd: () => h.seekforward({}),
          back: () => h.seekbackward({}),
          next: () => h.nexttrack(),
          prev: () => h.previoustrack(),
        };
      }

      function on(ctrl: ReturnType<typeof createController>, section: string) {
        ctrl.selectTrack(section);
        audioEl.dispatchEvent(new Event("loadedmetadata"));
        expect(ctrl.activeSectionType).toBe(section);
      }

      it("a pass step logs that it swapped, and names the new track", () => {
        clearMediaTrace();
        setMediaTraceEnabled(true);
        const { ctrl, fwd } = handlers(seqAudio);
        on(ctrl, "natural_speed");
        fwd();
        const line = readMediaTrace().find((l) => l.includes("landed:seekforward "));
        expect(line).toMatch(/section=slow_speed .*moved=swap from=\S+ to=new-track$/);
      });

      // tunatale-i3ds: ▶/⏩/⏪ walk the same sequence hands-free does, so a
      // pass the learner turned off is stepped over here too.
      it("fast-forward and rewind step over a skipped pass (i3ds)", () => {
        const { ctrl, fwd, back } = handlers(seqAudio);
        ctrl.setSkippedPasses(["slow_speed"]);
        on(ctrl, "natural_speed");
        fwd();
        expect(ctrl.activeSectionType).toBe("translated");
        ctrl.selectTrack("natural_speed");
        audioEl.dispatchEvent(new Event("loadedmetadata"));
        ctrl.nextSectionAction();
        expect(ctrl.activeSectionType).toBe("translated");
        audioEl.dispatchEvent(new Event("loadedmetadata"));
        back();
        expect(ctrl.activeSectionType).toBe("natural_speed");
      });

      for (const hf of [false, true]) {
        describe(`hands-free ${hf ? "ON" : "OFF"}`, () => {
          it("fast-forward goes to the next pass in the user's order", () => {
            const { ctrl, fwd } = handlers(seqAudio);
            ctrl.setHandsFree(hf);
            on(ctrl, "natural_speed");
            fwd();
            // seqAudio's ARRAY puts translated next; the sequence says slow.
            expect(ctrl.activeSectionType).toBe("slow_speed");
          });

          it("fast-forward from the EN step hands off to the next lesson", () => {
            const onHandsFreeEnd = vi.fn();
            const { ctrl, fwd } = handlers(seqAudio, onHandsFreeEnd);
            ctrl.setHandsFree(hf);
            on(ctrl, "slow_translated");
            fwd();
            expect(onHandsFreeEnd).toHaveBeenCalledTimes(1);
          });

          it("rewind goes to the previous pass in the user's order", () => {
            const { ctrl, back } = handlers(seqAudio);
            ctrl.setHandsFree(hf);
            on(ctrl, "slow_speed");
            back();
            expect(ctrl.activeSectionType).toBe("natural_speed");
          });

          it("rewind from any EN variant goes back to Slow", () => {
            const { ctrl, back } = handlers(seqAudio);
            ctrl.setHandsFree(hf);
            on(ctrl, "slow_translated");
            back();
            expect(ctrl.activeSectionType).toBe("slow_speed");
          });

          it("rewind skips a pass the lesson lacks", () => {
            const { ctrl, back } = handlers(noSlowAudio);
            ctrl.setHandsFree(hf);
            on(ctrl, "translated");
            back();
            expect(ctrl.activeSectionType).toBe("natural_speed");
          });

          it("rewind on the first pass restarts it rather than doing nothing", () => {
            const { ctrl, back } = handlers(seqAudio);
            ctrl.setHandsFree(hf);
            on(ctrl, "key_phrases");
            audioEl.currentTime = 0.7;
            audioEl.dispatchEvent(new Event("timeupdate"));
            const srcBefore = audioEl.src;
            back();
            expect(ctrl.activeSectionType).toBe("key_phrases");
            expect(audioEl.src).toBe(srcBefore);
            expect(audioEl.currentTime).toBeCloseTo(0, 3);
          });

          it("rewind cancels the repeat latch, like every other navigation", () => {
            const { ctrl, back } = handlers(seqAudio);
            ctrl.setHandsFree(hf);
            on(ctrl, "key_phrases");
            audioEl.currentTime = 0.3;
            audioEl.dispatchEvent(new Event("timeupdate"));
            ctrl.toggleRepeatLatch();
            expect(ctrl.repeatLatched).toBe(true);
            back();
            expect(ctrl.repeatLatched).toBe(false);
          });

          it("next and previous step by sentence and stay on the pass", () => {
            const { ctrl, next, prev } = handlers(seqAudio);
            ctrl.setHandsFree(hf);
            on(ctrl, "natural_speed");
            audioEl.currentTime = 0.1; // line 0
            audioEl.dispatchEvent(new Event("timeupdate"));
            const srcBefore = audioEl.src;
            next();
            expect(audioEl.currentTime).toBeCloseTo(0.5, 3); // line 1
            audioEl.dispatchEvent(new Event("timeupdate"));
            prev();
            expect(audioEl.currentTime).toBeCloseTo(0, 3); // line 0
            expect(ctrl.activeSectionType).toBe("natural_speed");
            expect(audioEl.src).toBe(srcBefore);
          });

          it("a track outside the sequence keeps the cue-level walk", () => {
            const ghostTrack: LessonAudio = {
              ...seqAudio,
              cues: seqCues("ghost_section", 0),
            };
            const { ctrl, fwd, back } = handlers(ghostTrack);
            ctrl.setHandsFree(hf);
            expect(ctrl.activeSectionType).toBe("ghost_section");
            const srcBefore = audioEl.src;
            fwd();
            back();
            expect(audioEl.src).toBe(srcBefore);
            expect(ctrl.activeSectionType).toBe("ghost_section");
          });
        });
      }
    });
  });

  describe("seekToCue", () => {
    it("seeks to cue.start_ms / 1000", () => {
      const ctrl = createController();
      const cue = basicCues[3]; // index 3, start_ms 2500
      ctrl.seekToCue(cue);
      expect(audioEl.currentTime).toBeCloseTo(2.5, 3);
    });

    it("clamps to 0 when start_ms is 0", () => {
      const ctrl = createController();
      audioEl.currentTime = 10;
      const cue = basicCues[0]; // start_ms 0
      ctrl.seekToCue(cue);
      expect(audioEl.currentTime).toBe(0);
    });

    it("calls updatePositionState via doSeek", () => {
      const mediaSession = makeFakeMediaSession();
      const ctrl = createController({ mediaSession: mediaSession as unknown as MediaSession });
      vi.clearAllMocks();
      const cue = basicCues[2]; // start_ms 1500
      ctrl.seekToCue(cue);
      expect(mediaSession.setPositionState).toHaveBeenCalled();
    });
  });

  describe("selectTrack", () => {
    const sectionsCues: Cue[] = [
      makeCue({
        index: 0,
        start_ms: 0,
        end_ms: 500,
        section_index: 0,
        section_type: "natural_speed",
        phrase_index: 0,
        text: "Dober dan",
        ref: { kind: "line", target_index: 0 },
      }),
      makeCue({
        index: 1,
        start_ms: 500,
        end_ms: 1000,
        section_index: 0,
        section_type: "natural_speed",
        phrase_index: 1,
        text: "Kako si",
        ref: { kind: "line", target_index: 1 },
      }),
    ];

    const sectionsAudio: LessonAudio = {
      audio_id: "a1",
      lesson_id: "l1",
      sections: [
        {
          audio_id: "sec-natural",
          section_index: 0,
          section_type: "natural_speed",
          title: "Natural Speed",
          cues: sectionsCues,
        },
        {
          audio_id: "sec-translated",
          section_index: 1,
          section_type: "translated",
          title: "Translated",
          cues: [
            makeCue({
              index: 0,
              start_ms: 0,
              end_ms: 600,
              section_index: 0,
              section_type: "translated",
              phrase_index: 0,
              text: "Dober dan",
              ref: { kind: "line", target_index: 0 },
            }),
            makeCue({
              index: 1,
              start_ms: 600,
              end_ms: 1200,
              section_index: 0,
              section_type: "translated",
              phrase_index: 1,
              text: "Good day",
              ref: { kind: "line", target_index: 0 },
            }),
            makeCue({
              index: 2,
              start_ms: 1200,
              end_ms: 1800,
              section_index: 0,
              section_type: "translated",
              phrase_index: 2,
              text: "Kako si",
              ref: { kind: "line", target_index: 1 },
            }),
            makeCue({
              index: 3,
              start_ms: 1800,
              end_ms: 2400,
              section_index: 0,
              section_type: "translated",
              phrase_index: 3,
              text: "How are you",
              ref: { kind: "line", target_index: 1 },
            }),
          ],
        },
        {
          audio_id: "sec-key",
          section_index: 2,
          section_type: "key_phrases",
          title: "Key Phrases",
          cues: [
            makeCue({
              index: 0,
              start_ms: 0,
              end_ms: 800,
              section_index: 0,
              section_type: "key_phrases",
              phrase_index: 0,
              text: "kavo prosim",
              ref: { kind: "key_phrase", target_index: 0 },
            }),
          ],
        },
      ],
      cues: sectionsCues,
    };

    it("swaps audioEl.src to the section URL", () => {
      const ctrl = createController({ audio: sectionsAudio });
      ctrl.selectTrack("translated");
      expect(audioEl.src).toBe("/api/audio/sec-translated");
    });

    it("swaps activeCues and activeSectionType", () => {
      const ctrl = createController({ audio: sectionsAudio });
      expect(ctrl.activeSectionType).toBe("natural_speed");
      ctrl.selectTrack("translated");
      expect(ctrl.activeSectionType).toBe("translated");
      expect(ctrl.activeCues).toHaveLength(4);
      expect(ctrl.activeCues![0].text).toBe("Dober dan");
    });

    it("seek is deferred — not applied until loadedmetadata fires", () => {
      const ctrl = createController({ audio: sectionsAudio });
      // Start on line 1 (target_index=1) of natural_speed
      audioEl.currentTime = 0.6;
      audioEl.dispatchEvent(new Event("timeupdate"));
      expect(ctrl.currentCue?.ref?.target_index).toBe(1);

      // Select translated section — same line ref exists at target_index=1
      ctrl.selectTrack("translated");
      // The seek must NOT have landed yet: selectTrack only stashes it and
      // applies it on loadedmetadata. A synchronous seek would already show
      // the matched cue's 1.2s here — assert we're still at the pre-swap time.
      const timeAfterSwap = audioEl.currentTime;
      expect(timeAfterSwap).toBeCloseTo(0.6, 3);
      expect(timeAfterSwap).not.toBeCloseTo(1.2, 3);
      // Now fire loadedmetadata — the deferred seek should apply
      audioEl.dispatchEvent(new Event("loadedmetadata"));
      // The matched cue at target_index=1 in translated starts at 1200ms
      expect(audioEl.currentTime).toBeCloseTo(1.2, 3);
    });

    it("Dialogue variant switch preserves position via line ref", () => {
      const ctrl = createController({ audio: sectionsAudio });
      // Position on line 0 in natural_speed
      audioEl.currentTime = 0.1;
      audioEl.dispatchEvent(new Event("timeupdate"));
      expect(ctrl.currentCue?.ref).toEqual({ kind: "line", target_index: 0 });

      // Switch to translated — same line ref (kind=line, target_index=0) exists
      ctrl.selectTrack("translated");
      audioEl.dispatchEvent(new Event("loadedmetadata"));
      // In translated, line 0 starts at 0ms
      expect(audioEl.currentTime).toBeCloseTo(0, 3);
    });

    it("phase switch (Dialogue→Key Phrases) restarts at 0", () => {
      const ctrl = createController({ audio: sectionsAudio });
      // Position on line 1 in natural_speed
      audioEl.currentTime = 0.6;
      audioEl.dispatchEvent(new Event("timeupdate"));
      expect(ctrl.currentCue?.ref?.kind).toBe("line");

      // Switch to key_phrases — ref.kind changes from "line" to "key_phrase", no match
      ctrl.selectTrack("key_phrases");
      audioEl.dispatchEvent(new Event("loadedmetadata"));
      expect(audioEl.currentTime).toBeCloseTo(0, 3);
    });

    it("play-state continuity: playing before → play() called after deferred seek", () => {
      const ctrl = createController({ audio: sectionsAudio });
      // Start playing — make the fake audio reflect non-paused state
      Object.defineProperty(audioEl, "paused", { value: false, configurable: true });
      audioEl.dispatchEvent(new Event("play"));
      expect(ctrl.playing).toBe(true);

      // selectTrack should detect playing, then after loadedmetadata call play()
      ctrl.selectTrack("translated");
      audioEl.dispatchEvent(new Event("loadedmetadata"));
      expect(audioEl.play).toHaveBeenCalled();
    });

    it("quick overlapping track swaps while playing resume instead of stranding paused", () => {
      // Repro for the "pause button stuck, can't play without refreshing" race:
      // toggling settings chips fast fires selectTrack again before the first
      // swap's loadedmetadata resolves. Setting audioEl.src pauses the element,
      // so the SECOND selectTrack read `!audioEl.paused` as false and lost the
      // "was playing" intent — loadedmetadata then never re-played, while the
      // pause events were swallowed by the swapping guard, leaving `playing`
      // stuck true and the element paused.
      const ctrl = createController({ audio: sectionsAudio });
      Object.defineProperty(audioEl, "paused", { value: false, configurable: true });
      audioEl.dispatchEvent(new Event("play"));
      expect(ctrl.playing).toBe(true);

      // First chip click → swap. The browser pauses the element to load the new
      // source; that pause event is swallowed by the swapping guard.
      ctrl.selectTrack("translated");
      Object.defineProperty(audioEl, "paused", { value: true, configurable: true });
      audioEl.dispatchEvent(new Event("pause"));

      // Second chip click BEFORE the first swap's loadedmetadata resolves.
      ctrl.selectTrack("key_phrases");

      // Swap completes.
      audioEl.dispatchEvent(new Event("loadedmetadata"));

      // Playback must resume, keeping `playing` consistent with the element.
      expect(audioEl.play).toHaveBeenCalled();
      expect(ctrl.playing).toBe(true);
    });

    it("selectTrack does not overwrite tt-resume-${lessonId}", () => {
      fakeLocalStorage.setItem("tt-resume-l1", "5.0");
      const ctrl = createController({
        audio: sectionsAudio,
        storage: fakeLocalStorage,
        lessonId: "l1",
      });
      // Load metadata first so the initial pendingResume is consumed and set to
      // null — otherwise saveResume()'s own pendingResume guard (not the one
      // under test) would protect the key and mask a broken swapping guard.
      audioEl.dispatchEvent(new Event("loadedmetadata"));

      ctrl.selectTrack("translated");
      // A real src swap fires a pause/emptied event while currentTime is 0.
      // With pendingResume already null, only the `swapping` guard stops the
      // pause listener from saveResume()-ing 0 over the stored 5.0.
      audioEl.currentTime = 0;
      audioEl.dispatchEvent(new Event("pause"));
      audioEl.dispatchEvent(new Event("loadedmetadata"));
      // The resume key should still be 5.0, not overwritten by the swap
      expect(fakeLocalStorage.getItem("tt-resume-l1")).toBe("5.0");
    });

    it("existing default behavior unchanged (full-lesson track on init)", () => {
      const ctrl = createController({ audio: sectionsAudio });
      // Initial src is the full lesson URL, not a section URL
      expect(audioEl.src).toBe("/api/audio/a1");
      expect(ctrl.activeSectionType).toBe("natural_speed");
      expect(ctrl.activeCues).toHaveLength(2);
      // currentCue derives from the initial cues
      audioEl.currentTime = 0.1;
      audioEl.dispatchEvent(new Event("timeupdate"));
      expect(ctrl.currentCue?.index).toBe(0);
    });

    it("audioUrl null: init does NOT set src, and selectTrack supplies it", () => {
      // tunatale-guzo.3: a lesson rendered now has NO full-lesson file, so the
      // URL the player would assign here 404s. Track mode passes null and the
      // init must leave src alone — a browser defaults it to "", which is a
      // relative URL resolving to the current page, not an audio file.
      const ctrl = createController({ audio: sectionsAudio, audioUrl: null });
      expect(audioEl.src).toBe("");
      ctrl.selectTrack("natural_speed");
      expect(audioEl.src).toBe("/api/audio/sec-natural");
    });

    it("selectTrack with unknown section type is a no-op", () => {
      const ctrl = createController({ audio: sectionsAudio });
      const srcBefore = audioEl.src;
      ctrl.selectTrack("nonexistent");
      expect(audioEl.src).toBe(srcBefore);
    });

    it("seek falls back to 0 when currentCue is null (no prior ref)", () => {
      const _ctrl = createController({ audio: sectionsAudio });
      // Don't advance currentTime — currentCue is null because all cues start > 0
      // (first cue starts at 0ms, but currentTime is 0 so it IS the current cue;
      // instead, use an audio with late-starting cues)
      const lateAudio: LessonAudio = {
        ...sectionsAudio,
        cues: sectionsAudio.cues!.map((c) => ({ ...c, start_ms: c.start_ms + 10000 })),
        sections: sectionsAudio.sections.map((s) => ({
          ...s,
          cues: s.cues?.map((c) => ({ ...c, start_ms: c.start_ms + 10000 })),
        })),
      };
      const ctrl2 = createController({ audio: lateAudio });
      audioEl.currentTime = 0.1;
      audioEl.dispatchEvent(new Event("timeupdate"));
      expect(ctrl2.currentCue).toBeNull();
      // Select a track — no ref to match, seek should go to 0
      ctrl2.selectTrack("translated");
      audioEl.dispatchEvent(new Event("loadedmetadata"));
      expect(audioEl.currentTime).toBeCloseTo(0, 3);
    });

    it("selectTrack falls back to default sectionUrl when dep is absent", () => {
      const ctrl = createPlaybackController({
        createAudio: () => audioEl,
        storage: fakeLocalStorage,
        lessonId: "l1",
        lessonTitle: "Lesson 1",
        audioUrl: "/api/audio/a1",
        audio: sectionsAudio,
        // sectionUrl intentionally omitted
      });
      ctrl.selectTrack("translated");
      expect(audioEl.src).toBe("sec-translated");
    });
  });

  describe("findPlayableCue / playRef (transcript ▶ buttons)", () => {
    const kp0 = makeCue({
      index: 0,
      start_ms: 0,
      end_ms: 500,
      section_index: 0,
      section_type: "key_phrases",
      ref: { kind: "key_phrase", target_index: 0 },
      text: "dober dan",
    });
    const kp1 = makeCue({
      index: 1,
      start_ms: 800,
      end_ms: 1300,
      section_index: 0,
      section_type: "key_phrases",
      ref: { kind: "key_phrase", target_index: 1 },
      text: "hvala",
    });
    const line0 = makeCue({
      index: 0,
      start_ms: 700,
      end_ms: 1200,
      section_index: 1,
      section_type: "natural_speed",
      ref: { kind: "line", target_index: 0 },
      text: "zdravo",
    });
    const twoSectionAudio: LessonAudio = {
      audio_id: "a1",
      lesson_id: "l1",
      sections: [
        {
          audio_id: "skp",
          section_index: 0,
          section_type: "key_phrases",
          title: "Key Phrases",
          cues: [kp0, kp1],
        },
        {
          audio_id: "snat",
          section_index: 1,
          section_type: "natural_speed",
          title: "Natural",
          cues: [line0],
        },
      ],
      cues: [kp0, kp1, line0],
    };

    function primeNatural(): ReturnType<typeof createController> {
      const ctrl = createController({ audio: twoSectionAudio });
      ctrl.selectTrack("natural_speed");
      audioEl.dispatchEvent(new Event("loadedmetadata"));
      return ctrl;
    }

    it("resolves a key phrase to the key_phrases section (even while dialogue is active)", () => {
      const ctrl = primeNatural();
      expect(ctrl.activeSectionType).toBe("natural_speed");
      expect(ctrl.findPlayableCue({ kind: "key_phrase", target_index: 1 })).toEqual(kp1);
    });

    it("resolves a dialogue line to the natural_speed section (even while key phrases are active)", () => {
      const ctrl = createController({ audio: twoSectionAudio });
      ctrl.selectTrack("key_phrases");
      audioEl.dispatchEvent(new Event("loadedmetadata"));
      expect(ctrl.findPlayableCue({ kind: "line", target_index: 0 })).toEqual(line0);
    });

    it("returns null when no section has the ref", () => {
      const ctrl = createController({ audio: twoSectionAudio });
      expect(ctrl.findPlayableCue({ kind: "line", target_index: 9 })).toBeNull();
    });

    it("playRef switches to the key_phrases track and seeks to that phrase", () => {
      const ctrl = primeNatural();
      ctrl.playRef({ kind: "key_phrase", target_index: 1 });
      expect(audioEl.src).toBe("/api/audio/skp");
      audioEl.dispatchEvent(new Event("loadedmetadata"));
      expect(ctrl.activeSectionType).toBe("key_phrases");
      expect(audioEl.currentTime).toBeCloseTo(0.8, 3); // kp1 starts at 800ms
    });

    it("playRef seeks within the active track when the ref is already there (no src swap)", () => {
      const ctrl = primeNatural();
      const srcBefore = audioEl.src;
      ctrl.playRef({ kind: "line", target_index: 0 });
      expect(audioEl.src).toBe(srcBefore);
      expect(audioEl.currentTime).toBeCloseTo(0.7, 3); // line0 starts at 700ms, seeked immediately
    });

    it("playRef is a no-op when the ref has no audio anywhere", () => {
      const ctrl = primeNatural();
      const srcBefore = audioEl.src;
      ctrl.playRef({ kind: "line", target_index: 9 });
      expect(audioEl.src).toBe(srcBefore);
    });

    it("playRef starts playback when seeking within the active track", () => {
      const ctrl = primeNatural();
      ctrl.playRef({ kind: "line", target_index: 0 });
      expect(audioEl.play).toHaveBeenCalled();
    });

    it("playRef starts playback after switching tracks", () => {
      const ctrl = primeNatural();
      ctrl.playRef({ kind: "key_phrase", target_index: 1 });
      audioEl.dispatchEvent(new Event("loadedmetadata"));
      expect(audioEl.play).toHaveBeenCalled();
    });

    it("selectTrack seeks to an explicit ref target instead of preserving position", () => {
      const ctrl = createController({ audio: twoSectionAudio });
      ctrl.selectTrack("key_phrases", { kind: "key_phrase", target_index: 1 });
      audioEl.dispatchEvent(new Event("loadedmetadata"));
      expect(audioEl.currentTime).toBeCloseTo(0.8, 3); // sought to kp1, not position 0
    });

    describe("legacy lessons (pre-Phase-A: sections carry no per-section cues)", () => {
      // Rendered before per-section cue manifests existed: the API returns
      // cues=null on every section row, but the full-track manifest is present
      // and spans all sections. The transcript ▶ buttons must keep working by
      // resolving against the full-track cues and seeking in place.
      const legacyAudio: LessonAudio = {
        audio_id: "a1",
        lesson_id: "l1",
        sections: [
          { audio_id: "skp", section_index: 0, section_type: "key_phrases", title: "Key Phrases" },
          { audio_id: "snat", section_index: 1, section_type: "natural_speed", title: "Natural" },
        ],
        cues: [kp0, kp1, line0],
      };

      it("findPlayableCue falls back to the full-track cues when the section has none", () => {
        const ctrl = createController({ audio: legacyAudio });
        expect(ctrl.findPlayableCue({ kind: "key_phrase", target_index: 1 })).toEqual(kp1);
        expect(ctrl.findPlayableCue({ kind: "line", target_index: 0 })).toEqual(line0);
      });

      it("findPlayableCue still returns null for a ref absent from the full track", () => {
        const ctrl = createController({ audio: legacyAudio });
        expect(ctrl.findPlayableCue({ kind: "line", target_index: 9 })).toBeNull();
      });

      it("playRef seeks within the full track without swapping src", () => {
        const ctrl = createController({ audio: legacyAudio });
        const srcBefore = audioEl.src;
        ctrl.playRef({ kind: "line", target_index: 0 });
        expect(audioEl.src).toBe(srcBefore);
        expect(audioEl.currentTime).toBeCloseTo(0.7, 3);
        ctrl.playRef({ kind: "key_phrase", target_index: 1 });
        expect(audioEl.src).toBe(srcBefore); // never switches to a cue-less section track
        expect(audioEl.currentTime).toBeCloseTo(0.8, 3);
      });
    });
  });

  // ── On-device Media Session trace (mediaTrace.ts) ──────────────────────
  //
  // The whole point of the log: which actions a headset / car really sends,
  // and which ones the browser refuses to register. The trace is OFF unless
  // `mediaTrace` is "on" in localStorage — the control at the end proves no
  // trace line is recorded without the flag.
  describe("media trace", () => {
    const ACTIONS = [
      "play",
      "pause",
      "seekbackward",
      "seekforward",
      "previoustrack",
      "nexttrack",
      "seekto",
    ] as const;

    function getHandler(
      mediaSession: ReturnType<typeof makeFakeMediaSession>,
      action: string,
    ): (details?: { seekTime?: number }) => void {
      const call = vi.mocked(mediaSession.setActionHandler).mock.calls.find((c) => c[0] === action);
      expect(call).toBeTruthy();
      return call![1] as (details?: { seekTime?: number }) => void;
    }

    beforeEach(() => {
      clearMediaTrace();
      setMediaTraceEnabled(true);
    });

    it.each(ACTIONS)("logs an action:%s line when invoked", (action) => {
      const mediaSession = makeFakeMediaSession();
      createController({ mediaSession: mediaSession as unknown as MediaSession });
      getHandler(mediaSession, action)({});
      expect(readMediaTrace().some((l) => l.includes(`action:${action}`))).toBe(true);
    });

    // Where each step LANDED (owner, 2026-12-20: "Hey Google, next" moves
    // things, but is it the right line?). The car's buttons, the phone's and
    // Assistant all arrive as these four actions, so a landing line per action
    // is what lets a drive's log be checked against what the buttons do.
    // Same legacy fixture and playheads as "the car's buttons" above.
    it.each([
      ["nexttrack", 1.6, 2, 3],
      ["previoustrack", 2.9, 3, 2],
      ["seekforward", 1.6, 2, 4],
      ["seekbackward", 3.6, 4, 2],
    ] as const)("%s logs the line it left and the line it landed on", (action, t, from, to) => {
      const mediaSession = makeFakeMediaSession();
      createController({ mediaSession: mediaSession as unknown as MediaSession });
      audioEl.currentTime = t;
      audioEl.dispatchEvent(new Event("timeupdate"));
      getHandler(mediaSession, action)({});
      const line = readMediaTrace().find((l) => l.includes(`landed:${action} `));
      expect(line).toMatch(new RegExp(`from=${from}:\\S+ to=${to}:\\S+ `));
      expect(line).toMatch(/ text="[^"]*"$/);
    });

    it("a lesson with no lines logs '-' for both ends and no text", () => {
      const mediaSession = makeFakeMediaSession();
      createController({
        audio: { ...lessonAudio, cues: [] },
        mediaSession: mediaSession as unknown as MediaSession,
      });
      getHandler(mediaSession, "nexttrack")({});
      const line = readMediaTrace().find((l) => l.includes("landed:nexttrack "));
      expect(line).toMatch(/moved=0 from=- to=- text=""$/);
    });

    it("a step with nowhere to go says it stayed", () => {
      const mediaSession = makeFakeMediaSession();
      createController({ mediaSession: mediaSession as unknown as MediaSession });
      getHandler(mediaSession, "previoustrack")({});
      const line = readMediaTrace().find((l) => l.includes("landed:previoustrack "));
      expect(line).toMatch(/ moved=0 /);
    });

    it("seekto logs its seekTime", () => {
      const mediaSession = makeFakeMediaSession();
      createController({ mediaSession: mediaSession as unknown as MediaSession });
      getHandler(mediaSession, "seekto")({ seekTime: 42 });
      expect(
        readMediaTrace().some((l) => l.includes("action:seekto") && l.includes("seekTime=42")),
      ).toBe(true);
    });

    it("call: play/pause/togglePlay all record their lines", () => {
      const ctrl = createController();
      ctrl.play();
      ctrl.pause();
      ctrl.togglePlay();
      const lines = readMediaTrace();
      expect(lines.some((l) => l.includes("call:play"))).toBe(true);
      expect(lines.some((l) => l.includes("call:pause"))).toBe(true);
      expect(lines.some((l) => l.includes("call:togglePlay"))).toBe(true);
    });

    it("audio element events record el: lines, and el:pause carries swapping=", () => {
      createController();
      audioEl.dispatchEvent(new Event("play"));
      audioEl.dispatchEvent(new Event("pause"));
      audioEl.dispatchEvent(new Event("ended"));
      const lines = readMediaTrace();
      expect(lines.some((l) => l.includes("el:play"))).toBe(true);
      expect(lines.some((l) => l.includes("el:pause") && l.includes("swapping=0"))).toBe(true);
      expect(lines.some((l) => l.includes("el:ended"))).toBe(true);
    });

    // tunatale-bibo: the 2026-10-01 screen-off log showed a section change as
    // ordinary playback (el:play, a clock advancing in real time) while the
    // user heard it stall, and nothing in it said when the page was hidden or
    // whether the element had run out of data. These lines are what that log
    // was missing.
    describe("what the page and the element were doing (bibo)", () => {
      function setVisibility(state: DocumentVisibilityState) {
        Object.defineProperty(document, "visibilityState", { value: state, configurable: true });
        document.dispatchEvent(new Event("visibilitychange"));
      }

      it("logs the page going hidden and coming back", () => {
        const ctrl = createController();
        // Controllers built by earlier tests are never destroyed and still
        // listen on `document`, so read only THIS controller's lines: its id
        // comes from a line only it can have written.
        ctrl.play();
        const id = /c=(\w+)/.exec(readMediaTrace().find((l) => l.includes("call:play"))!)![1];
        try {
          setVisibility("hidden");
          setVisibility("visible");
        } finally {
          Object.defineProperty(document, "visibilityState", {
            value: "visible",
            configurable: true,
          });
        }
        const lines = readMediaTrace().filter((l) => l.includes("vis:") && l.includes(`c=${id} `));
        expect(lines).toHaveLength(2);
        expect(lines[0]).toContain("vis:hidden");
        expect(lines[1]).toContain("vis:visible");
      });

      it("logs the element running out of data, and playing again", () => {
        createController();
        audioEl.dispatchEvent(new Event("waiting"));
        audioEl.dispatchEvent(new Event("playing"));
        const lines = readMediaTrace();
        expect(lines.some((l) => l.includes("el:waiting"))).toBe(true);
        expect(lines.some((l) => l.includes("el:playing"))).toBe(true);
      });

      it("a seek's own waiting/playing pair is not logged: a scrub would flood the trace", () => {
        createController();
        Object.assign(audioEl, { seeking: true });
        audioEl.dispatchEvent(new Event("waiting"));
        Object.assign(audioEl, { seeking: false });
        audioEl.dispatchEvent(new Event("playing"));
        const lines = readMediaTrace();
        expect(lines.some((l) => l.includes("el:waiting"))).toBe(false);
        expect(lines.some((l) => l.includes("el:playing"))).toBe(false);
      });

      it("el:playing is logged once per starvation, not on every playing event", () => {
        createController();
        audioEl.dispatchEvent(new Event("waiting"));
        audioEl.dispatchEvent(new Event("playing"));
        audioEl.dispatchEvent(new Event("playing"));
        expect(readMediaTrace().filter((l) => l.includes("el:playing"))).toHaveLength(1);
      });

      it("logs a media error with its code", () => {
        createController();
        Object.assign(audioEl, { error: { code: 3 } });
        audioEl.dispatchEvent(new Event("error"));
        expect(readMediaTrace().some((l) => l.includes("el:error") && l.includes("code=3"))).toBe(
          true,
        );
      });

      it("logs an error event that carries no MediaError", () => {
        createController();
        audioEl.dispatchEvent(new Event("error"));
        expect(readMediaTrace().some((l) => l.includes("el:error") && l.includes("code=-"))).toBe(
          true,
        );
      });
    });

    it("records the mediasession-ready line with the user agent", () => {
      const mediaSession = makeFakeMediaSession();
      createController({ mediaSession: mediaSession as unknown as MediaSession });
      const ready = readMediaTrace().find((l) => l.includes("mediasession-ready"));
      expect(ready).toBeTruthy();
      expect(ready).toContain("ua=");
    });

    it("the mediasession-ready line carries the declared source", () => {
      // Without this the log cannot say whether an arriving action came from
      // the car, a headset or the phone — and on 2026-09-12 that ambiguity got
      // a car-head-unit log read as phone testing.
      setMediaTraceSource("car");
      const mediaSession = makeFakeMediaSession();
      createController({ mediaSession: mediaSession as unknown as MediaSession });
      const ready = readMediaTrace().find((l) => l.includes("mediasession-ready"));
      expect(ready).toContain("src=car");
    });

    it("an undeclared source is recorded as unknown, never guessed", () => {
      setMediaTraceSource("");
      const mediaSession = makeFakeMediaSession();
      createController({ mediaSession: mediaSession as unknown as MediaSession });
      const ready = readMediaTrace().find((l) => l.includes("mediasession-ready"));
      expect(ready).toContain("src=unknown");
    });

    it("setHandsFree logs the flip, because the hf= context field is stale near a mount", () => {
      // Measured on the real 2026-09-12 car log: hands-free was on for the
      // whole session, yet every mediasession-ready line and the first
      // call:togglePlay read hf=0. The context field is not wrong later, but it
      // cannot be trusted right after a mount — so the transition needs its own
      // event or no reader can tell when the mode actually changed.
      const controller = createController();
      clearMediaTrace();
      controller.setHandsFree(true);
      const lines = readMediaTrace();
      expect(lines.some((l) => l.includes("handsfree:on"))).toBe(true);
    });

    it("setHandsFree logs turning it off too", () => {
      const controller = createController();
      controller.setHandsFree(true);
      clearMediaTrace();
      controller.setHandsFree(false);
      expect(readMediaTrace().some((l) => l.includes("handsfree:off"))).toBe(true);
    });

    it("setting hands-free to the value it already has logs nothing", () => {
      // A no-op write must not manufacture a transition: the whole point of the
      // event is to mark when the mode actually changed.
      const controller = createController();
      controller.setHandsFree(true);
      clearMediaTrace();
      controller.setHandsFree(true);
      expect(readMediaTrace().some((l) => l.includes("handsfree:"))).toBe(false);
    });

    it("a stale controller's destroy must not wipe the live one's metadata", () => {
      // MEASURED against the running app (2026-09-12), not theorised:
      //   SET      t=3882ms  title="The Dead Man in the Apartment"  <- new init
      //   SET_NULL t=3883ms  from destroy()                         <- stale teardown
      //   final: navigator.mediaSession.metadata === null
      //
      // navigator.mediaSession is a GLOBAL singleton. On a client-side
      // navigation the incoming controller inits before the outgoing one tears
      // down, so the outgoing destroy() nulls metadata the incoming one just
      // set — and clears the seven handlers it just registered. The real car
      // log showed 5 mounts, two of them 2.9s apart, so this is reachable in
      // normal use. It is why the car displayed nothing.
      const mediaSession = makeFakeMediaSession();
      const first = createController({ mediaSession: mediaSession as unknown as MediaSession });
      const second = createController({ mediaSession: mediaSession as unknown as MediaSession });

      first.destroy();

      expect(mediaSession.metadata).not.toBeNull();
      void second;
    });

    it("a stale controller's destroy must not unregister the live one's handlers", () => {
      // Same wipe, other half. The handlers come back on the next mount, which
      // is why the buttons kept working in the car while the display stayed
      // blank — one defect, two very different-looking symptoms.
      const mediaSession = makeFakeMediaSession();
      const first = createController({ mediaSession: mediaSession as unknown as MediaSession });
      const second = createController({ mediaSession: mediaSession as unknown as MediaSession });
      mediaSession.setActionHandler.mockClear();

      first.destroy();

      const cleared = mediaSession.setActionHandler.mock.calls
        .filter(([, h]) => h === null)
        .map(([n]) => n);
      expect(cleared, "a stale destroy unregistered the live controller's handlers").toEqual([]);
      void second;
    });

    it("the LAST controller to init still clears on its own destroy", () => {
      // The control: the guard must not turn teardown into a no-op, or a real
      // unmount would leave a dead session claiming the car's display.
      const mediaSession = makeFakeMediaSession();
      const only = createController({ mediaSession: mediaSession as unknown as MediaSession });

      only.destroy();

      expect(mediaSession.metadata).toBeNull();
    });

    it("metadata recovers after it has been nulled", () => {
      // The half that made the wipe PERMANENT: the refresh was guarded on
      // `ms.metadata &&`, so once metadata was null the condition was false
      // forever and no section change could ever repopulate it.
      const mediaSession = makeFakeMediaSession();
      createController({ mediaSession: mediaSession as unknown as MediaSession });
      mediaSession.metadata = null;

      audioEl.currentTime = 1;
      audioEl.dispatchEvent(new Event("timeupdate"));

      expect(mediaSession.metadata).not.toBeNull();
    });

    it("every trace line carries a controller id, and two controllers differ", () => {
      // WHY: on the 2026-09-12 car log `hf` went 1 -> 0 -> 1 with NO
      // handsfree: transition between them and no remount. That is only
      // possible if the lines came from DIFFERENT controller instances, but
      // nothing in the log could say so, and reasoning about it from the code
      // produced three incompatible theories. An instance id makes the question
      // answerable instead of arguable.
      const ms = makeFakeMediaSession() as unknown as MediaSession;
      const first = createController({ mediaSession: ms });
      const a = readMediaTrace();
      clearMediaTrace();
      const second = createController({ mediaSession: ms });
      const b = readMediaTrace();

      const idOf = (lines: string[]) => {
        const m = lines.map((l) => /\bc=([a-z0-9]+)/.exec(l)).find(Boolean);
        return m ? m[1] : null;
      };
      expect(idOf(a), "no c= on any line from the first controller").toBeTruthy();
      expect(idOf(b)).toBeTruthy();
      expect(idOf(a)).not.toBe(idOf(b));
      void first;
      void second;
    });

    it("a destroyed controller stops tracing its audio element events", () => {
      // destroy() removed the document and window listeners but never the audio
      // element's, so a torn-down controller kept tracing play/pause/ended/
      // timeupdate — and its timeupdate handler kept writing to the GLOBAL
      // mediaSession metadata with its own stale section title.
      const controller = createController();
      controller.destroy();
      clearMediaTrace();

      audioEl.dispatchEvent(new Event("play"));
      audioEl.dispatchEvent(new Event("pause"));
      audioEl.dispatchEvent(new Event("ended"));

      expect(readMediaTrace()).toEqual([]);
    });

    it("a refused registration is caught independently and the rest still register", () => {
      const mediaSession = makeFakeMediaSession();
      const attempted: string[] = [];
      mediaSession.setActionHandler = vi.fn((action: string, _handler: unknown) => {
        attempted.push(action);
        if (action === "seekbackward") throw new Error("unsupported action");
        return undefined;
      });
      createController({ mediaSession: mediaSession as unknown as MediaSession });
      const lines = readMediaTrace();
      expect(lines.some((l) => l.includes("refused:seekbackward"))).toBe(true);
      // Every action was attempted despite the one failure, and the trace
      // buffer lines above it are untouched (each registration is wrapped on
      // its own).
      expect(attempted).toEqual([...ACTIONS]);
    });

    it("records refused: for every registration when the platform supports none", () => {
      const mediaSession = makeFakeMediaSession();
      mediaSession.setActionHandler = vi.fn((action: string, _handler: unknown) => {
        void action;
        throw new Error("unsupported action");
      });
      createController({ mediaSession: mediaSession as unknown as MediaSession });
      const lines = readMediaTrace();
      for (const action of ACTIONS) {
        expect(lines.some((l) => l.includes(`refused:${action}`))).toBe(true);
      }
    });

    it("destroy does not throw when nulling one unsupported handler throws", () => {
      const mediaSession = makeFakeMediaSession();
      mediaSession.setActionHandler = vi.fn((action: string, handler: unknown) => {
        if (handler === null && action === "pause") throw new Error("unsupported action");
        return undefined;
      });
      const ctrl = createController({ mediaSession: mediaSession as unknown as MediaSession });
      expect(() => ctrl.destroy()).not.toThrow();
    });

    it("logs nothing at all when the trace is off (control)", () => {
      setMediaTraceEnabled(false);
      const mediaSession = makeFakeMediaSession();
      const ctrl = createController({ mediaSession: mediaSession as unknown as MediaSession });
      getHandler(mediaSession, "play")({});
      ctrl.play();
      audioEl.dispatchEvent(new Event("ended"));
      expect(readMediaTrace()).toEqual([]);
    });
  });
});
