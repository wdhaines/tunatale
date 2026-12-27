/**
 * MasteryLine: while the transcript is loading it holds its space (tunatale-9k7j).
 *
 * The line sits above the lesson player. Rendering nothing until the transcript
 * arrived and then three lines at once shoved every player control down ~45px,
 * so a tap aimed at Repeat landed on Play. The geometry itself is asserted in
 * Playwright (lesson-header-layout.spec.ts); jsdom has no layout, so these
 * tests pin only WHAT renders in each state.
 */
import { describe, it, expect, vi } from "vitest";
import { fireEvent } from "@testing-library/svelte";
import { renderHovered as render } from "../../test/hoverWords";
import MasteryLine from "./MasteryLine.svelte";
import { makeWordToken } from "../../test/factories";
import type { TranscriptData } from "#lib/api.js";

function transcript(): TranscriptData {
  return {
    lesson_id: "l1",
    key_phrases: [],
    dialogue_lines: [
      { words: [makeWordToken({ lemma: "dan", active_state: "new", progress: 0 })] },
    ],
  } as unknown as TranscriptData;
}

describe("MasteryLine", () => {
  it("reserves its space with a shimmering placeholder while loading", () => {
    const { container } = render(MasteryLine, { props: { transcript: null, loading: true } });
    const placeholder = container.querySelector(".mastery-placeholder");
    expect(placeholder).not.toBeNull();
    expect(placeholder!.getAttribute("aria-hidden")).toBe("true");
    // Same markup as the real line, so the same CSS gives the same height.
    expect(placeholder!.querySelector(".mastery-line")).not.toBeNull();
    expect(placeholder!.querySelectorAll(".mastery-sides .side-label")).toHaveLength(2);
  });

  it("keeps the space, blank, when the load failed and something else says so", () => {
    const { container } = render(MasteryLine, { props: { transcript: null, loading: false } });
    expect(container.querySelector(".mastery-placeholder.blank")).not.toBeNull();
    expect(container.querySelector("[role=alert]")).toBeNull();
  });

  it("says the failure itself where it is the only one to, with a retry", async () => {
    const onretry = vi.fn();
    const { container, getByRole } = render(MasteryLine, {
      props: { transcript: null, loading: false, onretry },
    });
    expect(getByRole("alert").textContent).toContain("Couldn't load the word marks.");
    // One first line, not two: the message stands in it, and the bars stay held.
    expect(container.querySelectorAll(".mastery-line")).toHaveLength(1);
    expect(container.querySelectorAll(".mastery-sides .side-label")).toHaveLength(2);
    await fireEvent.click(getByRole("button", { name: "Retry" }));
    expect(onretry).toHaveBeenCalledOnce();
  });

  it("shows the real line, not the placeholder, once the transcript is there", () => {
    const { container } = render(MasteryLine, {
      props: { transcript: transcript(), loading: true },
    });
    expect(container.querySelector(".mastery-placeholder")).toBeNull();
    expect(container.querySelector(".mastery-line")?.textContent).toContain("known");
  });
});
