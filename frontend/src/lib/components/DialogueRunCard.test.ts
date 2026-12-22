/**
 * The course page's "Listen to the dialogues" card (tunatale-h0q3.119): screen
 * rows S1-S3 of design-dialogue-runs-2026-12-21.md § 8, with the live Wolff
 * course's shape.
 */
import { describe, it, expect, vi, beforeEach } from "vitest";
import { cleanup, render, screen, fireEvent, waitFor, within } from "@testing-library/svelte";
import type { CurriculumDialogue } from "#lib/api.js";

const mockGoto = vi.fn();
vi.mock("$app/navigation", () => ({ goto: (...a: unknown[]) => mockGoto(...a) }));
vi.mock("#lib/api.js", () => ({
  api: { getCurriculumDialogues: vi.fn(), setDialogueFamiliarity: vi.fn() },
}));

import { api } from "#lib/api.js";
import { dialogueRun } from "#lib/stores/dialogueRun.svelte.js";
import { handsFreePassesPref, handsFreePref } from "#lib/stores/handsFreePref.svelte.js";
import DialogueRunCard from "./DialogueRunCard.svelte";

const list = vi.mocked(api.getCurriculumDialogues);
const save = vi.mocked(api.setDialogueFamiliarity);

const d = (day: number, title: string, over: Partial<CurriculumDialogue> = {}) => ({
  day,
  lesson_id: `l${day}`,
  title,
  learned: true,
  familiarity: "learning" as const,
  seconds: { natural: 60, enunciated: 120, english: 180 },
  ...over,
});
const COURSE: CurriculumDialogue[] = [
  d(1, "Visiting Mr. Abaya (Wolff 1, part 1)"),
  d(2, "Taking Leave (Wolff 1, part 2)"),
  d(13, "Inting Returns a Book (Wolff 1, conversation)"),
  d(14, "Perla Visits the Doctor (Wolff 2, conversation)", { learned: false }),
  d(17, "Looking for a Room", { learned: false }),
];
const atRest = COURSE.slice(0, 3).map((x) => ({ ...x, familiarity: "by_heart" as const }));

async function mount(dialogues = COURSE) {
  list.mockResolvedValue(dialogues);
  const r = render(DialogueRunCard, { props: { curriculumId: "c" } });
  if (dialogues.length > 0) await screen.findByText("Listen to the dialogues");
  else await waitFor(() => expect(list).toHaveBeenCalled());
  return r;
}
const open = () => fireEvent.click(screen.getByRole("button", { name: /Pick one, or set/ }));
const row = (title: RegExp) => screen.getByRole("button", { name: title }).closest(".row")!;

beforeEach(() => {
  localStorage.clear();
  sessionStorage.clear();
  dialogueRun.reset();
  handsFreePref.init();
  handsFreePassesPref.init();
  vi.resetAllMocks();
});

describe("closed", () => {
  it("S1 says how many, how long and where it starts", async () => {
    await mount();
    expect(screen.getByText("4 in this round · 24 min")).toBeTruthy();
    expect(screen.getByText("Starts at Visiting Mr. Abaya")).toBeTruthy();
  });

  it("says which of two dialogues with one name it starts at", async () => {
    await mount([d(1, "Visiting (Wolff 2, part 1)"), d(2, "Visiting (Wolff 2, part 2)")]);
    expect(screen.getByText("Starts at Visiting (Wolff 2, part 1)")).toBeTruthy();
  });

  it("S1 counts only the passes this device plays", async () => {
    localStorage.setItem("handsFreePassesOff", "enunciated,english,role");
    handsFreePassesPref.init();
    await mount();
    expect(screen.getByText("4 in this round · 4 min")).toBeTruthy();
  });

  it("a pass a dialogue does not have takes no time", async () => {
    await mount([d(1, "Short", { seconds: { natural: 61, enunciated: null, english: null } })]);
    expect(screen.getByText("1 in this round · 1 min")).toBeTruthy();
  });

  it("▶ starts the run there, hands-free and playing", async () => {
    handsFreePref.set("repeat");
    await mount();
    await fireEvent.click(screen.getByRole("button", { name: "Play the dialogues" }));
    expect(mockGoto).toHaveBeenCalledWith("/c/c/l/l1");
    expect(dialogueRun.get("c")).toMatchObject({ active: true, round: 0, day: 1, all: false });
    expect(handsFreePref.mode).toBe("on");
    expect(handsFreePref.handoffArmed()).toBe(true);
  });

  it("coming back ends the run and carries on where it stopped", async () => {
    dialogueRun.start("c", { round: 1, day: 13 });
    await mount();
    expect(dialogueRun.get("c").active).toBe(false);
    expect(screen.getByText("Carries on at Inting Returns a Book")).toBeTruthy();
  });

  it("S3 a course with no dialogue has no card", async () => {
    const { container } = await mount([]);
    expect(container.textContent).toBe("");
  });

  it("holds its place while it loads, once this device knows the course has dialogues", async () => {
    list.mockReturnValue(new Promise(() => {}));
    render(DialogueRunCard, { props: { curriculumId: "c" } });
    expect(screen.queryByTestId("dialogues-pending")).toBeNull();
    cleanup();
    await mount();
    cleanup();
    list.mockReturnValue(new Promise(() => {}));
    render(DialogueRunCard, { props: { curriculumId: "c" } });
    expect(screen.getByTestId("dialogues-pending")).toBeTruthy();
  });

  it("says a failed load, and Retry brings the card", async () => {
    list.mockRejectedValueOnce(new Error("offline"));
    render(DialogueRunCard, { props: { curriculumId: "c" } });
    expect((await screen.findByRole("alert")).textContent).toContain(
      "Couldn't load the dialogues.",
    );
    list.mockResolvedValue(COURSE);
    await fireEvent.click(screen.getByRole("button", { name: "Retry" }));
    expect(await screen.findByText("4 in this round · 24 min")).toBeTruthy();
  });
});

