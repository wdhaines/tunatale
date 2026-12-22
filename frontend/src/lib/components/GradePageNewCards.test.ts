/**
 * The Grade page on a drill lesson (tunatale-h0q3.116): a row says what its drill asks, a page with nothing to
 * grade shows only what Save adds, and a note says why some cards wait.
 * Design: .beads-tasks/briefs/design-grade-drill-lesson-2026-12-21.md § Step 2, oracle S1-S7.
 */
import { beforeEach, describe, expect, it, vi } from "vitest";
import { fireEvent, render, waitFor, within } from "@testing-library/svelte";
import {
  makeChoiceDrill,
  makeDrillSuggestion,
  makeGradePlan,
  makeGradePlanCard,
} from "../../test/factories";

vi.mock("#lib/api.js", () => ({
  api: { getGradePlan: vi.fn(), saveGrades: vi.fn(), getTranscript: vi.fn() },
}));
vi.mock("#lib/stores/listened.svelte.js", () => ({ listenedStore: { refresh: vi.fn() } }));
vi.mock("#lib/stores/queueStats.svelte.js", () => ({ queueStatsStore: { refresh: vi.fn() } }));

import { api } from "#lib/api.js";
import type { GradePlan } from "#lib/api.js";
import type { PeerSyncResult } from "#lib/api.js";
import { languageStore } from "#lib/stores/language.svelte.js";
import { syncStore } from "#lib/stores/sync.svelte.js";
import GradePage from "./GradePage.svelte";

type Suggestions = GradePlan["suggestions"];

const getPlan = vi.mocked(api.getGradePlan);
const save = vi.mocked(api.saveGrades);

const show = async (
  suggestions: Partial<Suggestions> = {},
  over: Partial<Omit<GradePlan, "suggestions">> = {},
) => {
  const base = makeGradePlan();
  getPlan.mockResolvedValue({
    ...base,
    ...over,
    suggestions: { ...base.suggestions, ...suggestions },
  });
  const view = render(GradePage, {
    props: { contentId: "l1", title: "Practice", backHref: "/c/c1/l/l1" },
  });
  await waitFor(() => expect(document.querySelector('.body[aria-busy="true"]')).toBeNull());
  await waitFor(() => expect(saveButton().disabled).toBe(false));
  return view;
};

const saveButton = () => document.querySelector("button.save") as HTMLButtonElement;
/** The text of each part of a row, one string a line, spaces folded. */
const linesOf = (row: Element) =>
  [...row.querySelectorAll(".what > *")].map((e) => e.textContent!.replace(/\s+/g, " ").trim());
const drillRows = () => [...document.querySelectorAll(".drill-row")];
const note = () => document.querySelector(".budget")?.textContent?.replace(/\s+/g, " ").trim();
const many = (n: number, fits: number, base = "drill-1") =>
  Array.from({ length: n }, (_, i) =>
    makeDrillSuggestion({
      key: `sent:test-01:${base}:${i + 1}`,
      will_create: i < fits,
      drill: {
        kind: "question_answer",
        before: null,
        cue: `Spm ${base.slice(-1)}${i}?`,
        answer: `Svar ${base.slice(-1)}${i}.`,
        english: `eng ${base.slice(-1)}${i}`,
      },
    }),
  );
const word = (key: string, fits: boolean) => ({ key, text: key, gloss: "x", will_create: fits });

beforeEach(() => {
  vi.clearAllMocks();
  localStorage.clear();
  vi.mocked(api.getTranscript).mockResolvedValue({
    lesson_id: "l1",
    key_phrases: [],
    dialogue_lines: [],
  });
  save.mockResolvedValue({
    status: "ok",
    applied: 0,
    created: 0,
    listen_count: 1,
    study_counted: true,
    not_made: [],
  });
});

