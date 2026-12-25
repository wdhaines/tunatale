import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  AUDIO_CACHE,
  buildPartialResponse,
  computeByteRange,
  handleAudioFetch,
  isCacheableAudioRequest,
  type CacheLike,
  type CacheStorageLike,
  type RequestLike,
} from "./audio-cache";

function req(url: string, method = "GET"): RequestLike {
  return { method, url };
}

/** A minimal stand-in for the SW's request: just a URL and a Range header. */
function audioRequest(url: string, range: string | null = null) {
  return {
    url,
    headers: { get: (name: string) => (name.toLowerCase() === "range" ? range : null) },
  };
}

function full200(body: string, contentType: string | null = "audio/ogg"): Response {
  const headers: Record<string, string> = {};
  if (contentType !== null) headers["Content-Type"] = contentType;
  return new Response(body, { status: 200, headers });
}

class FakeCache implements CacheLike {
  store = new Map<string, Response>();
  puts: string[] = [];
  // Real Cache.match returns a fresh (re-readable) Response each call.
  match(url: string): Promise<Response | undefined> {
    const r = this.store.get(url);
    return Promise.resolve(r ? r.clone() : undefined);
  }
  put(url: string, response: Response): Promise<void> {
    this.puts.push(url);
    this.store.set(url, response);
    return Promise.resolve();
  }
}

class FakeCaches implements CacheStorageLike {
  cache = new FakeCache();
  opened: string[] = [];
  open(name: string): Promise<CacheLike> {
    this.opened.push(name);
    return Promise.resolve(this.cache);
  }
}

describe("isCacheableAudioRequest", () => {
  it("caches GET /api/audio/{id}", () => {
    expect(isCacheableAudioRequest(req("https://host:5173/api/audio/abc-123"))).toBe(true);
  });
  it("does not cache non-GET methods", () => {
    expect(isCacheableAudioRequest(req("https://host/api/audio/abc-123", "POST"))).toBe(false);
  });
  it("does not cache the JSON lesson list (two path segments)", () => {
    expect(isCacheableAudioRequest(req("https://host/api/audio/lesson/abc"))).toBe(false);
  });
  it("does not cache unrelated paths", () => {
    expect(isCacheableAudioRequest(req("https://host/api/srs/review-queue"))).toBe(false);
  });
});

describe("computeByteRange", () => {
  it("parses a closed range", () => {
    expect(computeByteRange("bytes=2-5", 10)).toEqual({ start: 2, end: 5 });
  });
  it("parses an open range (start-)", () => {
    expect(computeByteRange("bytes=3-", 10)).toEqual({ start: 3, end: 9 });
  });
  it("parses a suffix range (-N = last N bytes)", () => {
    expect(computeByteRange("bytes=-4", 10)).toEqual({ start: 6, end: 9 });
  });
  it("clamps end to the last byte", () => {
    expect(computeByteRange("bytes=0-9999", 10)).toEqual({ start: 0, end: 9 });
  });
  it("clamps a suffix larger than the file to the whole file", () => {
    expect(computeByteRange("bytes=-9999", 10)).toEqual({ start: 0, end: 9 });
  });
  it("returns null for a malformed header", () => {
    expect(computeByteRange("items=0-1", 10)).toBeNull();
  });
  it("returns null when both ends are empty", () => {
    expect(computeByteRange("bytes=-", 10)).toBeNull();
  });
  it("returns null for a zero-length suffix", () => {
    expect(computeByteRange("bytes=-0", 10)).toBeNull();
  });
  it("returns null when start is past the end", () => {
    expect(computeByteRange("bytes=8-3", 10)).toBeNull();
  });
  it("returns null when start is at/after the total", () => {
    expect(computeByteRange("bytes=10-", 10)).toBeNull();
  });
});

