/**
 * The action row at the foot of the sticky card. With the player collapsed,
 * the reader's Recall chip sits ON this row beside the Grade pill, the same
 * height as the pill (the height is geometry and is pinned in
 * tests/reader-chips-layout.spec.ts); what is pinned here is that the chip is
 * a direct child of the row, which is what lets the row stretch it.
 */
import { describe, it, expect, beforeEach } from "vitest";
import { render, fireEvent } from "@testing-library/svelte";

import ListenActions from "./ListenActions.svelte";
import { readerEnglishPref } from "#lib/stores/readerEnglishPref.svelte.js";
import { readerProductionPref } from "#lib/stores/readerProductionPref.svelte.js";

beforeEach(() => {
  localStorage.clear();
  readerEnglishPref.set("off");
  readerProductionPref.set(false);
});

describe("ListenActions", () => {
  it("has no Recall chip unless asked", () => {
    const { container, queryByTestId } = render(ListenActions, {
      props: { gradeHref: "/grade/l1?back=%2F" },
    });
    expect(queryByTestId("reader-recall-chip")).toBeNull();
    expect(container.querySelector(".listen-actions")!.classList.contains("with-recall")).toBe(
      false,
    );
  });

  it("recallInline puts the Recall chip on the row itself, and only Recall", async () => {
    const { container, getByTestId, queryByTestId } = render(ListenActions, {
      props: { recallInline: true, gradeHref: "/grade/l1?back=%2F" },
    });
    const row = container.querySelector(".listen-actions")!;
    const recall = getByTestId("reader-recall-chip");
    // A direct child, like the pill: a wrapper would stop the row stretching
    // the chip to the pill's height.
    expect(recall.parentElement).toBe(row);
    expect(container.querySelector(".grade-link")!.parentElement).toBe(row);
    expect(row.classList.contains("with-recall")).toBe(true);
    expect(queryByTestId("reader-english-chip")).toBeNull();

    await fireEvent.click(recall);
    expect(readerProductionPref.enabled).toBe(true);
  });

  it("renders the Grade pill as a link to the grade page", () => {
    const { getByRole, container } = render(ListenActions, {
      props: { gradeHref: "/grade/l1?back=%2F" },
    });
    const link = getByRole("link", { name: "Grade" });
    expect(link.getAttribute("href")).toBe("/grade/l1?back=%2F");
    expect(link.parentElement).toBe(container.querySelector(".listen-actions"));
  });

  it("has no Grade link without one", () => {
    const { queryByRole } = render(ListenActions, {
      props: {},
    });
    expect(queryByRole("link", { name: "Grade" })).toBeNull();
  });
});
