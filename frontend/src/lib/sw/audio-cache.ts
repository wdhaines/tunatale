/**
 * Service-worker audio caching logic — kept as plain, fully-tested functions so
 * the service worker shell (`src/service-worker.ts`) stays a thin wrapper.
 * See `docs/offline-audio-plan.md` Phase 3.
 *
 * Strategy: **cache-first, full-file, with real Range support.** Lesson audio is
 * immutable (keyed by a server-minted UUID), so the first play fetches the whole
 * file once and every later play is served from the cache — online or offline.
 *
 * Why Range matters: `<audio>` requests with a `Range` header and Chromium media
 * playback *requires* a `206 Partial Content` response over a service worker — a
 * `200` makes it stall after the initial buffer (~seconds) and stop. And the
 * server's own `206` can't be cached (`Cache.put` rejects partials). So we cache
 * the full `200` and synthesize `206` slices from it ourselves.
 */

/** Cache bucket holding lesson-audio responses. Bump the suffix to invalidate. */
export const AUDIO_CACHE = "tt-audio-v1";

/** Cache bucket holding what a lesson page opens with (`#lib/lessonKeep.ts`). The page fills it; the worker only spares it. */
export const LESSON_CACHE = "tt-lessons-v1";

export interface RequestLike {
  readonly method: string;
  readonly url: string;
}

// Real browser `Cache`/`CacheStorage` satisfy these structurally (match/put
// accept a URL string); tests pass deterministic fakes.
export interface CacheLike {
  match(url: string): Promise<Response | undefined>;
  put(url: string, response: Response): Promise<void>;
}

export interface CacheStorageLike {
  open(name: string): Promise<CacheLike>;
}

/**
 * True for the lesson-audio byte endpoint (`GET /api/audio/{id}`) — the large
 * payload worth caching. The JSON list (`/api/audio/lesson/{id}`, two path
 * segments) and the zip download are deliberately excluded.
 */
export function isCacheableAudioRequest(request: RequestLike): boolean {
  if (request.method !== "GET") return false;
  const { pathname } = new URL(request.url);
  return /^\/api\/audio\/[^/]+$/.test(pathname);
}

/**
 * Resolve an HTTP `Range` header against a known total length to inclusive
 * `{start, end}` byte offsets. Supports `bytes=start-`, `bytes=start-end`, and
 * suffix `bytes=-N`. Returns null for an unparseable or unsatisfiable range.
 */
export function computeByteRange(
  rangeHeader: string,
  total: number,
): { start: number; end: number } | null {
  const match = /^bytes=(\d*)-(\d*)$/.exec(rangeHeader.trim());
  if (!match) return null;
  const [, startStr, endStr] = match;
  if (startStr === "" && endStr === "") return null;

  let start: number;
  let end: number;
  if (startStr === "") {
    // Suffix range: the last N bytes.
    const suffix = Number(endStr);
    if (suffix === 0) return null;
    start = Math.max(0, total - suffix);
    end = total - 1;
  } else {
    start = Number(startStr);
    end = endStr === "" ? total - 1 : Math.min(Number(endStr), total - 1);
  }
  // `end` is already clamped to total-1, so start>end also covers start>=total.
  if (start > end) return null;
  return { start, end };
}

/**
 * Build a `206 Partial Content` response (or a full `200` if the range is
 * unsatisfiable) by slicing the cached full-body response.
 */
export async function buildPartialResponse(full: Response, rangeHeader: string): Promise<Response> {
  const body = await full.arrayBuffer();
  const contentType = full.headers.get("content-type") ?? "application/octet-stream";
  const range = computeByteRange(rangeHeader, body.byteLength);
  if (range === null) {
    return new Response(body, {
      status: 200,
      headers: {
        "Content-Type": contentType,
        "Content-Length": String(body.byteLength),
        "Accept-Ranges": "bytes",
      },
    });
  }
  const slice = body.slice(range.start, range.end + 1);
  return new Response(slice, {
    status: 206,
    headers: {
      "Content-Type": contentType,
      "Content-Range": `bytes ${range.start}-${range.end}/${body.byteLength}`,
      "Content-Length": String(slice.byteLength),
      "Accept-Ranges": "bytes",
    },
  });
}

