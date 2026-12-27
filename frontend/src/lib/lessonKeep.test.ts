import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("#lib/api.js", () => ({
  api: {
    getCurriculum: vi.fn(),
    getLesson: vi.fn(),
    getLessonAudio: vi.fn(),
    getCurriculumProgress: vi.fn(),
    audioUrl: (id: string) => `/api/audio/${id}`,
  },
}));

import { api } from "#lib/api.js";
import { readMediaTrace, setMediaTraceEnabled } from "#lib/mediaTrace.js";
import { AUDIO_CACHE, LESSON_CACHE } from "#lib/sw/audio-cache.js";
import { listenedStore } from "#lib/stores/listened.svelte.js";
import { prefetchPrefStore } from "#lib/stores/prefetchPref.svelte.js";
import { takeRoleEnglishPref } from "#lib/stores/takeRoleEnglishPref.svelte.js";
import { takeRoleNamesPref } from "#lib/stores/takeRoleNamesPref.svelte.js";
import { handsFreePassesPref, lessonPasses } from "#lib/stores/handsFreePref.svelte.js";
import {
  courseDays,
  downloadAhead,
  lessonWhenReady,
  networkBack,
  openLesson,
  openWith,
  READY_MS,
  recordingBack,
  RETRY_MS,
} from "./lessonKeep";

const curriculum = { id: "c1", days: [] };
const lesson = { id: "l1", day: 1 };
const DIALOGUE = ["key_phrases", "natural_speed", "slow_speed", "translated"];
const audioOf = (types: string[]) => ({
  audio_id: "full",
  lesson_id: "l1",
  sections: types.map((t, i) => ({ audio_id: `${t}-${i}`, section_type: t })),
});
const audio = audioOf(DIALOGUE);
const role = (audio_id: string, who: string, names: boolean, section_index: number) => ({
  audio_id,
  section_type: "take_role",
  section_index,
  role: who,
  names,
});
const roles = {
  audio_id: "full",
  lesson_id: "l1",
  sections: [
    role("ana", "Ana", false, 0),
    role("ana-names", "Ana", true, 1),
    role("ben", "Ben", false, 2),
    role("ben-names", "Ben", true, 3),
  ],
};

const buckets = new Map<string, Map<string, string>>();
const bucket = (name: string) => {
  if (!buckets.has(name)) buckets.set(name, new Map());
  return buckets.get(name)!;
};
const fakeCaches = {
  open: async (name: string) => ({
    match: async (url: string) => {
      const body = bucket(name).get(url);
      return body === undefined ? undefined : new Response(body);
    },
    put: async (url: string, response: Response) => {
      bucket(name).set(url, await response.text());
    },
  }),
};

const answer = (a: object | null = audio) => {
  vi.mocked(api.getCurriculum).mockResolvedValue(curriculum as never);
  vi.mocked(api.getLesson).mockResolvedValue(lesson as never);
  vi.mocked(api.getLessonAudio).mockResolvedValue(a as never);
};
const fail = (err: Error) => {
  for (const m of [api.getCurriculum, api.getLesson, api.getLessonAudio])
    vi.mocked(m).mockRejectedValue(err);
};
const http = (status: number) => Object.assign(new Error(`HTTP ${status}`), { status });
const noNetwork = () => fail(new TypeError("Failed to fetch"));
const keepRecordings = (...ids: string[]) =>
  ids.forEach((id) => bucket(AUDIO_CACHE).set(`/api/audio/${id}`, "sound"));
/** Open the lesson once with the network on, which keeps its answers. */
async function openedBefore(a: object | null = audio) {
  answer(a);
  await openLesson("c1", "l1");
  await vi.waitFor(() => expect(bucket(LESSON_CACHE).size).toBe(1));
}

