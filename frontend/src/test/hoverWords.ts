/**
 * `render`, with the pointer over every word, the ones drawn later included.
 *
 * A word's popover is drawn only while the word is open, hovered or focused (tunatale-xnv9.18), so a
 * test about what a popover HOLDS renders with this. A test about when it opens uses plain `render`.
 */
import { flushSync } from "svelte";
import { fireEvent, render } from "@testing-library/svelte";

export const renderHovered = ((...args: Parameters<typeof render>) => {
  const result = render(...args);
  const hovered = new WeakSet<Element>();
  const hoverNew = () =>
    flushSync(() => {
      for (const word of result.container.querySelectorAll(".tt-wrap")) {
        if (hovered.has(word)) continue;
        hovered.add(word);
        void fireEvent.pointerEnter(word);
      }
    });
  hoverNew();
  new MutationObserver(hoverNew).observe(result.container, { childList: true, subtree: true });
  return result;
}) as typeof render;
