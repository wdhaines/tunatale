import { ReadableStream } from "node:stream/web";
import { afterEach, beforeEach, describe, it, expect, vi } from "vitest";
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

/** A server whose answers are scripted, one per request: each gets the body to write to and the abort signal. */
type Script = (body: {
  enqueue(piece: Uint8Array): void;
  close(): void;
  error(why: unknown): void;
}) => void;

const bytes = (text: string) => new TextEncoder().encode(text);

/** Sends everything at once. */
const sends =
  (text: string): Script =>
  (body) => {
    body.enqueue(bytes(text));
    body.close();
  };

function scriptedServer(scripts: (Script | "no answer")[]) {
  const start = Date.now();
  const asked: { at: number; url: string; cache: RequestCache | undefined }[] = [];
  const fetch = (url: string, init?: RequestInit): Promise<Response> => {
    const script = scripts[Math.min(asked.length, scripts.length - 1)];
    asked.push({ at: (Date.now() - start) / 1000, url, cache: init?.cache });
    const signal = init?.signal;
    // As a browser does: an abort rejects a request that has no answer yet, and breaks a body half read.
    if (script === "no answer") {
      return new Promise((_, reject) => {
        signal?.addEventListener("abort", () => reject(signal.reason));
      });
    }
    const body = new ReadableStream<Uint8Array>({
      start(controller) {
        signal?.addEventListener("abort", () => controller.error(signal.reason));
        script(controller);
      },
    });
    // jsdom's Response takes no stream, so this has the parts of one that a download reads.
    const headers = new Headers({ "Content-Type": "audio/ogg" });
    const answer = { status: 200, headers, body };
    return Promise.resolve(answer as unknown as Response);
  };
  return { asked, fetch };
}

// A connection that dies in a dead spot neither answers nor closes, and it held the
// player for up to a minute after the signal was back (tunatale-h0q3.127).
describe("a download that stops moving", () => {
  beforeEach(() => {
    vi.useFakeTimers();
  });
  afterEach(() => {
    vi.useRealTimers();
  });

  it("asks again when 5 s pass without an answer, past the browser's own cache", async () => {
    const server = scriptedServer(["no answer", sends("0123456789")]);
    const url = "https://h/api/audio/dead";
    const caches = new FakeCaches();
    const playing = handleAudioFetch(audioRequest(url, "bytes=0-3"), {
      caches,
      fetch: server.fetch,
    });

    await vi.advanceTimersByTimeAsync(4999);
    expect(server.asked).toHaveLength(1);
    await vi.advanceTimersByTimeAsync(1);

    const result = await playing;
    expect(result.status).toBe(206);
    expect(result.headers.get("Content-Type")).toBe("audio/ogg");
    expect(await result.text()).toBe("0123");
    // Without no-store the second request queues behind the dead one in the browser's cache.
    expect(server.asked).toEqual([
      { at: 0, url, cache: "no-store" },
      { at: 5, url, cache: "no-store" },
    ]);
    expect(caches.cache.puts).toEqual([url]);
    expect(vi.getTimerCount()).toBe(0);
  });

  it("drops what arrived before the connection died: the recording is the second answer alone", async () => {
    const server = scriptedServer([(body) => body.enqueue(bytes("0123")), sends("0123456789")]);
    const caches = new FakeCaches();
    const playing = handleAudioFetch(audioRequest("https://h/api/audio/half"), {
      caches,
      fetch: server.fetch,
    });
    await vi.advanceTimersByTimeAsync(5000);
    expect(await (await playing).text()).toBe("0123456789");
    expect(server.asked).toHaveLength(2);
    expect(await caches.cache.store.get("https://h/api/audio/half")!.clone().text()).toBe(
      "0123456789",
    );
  });

  it("never drops a slow download that moves: each piece restarts the clock", async () => {
    const server = scriptedServer([
      (body) => {
        for (const [i, piece] of ["01", "23", "45", "67"].entries()) {
          setTimeout(() => body.enqueue(bytes(piece)), (i + 1) * 4000);
        }
        setTimeout(() => body.close(), 20_000);
      },
    ]);
    const playing = handleAudioFetch(audioRequest("https://h/api/audio/slow"), {
      caches: new FakeCaches(),
      fetch: server.fetch,
    });
    await vi.advanceTimersByTimeAsync(20_000);
    expect(await (await playing).text()).toBe("01234567");
    expect(server.asked).toHaveLength(1);
  });

  it("waits longer each time, to 20 s, so a server slow to begin is not asked for ever", async () => {
    const server = scriptedServer([...Array(7).fill("no answer"), sends("done")]);
    const playing = handleAudioFetch(audioRequest("https://h/api/audio/busy"), {
      caches: new FakeCaches(),
      fetch: server.fetch,
    });
    await vi.advanceTimersByTimeAsync(95_000);
    expect(await (await playing).text()).toBe("done");
    expect(server.asked.map(({ at }) => at)).toEqual([0, 5, 10, 20, 35, 55, 75, 95]);
  });

  it("still shares one download between the requests that wait for it", async () => {
    const server = scriptedServer(["no answer", sends("0123456789")]);
    const deps = { caches: new FakeCaches(), fetch: server.fetch };
    const url = "https://h/api/audio/shared-dead";
    const slice = handleAudioFetch(audioRequest(url, "bytes=0-3"), deps);
    await vi.advanceTimersByTimeAsync(3000);
    const whole = handleAudioFetch(audioRequest(url), deps);
    await vi.advanceTimersByTimeAsync(2000);
    expect(await (await slice).text()).toBe("0123");
    expect(await (await whole).text()).toBe("0123456789");
    expect(server.asked).toHaveLength(2);
  });

  it("fails at once when the network says no, and the next request asks afresh", async () => {
    const url = "https://h/api/audio/offline";
    const caches = new FakeCaches();
    let asked = 0;
    const refuse = () => {
      asked++;
      return Promise.reject(new TypeError("Failed to fetch"));
    };
    await expect(handleAudioFetch(audioRequest(url), { caches, fetch: refuse })).rejects.toThrow(
      "Failed to fetch",
    );
    expect(asked).toBe(1);
    expect(vi.getTimerCount()).toBe(0);

    const server = scriptedServer([sends("back")]);
    const again = await handleAudioFetch(audioRequest(url), { caches, fetch: server.fetch });
    expect(await again.text()).toBe("back");
  });

  it("fails at once when the connection closes half way", async () => {
    const server = scriptedServer([
      (body) => {
        body.enqueue(bytes("01"));
        setTimeout(() => body.error(new TypeError("network error")), 1000);
      },
    ]);
    const playing = handleAudioFetch(audioRequest("https://h/api/audio/closed"), {
      caches: new FakeCaches(),
      fetch: server.fetch,
    });
    const failed = expect(playing).rejects.toThrow("network error");
    await vi.advanceTimersByTimeAsync(1000);
    await failed;
    expect(server.asked).toHaveLength(1);
  });

  it("plays a recording the device has no room to keep", async () => {
    const caches = new FakeCaches();
    caches.cache.put = () => Promise.reject(new DOMException("full", "QuotaExceededError"));
    const server = scriptedServer([sends("0123456789")]);
    const result = await handleAudioFetch(audioRequest("https://h/api/audio/full", "bytes=2-5"), {
      caches,
      fetch: server.fetch,
    });
    expect(result.status).toBe(206);
    expect(await result.text()).toBe("2345");
  });
});