const online = () => window.dispatchEvent(new Event("online"));
/** Whether the lesson opens at once, or has to wait for the network. */
async function opens(inDialogueRun: boolean, lessonId = "l1"): Promise<boolean> {
  let waits = false;
  const answers = await lessonWhenReady(
    "c1",
    lessonId,
    inDialogueRun,
    () => !waits,
    () => {
      waits = true;
      queueMicrotask(online); // do not sit out the wait
    },
  );
  expect(answers === null).toBe(waits);
  return !waits;
}
/** Each of the three answers comes after *ms*. */
const answerAfter = (ms: number) => {
  const late = (value: object) => () =>
    new Promise((resolve) => setTimeout(() => resolve(value), ms)) as never;
  vi.mocked(api.getCurriculum).mockImplementation(late(curriculum));
  vi.mocked(api.getLesson).mockImplementation(late(lesson));
  vi.mocked(api.getLessonAudio).mockImplementation(late(audio));
};

beforeEach(() => {
  buckets.clear();
  localStorage.clear();
  handsFreePassesPref.init();
  vi.stubGlobal("caches", fakeCaches);
});
afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

describe("openLesson", () => {
  it("gives the server's answers", async () => {
    answer();
    expect(await openLesson("c1", "l1")).toEqual({ curriculum, lesson, audio });
  });

  it.each([
    ["no network", new TypeError("Failed to fetch")],
    ["a gateway with no server behind it", http(502)],
  ])("with %s, a lesson opened before opens again", async (_name, err) => {
    await openedBefore();
    fail(err);
    expect(await openLesson("c1", "l1")).toEqual({ curriculum, lesson, audio });
  });

  it("a kept lesson stands in when only the audio list went missing", async () => {
    await openedBefore();
    vi.mocked(api.getLessonAudio).mockRejectedValue(new TypeError("Failed to fetch"));
    expect((await openLesson("c1", "l1")).audio).toEqual(audio);
  });

  it("a lesson the server says is gone is gone, kept or not", async () => {
    await openedBefore();
    fail(http(404));
    expect(await openLesson("c1", "l1")).toEqual({ curriculum: null, lesson: null, audio: null });
  });

  it("with no network, a lesson never opened gives nothing", async () => {
    noNetwork();
    expect(await openLesson("c1", "l1")).toEqual({ curriculum: null, lesson: null, audio: null });
  });

  it("a kept lesson answers only for its own course", async () => {
    await openedBefore();
    noNetwork();
    expect((await openLesson("other", "l1")).lesson).toBeNull();
  });

  it("works where the browser keeps nothing", async () => {
    vi.stubGlobal("caches", undefined);
    answer();
    expect((await openLesson("c1", "l1")).lesson).toEqual(lesson);
    noNetwork();
    expect((await openLesson("c1", "l1")).lesson).toBeNull();
  });

  it("storage that refuses costs only the copy", async () => {
    vi.stubGlobal("caches", { open: () => Promise.reject(new Error("quota")) });
    answer();
    expect((await openLesson("c1", "l1")).lesson).toEqual(lesson);
    noNetwork();
    expect((await openLesson("c1", "l1")).lesson).toBeNull();
  });
});

