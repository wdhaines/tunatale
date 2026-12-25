import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { registerCatalog, setLocale, setSwitched, t, type MessageKey } from "./i18n.svelte";
import { englishFor, recordSwitched, startLabelReveal } from "./labelReveal";

// design-xqqz4-switch-rule-2026-12.md § 3: long-pressing a switched label shows
// its English in a bubble while held, and never presses the button. A plain tap
// still presses it. The real press sequence is pinned in Playwright (S10).
const GOOD = "grade.good" as MessageKey;
const HARD = "grade.hard" as MessageKey;
const TAB = "gradePage.tabSay" as MessageKey;

function press(el: Element, type: string, init: PointerEventInit = {}) {
  el.dispatchEvent(
    new PointerEvent(type, { bubbles: true, button: 0, clientX: 10, clientY: 10, ...init }),
  );
}

describe("label reveal", () => {
  let stop: () => void;
  let onClick: ReturnType<typeof vi.fn<(e: Event) => void>>;
  let button: HTMLButtonElement;

  beforeEach(() => {
    vi.useFakeTimers();
    registerCatalog("ceb", { [GOOD]: "Maayo", [HARD]: "Lisod", [TAB]: "Sulti · {count}" });
    setLocale("ceb");
    setSwitched(new Set([GOOD, TAB]));
    onClick = vi.fn<(e: Event) => void>();
    button = document.createElement("button");
    button.textContent = t(GOOD);
    button.addEventListener("click", onClick);
    document.body.append(button);
    stop = startLabelReveal();
  });
  afterEach(() => {
    stop();
    document.body.innerHTML = "";
    vi.useRealTimers();
    setSwitched(new Set());
    setLocale("en");
  });

  const bubble = () => document.querySelector<HTMLElement>("[data-label-reveal]");

  it("records each switched label's English, params included", () => {
    expect(englishFor("Maayo")).toBe("Good");
    t(TAB, { count: 3 });
    expect(englishFor("Sulti · 3")).toBe("Say it · 3");
    expect(englishFor("Lisod")).toBeUndefined();
  });

  it("puts a label inside a label in English too", () => {
    const OUTER = "masteryBands.understand" as MessageKey;
    registerCatalog("ceb", { [GOOD]: "Maayo", [OUTER]: "Sabot: {label}" });
    setSwitched(new Set([GOOD, OUTER]));
    t(OUTER, { label: t(GOOD) });
    expect(englishFor("Sabot: Maayo")).toBe("Understand: Good");
    t(OUTER, { label: `${t(GOOD)} · 3` }); // as masteryBands.sideLabel joins two
    expect(englishFor("Sabot: Maayo · 3")).toBe("Understand: Good · 3");
    t(OUTER, { label: "balay" });
    expect(englishFor("Sabot: balay")).toBe("Understand: balay");
  });

  it("a long-press shows the English while held, then the click is swallowed", () => {
    press(button, "pointerdown");
    vi.advanceTimersByTime(449);
    expect(bubble()).toBeNull();
    vi.advanceTimersByTime(1);
    expect(bubble()?.textContent).toBe("Good");
    expect(bubble()?.getAttribute("role")).toBe("tooltip");
    press(button, "pointerup");
    expect(bubble()).toBeNull();
    button.click();
    expect(onClick).not.toHaveBeenCalled();
    button.click();
    expect(onClick).toHaveBeenCalledTimes(1);
  });

  it("a long-press swallows Android's contextmenu", () => {
    press(button, "pointerdown");
    vi.advanceTimersByTime(450);
    const menu = new Event("contextmenu", { bubbles: true, cancelable: true });
    button.dispatchEvent(menu);
    expect(menu.defaultPrevented).toBe(true);
  });

  it("a plain tap presses the button and shows nothing", () => {
    press(button, "pointerdown");
    vi.advanceTimersByTime(200);
    press(button, "pointerup");
    button.click();
    vi.advanceTimersByTime(1000);
    expect(onClick).toHaveBeenCalledTimes(1);
    expect(bubble()).toBeNull();
  });

  it("keeps the newest 500 labels", () => {
    for (let i = 0; i < 501; i++) recordSwitched(`Sulti · ${i}`, `Say it · ${i}`);
    expect(englishFor("Sulti · 0")).toBeUndefined();
    expect(englishFor("Sulti · 500")).toBe("Say it · 500");
  });

  it("a move with no press pending does nothing", () => {
    press(button, "pointermove", { clientX: 400 });
    expect(bubble()).toBeNull();
  });

  it("moving the finger cancels it", () => {
    press(button, "pointerdown");
    press(button, "pointermove", { clientX: 40 });
    vi.advanceTimersByTime(500);
    expect(bubble()).toBeNull();
  });

  it("jitter does not cancel it", () => {
    press(button, "pointerdown");
    press(button, "pointermove", { clientX: 14 });
    vi.advanceTimersByTime(450);
    expect(bubble()?.textContent).toBe("Good");
  });

  it("pointercancel hides it", () => {
    press(button, "pointerdown");
    vi.advanceTimersByTime(450);
    press(button, "pointercancel");
    expect(bubble()).toBeNull();
  });

  it("finds the label from a child of the button", () => {
    button.innerHTML = "<span>Maayo</span>";
    press(button.firstElementChild!, "pointerdown");
    vi.advanceTimersByTime(450);
    expect(bubble()?.textContent).toBe("Good");
  });

  it("a line of labels joined by dots shows them all in English", () => {
    button.textContent = `${t(GOOD)} · ${t(TAB, { count: 3 })} · 8d`;
    press(button, "pointerdown");
    vi.advanceTimersByTime(450);
    // The middle one holds a dot of its own.
    expect(bubble()?.textContent).toBe("Good · Say it · 3 · 8d");
  });

  it("a page of text around the pressed element is not a label", () => {
    // Every word's popover says "Not due · in 3d", so an ancestor's text has a hundred dots.
    // Trying each run of them held a tap for 1.5 s at a phone's speed (2026-12-25).
    const page = document.createElement("div");
    page.textContent = `${Array.from({ length: 100 }, (_, i) => `in ${i}d`).join(" · ")} · ${t(GOOD)}`;
    const chip = document.createElement("button");
    chip.textContent = "Recall";
    page.append(" · ", chip);
    document.body.append(page);
    press(chip, "pointerdown");
    vi.advanceTimersByTime(450);
    expect(document.querySelector("[data-label-reveal]")).toBeNull();
    page.remove();
  });

  it("an English label does nothing", () => {
    button.textContent = t(HARD);
    press(button, "pointerdown");
    vi.advanceTimersByTime(450);
    expect(bubble()).toBeNull();
    button.click();
    expect(onClick).toHaveBeenCalledTimes(1);
  });

  it("an element that owns its long-press is left alone", () => {
    const owner = document.createElement("span");
    owner.dataset.ownLongPress = "";
    owner.append(button);
    document.body.append(owner);
    press(button, "pointerdown");
    vi.advanceTimersByTime(450);
    expect(bubble()).toBeNull();
  });

  it("a part of it that hands its labels back reveals them", () => {
    const owner = document.createElement("span");
    owner.dataset.ownLongPress = "";
    const inner = document.createElement("span");
    inner.dataset.revealLabels = "";
    inner.append(button);
    owner.append(inner);
    document.body.append(owner);
    press(button, "pointerdown");
    vi.advanceTimersByTime(450);
    expect(bubble()?.textContent).toBe("Good");
  });

  it("a right button never reveals", () => {
    press(button, "pointerdown", { button: 2 });
    vi.advanceTimersByTime(450);
    expect(bubble()).toBeNull();
  });

  it("stop removes the listeners", () => {
    stop();
    press(button, "pointerdown");
    vi.advanceTimersByTime(450);
    expect(bubble()).toBeNull();
    stop = () => {};
  });
});