describe("S1: a row says what its drill asks", () => {
  const TRANSFORMATION = {
    kind: "transformation" as const,
    of: 7,
    cue: "Dette er huset.",
    answer: "Er dette huset?",
    before_cue: "SISTE SPØRSMÅL",
    before: "SISTE SVAR",
  };

  it.each([
    [
      "substitution",
      {},
      ["Say it with the new word. 16 steps", "Han er her. + hun", "→ Hun er her."],
    ],
    [
      "transformation, its first pair and never the worked one",
      TRANSFORMATION,
      ["Change the sentence. 7 steps", "Dette er huset.", "→ Er dette huset?"],
    ],
    [
      "true_false",
      { kind: "true_false" as const, of: 1, cue: "Oslo er i Norge.", answer: "Ja.", before: null },
      ["True or false? 1 step", "Oslo er i Norge.", "→ Ja."],
    ],
    [
      "choice",
      makeChoiceDrill({ of: 5 }),
      ["Fill the gap. 5 steps", "hanhunherder", "Hun er her i dag."],
    ],
    [
      "choice with a question and more than six choices",
      makeChoiceDrill({
        of: 5,
        cue: "Hvem?",
        choices: ["a", "b", "c", "d", "e", "f", "g", "h"],
      }),
      ["Fill the gap. 5 steps", "abcdef+2", "Hvem? Hun er her i dag."],
    ],
  ])("%s", async (_name, drill, lines) => {
    await show({ drills: [makeDrillSuggestion({ drill })] });
    expect(linesOf(drillRows()[0])).toEqual(lines);
  });

  it("titles the row by the lesson's own instruction when it has one", async () => {
    await show({ drills: [makeDrillSuggestion({ instruction: "Ask where." })] });
    expect(linesOf(drillRows()[0])[0]).toBe("Ask where. 16 steps");
  });

  it("marks a choice's blanks in the sentence", async () => {
    await show({ drills: [makeDrillSuggestion({ drill: makeChoiceDrill() })] });
    expect([...drillRows()[0].querySelectorAll("b")].map((b) => b.textContent)).toEqual([
      "Hun",
      "her",
    ]);
  });

  it("puts a question drill's cards under one heading, each with its question, answer and English", async () => {
    const [bare] = many(1, 1, "drill-2");
    bare.drill.english = "";
    const view = await show({ drills: [...many(2, 2), { ...bare, instruction: "Svar kort." }] });
    expect(view.getAllByRole("heading", { level: 2 }).map((h) => h.textContent)).toEqual([
      "Answer the question. 2 cards",
      "Svar kort. 1 card",
    ]);
    expect(drillRows().map(linesOf)).toEqual([
      ["Spm 10?", "→ Svar 10.", "eng 10"],
      ["Spm 11?", "→ Svar 11.", "eng 11"],
      ["Spm 20?", "→ Svar 20."],
    ]);
  });

  it("shows no tab and no range, and Save counts the cards only", async () => {
    const view = await show({ drills: [makeDrillSuggestion()] });
    expect(view.queryByRole("tab")).toBeNull();
    expect(view.queryByRole("group", { name: "Due range" })).toBeNull();
    expect(view.getByText("Nothing to grade yet. This lesson's new cards:")).toBeTruthy();
    expect(view.queryByRole("heading", { name: "Drill cards" })).toBeNull();
    expect(saveButton().textContent).toBe("Save · 1 new card");
    expect(view.getByText("Saving marks this lesson studied.")).toBeTruthy();
    expect(note()).toBeUndefined();
  });

  it("keeps the sections of a lesson that adds words too", async () => {
    const view = await show({ words: [word("hus", true)], drills: [makeDrillSuggestion()] });
    expect(view.getByRole("heading", { name: "Words" })).toBeTruthy();
    expect(view.getByRole("heading", { name: "Drill cards" })).toBeTruthy();
  });
});

describe("S2: a card due past the range keeps the tabs", () => {
  it.each([
    ["later", { later: { recognition: 0, production: 1 } }],
    ["in range", { cards: [makeGradePlanCard({ item_id: 1, text: "hus", gloss: "house" })] }],
  ])("%s", async (_name, over) => {
    const view = await show({ drills: [makeDrillSuggestion()] }, over);
    expect(view.getAllByRole("tab")).toHaveLength(3);
    expect(view.getByRole("group", { name: "Due range" })).toBeTruthy();
    expect(view.queryByText(/^Nothing to grade/)).toBeNull();
  });
});