// One lost answer held the tap on Home for ever (tunatale-xnv9.16).
describe("openLesson, when an answer never comes", () => {
  const never = () => new Promise<never>(() => {});
  const ASKS = {
    audio: api.getLessonAudio,
    curriculum: api.getCurriculum,
    lesson: api.getLesson,
  } as const;
  type Asked = keyof typeof ASKS;
  const hang = (which: Asked) => vi.mocked(ASKS[which]).mockReturnValue(never());
  /** What the tap has opened with so far; undefined while it waits. */
  function tap() {
    const out: { answers?: Awaited<ReturnType<typeof openLesson>> } = {};
    void openLesson("c1", "l1").then((a) => (out.answers = a));
    return out;
  }

  it("no audio answer and nothing kept: opens after the wait, the audio still to come", async () => {
    vi.useFakeTimers();
    answer();
    hang("audio");
    const out = tap();
    await vi.advanceTimersByTimeAsync(READY_MS - 1);
    expect(out.answers).toBeUndefined();
    await vi.advanceTimersByTimeAsync(1);
    expect(out.answers).toMatchObject({ curriculum, lesson, audio: null });
    expect(out.answers!.audioLate).toBeInstanceOf(Promise);
  });

  it("an audio answer that comes later is handed on, and the whole is kept then", async () => {
    vi.useFakeTimers();
    answer();
    vi.mocked(api.getLessonAudio).mockReturnValue(
      new Promise((r) => setTimeout(() => r(audio as never), READY_MS + 2000)),
    );
    const out = tap();
    await vi.advanceTimersByTimeAsync(READY_MS);
    expect(bucket(LESSON_CACHE).size).toBe(0);
    await vi.advanceTimersByTimeAsync(2000);
    expect(await out.answers!.audioLate).toEqual(audio);
    expect(bucket(LESSON_CACHE).size).toBe(1);
  });

  it.each(["audio", "curriculum", "lesson"] as const)(
    "no %s answer and a kept copy: the copy opens after the wait",
    async (which) => {
      await openedBefore();
      vi.useFakeTimers();
      hang(which);
      const out = tap();
      await vi.advanceTimersByTimeAsync(READY_MS - 1);
      expect(out.answers).toBeUndefined();
      await vi.advanceTimersByTimeAsync(1);
      expect(out.answers).toEqual({ curriculum, lesson, audio });
    },
  );

  it("answers that all come just in time are the server's, kept copy or not", async () => {
    await openedBefore(null);
    vi.useFakeTimers();
    answerAfter(READY_MS - 1);
    const out = tap();
    await vi.advanceTimersByTimeAsync(READY_MS - 1);
    expect(out.answers).toEqual({ curriculum, lesson, audio });
  });

  it.each(["curriculum", "lesson"] as const)(
    "no %s answer and nothing kept: keeps waiting, and opens when it comes",
    async (which) => {
      vi.useFakeTimers();
      answer();
      let land!: (value: never) => void;
      vi.mocked(ASKS[which]).mockReturnValue(new Promise<never>((r) => (land = r)));
      const out = tap();
      await vi.advanceTimersByTimeAsync(20 * READY_MS);
      expect(out.answers).toBeUndefined();
      land((which === "lesson" ? lesson : curriculum) as never);
      await vi.advanceTimersByTimeAsync(0);
      expect(out.answers).toMatchObject({ curriculum, lesson });
    },
  );

  it.each(["audio", "curriculum", "lesson"] as const)(
    "a partial answer is never kept (%s missing)",
    async (which) => {
      vi.useFakeTimers();
      answer();
      hang(which);
      tap();
      await vi.advanceTimersByTimeAsync(20 * READY_MS);
      expect(bucket(LESSON_CACHE).size).toBe(0);
    },
  );

  it("a lesson the server says is gone is gone, though its audio never answers", async () => {
    await openedBefore();
    vi.useFakeTimers();
    vi.mocked(api.getLesson).mockRejectedValue(http(404));
    hang("audio");
    const out = tap();
    await vi.advanceTimersByTimeAsync(READY_MS);
    expect(out.answers).toMatchObject({ curriculum, lesson: null, audio: null });
  });

  it("a copy kept without audio opens with the audio still to come", async () => {
    await openedBefore(null);
    vi.useFakeTimers();
    hang("audio");
    const out = tap();
    await vi.advanceTimersByTimeAsync(READY_MS);
    expect(out.answers).toMatchObject({ curriculum, lesson, audio: null });
    expect(out.answers!.audioLate).toBeInstanceOf(Promise);
  });
});