// Recordings on their way: the player and the download-ahead can want one at the
// same moment, and on mobile data it must not be paid for twice (tunatale-h0q3.125).
const downloading = new Map<string, Promise<Response>>();

type Fetch = (url: string, init?: RequestInit) => Promise<Response>;

/**
 * How long a download may stand still before it is dropped and asked for again, by
 * attempt; the last one repeats. A connection that died in a dead spot is not closed,
 * and Chrome waits up to a minute on it. The limit grows because a busy server can need
 * more than 5 s to begin, and would otherwise be asked for ever (tunatale-h0q3.127).
 */
const STALL_LIMITS_MS = [5_000, 5_000, 10_000, 15_000, 20_000];

/** The whole answer, asked for again each time nothing has arrived for the limit. */
async function fetchWhole(url: string, fetch: Fetch): Promise<Response> {
  for (let attempt = 0; ; attempt++) {
    const limit = STALL_LIMITS_MS[Math.min(attempt, STALL_LIMITS_MS.length - 1)];
    const stalled = new AbortController();
    let timer = setTimeout(() => stalled.abort(), limit);
    try {
      // no-store: otherwise the second request queues behind the dead one in the browser's cache.
      const response = await fetch(url, { signal: stalled.signal, cache: "no-store" });
      if (response.status !== 200) return response;
      const pieces: Uint8Array[] = [];
      const reader = response.body!.getReader();
      for (let read = await reader.read(); !read.done; read = await reader.read()) {
        clearTimeout(timer);
        timer = setTimeout(() => stalled.abort(), limit);
        pieces.push(read.value);
      }
      return new Response(joined(pieces), { status: 200, headers: response.headers });
    } catch (err) {
      if (!stalled.signal.aborted) throw err;
    } finally {
      clearTimeout(timer);
    }
  }
}

function joined(pieces: Uint8Array[]): Uint8Array<ArrayBuffer> {
  const whole = new Uint8Array(pieces.reduce((length, piece) => length + piece.length, 0));
  let at = 0;
  for (const piece of pieces) {
    whole.set(piece, at);
    at += piece.length;
  }
  return whole;
}

/** Fetch and store the full file, once however many ask for it meanwhile. */
async function download(url: string, cache: CacheLike, fetch: Fetch): Promise<Response> {
  let whole = downloading.get(url);
  if (whole === undefined) {
    whole = (async () => {
      try {
        const response = await fetchWhole(url, fetch);
        if (response.status === 200) {
          // A device with no room loses the copy, not the recording.
          await cache.put(url, response.clone()).catch(() => {});
        }
        return response;
      } finally {
        downloading.delete(url);
      }
    })();
    downloading.set(url, whole);
  }
  return (await whole).clone();
}

/**
 * Serve an audio request cache-first. On a miss, fetch the *full* file (by URL,
 * so no `Range` header → a cacheable `200`), store it, then satisfy the original
 * request: a `Range` request gets a synthesized `206` slice; a plain request
 * gets the full response. Non-200 network responses pass through uncached.
 */
export async function handleAudioFetch(
  request: { url: string; headers: { get(name: string): string | null } },
  deps: { caches: CacheStorageLike; fetch: Fetch },
): Promise<Response> {
  const cache = await deps.caches.open(AUDIO_CACHE);
  let full = await cache.match(request.url);
  if (full === undefined) {
    const networkResponse = await download(request.url, cache, deps.fetch);
    if (networkResponse.status !== 200) return networkResponse;
    full = networkResponse;
  }

  const rangeHeader = request.headers.get("range");
  if (rangeHeader === null) return full;
  return buildPartialResponse(full, rangeHeader);
}