describe("S3: the day's budget is spent", () => {
  const budget: Suggestions["budget"] = {
    cap: 7,
    left: 0,
    used_by: [
      { kind: "lesson", title: "Where Is He", count: 4 },
      { kind: "labels", title: null, count: 3 },
      { kind: "review", title: null, count: 2 },
      { kind: "other", title: null, count: 1 },
    ],
  };

  it("says who used it, leaves every card off, and a tap adds one", async () => {
    const drills = many(6, 0);
    await show({ drills, budget });
    expect(note()).toBe(
      "Today's 7 new cards are used up. 4 from Where Is He, 3 words for the app's labels, 2 started in Review, " +
        "1 other. These come on their own, a few a day. Tap one to add it now.",
    );
    const buttons = drillRows().map((r) => within(r as HTMLElement).getByRole("button"));
    expect(buttons.map((b) => b.textContent)).toEqual(Array(6).fill("Later"));
    expect(saveButton().textContent).toBe("Mark as studied");
    // The button says it, so the line does not.
    expect(document.body.textContent).not.toContain("Saving marks this lesson studied.");

    await fireEvent.click(buttons[2]);
    expect(saveButton().textContent).toBe("Save · 1 new card");
    await fireEvent.click(saveButton());
    await waitFor(() => expect(save).toHaveBeenCalled());
    expect(save.mock.calls[0][1]).toMatchObject({
      declined: [],
      over_cap: [{ kind: "drill", key: drills[2].key }],
    });
  });

  it("leaves the names out when nothing is on record", async () => {
    await show({ drills: many(2, 0), budget: { cap: 1, left: 0, used_by: [] } });
    expect(note()).toBe(
      "Today's 1 new card is used up. These come on their own, a few a day. Tap one to add it now.",
    );
  });
});

describe("S4: some fit and the rest fold", () => {
  it("shows what fits, and the fold opens the rest in place", async () => {
    const view = await show({ drills: [...many(6, 6), ...many(12, 1, "drill-2")] });
    expect(note()).toMatch(
      /^7 fit today, 11 wait\. The rest come on their own, a few a day\. Tap one/,
    );
    expect(drillRows()).toHaveLength(7);
    const headings = () => view.getAllByRole("heading", { level: 2 }).map((h) => h.textContent);
    const both = ["Answer the question. 6 cards", "Answer the question. 12 cards"];
    expect(headings()).toEqual(both);
    await fireEvent.click(view.getByRole("button", { name: "Show the 11 that wait" }));
    expect(drillRows()).toHaveLength(18);
    expect(headings()).toEqual(both);
    expect(view.queryByRole("button", { name: /^Show the/ })).toBeNull();
  });

  it("three waiting are too few to fold", async () => {
    const view = await show({ drills: many(4, 1) });
    expect(note()).toMatch(/^1 fits today, 3 wait\./);
    expect(drillRows()).toHaveLength(4);
    expect(view.queryByRole("button", { name: /^Show the/ })).toBeNull();
  });
});

describe("S5: a card turned off earlier is not waiting", () => {
  it("shows Off, with no note", async () => {
    const off = makeDrillSuggestion({ will_create: false, turned_off: true });
    const view = await show({ drills: [off] }, { studied: true });
    expect(view.getByRole("button", { name: "Off" })).toBeTruthy();
    expect(note()).toBeUndefined();
    expect(view.getByText("Nothing to grade yet. Cards you can still add:")).toBeTruthy();
    expect(saveButton().textContent).toBe("Save");
  });
});