describe("lessonWhenReady", () => {
  const here = () => true;

  it("gives the server's answers, and the page it opens asks for nothing again", async () => {
    answer();
    const answers = await lessonWhenReady("c1", "l1", true, here, vi.fn());
    expect(answers).toEqual({ curriculum, lesson, audio });
    openWith("l1", answers!);
    vi.clearAllMocks();
    expect(await openLesson("c1", "l1")).toEqual({ curriculum, lesson, audio });
    expect(api.getLesson).not.toHaveBeenCalled();
    // Once: the next opening asks again.
    await openLesson("c1", "l1");
    expect(api.getLesson).toHaveBeenCalledTimes(1);
  });

  it("a hand-off called off leaves nothing behind for the lesson opened by hand later", async () => {
    answer();
    await lessonWhenReady("c1", "l1", true, here, vi.fn());
    vi.clearAllMocks();
    await openLesson("c1", "l1");
    expect(api.getLesson).toHaveBeenCalledTimes(1);
  });

  it("another lesson opened instead gets its own answers", async () => {
    openWith("l1", { curriculum, lesson, audio } as never);
    answer();
    vi.clearAllMocks();
    await openLesson("c1", "l2");
    expect(api.getLesson).toHaveBeenCalledWith("l2");
    await openLesson("c1", "l1"); // use up what was handed over
  });

  it("leaves a refusal to the page, which says it", async () => {
    fail(http(404));
    const answers = await lessonWhenReady("c1", "l1", true, here, vi.fn());
    expect(answers).toEqual({ curriculum: null, lesson: null, audio: null });
  });

  it("with no network, is ready once the passes the run plays are kept", async () => {
    await openedBefore();
    noNetwork();
    expect(await opens(true)).toBe(false);
    keepRecordings("natural_speed-1", "slow_speed-2");
    expect(await opens(true)).toBe(false);
    keepRecordings("translated-3");
    expect(await opens(true)).toBe(true);
    // The full course plays the key phrases too.
    expect(await opens(false)).toBe(false);
    keepRecordings("key_phrases-0");
    expect(await opens(false)).toBe(true);
  });

  it("a pass switched off need not be kept", async () => {
    await openedBefore();
    noNetwork();
    keepRecordings("natural_speed-1", "slow_speed-2");
    handsFreePassesPref.forLesson(lessonPasses(false)).setOn("english", false);
    expect(await opens(true)).toBe(true);
  });

  it("of Take a Role, needs the one recording this study plays", async () => {
    await openedBefore(roles);
    noNetwork();
    keepRecordings("ana", "ben-names");
    expect(await opens(false)).toBe(false);
    keepRecordings("ana-names");
    expect(await opens(false)).toBe(true);
  });

  it("a lesson with one recording for everything needs that one", async () => {
    await openedBefore(audioOf([]));
    noNetwork();
    expect(await opens(false)).toBe(false);
    keepRecordings("full");
    expect(await opens(false)).toBe(true);
  });

  it("a lesson kept without audio is not ready with no network", async () => {
    await openedBefore(null);
    noNetwork();
    expect(await opens(true)).toBe(false);
  });

  it("goes by what is kept when the server is too slow to answer", async () => {
    await openedBefore();
    keepRecordings("natural_speed-1", "slow_speed-2", "translated-3");
    vi.useFakeTimers();
    answerAfter(60_000);
    const onWait = vi.fn();
    const ready = lessonWhenReady("c1", "l1", true, here, onWait);
    await vi.advanceTimersByTimeAsync(READY_MS);
    expect((await ready)?.audio).toEqual(audio);
    expect(onWait).not.toHaveBeenCalled();
  });

  // The answers of a slow network were thrown away at 5 s and asked for again, for ever.
  it("takes an answer that comes after it has begun to wait", async () => {
    vi.useFakeTimers();
    answerAfter(READY_MS + 1000);
    const onWait = vi.fn();
    let answers: unknown;
    void lessonWhenReady("c1", "l1", true, here, onWait).then((a) => (answers = a));
    await vi.advanceTimersByTimeAsync(READY_MS);
    expect(onWait).toHaveBeenCalledTimes(1);
    expect(answers).toBeUndefined();
    await vi.advanceTimersByTimeAsync(1000);
    expect(answers).toEqual({ curriculum, lesson, audio });
  });

  it("asks again while it waits, and still takes whichever answer lands first", async () => {
    vi.useFakeTimers();
    vi.mocked(api.getLesson).mockClear();
    answerAfter(RETRY_MS + READY_MS + 2000); // the first lands 2 s into the second wait for one
    let answers: unknown;
    void lessonWhenReady("c1", "l1", true, here, vi.fn()).then((a) => (answers = a));
    await vi.advanceTimersByTimeAsync(READY_MS + RETRY_MS);
    expect(api.getLesson).toHaveBeenCalledTimes(2);
    await vi.advanceTimersByTimeAsync(2000);
    expect(answers).toEqual({ curriculum, lesson, audio });
  });

  it("opens from the server as soon as the network is back", async () => {
    noNetwork();
    const onWait = vi.fn(() => {
      answer();
      queueMicrotask(online);
    });
    const answers = await lessonWhenReady("c1", "l1", true, here, onWait);
    expect(answers).toEqual({ curriculum, lesson, audio });
  });

  it.each([
    ["while the server is asked", 0],
    ["while the device is searched", 1],
    ["once the device has been searched", 2],
  ])("gives nothing when called off %s", async (_name, after) => {
    await openedBefore();
    keepRecordings("natural_speed-1", "slow_speed-2", "translated-3");
    if (after < 2) buckets.get(AUDIO_CACHE)!.clear();
    noNetwork();
    let asked = 0;
    const onWait = vi.fn();
    const stay = () => asked++ < (after === 2 ? 1 : after);
    expect(await lessonWhenReady("c1", "l1", true, stay, onWait)).toBeNull();
    expect(onWait).not.toHaveBeenCalled();
  });

  it("gives nothing when called off as the late answer lands", async () => {
    vi.useFakeTimers();
    answerAfter(READY_MS + 1000);
    let on = true;
    const ready = lessonWhenReady(
      "c1",
      "l1",
      true,
      () => on,
      () => (on = false),
    );
    await vi.advanceTimersByTimeAsync(READY_MS + 1000);
    expect(await ready).toBeNull();
  });
});

