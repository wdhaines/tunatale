/**
 * The verb chart over the page (tunatale-v7c4.4): a tap on any link into the chart opens it
 * as a history entry of this page, so Back closes it. The real round trip (Back, scroll,
 * the review keys) is tests/verb-chart-overlay.spec.ts.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { fireEvent, render, waitFor } from "@testing-library/svelte";
import type { VerbChart } from "#lib/api.js";
import chartJson from "../../../../backend/app/plugins/languages/ceb/data/verb_chart.json";

const nav = vi.hoisted(() => ({ state: {} as { chart?: { row: string; affixes: string[] } } }));
const pushState = vi.hoisted(() => vi.fn());
vi.mock("$app/state", () => ({
  page: {
    get state() {
      return nav.state;
    },
  },
}));
vi.mock("$app/navigation", () => ({ pushState }));
vi.mock("#lib/api.js", () => ({ api: { getVerbChart: vi.fn() } }));

import { api } from "#lib/api.js";
import VerbChartOverlay from "./VerbChartOverlay.svelte";

const HREF = "/reference/verb-chart?row=circumstance-an&affix=-an&affix=gi-%E2%80%A6-an";
const scrolled: Element[] = [];
let back: ReturnType<typeof vi.spyOn>;
let opener: HTMLButtonElement;

beforeEach(() => {
  vi.clearAllMocks();
  nav.state = {};
  scrolled.length = 0;
  vi.mocked(api.getVerbChart).mockResolvedValue(chartJson as VerbChart);
  vi.spyOn(Element.prototype, "getClientRects").mockImplementation(function (this: Element) {
    return { length: this.matches("section.card") ? 1 : 0 } as DOMRectList;
  });
  Element.prototype.scrollIntoView = vi.fn(function (this: Element) {
    scrolled.push(this);
  });
  back = vi.spyOn(history, "back").mockImplementation(() => {});
  opener = document.createElement("button");
  document.body.append(opener);
});
afterEach(() => {
  vi.restoreAllMocks();
  document.body.replaceChildren();
});

/** A link on the page under the overlay, inside a popover that swallows clicks, as Tooltip.svelte does. */
function link(href: string, inner = "Verb chart ›"): HTMLElement {
  const popover = document.createElement("span");
  popover.addEventListener("click", (e) => e.stopPropagation());
  popover.innerHTML = `<a href="${href.replaceAll("&", "&amp;")}"><b>${inner}</b></a>`;
  document.body.append(popover);
  return popover.querySelector("b")!;
}
/** Clicks *el*; true when the browser would still follow the link. */
const follows = (el: Element, init: MouseEventInit = {}) =>
  el.dispatchEvent(new MouseEvent("click", { bubbles: true, cancelable: true, ...init }));

function open() {
  nav.state = { chart: { row: "circumstance-an", affixes: ["-an", "gi-…-an"] } };
  opener.focus();
  return render(VerbChartOverlay);
}

describe("a link into the chart", () => {
  it("opens it over the page at the link's row and affixes, though a popover swallows the click", () => {
    const { container } = render(VerbChartOverlay);
    expect(follows(link(HREF))).toBe(false);
    expect(pushState).toHaveBeenCalledExactlyOnceWith("", {
      chart: { row: "circumstance-an", affixes: ["-an", "gi-…-an"] },
    });
    expect(container.querySelector("[role=dialog]")).toBeNull();
  });

  it.each([
    ["ctrl", { ctrlKey: true }],
    ["cmd", { metaKey: true }],
    ["shift", { shiftKey: true }],
    ["alt", { altKey: true }],
    ["middle", { button: 1 }],
  ])("stays an ordinary link for a %s click", (_name, init) => {
    render(VerbChartOverlay);
    link(HREF).addEventListener("click", (e) => e.stopImmediatePropagation());
    follows(document.querySelector("b")!, init);
    expect(pushState).not.toHaveBeenCalled();
  });

  it("leaves every other link, and a click on no link, alone", () => {
    render(VerbChartOverlay);
    for (const href of ["/reference/verb-chart", "/reference/other?row=x", "/review", "#x"]) {
      expect(follows(link(href)), href).toBe(true);
    }
    expect(follows(document.body)).toBe(true);
    document.dispatchEvent(new MouseEvent("click"));
    expect(pushState).not.toHaveBeenCalled();
  });

  it("stops listening when the app's layout goes", () => {
    render(VerbChartOverlay).unmount();
    follows(link(HREF));
    expect(pushState).not.toHaveBeenCalled();
  });
});