describe("S6: nothing to add either", () => {
  it.each([
    [4, "Nothing to grade yet. 4 cards from this lesson start in Review."],
    [1, "Nothing to grade yet. 1 card from this lesson starts in Review."],
    [0, "Nothing to grade on this lesson."],
  ])("%i still new", async (waiting_new, text) => {
    const view = await show({}, { studied: true, waiting_new });
    expect(view.getByText(text)).toBeTruthy();
    expect(document.querySelector(".body")).toBeNull();
  });

  it("a plan that fails to refresh after a Save still says so", async () => {
    const view = await show({}, { studied: true });
    getPlan.mockRejectedValue(new Error("down"));
    await fireEvent.click(saveButton());
    expect(await view.findByText("Couldn't load your cards.")).toBeTruthy();
  });
});

describe("S7: words and drill cards both past the budget, with cards to grade", () => {
  it("the note counts both, the fold only the drill cards", async () => {
    const view = await show(
      {
        words: [word("hus", true), word("bil", false), word("katt", false)],
        drills: many(5, 0),
        budget: { cap: 7, left: 1, used_by: [{ kind: "labels", title: null, count: 1 }] },
      },
      { later: { recognition: 1, production: 0 } },
    );
    expect(note()).toBeUndefined(); // the other tabs say nothing of it
    await fireEvent.click(view.getByRole("tab", { name: /New cards/ }));
    expect(note()).toBe(
      "1 fits today, 7 wait. 1 word for the app's labels. " +
        "The drill cards come on their own, a few a day. The words wait for your next Save here.",
    );
    expect(view.getAllByRole("button", { name: "Not today" })).toHaveLength(2); // the words
    expect(view.getByRole("button", { name: "Show the 5 that wait" })).toBeTruthy();
    expect(drillRows()).toHaveLength(0);
    expect(document.querySelectorAll(".add-row")).toHaveLength(3);
  });
});

// tunatale-h0q3.117: the sync brings a waiting drill card; nothing brings a word but another Save.
describe("How the waiting cards get added", () => {
  const SAVE_AGAIN = /Save this lesson again another day to add more\. Tap one to add it now\.$/;
  const waitButtons = () =>
    [...document.querySelectorAll("button.toggle")].map((b) => b.textContent);

  it("words alone wait for a Save", async () => {
    await show({ words: [word("bil", false)] });
    expect(note()).toMatch(SAVE_AGAIN);
    expect(waitButtons()).toEqual(["Not today"]);
  });

  it("with no sync, drill cards wait for a Save too", async () => {
    const available = vi.spyOn(languageStore, "syncAvailable", "get").mockReturnValue(false);
    try {
      await show({ drills: many(2, 0) });
      expect(note()).toMatch(SAVE_AGAIN);
      expect(waitButtons()).toEqual(["Not today", "Not today"]);
    } finally {
      available.mockRestore();
    }
  });
});

// Review 2026-12-21 F2: the sync brings waiting drill cards, so the plan on screen goes stale.
describe("A sync while the page is open", () => {
  const synced = () => syncStore.notify({} as PeerSyncResult);
  const button = (text: string) =>
    within(drillRows().find((r) => r.textContent!.includes(text)) as HTMLElement).getByRole(
      "button",
    );

  it("reads the plan again, and every choice stays as the learner left it", async () => {
    const base = makeGradePlan();
    const [a, b, c] = many(3, 2); // a and b fit, c waits
    await show({ drills: [a, b, c] });
    await fireEvent.click(button("Spm 10?")); // a off
    await fireEvent.click(button("Spm 12?")); // c on
    // The sync put b in the deck and took the last of the budget; c fits none the better.
    getPlan.mockResolvedValue({
      ...base,
      suggestions: { ...base.suggestions, drills: [{ ...a, will_create: false }, c] },
    });
    synced();
    await waitFor(() => expect(drillRows()).toHaveLength(2));
    expect(button("Spm 10?").textContent).not.toBe("Add ✓");
    expect(button("Spm 12?").textContent).toBe("Add ✓");
    expect(saveButton().textContent).toBe("Save · 1 new card");
  });

  it("a sync from before the page opened asks for nothing", async () => {
    synced();
    await show({ drills: many(1, 1) });
    expect(getPlan).toHaveBeenCalledTimes(1);
  });
});
