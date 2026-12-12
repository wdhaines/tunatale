/**
 * A curriculum or review-session id lives in ONE language's database, so a link
 * to it opened while another language is active 404s. These pin the hop to the
 * language that holds it, against the real API client with only the network
 * stubbed: the X-TT-Language header each request carries decides the answer.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import { api } from "./api";
import { owningLanguage, reloadInOwningLanguage } from "./languageOwner";

const wolff = (code: string) => api.getCurriculum("wolff-1", code);

const LANGUAGES = ["sl", "no", "ceb"];

function json(status: number, body: unknown): Response {
  return {
    ok: status < 400,
    status,
    statusText: status === 404 ? "Not Found" : "",
    json: async () => body,
    headers: new Headers(),
  } as unknown as Response;
}

/** A backend where each curriculum or review-session id is held by the languages listed for it. */
function backend(holders: Record<string, string[]>) {
  return vi.fn(async (url: string, init?: RequestInit) => {
    const lang = (init?.headers as Record<string, string> | undefined)?.["X-TT-Language"];
    if (url === "/api/languages") {
      return json(200, {
        languages: LANGUAGES.map((code) => ({ code, name: code })),
        active: "sl",
      });
    }
    const id = /^\/api\/(?:curriculum|review-sessions)\/([^/]+)$/.exec(url)?.[1];
    if (id !== undefined && lang !== undefined && holders[id]?.includes(lang)) {
      return json(200, { id });
    }
    return json(404, { detail: "Not Found" });
  });
}

/** The languages a curriculum request was sent under, in order. */
function askedLanguages(fetchMock: ReturnType<typeof backend>): (string | undefined)[] {
  return fetchMock.mock.calls
    .filter(([url]) => url.startsWith("/api/curriculum/"))
    .map(([, init]) => (init?.headers as Record<string, string> | undefined)?.["X-TT-Language"]);
}

beforeEach(() => {
  localStorage.setItem("tt-language", "no");
});

afterEach(() => {
  vi.unstubAllGlobals();
  localStorage.clear();
});

describe("owningLanguage", () => {
  it("names the other language that holds the curriculum", async () => {
    const fetchMock = backend({ "wolff-1": ["ceb"] });
    vi.stubGlobal("fetch", fetchMock);

    expect(await owningLanguage(wolff)).toBe("ceb");
    // The active language already answered 404; it is not asked again.
    expect(askedLanguages(fetchMock)).toEqual(["sl", "ceb"]);
  });

  it("is null when no other language holds it", async () => {
    vi.stubGlobal("fetch", backend({ "wolff-1": [] }));

    expect(await owningLanguage(wolff)).toBeNull();
  });

  it("is null when the language list cannot be read", async () => {
    vi.stubGlobal("fetch", vi.fn().mockRejectedValue(new TypeError("Failed to fetch")));

    expect(await owningLanguage(wolff)).toBeNull();
  });

  it("finds a review session the same way", async () => {
    vi.stubGlobal("fetch", backend({ "a-visitor-c874abbd": ["sl"] }));

    expect(await owningLanguage((code) => api.getReviewSession("a-visitor-c874abbd", code))).toBe(
      "sl",
    );
  });
});

describe("reloadInOwningLanguage", () => {
  it("makes the owning language active and reloads the page under it", async () => {
    vi.stubGlobal("fetch", backend({ "wolff-1": ["ceb"] }));
    const reload = vi.fn();
    vi.stubGlobal("location", { reload });

    // It never settles: the reload replaces the page it was called from.
    void reloadInOwningLanguage(wolff);

    await vi.waitFor(() => expect(reload).toHaveBeenCalledOnce());
    expect(localStorage.getItem("tt-language")).toBe("ceb");
  });

  it("returns without reloading when no language holds it, so the caller can 404", async () => {
    vi.stubGlobal("fetch", backend({}));
    const reload = vi.fn();
    vi.stubGlobal("location", { reload });

    await reloadInOwningLanguage(wolff);

    expect(reload).not.toHaveBeenCalled();
    expect(localStorage.getItem("tt-language")).toBe("no");
  });
});
