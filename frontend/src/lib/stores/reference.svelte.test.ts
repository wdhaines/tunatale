import { beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("#lib/api.js", () => ({
  LANGUAGE_STORAGE_KEY: "tt-language",
  api: { getReferencePages: vi.fn() },
}));

import { api } from "#lib/api.js";
import { referenceStore } from "./reference.svelte.js";

const mockPages = vi.mocked(api.getReferencePages);
const CHART = [{ id: "verb-chart", title: "The verb chart" }];

beforeEach(() => {
  vi.clearAllMocks();
  localStorage.clear();
});

describe("referenceStore", () => {
  it("holds the active language's pages after a refresh", async () => {
    mockPages.mockResolvedValue({ pages: CHART });
    const asked = referenceStore.refresh("ceb");
    expect(referenceStore.status).toBe("loading");
    await asked;
    expect(referenceStore.pages).toEqual(CHART);
    expect(referenceStore.status).toBe("loaded");
  });

  it("recalls the stored language's pages before anything is asked", async () => {
    mockPages.mockResolvedValue({ pages: CHART });
    await referenceStore.refresh("ceb");
    localStorage.setItem("tt-language", "no");
    referenceStore.recall();
    expect(referenceStore.pages).toEqual([]);
    localStorage.setItem("tt-language", "ceb");
    referenceStore.recall();
    expect(referenceStore.pages).toEqual(CHART);
  });

  it("recalls nothing on a device with no language, or a memory it cannot read", () => {
    referenceStore.recall();
    expect(referenceStore.pages).toEqual([]);
    localStorage.setItem("tt-reference-pages", "{not json");
    localStorage.setItem("tt-language", "ceb");
    referenceStore.recall();
    expect(referenceStore.pages).toEqual([]);
  });

  it("a failed refresh keeps this language's remembered pages, never another's", async () => {
    mockPages.mockResolvedValue({ pages: CHART });
    await referenceStore.refresh("ceb");
    mockPages.mockRejectedValue(new Error("offline"));
    await referenceStore.refresh("ceb");
    expect(referenceStore.pages).toEqual(CHART);
    expect(referenceStore.status).toBe("failed");
    await referenceStore.refresh("no");
    expect(referenceStore.pages).toEqual([]);
  });

  it("drops the answer, and the failure, of a language since left", async () => {
    let land!: (r: { pages: typeof CHART }) => void;
    let fail!: (e: Error) => void;
    mockPages
      .mockReturnValueOnce(new Promise((r) => (land = r)))
      .mockReturnValueOnce(new Promise((_, r) => (fail = r)))
      .mockResolvedValueOnce({ pages: [] });
    const first = referenceStore.refresh("ceb");
    const second = referenceStore.refresh("sl");
    await referenceStore.refresh("no");
    land({ pages: CHART });
    fail(new Error("late"));
    await Promise.all([first, second]);
    expect(referenceStore.pages).toEqual([]);
    expect(referenceStore.status).toBe("loaded");
  });
});