describe("the open chart", () => {
  it("shows the chart with its form marked, its row in view, and the x focused", async () => {
    const { findByRole, container, getByRole } = open();
    const dialog = await findByRole("dialog", { name: "The verb chart" });
    await waitFor(() => expect(scrolled).toHaveLength(1));
    expect(scrolled[0].matches('section.card[data-row="circumstance-an"]')).toBe(true);
    expect(dialog.contains(scrolled[0])).toBe(true);
    const marks = [...container.querySelectorAll("tr .marked")].map((m) => m.textContent);
    expect(new Set(marks)).toEqual(new Set(["-an", "gi-…-an"]));
    expect(document.activeElement).toBe(getByRole("button", { name: "Close" }));
  });

  it("closes by the x with one step back, however fast it is tapped twice", async () => {
    const { getByRole } = open();
    const x = getByRole("button", { name: "Close" });
    await fireEvent.click(x);
    await fireEvent.click(x);
    expect(back).toHaveBeenCalledTimes(1);
  });

  it("closes on Escape and on a tap outside, not on a tap inside", async () => {
    const first = open();
    await fireEvent.click(first.getByRole("dialog"));
    expect(back).not.toHaveBeenCalled();
    await fireEvent.click(first.container.querySelector(".backdrop")!);
    expect(back).toHaveBeenCalledTimes(1);
    first.unmount();
    open();
    await fireEvent.keyDown(document.body, { key: "Escape" });
    expect(back).toHaveBeenCalledTimes(2);
  });

  it("keeps keys from the page under it: Space and 1-4 grade a Review card", async () => {
    const page = vi.fn();
    window.addEventListener("keydown", page);
    const { unmount } = open();
    for (const key of [" ", "3", "Escape", "Tab"]) await fireEvent.keyDown(document.body, { key });
    expect(page).not.toHaveBeenCalled();
    unmount();
    await fireEvent.keyDown(document.body, { key: "3" });
    expect(page).toHaveBeenCalledTimes(1);
    window.removeEventListener("keydown", page);
  });

  it("keeps Tab inside, both ways round, and gives the focus back on closing", async () => {
    const { getByRole, findByRole, unmount } = open();
    await findByRole("dialog", { name: "The verb chart" });
    const x = getByRole("button", { name: "Close" });
    const tab = (shiftKey = false) =>
      fireEvent.keyDown(document.activeElement!, { key: "Tab", shiftKey });
    await tab(true);
    const last = document.activeElement as HTMLElement;
    expect(last).not.toBe(x);
    expect(getByRole("dialog").contains(last)).toBe(true);
    await tab();
    expect(document.activeElement).toBe(x);
    expect(await tab()).toBe(true); // in the middle the browser moves the focus itself
    opener.focus();
    await tab();
    expect(document.activeElement).toBe(x);
    opener.focus();
    await tab(true);
    expect(document.activeElement).toBe(last);
    unmount();
    expect(document.activeElement).toBe(opener);
  });

  it("jumps to a trigger inside the chart without a new address, which would close it", async () => {
    const { findByRole, container } = open();
    await findByRole("dialog", { name: "The verb chart" });
    scrolled.length = 0;
    const jump = container.querySelector<HTMLElement>(
      '.jump.narrow a[href="#card-group-patient"]',
    )!;
    expect(follows(jump)).toBe(false);
    expect(scrolled.map((el) => el.id)).toEqual(["card-group-patient"]);
  });
});