describe("buildPartialResponse", () => {
  it("returns a 206 slice with Content-Range for a valid range", async () => {
    const res = await buildPartialResponse(full200("0123456789"), "bytes=2-5");
    expect(res.status).toBe(206);
    expect(res.headers.get("Content-Range")).toBe("bytes 2-5/10");
    expect(res.headers.get("Content-Length")).toBe("4");
    expect(res.headers.get("Content-Type")).toBe("audio/ogg");
    expect(await res.text()).toBe("2345");
  });
  it("returns the full 200 when the range is unsatisfiable", async () => {
    const res = await buildPartialResponse(full200("0123456789"), "bytes=50-60");
    expect(res.status).toBe(200);
    expect(await res.text()).toBe("0123456789");
  });
  it("falls back to octet-stream when the source has no content-type", async () => {
    // A binary (BufferSource) body sets no Content-Type, unlike a string body.
    const noType = new Response(new Uint8Array([48, 49, 50, 51]), { status: 200 });
    const res = await buildPartialResponse(noType, "bytes=0-1");
    expect(res.headers.get("Content-Type")).toBe("application/octet-stream");
  });
});

describe("handleAudioFetch", () => {
  it("on a cache miss, fetches the full file, caches it, and returns it (no range)", async () => {
    const caches = new FakeCaches();
    const result = await handleAudioFetch(audioRequest("https://h/api/audio/x"), {
      caches,
      fetch: () => Promise.resolve(full200("0123456789")),
    });
    expect(result.status).toBe(200);
    expect(await result.text()).toBe("0123456789");
    expect(caches.opened).toEqual([AUDIO_CACHE]);
    expect(caches.cache.puts).toEqual(["https://h/api/audio/x"]);
  });

  it("on a cache miss with a Range header, returns a 206 slice", async () => {
    const caches = new FakeCaches();
    const result = await handleAudioFetch(audioRequest("https://h/api/audio/y", "bytes=0-3"), {
      caches,
      fetch: () => Promise.resolve(full200("0123456789")),
    });
    expect(result.status).toBe(206);
    expect(await result.text()).toBe("0123");
  });

  it("serves a cache hit without fetching (range sliced from cache)", async () => {
    const caches = new FakeCaches();
    caches.cache.store.set("https://h/api/audio/z", full200("0123456789"));
    let fetched = false;
    const result = await handleAudioFetch(audioRequest("https://h/api/audio/z", "bytes=4-6"), {
      caches,
      fetch: () => {
        fetched = true;
        return Promise.resolve(full200("xxxxxxxxxx"));
      },
    });
    expect(fetched).toBe(false);
    expect(result.status).toBe(206);
    expect(await result.text()).toBe("456");
  });

  // The player and the download-ahead can ask for one recording at once (tunatale-h0q3.125).
  it("downloads a recording once for two requests that overlap", async () => {
    const caches = new FakeCaches();
    let fetches = 0;
    const deps = {
      caches,
      fetch: async () => {
        fetches++;
        await new Promise((r) => setTimeout(r, 5));
        return full200("0123456789");
      },
    };
    const url = "https://h/api/audio/twice";
    const [slice, whole] = await Promise.all([
      handleAudioFetch(audioRequest(url, "bytes=0-3"), deps),
      handleAudioFetch(audioRequest(url), deps),
    ]);
    expect(await slice.text()).toBe("0123");
    expect(await whole.text()).toBe("0123456789");
    expect(fetches).toBe(1);
  });

  it("passes a non-200 network response through without caching", async () => {
    const caches = new FakeCaches();
    const result = await handleAudioFetch(audioRequest("https://h/api/audio/e", "bytes=0-3"), {
      caches,
      fetch: () => Promise.resolve(new Response("nope", { status: 404 })),
    });
    expect(result.status).toBe(404);
    expect(caches.cache.puts).toHaveLength(0);
  });
});

/**
 * A server on a line: each request for a recording gets the next script, and each other
 * request is counted as a tiny one and fails when *deaf*, as on a dead connection.
 */
