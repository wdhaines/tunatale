import { afterEach, beforeEach, describe, expect, it, vi, type Mock } from "vitest";
import { createPlaybackController } from "../playbackController.svelte";
import { adoptParkedKeepAlive, type KeepAlive } from "../keepAlive";
import type { Cue, LessonAudio } from "#lib/api.js";
import { clearMediaTrace, readMediaTrace, setMediaTraceEnabled } from "#lib/mediaTrace.js";

// One rule for every wait of hands-free (tunatale-h0q3.126, .128): while it means to make a
// sound and cannot, the silent sound plays; the wait ends by itself when the thing arrives;
// any pause calls it off, so nothing starts out loud later; and it goes on when whoever
// paused it plays again. jsdom checks the bookkeeping; the events themselves are the
// browser's, in tests/hands-free-offline.spec.ts.

function section(index: number, type: string) {
  const cue: Cue = {
    index: 0,
    start_ms: 0,
    end_ms: 1000,
    section_index: index,
    section_type: type,
    phrase_index: 0,
    role: "female-1",
    language_code: "no",
    text: "God dag",
    ref: { kind: "line", target_index: 0 },
  };
  return {
    audio_id: `sec-${type}`,
    section_index: index,
    section_type: type,
    title: type,
    cues: [cue],
  };
}
const sections = [section(0, "natural_speed"), section(1, "slow_speed"), section(2, "translated")];
const lessonAudio: LessonAudio = {
  audio_id: "a1",
  lesson_id: "l1",
  sections,
  cues: sections[0].cues,
};

/** An element whose play and pause change what it says of itself; the events are sent by hand. */
function makeElement() {
  const el = Object.assign(new EventTarget(), {
    currentTime: 0,
    duration: 100,
    paused: true,
    ended: false,
    seeking: false,
    playbackRate: 1,
    src: "",
    volume: 1,
    error: null as { code: number } | null,
    play: vi.fn(async () => {
      el.paused = false;
      el.ended = false;
    }),
    pause: vi.fn(() => {
      el.paused = true;
    }),
  });
  return el;
}

const flush = () => new Promise((r) => setTimeout(r, 0));