describe("courseDays", () => {
  const days = [{ day: 1, position: 1, lesson_id: "l1" }];
  const list = vi.mocked(api.getCurriculumProgress);
  const listed = async () => {
    list.mockResolvedValue(days);
    await courseDays("c1");
    await vi.waitFor(() => expect(bucket(LESSON_CACHE).size).toBe(1));
  };

  it("gives the server's list", async () => {
    list.mockResolvedValue(days);
    expect(await courseDays("c1")).toEqual(days);
  });

  it("gives the kept list when there is no network, for its own course only", async () => {
    await listed();
    list.mockRejectedValue(new TypeError("Failed to fetch"));
    expect(await courseDays("c1")).toEqual(days);
    expect(await courseDays("c2")).toBeNull();
  });

  it("goes by the kept list when the server does not answer in time", async () => {
    await listed();
    vi.useFakeTimers();
    list.mockReturnValue(new Promise(() => {}));
    let got: unknown;
    void courseDays("c1").then((d) => (got = d));
    await vi.advanceTimersByTimeAsync(READY_MS - 1);
    expect(got).toBeUndefined();
    await vi.advanceTimersByTimeAsync(1);
    expect(got).toEqual(days);
  });

  it("an answer that comes too late is there for the next time", async () => {
    vi.useFakeTimers();
    list.mockReturnValue(new Promise((r) => setTimeout(() => r(days), READY_MS + 1000)));
    const first = courseDays("c1");
    await vi.advanceTimersByTimeAsync(READY_MS);
    expect(await first).toBeNull();
    await vi.advanceTimersByTimeAsync(1000);
    list.mockRejectedValue(new TypeError("Failed to fetch"));
    expect(await courseDays("c1")).toEqual(days);
  });

  it("tells who asked of an answer that comes too late, and only of that one", async () => {
    vi.useFakeTimers();
    const late = vi.fn();
    list.mockResolvedValueOnce(days);
    await courseDays("c1", late);
    expect(late).not.toHaveBeenCalled();
    list.mockReturnValue(new Promise((r) => setTimeout(() => r(days), READY_MS + 1000)));
    void courseDays("c1", late);
    await vi.advanceTimersByTimeAsync(READY_MS);
    expect(late).not.toHaveBeenCalled();
    await vi.advanceTimersByTimeAsync(1000);
    expect(late).toHaveBeenCalledExactlyOnceWith(days);
  });

  it("a refusal is the truth, kept list or not", async () => {
    await listed();
    list.mockRejectedValue(http(404));
    await expect(courseDays("c1")).rejects.toThrow("HTTP 404");
  });

  it("works where the browser keeps nothing", async () => {
    vi.stubGlobal("caches", undefined);
    list.mockResolvedValue(days);
    expect(await courseDays("c1")).toEqual(days);
    list.mockRejectedValue(new TypeError("Failed to fetch"));
    expect(await courseDays("c1")).toBeNull();
  });
});

