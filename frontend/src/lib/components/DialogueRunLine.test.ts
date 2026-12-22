/** Listen's line in a dialogues-only run (tunatale-h0q3.120). */
import { describe, it, expect, vi, beforeEach } from "vitest";
import { render, fireEvent, screen } from "@testing-library/svelte";
import type { CurriculumDialogue } from "#lib/api.js";

vi.mock("#lib/api.js", () => ({ api: { getCurriculumDialogues: vi.fn() } }));
import { api } from "#lib/api.js";
import { dialogueRun } from "#lib/stores/dialogueRun.svelte.js";
import DialogueRunLine from "./DialogueRunLine.svelte";

const d = (day: number, title: string, familiarity: CurriculumDialogue["familiarity"]) => ({
  day,
  lesson_id: `l${day}`,
  title,
  learned: true,
  familiarity,
  seconds: { natural: 60, enunciated: null, english: null },
});

async function mount(dialogues: CurriculumDialogue[], round: number, day: number) {
  vi.mocked(api.getCurriculumDialogues).mockResolvedValue(dialogues);
  await dialogueRun.load("c");
  const onPlayEverything = vi.fn();
  const { container } = render(DialogueRunLine, {
    props: { curriculumId: "c", place: { round, day }, onPlayEverything },
  });
  const text = (sel: string) => container.querySelector(sel)?.textContent ?? null;
  return { onPlayEverything, line: () => [text("b"), text("small")] };
}

beforeEach(() => {
  localStorage.clear();
  dialogueRun.reset();
});

describe("the line", () => {
  const COURSE = [
    d(1, "Visiting", "by_heart"),
    d(2, "Taking Leave (part 2)", "learning"),
    d(3, "Book", "learning"),
  ];

  it("says where in the round, and what is next", async () => {
    const { line } = await mount(COURSE, 0, 2);
    expect(line()).toEqual(["Dialogues · 1 of 2", "Next: Book"]);
  });
  it("gives no count to a dialogue outside the round", async () => {
    const { line } = await mount(COURSE, 0, 1);
    expect(line()).toEqual(["Dialogues", "Next: Taking Leave"]);
  });
  it("keeps the bracket of a name two dialogues share", async () => {
    const parts = ["Visiting (Wolff 2, part 1)", "Visiting (Wolff 2, part 2)"];
    const { line } = await mount(
      parts.map((title, i) => d(i + 1, title, "learning")),
      0,
      1,
    );
    expect(line()).toEqual(["Dialogues · 1 of 2", "Next: Visiting (Wolff 2, part 2)"]);
  });
  it("names nothing next when everything rests", async () => {
    const { line } = await mount([COURSE[0]], 0, 1);
    expect(line()).toEqual(["Dialogues", null]);
  });
  it("Play everything asks the page to end the run", async () => {
    const { onPlayEverything } = await mount(COURSE, 0, 2);
    await fireEvent.click(screen.getByRole("button", { name: "Play everything" }));
    expect(onPlayEverything).toHaveBeenCalledTimes(1);
  });
});
