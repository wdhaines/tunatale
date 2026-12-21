/** /reference — the Reference tab's index of the active language's pages. */
import { beforeEach, describe, expect, it, vi } from "vitest";
import { fireEvent, render } from "@testing-library/svelte";

vi.mock("#lib/api.js", () => ({
  LANGUAGE_STORAGE_KEY: "tt-language",
  api: { getReferencePages: vi.fn() },
}));

import { api } from "#lib/api.js";
import { referenceStore } from "#lib/stores/reference.svelte.js";
import Reference from "./+page.svelte";

const mockPages = vi.mocked(api.getReferencePages);

beforeEach(() => {
  vi.clearAllMocks();
  localStorage.clear();
});

describe("/reference", () => {
  it("links each page", async () => {
    mockPages.mockResolvedValue({ pages: [{ id: "verb-chart", title: "The verb chart" }] });
    await referenceStore.refresh("ceb");
    const { getByRole } = render(Reference);
    expect(getByRole("link", { name: "The verb chart" }).getAttribute("href")).toBe(
      "/reference/verb-chart",
    );
  });

  it("says so when the language has none", async () => {
    mockPages.mockResolvedValue({ pages: [] });
    await referenceStore.refresh("ceb");
    const { getByText } = render(Reference);
    expect(getByText("No reference pages for this language yet.")).toBeTruthy();
  });

  it("holds a place while they load, and does not say there are none", () => {
    mockPages.mockReturnValue(new Promise(() => {}));
    void referenceStore.refresh("ceb");
    const { container, queryByText } = render(Reference);
    expect(container.querySelector(".sk")).toBeTruthy();
    expect(queryByText("No reference pages for this language yet.")).toBeNull();
  });

  it("says the load failed, and Retry brings the pages", async () => {
    mockPages.mockRejectedValueOnce(new Error("offline"));
    await referenceStore.refresh("ceb");
    const { getByRole, findByRole, queryByText } = render(Reference);
    expect(getByRole("alert").textContent).toContain("Couldn't load the reference pages.");
    expect(queryByText("No reference pages for this language yet.")).toBeNull();
    mockPages.mockResolvedValue({ pages: [{ id: "verb-chart", title: "The verb chart" }] });
    await fireEvent.click(getByRole("button", { name: "Retry" }));
    expect(await findByRole("link", { name: "The verb chart" })).toBeTruthy();
  });
});