describe("recordingBack", () => {
  const url = "/api/audio/x";
  const status = (n: number) => () => Promise.resolve(new Response(null, { status: n }));
  /** What the server does each time it is asked. */
  function server(...does: (() => Promise<Response>)[]) {
    const fetch = vi.fn((_url: string) =>
      does[Math.min(fetch.mock.calls.length, does.length) - 1](),
    );
    vi.stubGlobal("fetch", fetch);
    return fetch;
  }
  function wait(here = () => true) {
    const got: { there?: boolean | null } = {};
    void recordingBack(url, here).then((there) => (got.there = there));
    return got;
  }
  beforeEach(() => {
    vi.useFakeTimers();
  });
  const back = async () => {
    online();
    await vi.advanceTimersByTimeAsync(0);
  };

  it("asks when the browser says it is online, and says the recording is there", async () => {
    const fetch = server(status(200));
    const got = wait();
    await vi.advanceTimersByTimeAsync(1000);
    expect(fetch).not.toHaveBeenCalled();
    await back();
    expect(fetch).toHaveBeenCalledWith(url);
    expect(got.there).toBe(true);
  });

  it("no answer, or a gateway's, is asked again every while", async () => {
    const fetch = server(
      () => Promise.reject(new TypeError("Failed to fetch")),
      status(502),
      status(200),
    );
    const got = wait();
    await vi.advanceTimersByTimeAsync(RETRY_MS * 2);
    expect(fetch).toHaveBeenCalledTimes(2);
    expect(got.there).toBeUndefined();
    await vi.advanceTimersByTimeAsync(RETRY_MS);
    expect(got.there).toBe(true);
  });

  it("a refused recording is not asked for again", async () => {
    const fetch = server(status(404));
    const got = wait();
    await back();
    expect(got.there).toBe(false);
    await vi.advanceTimersByTimeAsync(RETRY_MS * 3);
    expect(fetch).toHaveBeenCalledTimes(1);
  });

  it("a request that hangs does not hold it up, and may still be the one that answers", async () => {
    let land!: (r: Response) => void;
    const fetch = server(
      () => new Promise((r) => (land = r)),
      () => new Promise(() => {}),
    );
    const got = wait();
    await back();
    await vi.advanceTimersByTimeAsync(RETRY_MS);
    expect(fetch).toHaveBeenCalledTimes(2);
    land(new Response("sound"));
    await vi.advanceTimersByTimeAsync(0);
    expect(got.there).toBe(true);
  });

  it("called off, it asks no more", async () => {
    const fetch = server(status(200));
    let on = true;
    const got = wait(() => on);
    on = false;
    await back();
    expect(got.there).toBeNull();
    expect(fetch).not.toHaveBeenCalled();
  });
});