describe("opened", () => {
  it("lists the learned ones with their answers, then the new one alone", async () => {
    await mount();
    await open();
    expect(row(/Taking Leave/).textContent).toContain("Wolff 1, part 2 · 6 min");
    expect(row(/Taking Leave/).textContent).toContain("Still learning");
    expect(row(/Perla/).textContent).toContain("Wolff 2, conversation · 6 min · plays last");
    expect(screen.queryByText("Looking for a Room")).toBeNull();
  });

  it("S2 By heart takes it out of the round and mutes its row", async () => {
    await mount();
    await open();
    await fireEvent.click(within(row(/Abaya/) as HTMLElement).getByText(/Still learning/));
    const choices = screen.getByRole("group", { name: "How well do you know this dialogue?" });
    await fireEvent.click(within(choices).getByRole("button", { name: /By heart/ }));
    expect(save).toHaveBeenCalledWith("c", 1, "by_heart");
    expect(screen.getByText("3 in this round · 18 min")).toBeTruthy();
    expect(row(/Abaya/).classList).toContain("resting");
    expect(screen.getByText("Starts at Taking Leave")).toBeTruthy();
  });

  it("a failed save puts the old answer back and says so", async () => {
    save.mockRejectedValue(new Error("offline"));
    await mount();
    await open();
    await fireEvent.click(within(row(/Abaya/) as HTMLElement).getByText(/Still learning/));
    await fireEvent.click(screen.getByRole("button", { name: /By heart/ }));
    expect((await screen.findByRole("alert")).textContent).toContain("Couldn't save that");
    expect(screen.getByText("4 in this round · 24 min")).toBeTruthy();
  });

  it("a second tap on the answer closes its choices", async () => {
    await mount();
    await open();
    const pill = within(row(/Abaya/) as HTMLElement).getByText(/Still learning/);
    await fireEvent.click(pill);
    await fireEvent.click(pill);
    expect(screen.queryByRole("group")).toBeNull();
  });

  it("a title starts there", async () => {
    await mount();
    await open();
    await fireEvent.click(screen.getByRole("button", { name: /Taking Leave/ }));
    expect(mockGoto).toHaveBeenCalledWith("/c/c/l/l2");
    expect(dialogueRun.get("c")).toMatchObject({ active: true, round: 0, day: 2 });
  });

  it("so does the new one's", async () => {
    await mount();
    await open();
    await fireEvent.click(screen.getByRole("button", { name: /Perla/ }));
    expect(mockGoto).toHaveBeenCalledWith("/c/c/l/l14");
  });

  it("the switch leaves the new one out", async () => {
    await mount();
    await open();
    const sw = screen.getByRole("switch", { name: "Play the next new one" });
    expect(sw.getAttribute("aria-checked")).toBe("true");
    await fireEvent.click(sw);
    expect(sw.getAttribute("aria-checked")).toBe("false");
    expect(screen.getByText("3 in this round · 18 min")).toBeTruthy();
    expect(row(/Perla/).textContent).not.toContain("plays last");
  });

  it("with nothing learned there is only the new one, and no switch", async () => {
    await mount(COURSE.map((x) => ({ ...x, learned: false })));
    await open();
    expect(screen.getByText("1 in this round · 6 min")).toBeTruthy();
    expect(screen.queryByRole("switch")).toBeNull();
    expect(screen.queryByText("Tap a title to start there")).toBeNull();
  });
});

describe("S3 all resting", () => {
  it("says so, and Play them all plays them whatever their answers", async () => {
    await mount(atRest);
    expect(screen.getByText("All your dialogues are resting.")).toBeTruthy();
    await fireEvent.click(screen.getByRole("button", { name: "Play them all" }));
    expect(mockGoto).toHaveBeenCalledWith("/c/c/l/l1");
    expect(dialogueRun.get("c")).toMatchObject({ active: true, all: true });
  });

  it("a resting one can still be started by its title", async () => {
    await mount(atRest);
    await open();
    await fireEvent.click(screen.getByRole("button", { name: /Taking Leave/ }));
    expect(dialogueRun.get("c")).toMatchObject({ active: true, round: 0, day: 2, all: false });
  });
});
