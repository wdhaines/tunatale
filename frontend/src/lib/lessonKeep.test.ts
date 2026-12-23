import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("#lib/api.js", () => ({
  api: {
    getCurriculum: vi.fn(),
    getLesson: vi.fn(),
    getLessonAudio: vi.fn(),
    audioUrl: (id: string) => `/api/audio/${id}`,
  },
}));

import { api } from "#lib/api.js";
import { AUDIO_CACHE, LESSON_CACHE } from "#lib/sw/audio-cache.js";
import { listenedStore } from "#lib/stores/listened.svelte.js";
import { prefetchPrefStore } from "#lib/stores/prefetchPref.svelte.js";
import { takeRoleEnglishPref } from "#lib/stores/takeRoleEnglishPref.svelte.js";
import { takeRoleNamesPref } from "#lib/stores/takeRoleNamesPref.svelte.js";
import { handsFreePassesPref, lessonPasses } from "#lib/stores/handsFreePref.svelte.js";
import {
  downloadAhead,
  networkBack,
  openLesson,
  prepareLesson,
  READY_MS,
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

describe("prepareLesson", () => {
  it("is ready when the server answers, and the page asks for nothing again", async () => {
    answer();
    expect(await prepareLesson("c1", "l1", true)).toBe(true);
    vi.clearAllMocks();
    expect(await openLesson("c1", "l1")).toEqual({ curriculum, lesson, audio });
    expect(api.getLesson).not.toHaveBeenCalled();
    // Once: the next opening asks again.
    await openLesson("c1", "l1");
    expect(api.getLesson).toHaveBeenCalledTimes(1);
  });

  it("another lesson opened instead gets its own answers", async () => {
    answer();
    await prepareLesson("c1", "l1", true);
    vi.clearAllMocks();
    await openLesson("c1", "l2");
    expect(api.getLesson).toHaveBeenCalledWith("l2");
    await openLesson("c1", "l1"); // use up what was prepared
  });

  it("leaves a refusal to the page, which says it", async () => {
    fail(http(404));
    expect(await prepareLesson("c1", "l1", true)).toBe(true);
    expect((await openLesson("c1", "l1")).lesson).toBeNull();
  });

  it("with no network, is ready once the passes the run plays are kept", async () => {
    await openedBefore();
    noNetwork();
    expect(await prepareLesson("c1", "l1", true)).toBe(false);
    keepRecordings("natural_speed-1", "slow_speed-2");
    expect(await prepareLesson("c1", "l1", true)).toBe(false);
    keepRecordings("translated-3");
    expect(await prepareLesson("c1", "l1", true)).toBe(true);
    // The full course plays the key phrases too.
    expect((await openLesson("c1", "l1")).audio).toEqual(audio);
    expect(await prepareLesson("c1", "l1", false)).toBe(false);
    keepRecordings("key_phrases-0");
    expect(await prepareLesson("c1", "l1", false)).toBe(true);
    await openLesson("c1", "l1");
  });

  it("a pass switched off need not be kept", async () => {
    await openedBefore();
    noNetwork();
    keepRecordings("natural_speed-1", "slow_speed-2");
    handsFreePassesPref.forLesson(lessonPasses(false)).setOn("english", false);
    expect(await prepareLesson("c1", "l1", true)).toBe(true);
    await openLesson("c1", "l1");
  });

  it("of Take a Role, needs the one recording this study plays", async () => {
    await openedBefore(roles);
    noNetwork();
    keepRecordings("ana", "ben-names");
    expect(await prepareLesson("c1", "l1", false)).toBe(false);
    keepRecordings("ana-names");
    expect(await prepareLesson("c1", "l1", false)).toBe(true);
    await openLesson("c1", "l1");
  });

  it("a lesson with one recording for everything needs that one", async () => {
    await openedBefore(audioOf([]));
    noNetwork();
    expect(await prepareLesson("c1", "l1", false)).toBe(false);
    keepRecordings("full");
    expect(await prepareLesson("c1", "l1", false)).toBe(true);
    await openLesson("c1", "l1");
  });

  it("a lesson kept without audio is not ready with no network", async () => {
    await openedBefore(null);
    noNetwork();
    expect(await prepareLesson("c1", "l1", true)).toBe(false);
  });

  it("goes by what is kept when the server is too slow to answer", async () => {
    await openedBefore();
    keepRecordings("natural_speed-1", "slow_speed-2", "translated-3");
    for (const m of [api.getCurriculum, api.getLesson, api.getLessonAudio])
      vi.mocked(m).mockReturnValue(new Promise(() => {}) as never);
    vi.useFakeTimers();
    const ready = prepareLesson("c1", "l1", true);
    await vi.advanceTimersByTimeAsync(READY_MS);
    expect(await ready).toBe(true);
    await openLesson("c1", "l1");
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
    await downloadAhead("c1", audio as never, true, "l2");
    expect(fetched).toEqual(["slow_speed-2", "translated-3", "n2"].map(recording));
    noNetwork();
    expect(await prepareLesson("c1", "l2", true)).toBe(true);
    await openLesson("c1", "l2");
  });

  it("works on mobile data", async () => {
    connection({ type: "cellular", saveData: false });
    await downloadAhead("c1", audio as never, true, null);
    expect(fetched.length).toBe(3);
    expect(api.getLesson).not.toHaveBeenCalled();
  });

  it("asks for the next lesson once, however many passes play", async () => {
    await downloadAhead("c1", audio as never, true, "l3");
    await downloadAhead("c1", audio as never, true, "l3");
    expect(api.getLesson).toHaveBeenCalledTimes(1);
    expect(fetched.length).toBe(4);
  });

  it("tries again after the network failed, and says nothing", async () => {
    noNetwork();
    await downloadAhead("c1", audio as never, true, "l4");
    vi.stubGlobal("fetch", () => Promise.reject(new TypeError("Failed to fetch")));
    await downloadAhead("c1", audioOf(["slow_speed", "translated"]) as never, true, "l4");
    vi.stubGlobal("fetch", async (url: string) => {
      fetched.push(url);
      return new Response("sound");
    });
    answer(next);
    await downloadAhead("c1", audio as never, true, "l4");
    expect(fetched).toContain(recording("n2"));
  });

  it("a next lesson with no audio has nothing to fetch", async () => {
    answer(null);
    await downloadAhead("c1", audio as never, true, "l5");
    expect(fetched.length).toBe(3);
  });

  it("takes the one Take a Role recording this study plays", async () => {
    await downloadAhead("c1", roles as never, false, null);
    expect(fetched).toEqual([recording("ana-names")]);
    vi.spyOn(listenedStore, "count").mockReturnValue(1);
    takeRoleNamesPref.set("off");
    await downloadAhead("c1", roles as never, false, null);
    expect(fetched.at(-1)).toBe(recording("ben"));
    vi.restoreAllMocks();
  });

  it("takes the first Take a Role recording when the lesson lacks the form asked for", async () => {
    takeRoleEnglishPref.set("before"); // these have no English cues; the player falls back the same way
    await downloadAhead("c1", roles as never, false, null);
    expect(fetched).toEqual([recording("ana")]);
    takeRoleEnglishPref.set("off");
  });

  it.each([
    ["the phone saves data", () => connection({ saveData: true })],
    ["downloads are switched off", () => prefetchPrefStore.set(false)],
    ["the browser keeps nothing", () => vi.stubGlobal("caches", undefined)],
  ])("fetches nothing when %s", async (_name, set) => {
    set();
    await downloadAhead("c1", audio as never, true, "l6");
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