describe("downloadAhead", () => {
  const fetched: string[] = [];
  const recording = (id: string) => `/api/audio/${id}`;
  const next = {
    ...audioOf(["natural_speed"]),
    sections: [{ audio_id: "n2", section_type: "natural_speed" }],
  };
  const connection = (c: object | undefined) =>
    Object.defineProperty(navigator, "connection", { value: c, configurable: true });
  beforeEach(() => {
    vi.clearAllMocks();
    fetched.length = 0;
    prefetchPrefStore.init();
    takeRoleNamesPref.init();
    connection(undefined);
    vi.stubGlobal("fetch", async (url: string) => {
      fetched.push(url);
      return new Response("sound");
    });
    answer(next);
  });

  it("fetches this lesson's passes, then the next lesson with its own", async () => {
    keepRecordings("natural_speed-1");
    await downloadAhead("c1", audio as never, true, "l2", null);
    expect(fetched).toEqual(["slow_speed-2", "translated-3", "n2"].map(recording));
    noNetwork();
    expect(await opens(true, "l2")).toBe(true);
  });

  // On a slow link the passes behind the learner held up the one they had skipped to (tunatale-h0q3.127).
  it("starts with the pass being played, and fetches what is behind it after the next lesson", async () => {
    await downloadAhead("c1", audio as never, false, "l8", "slow_speed");
    const order = ["slow_speed-2", "translated-3", "n2", "key_phrases-0", "natural_speed-1"];
    expect(fetched).toEqual(order.map(recording));
  });

  it.each([
    ["is already on the device", async () => downloadAhead("c1", next as never, false, "l9", null)],
    ["gives no answer", async () => noNetwork()],
  ])("fetches what is behind also when the next lesson %s", async (_name, set) => {
    await set();
    fetched.length = 0;
    buckets.clear();
    await downloadAhead("c1", audio as never, false, "l9", "translated");
    const order = ["translated-3", "key_phrases-0", "natural_speed-1", "slow_speed-2"];
    expect(fetched).toEqual(order.map(recording));
  });

  it("counts passes: Take a Role has several recordings, and one of them is the pass", async () => {
    const lessonWithRole = {
      ...roles,
      sections: [
        { audio_id: "keys", section_type: "key_phrases" },
        ...roles.sections,
        { audio_id: "drill", section_type: "affix_drill" },
      ],
    };
    await downloadAhead("c1", lessonWithRole as never, false, null, "take_role");
    expect(fetched).toEqual(["ana-names", "drill", "keys"].map(recording));
    fetched.length = 0;
    buckets.clear();
    await downloadAhead("c1", lessonWithRole as never, false, null, "affix_drill");
    expect(fetched).toEqual(["drill", "keys", "ana-names"].map(recording));
  });

  it("keeps the old order for a pass hands-free does not play", async () => {
    await downloadAhead("c1", audio as never, false, null, "en_translated");
    expect(fetched).toEqual(audio.sections.map((s) => recording(s.audio_id)));
  });

  it("a lesson from before passes had recordings has one for everything", async () => {
    await downloadAhead("c1", audioOf([]) as never, false, null, "natural_speed");
    expect(fetched).toEqual([recording("full")]);
  });

  it("the trace says how fast the link was, a line a recording", async () => {
    setMediaTraceEnabled(true);
    vi.stubGlobal("fetch", async () => {
      vi.setSystemTime(Date.now() + 1500);
      return new Response("sound", { headers: { "content-length": "646200" } });
    });
    vi.useFakeTimers({ toFake: ["Date"] });
    await downloadAhead("c1", audioOf(["natural_speed"]) as never, true, null, null);
    const lines = readMediaTrace().filter((line) => line.includes("ahead:"));
    expect(lines).toHaveLength(1);
    expect(lines[0]).toContain("ahead:got kb=646 ms=1500 status=200");
  });

  it("works on mobile data", async () => {
    connection({ type: "cellular", saveData: false });
    await downloadAhead("c1", audio as never, true, null, null);
    expect(fetched.length).toBe(3);
    expect(api.getLesson).not.toHaveBeenCalled();
  });

  it("asks for the next lesson once, however many passes play", async () => {
    await downloadAhead("c1", audio as never, true, "l3", null);
    await downloadAhead("c1", audio as never, true, "l3", null);
    expect(api.getLesson).toHaveBeenCalledTimes(1);
    expect(fetched.length).toBe(4);
  });

  it("tries again after the network failed, and says nothing", async () => {
    noNetwork();
    await downloadAhead("c1", audio as never, true, "l4", null);
    vi.stubGlobal("fetch", () => Promise.reject(new TypeError("Failed to fetch")));
    await downloadAhead("c1", audioOf(["slow_speed", "translated"]) as never, true, "l4", null);
    vi.stubGlobal("fetch", async (url: string) => {
      fetched.push(url);
      return new Response("sound");
    });
    answer(next);
    await downloadAhead("c1", audio as never, true, "l4", null);
    expect(fetched).toContain(recording("n2"));
  });

  it("tries again when a recording did not arrive: a gateway's 502 is not a recording", async () => {
    vi.stubGlobal("fetch", async (url: string) => {
      fetched.push(url);
      return new Response(null, { status: url.endsWith("n2") ? 502 : 200 });
    });
    await downloadAhead("c1", audio as never, true, "l7", null);
    fetched.length = 0;
    vi.stubGlobal("fetch", async (url: string) => {
      fetched.push(url);
      return new Response("sound");
    });
    await downloadAhead("c1", audio as never, true, "l7", null);
    expect(fetched).toEqual([recording("n2")]);
  });

  it("a next lesson with no audio has nothing to fetch", async () => {
    answer(null);
    await downloadAhead("c1", audio as never, true, "l5", null);
    expect(fetched.length).toBe(3);
  });

  it("takes the one Take a Role recording this study plays", async () => {
    await downloadAhead("c1", roles as never, false, null, null);
    expect(fetched).toEqual([recording("ana-names")]);
    vi.spyOn(listenedStore, "count").mockReturnValue(1);
    takeRoleNamesPref.set("off");
    await downloadAhead("c1", roles as never, false, null, null);
    expect(fetched.at(-1)).toBe(recording("ben"));
    vi.restoreAllMocks();
  });

  it("takes the first Take a Role recording when the lesson lacks the form asked for", async () => {
    takeRoleEnglishPref.set("before"); // these have no English cues; the player falls back the same way
    await downloadAhead("c1", roles as never, false, null, null);
    expect(fetched).toEqual([recording("ana")]);
    takeRoleEnglishPref.set("off");
  });

  it.each([
    ["the phone saves data", () => connection({ saveData: true })],
    ["downloads are switched off", () => prefetchPrefStore.set(false)],
    ["the browser keeps nothing", () => vi.stubGlobal("caches", undefined)],
  ])("fetches nothing when %s", async (_name, set) => {
    set();
    await downloadAhead("c1", audio as never, true, "l6", null);
    expect(fetched).toEqual([]);
    expect(api.getLesson).not.toHaveBeenCalled();
    prefetchPrefStore.set(true);
  });
});

describe("networkBack", () => {
  it("settles when the browser is online again, or after a while", async () => {
    vi.useFakeTimers();
    let n = 0;
    void networkBack().then(() => n++);
    await vi.advanceTimersByTimeAsync(RETRY_MS - 1);
    expect(n).toBe(0);
    window.dispatchEvent(new Event("online"));
    await vi.advanceTimersByTimeAsync(0);
    expect(n).toBe(1);
    void networkBack().then(() => n++);
    await vi.advanceTimersByTimeAsync(RETRY_MS);
    expect(n).toBe(2);
  });
});