describe("what hands-free waits for", () => {
  let el: ReturnType<typeof makeElement>;
  let keepAlive: { [K in keyof KeepAlive]: Mock };
  let onHandsFreeEnd: Mock<() => Promise<unknown>>;
  let onHandOffOff: Mock<() => void>;
  let recordingBack: Mock<(url: string, here: () => boolean) => Promise<boolean | null>>;
  let answers: ((there: boolean | null) => void)[];
  let actions: Record<string, (() => void) | null>;

  beforeEach(() => {
    clearMediaTrace();
    setMediaTraceEnabled(true);
    vi.stubGlobal("MediaMetadata", class {});
    el = makeElement();
    keepAlive = {
      start: vi.fn(),
      stop: vi.fn(),
      destroy: vi.fn(),
      reportTo: vi.fn(),
      onOutside: vi.fn(),
    };
    onHandsFreeEnd = vi.fn(() => new Promise(() => {}));
    onHandOffOff = vi.fn();
    answers = [];
    recordingBack = vi.fn(() => new Promise((r) => answers.push(r)));
    actions = {};
  });
  afterEach(() => {
    setMediaTraceEnabled(false);
    vi.unstubAllGlobals();
    adoptParkedKeepAlive();
  });

  const send = (type: string) => el.dispatchEvent(new Event(type));
  const started = () => {
    Object.assign(el, { paused: false, ended: false });
    send("play");
  };
  const loaded = () => send("loadedmetadata");
  const traced = (event: string, detail = "") =>
    readMediaTrace().some((l) => l.includes(` ${event} `) && l.includes(detail));
  /** Someone else pauses the silent sound, or plays it again. */
  const outside = (playing: boolean) => keepAlive.onOutside.mock.calls[0][0](playing);

  function make(over: Partial<Parameters<typeof createPlaybackController>[0]> = {}) {
    const store: Record<string, string> = {};
    return createPlaybackController({
      createAudio: () => el as unknown as HTMLAudioElement,
      keepAlive,
      mediaSession: {
        metadata: null,
        playbackState: "none",
        setActionHandler: (name: string, h: (() => void) | null) => (actions[name] = h),
        setPositionState: () => {},
      } as unknown as MediaSession,
      storage: {
        getItem: (k: string) => store[k] ?? null,
        setItem: (k: string, v: string) => (store[k] = v),
      } as unknown as Storage,
      lessonId: "l1",
      audioUrl: null,
      audio: lessonAudio,
      sectionUrl: (id: string) => `/api/audio/${id}`,
      onHandsFreeEnd,
      onHandOffOff,
      recordingBack,
      ...over,
    });
  }

  /** The last pass is sounding. */
  function inLastPass(handsFree = true) {
    const ctrl = make();
    ctrl.setHandsFree(handsFree);
    ctrl.selectTrack("translated", null, true);
    loaded();
    started();
    return ctrl;
  }
  function playedOut() {
    Object.assign(el, { paused: true, ended: true });
    send("pause");
    send("ended");
  }
  /** The last pass has ended and the page's hand-off is waiting. */
  function waitingForLesson() {
    const ctrl = inLastPass();
    playedOut();
    expect(onHandsFreeEnd).toHaveBeenCalledTimes(1);
    expect(keepAlive.stop).not.toHaveBeenCalled();
    return ctrl;
  }

  describe("the next lesson", () => {
    it.each([
      ["the page's pause", (c: ReturnType<typeof make>) => c.pause()],
      ["the car's or the notification's pause", () => actions.pause!()],
    ])("%s calls the wait off", (_name, pause) => {
      const ctrl = waitingForLesson();
      pause(ctrl);
      expect(onHandOffOff).toHaveBeenCalledTimes(1);
      expect(keepAlive.stop).toHaveBeenCalledTimes(1);
      expect(traced("wait:off", "lesson by=pause")).toBe(true);
      outside(true); // whatever plays the silent sound later, nothing goes on
      expect(onHandsFreeEnd).toHaveBeenCalledTimes(1);
      ctrl.destroy();
      expect(adoptParkedKeepAlive()).toBeNull();
    });

    it("every player paused by the browser calls it off, and played again by it, it goes on", () => {
      waitingForLesson();
      outside(false);
      expect(onHandOffOff).toHaveBeenCalledTimes(1);
      expect(onHandsFreeEnd).toHaveBeenCalledTimes(1);
      outside(true);
      expect(onHandsFreeEnd).toHaveBeenCalledTimes(2);
      expect(traced("wait:on")).toBe(true);
      outside(true);
      expect(onHandsFreeEnd).toHaveBeenCalledTimes(2);
    });

    it("the learner plays this lesson after an outside pause: that is what goes on", () => {
      waitingForLesson();
      outside(false);
      started();
      outside(true);
      expect(onHandsFreeEnd).toHaveBeenCalledTimes(1);
    });

    it("playing this lesson again calls it off, and its end hands off again", () => {
      waitingForLesson();
      started();
      expect(onHandOffOff).toHaveBeenCalledTimes(1);
      expect(keepAlive.stop).not.toHaveBeenCalled();
      playedOut();
      expect(onHandsFreeEnd).toHaveBeenCalledTimes(2);
    });

    it("forward again: the older hand-off ending does not stop the silent sound", async () => {
      const ends: (() => void)[] = [];
      onHandsFreeEnd.mockImplementation(() => new Promise<void>((r) => ends.push(r)));
      const ctrl = waitingForLesson();
      ctrl.nextSectionAction();
      expect(onHandsFreeEnd).toHaveBeenCalledTimes(2);
      ends[0]();
      await flush();
      expect(keepAlive.stop).not.toHaveBeenCalled();
      ends[1]();
      await flush();
      expect(keepAlive.stop).toHaveBeenCalledTimes(1);
    });

    it("forward in the middle of the last pass: it says it plays, and a pause calls the wait off", () => {
      const ctrl = inLastPass();
      ctrl.nextSectionAction();
      expect(ctrl.playing).toBe(true);
      ctrl.togglePlay();
      send("pause");
      expect(ctrl.playing).toBe(false);
      expect(onHandOffOff).toHaveBeenCalledTimes(1);
      expect(keepAlive.stop).toHaveBeenCalled();
    });

    it("forward with hands-free off: the pass plays out and the silent sound goes on", () => {
      const ctrl = inLastPass(false);
      ctrl.nextSectionAction();
      playedOut();
      expect(ctrl.playing).toBe(false);
      expect(onHandOffOff).not.toHaveBeenCalled();
      expect(keepAlive.stop).not.toHaveBeenCalled();
    });

    it("a pause with nothing waited for calls nothing off", () => {
      const ctrl = inLastPass();
      ctrl.pause();
      send("pause");
      outside(false);
      outside(true);
      expect(onHandOffOff).not.toHaveBeenCalled();
      expect(onHandsFreeEnd).not.toHaveBeenCalled();
    });

    it("works for a page that does not listen", () => {
      const ctrl = make({ onHandOffOff: undefined });
      ctrl.setHandsFree(true);
      ctrl.selectTrack("translated", null, true);
      loaded();
      started();
      playedOut();
      ctrl.pause();
      expect(keepAlive.stop).toHaveBeenCalledTimes(1);
    });
  });

  describe("a recording that did not load", () => {
    const SECOND = "/api/audio/sec-slow_speed";
    /** The first pass ended, and the second one's load fails. */
    function failed(over = {}) {
      const ctrl = make(over);
      ctrl.setHandsFree(true);
      started();
      playedOut();
      expect(el.src).toBe(SECOND);
      send("play"); // the browser says so before it has tried to load it
      el.error = { code: 4 };
      send("error");
      el.play.mockClear();
      keepAlive.start.mockClear();
      return ctrl;
    }
    const here = (n = 0) => recordingBack.mock.calls[n][1]();
    async function answer(there: boolean | null, n = 0) {
      answers[n](there);
      await flush();
    }

    it("is waited for, loaded again and played from where it was", async () => {
      const ctrl = failed();
      expect(ctrl.waiting).toBe(true);
      expect(ctrl.playing).toBe(true);
      expect(recordingBack).toHaveBeenCalledWith(SECOND, expect.any(Function));
      expect(keepAlive.stop).not.toHaveBeenCalled();
      const src = vi.fn();
      Object.defineProperty(el, "src", { get: () => SECOND, set: src });
      await answer(true);
      expect(src).toHaveBeenCalledWith(SECOND); // assigning it is what loads it
      expect(ctrl.waiting).toBe(false);
      el.play.mockClear();
      loaded();
      expect(el.currentTime).toBe(0);
      expect(el.play).toHaveBeenCalledTimes(1);
    });

    it("lost in the middle, it goes on from the middle", async () => {
      make();
      started();
      el.currentTime = 42;
      el.error = { code: 2 };
      send("error");
      expect(keepAlive.start).toHaveBeenCalled();
      await answer(true);
      el.currentTime = 0;
      loaded();
      expect(el.currentTime).toBe(42);
    });

    it("the refused play() of a first load does not stop the silent sound", async () => {
      const ctrl = make();
      el.play.mockImplementationOnce(() =>
        Promise.reject(new DOMException("", "NotSupportedError")),
      );
      ctrl.togglePlay();
      send("play");
      el.error = { code: 4 };
      send("error");
      await flush();
      expect(ctrl.waiting).toBe(true);
      expect(keepAlive.stop).not.toHaveBeenCalled();
    });

    it.each([
      ["the page's button", (c: ReturnType<typeof make>) => c.togglePlay()],
      ["a pause", (c: ReturnType<typeof make>) => c.pause()],
      ["the car's pause", () => actions.pause!()],
    ])("%s calls it off, and one tap on play loads it again", async (_name, pause) => {
      const ctrl = failed();
      pause(ctrl);
      expect(ctrl.waiting).toBe(false);
      expect(ctrl.playing).toBe(false);
      expect(here()).toBe(false);
      expect(keepAlive.stop).toHaveBeenCalledTimes(1);
      await answer(true); // too late
      expect(el.play).not.toHaveBeenCalled();
      ctrl.togglePlay();
      loaded();
      expect(ctrl.playing).toBe(true);
      expect(el.play).toHaveBeenCalled();
    });

    it("every player paused by the browser calls it off, and played again by it, it loads", () => {
      const ctrl = failed();
      outside(false);
      expect(ctrl.waiting).toBe(false);
      expect(here()).toBe(false);
      expect(el.play).not.toHaveBeenCalled();
      outside(true);
      expect(el.play).toHaveBeenCalled();
    });

    it("refused by the server, it stops and says why", async () => {
      const ctrl = failed();
      await answer(false);
      expect(ctrl.waiting).toBe(false);
      expect(ctrl.playing).toBe(false);
      expect(keepAlive.stop).toHaveBeenCalledTimes(1);
      expect(traced("wait:recording", "there=0")).toBe(true);
      expect(el.play).not.toHaveBeenCalled();
    });

    it.each([
      ["the page", (c: ReturnType<typeof make>) => c.play()],
      ["the car", () => actions.play!()],
    ])("play from %s loads a failed recording again", (_name, play) => {
      const ctrl = failed();
      ctrl.pause();
      play(ctrl);
      loaded();
      expect(ctrl.playing).toBe(true);
      expect(el.play).toHaveBeenCalled();
    });

    it("another track picked meanwhile plays instead", async () => {
      const ctrl = failed();
      ctrl.selectTrack("translated", null, true);
      expect(ctrl.waiting).toBe(false);
      expect(here()).toBe(false);
      loaded();
      expect(el.play).toHaveBeenCalledTimes(1);
      await answer(true);
      expect(el.play).toHaveBeenCalledTimes(1);
    });

    it("a page left meanwhile starts nothing", async () => {
      const ctrl = failed();
      ctrl.destroy();
      expect(here()).toBe(false);
      await answer(null);
      expect(el.play).not.toHaveBeenCalled();
    });

    // Review of PR #679, F6: the button said Play, so one tap called the wait off.
    it("a line tapped while paused whose recording fails: the button says Pause", async () => {
      const ctrl = make();
      loaded();
      ctrl.playCue("slow_speed", sections[1].cues[0]);
      el.error = { code: 4 };
      send("error");
      expect(ctrl.waiting).toBe(true);
      expect(ctrl.playing).toBe(true);
      ctrl.selectTrack("translated", null, true);
      loaded();
      expect(el.play).toHaveBeenCalledTimes(1);
    });

    it("one that fails while nothing plays is not waited for", () => {
      const ctrl = make();
      el.error = { code: 4 };
      send("error");
      expect(ctrl.waiting).toBe(false);
      expect(recordingBack).not.toHaveBeenCalled();
    });

    // Review of 2026-12-24, F2: the tap did nothing, with the network back too.
    describe("a line tapped after its recording failed while nothing played", () => {
      const cue = {
        ...sections[0].cues[0],
        start_ms: 7000,
        ref: { kind: "line", target_index: 1 },
      };
      const two = { ...sections[0], cues: [sections[0].cues[0], cue as Cue] };
      const audio = { ...lessonAudio, sections: [two, sections[1]], cues: two.cues };
      const taps: [string, (c: ReturnType<typeof make>) => void][] = [
        ["on Read", (c) => c.playRef(cue.ref as Cue["ref"] & object)],
        ["on Listen", (c) => c.playCue("natural_speed", cue as Cue)],
      ];
      function failsSilently() {
        el.error = { code: 4 };
        send("error");
        expect(recordingBack).not.toHaveBeenCalled();
      }

      it.each(taps)("%s: it loads again and plays that line", (_name, tap) => {
        const ctrl = make({ audio });
        failsSilently();
        tap(ctrl);
        expect(ctrl.playing).toBe(true);
        el.error = null;
        el.currentTime = 0;
        loaded();
        expect(el.currentTime).toBe(7);
        expect(el.paused).toBe(false);
      });

      it.each(taps)("%s, a track change having failed: that line, not the old place", (_n, tap) => {
        const ctrl = make({ audio });
        loaded();
        ctrl.selectTrack("slow_speed", null, true);
        loaded();
        ctrl.selectTrack("natural_speed", null, true);
        failsSilently();
        tap(ctrl);
        el.error = null;
        loaded();
        expect(el.currentTime).toBe(7);
        expect(el.paused).toBe(false);
      });

      it.each(taps)("%s: failing again, it is waited for", (_name, tap) => {
        const ctrl = make({ audio });
        failsSilently();
        tap(ctrl);
        send("error");
        expect(ctrl.waiting).toBe(true);
      });
    });

    it("without a way to ask for it, nothing is waited for", () => {
      expect(failed({ recordingBack: undefined }).waiting).toBe(false);
    });
  });

  // Review of PR #679, F5: a recording asked for that has neither loaded nor failed.
  describe("a recording still loading", () => {
    /** Section forward in the middle of the first pass; the second gets no answer. */
    function loading() {
      const ctrl = make();
      ctrl.setHandsFree(true);
      loaded();
      started();
      ctrl.nextSectionAction();
      send("pause"); // the src assigned stops the first pass,
      send("play"); // and the play() behind it says so before anything has loaded
      el.play.mockClear();
      expect(ctrl.playing).toBe(true);
      expect(keepAlive.stop).not.toHaveBeenCalled();
      return ctrl;
    }

    it("plays once it has loaded", () => {
      loading();
      loaded();
      expect(el.play).toHaveBeenCalledTimes(1);
    });

    it.each([
      ["the page's button", (c: ReturnType<typeof make>) => c.togglePlay()],
      ["a pause", (c: ReturnType<typeof make>) => c.pause()],
      ["the car's pause", () => actions.pause!()],
    ])("%s holds: it loads and stays silent, and one tap plays it", (_name, pause) => {
      const ctrl = loading();
      pause(ctrl);
      expect(ctrl.playing).toBe(false);
      expect(keepAlive.stop).toHaveBeenCalledTimes(1);
      expect(traced("wait:off", "loading by=")).toBe(true);
      loaded();
      outside(true);
      expect(el.play).not.toHaveBeenCalled();
      ctrl.togglePlay();
      expect(el.play).toHaveBeenCalledTimes(1);
    });

    // The browser does not know a recording that has not loaded, so a call or a prompt pauses
    // the silent sound ALONE (measured in Chromium, review of 2026-12-24): the player itself
    // must hold the recording. Nothing here pauses `el` by hand.
    const cases = [
      ["the next pass", loading],
      ["a lesson's first recording", loadingFirst],
    ] as const;
    /** The lesson's own first recording: asked to play, no track change behind it. */
    function loadingFirst() {
      const ctrl = make();
      ctrl.togglePlay();
      send("play");
      el.play.mockClear();
      expect(ctrl.playing).toBe(true);
      return ctrl;
    }
    function fails() {
      el.error = { code: 4 };
      send("error");
    }

    /** Whoever paused plays again; the element says "play" only if it had been paused. */
    function resumed() {
      const was = el.paused;
      outside(true);
      if (was && !el.paused) send("play");
    }

    describe.each(cases)("%s, and an outside pause", (_name, load) => {
      it("holds it: it lands silent, and plays when the interruption ends", () => {
        const ctrl = load();
        expect(el.paused).toBe(false);
        outside(false);
        expect(el.paused).toBe(true);
        expect(ctrl.playing).toBe(false);
        send("pause"); // the browser queues the event of our own pause()
        loaded();
        expect(el.play).not.toHaveBeenCalled();
        outside(true);
        expect(el.play).toHaveBeenCalledTimes(1);
        send("play");
        expect(ctrl.playing).toBe(true);
      });

      it("still goes on when it loads before the pause event arrives", () => {
        load();
        outside(false);
        loaded();
        send("pause");
        expect(el.play).not.toHaveBeenCalled();
        outside(true);
        expect(el.play).toHaveBeenCalledTimes(1);
      });

      it("over before it lands: it plays, and the button says Pause", () => {
        const ctrl = load();
        outside(false);
        send("pause");
        resumed();
        loaded();
        expect(el.paused).toBe(false);
        expect(ctrl.playing).toBe(true);
      });

      it("over, and then the load fails: it is waited for", () => {
        const ctrl = load();
        outside(false);
        send("pause");
        resumed();
        fails();
        expect(ctrl.waiting).toBe(true);
        expect(recordingBack).toHaveBeenCalledTimes(1);
      });

      it("failed during it: it is loaded again when the interruption ends", () => {
        load();
        outside(false);
        send("pause");
        fails();
        expect(recordingBack).not.toHaveBeenCalled();
        outside(true);
        loaded();
        expect(el.play).toHaveBeenCalled();
      });

      it("then the learner's own pause: nothing goes on by itself", () => {
        const ctrl = load();
        outside(false);
        send("pause");
        ctrl.pause();
        loaded();
        outside(true);
        expect(el.play).not.toHaveBeenCalled();
      });
    });

    it("a tap on play during the load, then a pause: it stays silent", () => {
      const ctrl = loading();
      ctrl.togglePlay();
      ctrl.togglePlay();
      started();
      expect(ctrl.playing).toBe(true);
      ctrl.togglePlay();
      expect(ctrl.playing).toBe(false);
      expect(el.paused).toBe(true);
    });

    it("a line of another recording tapped while paused, then the car's pause", () => {
      const ctrl = make();
      loaded();
      ctrl.playCue("slow_speed", sections[1].cues[0]);
      expect(ctrl.playing).toBe(false); // nothing has sounded yet
      actions.pause!();
      loaded();
      expect(el.play).not.toHaveBeenCalled();
    });

    it("a line of the first recording tapped before it loads, then the car's pause", () => {
      const ctrl = make();
      ctrl.playCue("natural_speed", sections[0].cues[0]);
      actions.pause!();
      loaded();
      expect(el.play).not.toHaveBeenCalled();
    });
  });
});