function serverWith(scripts: { after: number; gives: Response | Error }[], deaf = false) {
  const start = Date.now();
  const recordings: { at: number; init: RequestInit | undefined }[] = [];
  const tiny: { at: number; url: string; cache: RequestCache | undefined }[] = [];
  const fetch = (url: string, init?: RequestInit): Promise<Response> => {
    const at = (Date.now() - start) / 1000;
    if (!url.includes("/api/audio/")) {
      tiny.push({ at, url, cache: init?.cache });
      return deaf ? Promise.reject(new TypeError("Failed to fetch")) : Promise.resolve(full200(""));
    }
    recordings.push({ at, init });
    const script = scripts[recordings.length - 1];
    if (script === undefined) return new Promise(() => {}); // one request too many hears nothing
    const { after, gives } = script;
    return new Promise((resolve, reject) => {
      setTimeout(() => (gives instanceof Error ? reject(gives) : resolve(gives)), after * 1000);
    });
  };
  return { recordings, tiny, fetch };
}
const died = () => new TypeError("Failed to fetch");

// Chrome closes a connection that died in a dead spot, but looks only when something is
// asked for on it after 10 s without a byte (tunatale-h0q3.127).
describe("a download on a weak link", () => {
  beforeEach(() => {
    vi.useFakeTimers();
  });
  afterEach(() => {
    vi.useRealTimers();
  });

  it("asks for something tiny every 10.5 s, never for the recording again, and stops with the download", async () => {
    const server = serverWith([{ after: 35, gives: full200("0123456789") }]);
    const playing = handleAudioFetch(audioRequest("https://h/api/audio/slow"), {
      caches: new FakeCaches(),
      fetch: server.fetch,
    });
    await vi.advanceTimersByTimeAsync(35_000);
    expect(await (await playing).text()).toBe("0123456789");
    expect(server.tiny).toEqual(
      [10.5, 21, 31.5].map((at) => ({ at, url: "/api/health", cache: "no-store" })),
    );
    // no-store on the recording would throw away the part that had arrived.
    expect(server.recordings).toEqual([{ at: 0, init: undefined }]);
    expect(vi.getTimerCount()).toBe(0);
  });

  it("asks for nothing beside a download that is quick", async () => {
    const server = serverWith([{ after: 10, gives: full200("0123456789") }]);
    const playing = handleAudioFetch(audioRequest("https://h/api/audio/quick"), {
      caches: new FakeCaches(),
      fetch: server.fetch,
    });
    await vi.advanceTimersByTimeAsync(10_000);
    expect((await playing).status).toBe(200);
    expect(server.tiny).toEqual([]);
    expect(vi.getTimerCount()).toBe(0);
  });

  it("asks again at once when the connection turned out to be dead, for everyone who waits", async () => {
    const server = serverWith([
      { after: 21, gives: died() },
      { after: 1, gives: full200("0123456789") },
    ]);
    const caches = new FakeCaches();
    const deps = { caches, fetch: server.fetch };
    const url = "https://h/api/audio/dead";
    const slice = handleAudioFetch(audioRequest(url, "bytes=0-3"), deps);
    await vi.advanceTimersByTimeAsync(21_500);
    const whole = handleAudioFetch(audioRequest(url), deps); // while the second try is on its way
    await vi.advanceTimersByTimeAsync(500);
    expect(await (await slice).text()).toBe("0123");
    expect(await (await whole).text()).toBe("0123456789");
    expect(server.recordings.map(({ at }) => at)).toEqual([0, 21]);
    expect(caches.cache.puts).toEqual([url]);
    expect(vi.getTimerCount()).toBe(0);
  });

  it("leaves a failure before the first tiny request to the page: there is no network", async () => {
    const server = serverWith([{ after: 2, gives: died() }]);
    const playing = handleAudioFetch(audioRequest("https://h/api/audio/offline"), {
      caches: new FakeCaches(),
      fetch: server.fetch,
    });
    const failed = expect(playing).rejects.toThrow("Failed to fetch");
    await vi.advanceTimersByTimeAsync(2000);
    await failed;
    expect(server.recordings).toHaveLength(1);
    expect(vi.getTimerCount()).toBe(0);
  });

  it("goes back to the page when the second try fails at once", async () => {
    const server = serverWith([
      { after: 21, gives: died() },
      { after: 0, gives: died() },
    ]);
    const playing = handleAudioFetch(audioRequest("https://h/api/audio/gone"), {
      caches: new FakeCaches(),
      fetch: server.fetch,
    });
    const failed = expect(playing).rejects.toThrow("Failed to fetch");
    await vi.advanceTimersByTimeAsync(21_100);
    await failed;
    expect(server.recordings).toHaveLength(2);
  });

  it("a tiny request that fails is nobody's error", async () => {
    const unhandled = vi.fn();
    process.on("unhandledRejection", unhandled);
    const server = serverWith([{ after: 12, gives: full200("0123456789") }], true);
    const playing = handleAudioFetch(audioRequest("https://h/api/audio/deaf"), {
      caches: new FakeCaches(),
      fetch: server.fetch,
    });
    await vi.advanceTimersByTimeAsync(12_000);
    expect(await (await playing).text()).toBe("0123456789");
    expect(server.tiny).toHaveLength(1);
    vi.useRealTimers();
    await new Promise((r) => setTimeout(r, 0));
    process.off("unhandledRejection", unhandled);
    expect(unhandled).not.toHaveBeenCalled();
  });

  /** A cache whose first *puts* fail so, each after *after* seconds. */
  function cachesRefusing(...refusals: { after: number; error: Error }[]): FakeCaches {
    const caches = new FakeCaches();
    const put = caches.cache.put.bind(caches.cache);
    caches.cache.put = async (url, response) => {
      const refusal = refusals.shift();
      if (refusal === undefined) return put(url, response);
      await new Promise((r) => setTimeout(r, refusal.after * 1000));
      throw refusal.error;
    };
    return caches;
  }

  it("a device with no room loses the copy, not the recording", async () => {
    const full = Object.assign(new Error("full"), { name: "QuotaExceededError" });
    const caches = cachesRefusing({ after: 0, error: full });
    const server = serverWith([{ after: 0, gives: full200("0123456789") }]);
    const playing = handleAudioFetch(audioRequest("https://h/api/audio/big", "bytes=0-3"), {
      caches,
      fetch: server.fetch,
    });
    await vi.advanceTimersByTimeAsync(100);
    expect(await (await playing).text()).toBe("0123");
    expect(server.recordings).toHaveLength(1);
    expect(caches.cache.store.size).toBe(0);
  });

  it("a recording that broke off half-way is asked for again, never played as it is", async () => {
    // The answer has begun, so it is the cache, reading it, that meets the break.
    const caches = cachesRefusing({ after: 21, error: died() });
    const server = serverWith([
      { after: 0, gives: full200("0123") },
      { after: 0, gives: full200("0123456789") },
    ]);
    const playing = handleAudioFetch(audioRequest("https://h/api/audio/half"), {
      caches,
      fetch: server.fetch,
    });
    await vi.advanceTimersByTimeAsync(21_100);
    expect(await (await playing).text()).toBe("0123456789");
  });

  it("one that broke off before the first tiny request fails: half of it is not the recording", async () => {
    const server = serverWith([{ after: 0, gives: full200("0123") }]);
    const playing = handleAudioFetch(audioRequest("https://h/api/audio/broken"), {
      caches: cachesRefusing({ after: 3, error: died() }),
      fetch: server.fetch,
    });
    const failed = expect(playing).rejects.toThrow("Failed to fetch");
    await vi.advanceTimersByTimeAsync(3100);
    await failed;
  });
});
