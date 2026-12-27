// A tapped word says it is being added, and says when that failed (tunatale-v7c4.3).
import { describe, it, expect, vi } from "vitest";
import { renderHovered as render } from "../test/hoverWords";
import WordSpan from "./WordSpan.svelte";
import { makeWordToken } from "../test/factories";

const word = makeWordToken({ surface: "haya", lemma: "haya", active_state: "unknown" });

function show(status: "adding" | "failed" | null) {
  return render(WordSpan, {
    props: {
      word,
      onWordClick: vi.fn(),
      onStartPhrase: vi.fn(),
      onCloze: vi.fn(),
      tooltipActions: { onIgnoreLemma: vi.fn(), wordAddStatus: () => status },
    },
  });
}

describe("WordSpan while its card is being added", () => {
  it("marks the word and puts Adding… where the buttons were", () => {
    const { container, queryAllByRole, getByRole } = show("adding");
    const el = container.querySelector(".word")!;
    expect(el.classList.contains("word-adding")).toBe(true);
    expect(el.getAttribute("aria-busy")).toBe("true");
    expect(getByRole("status").textContent).toBe("Adding…");
    // The word itself is the only button left.
    expect(queryAllByRole("button")).toEqual([el]);
  });

  it("marks a failure and offers the button again", () => {
    const { container, getByRole } = show("failed");
    const el = container.querySelector(".word")!;
    expect(el.classList.contains("word-add-failed")).toBe(true);
    expect(el.hasAttribute("aria-busy")).toBe(false);
    expect(getByRole("status").textContent).toBe("Not added. Try again.");
    expect(getByRole("button", { name: "Start learning" })).toBeTruthy();
  });

  it("says nothing about a word nobody tapped", () => {
    const { container, queryByRole } = show(null);
    expect(container.querySelector(".word-adding, .word-add-failed")).toBeNull();
    expect(queryByRole("status")).toBeNull();
  });
});
