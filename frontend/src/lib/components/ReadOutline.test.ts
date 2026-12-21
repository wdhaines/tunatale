import { describe, expect, it, vi } from "vitest";
import { render } from "@testing-library/svelte";
import type { Cue } from "#lib/api.js";
import { englishFor } from "#lib/i18n/labelReveal.js";
import type { ReadTab } from "#lib/reading/readTabs.js";
import ReadOutline from "./ReadOutline.svelte";

const model = { index: 2, role: "model", text: "Nia siya dinhi." } as Cue;

describe("ReadOutline (tunatale-h0q3.82)", () => {
  it.each([
    ["Nîa siyá dínhi.", "Nîa siyá dínhi."],
    [undefined, "Nia siya dinhi."], // no written spelling: as spoken
  ])("names a drill by its model's spelling %s", (written, shown) => {
    const drill = {
      opener: model,
      note: "",
      model: { ...model, written },
      label: "x",
      examples: [],
      start: null,
      steps: [],
    };
    const tabs: ReadTab[] = [{ id: "drill-1", kind: "story_drill", label: "Drill 1", drill }];
    const { container } = render(ReadOutline, {
      props: {
        tabs,
        keyPhraseCount: null,
        dialogueLineCount: null,
        ruleDrill: null,
        onopen: vi.fn(),
      },
    });
    expect(container.querySelector(".ceb")!.textContent).toBe(shown);
  });

  it.each([
    ["A short word moves up.", ["Tubaga ang pangutana.", "A short word moves up."]],
    ["", ["Tubaga ang pangutana."]],
  ])("writes the instruction as said, then the hint %j (tunatale-h0q3.16)", (note, shown) => {
    const opener = {
      index: 1,
      role: "narrator",
      text: "Tubaga ang pangutana.",
      english: "Answer the question.",
    } as Cue;
    const drill = {
      opener,
      note,
      model: null,
      label: opener.text,
      examples: [],
      start: null,
      steps: [],
    };
    const tabs: ReadTab[] = [{ id: "drill-1", kind: "story_drill", label: "Drill 1", drill }];
    const { container } = render(ReadOutline, {
      props: {
        tabs,
        keyPhraseCount: null,
        dialogueLineCount: null,
        ruleDrill: null,
        onopen: vi.fn(),
      },
    });
    expect([...container.querySelectorAll(".note")].map((el) => el.textContent)).toEqual(shown);
    expect(englishFor("Tubaga ang pangutana.")).toBe("Answer the question.");
  });
});
