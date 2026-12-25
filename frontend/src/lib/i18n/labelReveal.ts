// Long-press a switched label to see its English (tunatale-xqqz.4, owner
// 2026-12-05; design-xqqz4-switch-rule-2026-12.md § 3). The bubble shows while
// the finger is down, and the click the press would end in is swallowed, so a
// long-press never presses the button. Tooltip.svelte's 450 ms pattern.
//
// One document-level listener rather than a wrapper per label: t() records
// each target-language string it returns with its English, and a press finds
// its label by the pressed element's text. An element that owns its own
// long-press (a word's Tooltip, the hands-free chip) carries
// data-own-long-press and is left alone, except for a part of it that carries
// data-reveal-labels (the word's popover, tunatale-v7c4.2).

const LONG_PRESS_MS = 450;
const MOVE_CANCEL_PX = 10;
// The pressed element and a few ancestors: a button's text is often in a span.
const MAX_DEPTH = 4;
// Interpolated labels ("Sulti · 12") add an entry per value; keep the newest.
const MAX_ENTRIES = 500;
// A line of joined labels has a few parts. More is a stretch of the page, reached by climbing
// from the pressed element, and the search for runs grows with the square of the parts.
const MAX_PARTS = 12;

const english = new Map<string, string>();

function normalize(text: string): string {
  return text.replace(/\s+/g, " ").trim();
}

/** Record that *shown* (target language) reads *en* in English. Called by t(). */
export function recordSwitched(shown: string, en: string): void {
  const key = normalize(shown);
  english.delete(key);
  english.set(key, en);
  if (english.size > MAX_ENTRIES) english.delete(english.keys().next().value!);
}

/** The English of a switched label's text, if t() returned it. */
export function englishFor(shown: string): string | undefined {
  return english.get(normalize(shown));
}

/** *shown* with every switched label in it in English: the whole of it, or parts joined by " · ". */
export function englishParam(shown: string): string {
  const whole = englishFor(shown);
  if (whole !== undefined) return whole;
  const parts = normalize(shown).split(" · ");
  if (parts.length > MAX_PARTS) return normalize(shown);
  const out: string[] = [];
  for (let i = 0; i < parts.length;) {
    // The longest run first: a label may hold a dot of its own ("Sulti · 3").
    let end = parts.length;
    while (end > i + 1 && englishFor(parts.slice(i, end).join(" · ")) === undefined) end--;
    const run = parts.slice(i, end).join(" · ");
    out.push(englishFor(run) ?? run);
    i = end;
  }
  return out.join(" · ");
}

function labelAt(target: EventTarget | null): { el: Element; en: string } | null {
  let el = target instanceof Element ? target : null;
  const nearest = el?.closest("[data-own-long-press], [data-reveal-labels]");
  if (nearest?.hasAttribute("data-own-long-press")) return null;
  for (let depth = 0; el && el !== document.body && depth < MAX_DEPTH; depth++) {
    const shown = normalize(el.textContent ?? "");
    const en = englishParam(shown);
    if (en !== shown) return { el, en };
    el = el.parentElement;
  }
  return null;
}

/** Listen for long-presses on switched labels. Returns the teardown. */
export function startLabelReveal(): () => void {
  let timer: ReturnType<typeof setTimeout> | null = null;
  let bubble: HTMLElement | null = null;
  let swallowClick = false;
  let startX = 0;
  let startY = 0;

  function hide() {
    if (timer !== null) clearTimeout(timer);
    timer = null;
    bubble?.remove();
    bubble = null;
  }

  function show(el: Element, en: string) {
    timer = null;
    swallowClick = true;
    bubble = document.createElement("div");
    bubble.dataset.labelReveal = "";
    bubble.setAttribute("role", "tooltip");
    bubble.className = "label-reveal";
    bubble.textContent = en;
    const rect = el.getBoundingClientRect();
    bubble.style.left = `${rect.left + rect.width / 2}px`;
    bubble.style.top = `${rect.top}px`;
    document.body.append(bubble);
  }

  function onDown(e: PointerEvent) {
    hide();
    swallowClick = false;
    if (e.button !== 0) return;
    const label = labelAt(e.target);
    if (!label) return;
    startX = e.clientX;
    startY = e.clientY;
    timer = setTimeout(() => show(label.el, label.en), LONG_PRESS_MS);
  }

  function onMove(e: PointerEvent) {
    if (timer === null) return;
    if (Math.hypot(e.clientX - startX, e.clientY - startY) > MOVE_CANCEL_PX) hide();
  }

  function onClick(e: MouseEvent) {
    if (!swallowClick) return;
    swallowClick = false;
    e.preventDefault();
    e.stopPropagation();
  }

  function onContextMenu(e: Event) {
    if (timer !== null || bubble !== null) e.preventDefault();
  }

  const opts = { capture: true };
  document.addEventListener("pointerdown", onDown, opts);
  document.addEventListener("pointermove", onMove, opts);
  document.addEventListener("pointerup", hide, opts);
  document.addEventListener("pointercancel", hide, opts);
  document.addEventListener("click", onClick, opts);
  document.addEventListener("contextmenu", onContextMenu, opts);
  return () => {
    hide();
    document.removeEventListener("pointerdown", onDown, opts);
    document.removeEventListener("pointermove", onMove, opts);
    document.removeEventListener("pointerup", hide, opts);
    document.removeEventListener("pointercancel", hide, opts);
    document.removeEventListener("click", onClick, opts);
    document.removeEventListener("contextmenu", onContextMenu, opts);
  };
}
