/**
 * The Grade page (tunatale-5i1p.3): one lesson's cards due within a range,
 * nothing pre-graded, Save sends only what was tapped.
 * Design: .beads-tasks/briefs/design-grade-page-2026-11.md § The page.
 */
import { beforeEach, describe, expect, it, vi } from "vitest";
import { fireEvent, render, waitFor, within } from "@testing-library/svelte";
import {
  NO_EXERCISE,
  makeChoiceDrill,
  makeDrillSuggestion,
  makeGradePlan,
  makeGradePlanCard,
  makeQuestionDrill,
  makeWordToken,
} from "../../test/factories";

vi.mock("#lib/api.js", () => ({
  api: {
    getGradePlan: vi.fn(),
    saveGrades: vi.fn(),
    getTranscript: vi.fn(),
    setDialogueFamiliarity: vi.fn(),
  },
}));
vi.mock("#lib/stores/listened.svelte.js", () => ({ listenedStore: { refresh: vi.fn() } }));
vi.mock("#lib/stores/queueStats.svelte.js", () => ({ queueStatsStore: { refresh: vi.fn() } }));

import { api } from "#lib/api.js";
import { listenedStore } from "#lib/stores/listened.svelte.js";
import { queueStatsStore } from "#lib/stores/queueStats.svelte.js";
import { gradeRangePref } from "#lib/stores/gradeRangePref.svelte.js";
import GradePage from "./GradePage.svelte";
import type { MessageKey } from "#lib/i18n/i18n.svelte.js";
import { registerCatalog, setLocale, setSwitched } from "#lib/i18n/i18n.svelte.js";

const getPlan = vi.mocked(api.getGradePlan);
const save = vi.mocked(api.saveGrades);
const getTranscript = vi.mocked(api.getTranscript);

const noUse = { cap: 7, left: 7, used_by: [] };
const today = new Date().toISOString();
const inDays = (n: number) => new Date(Date.now() + n * 86_400_000).toISOString();

const word = makeGradePlanCard({ item_id: 1, text: "búntag", gloss: "morning", due_at: today });
const ahead = makeGradePlanCard({
  item_id: 2,
  text: "dínhi",
  gloss: "here",
  due_at: inDays(2),
  grade_class: "ahead",
});
const say = makeGradePlanCard({
  item_id: 3,
  direction: "production",
  text: "Nia",
  gloss: "is here",
  due_at: today,
});

const plan = (over = {}) =>
  makeGradePlan({
    cards: [word, ahead, say],
    later: { recognition: 4, production: 0 },
    ...over,
  });

const transcript = {
  lesson_id: "l1",
  key_phrases: [],
  dialogue_lines: [
    {
      role: "male-1",
      words: [
        makeWordToken({ surface: "Nia", srs_item_id: 3 }),
        makeWordToken({ surface: "mi", srs_item_id: 4 }),
      ],
    },
  ],
};

const ok = {
  status: "ok",
  applied: 0,
  created: 0,
  listen_count: 1,
  study_counted: true,
  not_made: [],
};

function renderPage() {
  return render(GradePage, {
    props: { contentId: "l1", title: "Wolff 1", backHref: "/c/c1/l/l1" },
  });
}

async function ready() {
  const view = renderPage();
  await view.findByText("búntag");
  return view;
}

function rowOf(text: string): HTMLElement {
  return document.querySelector(`[data-row-text="${text}"]`) as HTMLElement;
}

beforeEach(() => {
  vi.clearAllMocks();
  localStorage.clear();
  gradeRangePref.set(3);
  localStorage.clear();
  getPlan.mockResolvedValue(plan());
  getTranscript.mockResolvedValue(transcript);
  save.mockResolvedValue(ok);
});

describe("GradePage — loading and the range", () => {
  it("reads the plan at the remembered range, three days by default", async () => {
    await ready();
    expect(getPlan).toHaveBeenCalledWith("l1", 3);
    expect(document.querySelector('[data-range="3"]')?.getAttribute("aria-pressed")).toBe("true");
  });

  it("a range chip refetches at that range and is remembered", async () => {
    const view = await ready();
    await fireEvent.click(view.getByRole("button", { name: "7 days" }));
    await waitFor(() => expect(getPlan).toHaveBeenLastCalledWith("l1", 7));
    expect(gradeRangePref.value).toBe(7);
    await fireEvent.click(view.getByRole("button", { name: "all" }));
    await waitFor(() => expect(getPlan).toHaveBeenLastCalledWith("l1", null));
    expect(view.getByTestId("range-value").textContent).toBe("all");
  });

  it("a slower response for a range since replaced does not win", async () => {
    const view = await ready();
    let late: (p: ReturnType<typeof plan>) => void = () => {};
    getPlan.mockImplementationOnce(() => new Promise((resolve) => (late = resolve)));
    await fireEvent.click(view.getByRole("button", { name: "7 days" }));
    getPlan.mockResolvedValueOnce(plan({ cards: [ahead] }));
    await fireEvent.click(view.getByRole("button", { name: "all" }));
    await waitFor(() => expect(view.queryByText("búntag")).toBeNull());
    late(plan());
    await new Promise((r) => setTimeout(r, 0));
    expect(view.queryByText("búntag")).toBeNull();
  });

  it("− and + move the range one day", async () => {
    const view = await ready();
    await fireEvent.click(view.getByRole("button", { name: "One day more" }));
    await waitFor(() => expect(getPlan).toHaveBeenLastCalledWith("l1", 4));
    expect(view.getByTestId("range-value").textContent).toBe("4 d");
    await fireEvent.click(view.getByRole("button", { name: "One day less" }));
    await fireEvent.click(view.getByRole("button", { name: "One day less" }));
    await waitFor(() => expect(getPlan).toHaveBeenLastCalledWith("l1", 2));
  });

  it("says how many more are due past the range", async () => {
    const view = await ready();
    expect(view.getByText("4 more due later. Widen the range to see them.")).toBeTruthy();
  });

  it("holds four rows and counts nothing until the plan lands", () => {
    getPlan.mockReturnValue(new Promise(() => {}));
    const view = renderPage();
    expect(view.container.querySelectorAll(".body .row .sk").length).toBeGreaterThan(4);
    expect(view.container.querySelector(".tabs")!.textContent).not.toMatch(/\d/);
    const save = view.getByRole("button", { name: "Save" }) as HTMLButtonElement;
    expect(save.disabled).toBe(true);
  });

  it("says the plan failed, and Retry brings it", async () => {
    getPlan.mockRejectedValueOnce(new Error("boom"));
    const view = renderPage();
    expect(await view.findByText("Couldn't load your cards.")).toBeTruthy();
    expect(view.container.querySelector(".tabs")!.textContent).not.toMatch(/\d/);
    await fireEvent.click(view.getByRole("button", { name: "Retry" }));
    expect(await view.findByText("búntag")).toBeTruthy();
    expect(view.queryByRole("alert")).toBeNull();
  });

  it("dims the old range's rows while a new range loads; a failure of a range since left is ignored", async () => {
    const view = await ready();
    let fail!: (e: Error) => void;
    getPlan.mockReturnValueOnce(new Promise((_, reject) => (fail = reject)));
    await fireEvent.click(view.getByRole("button", { name: "now" }));
    expect(view.container.querySelector(".body.updating")).toBeTruthy();
    getPlan.mockResolvedValue(plan());
    await fireEvent.click(view.getByRole("button", { name: "all" }));
    await waitFor(() => expect(view.container.querySelector(".body.updating")).toBeNull());
    fail(new Error("late"));
    await new Promise((r) => setTimeout(r, 0));
    expect(view.queryByRole("alert")).toBeNull();
  });

  it("a transcript failure only costs Say it its line context", async () => {
    getTranscript.mockRejectedValueOnce(new Error("no transcript"));
    const view = await ready();
    await fireEvent.click(view.getByRole("tab", { name: /Say it/ }));
    expect(rowOf("Nia").querySelector(".hidden-word")).toBeTruthy();
    expect(view.queryByText("no transcript")).toBeNull();
  });

  it("an empty range says so", async () => {
    getPlan.mockResolvedValue(plan({ cards: [], later: { recognition: 1, production: 0 } }));
    const view = renderPage();
    expect(await view.findByText("Nothing due in this range.")).toBeTruthy();
  });
});

describe("GradePage — Understand", () => {
  it("lists recognition rows only, soonest first, with their due tags", async () => {
    const view = await ready();
    const rows = [...document.querySelectorAll("[data-row-text]")].map((r) =>
      r.getAttribute("data-row-text"),
    );
    expect(rows).toEqual(["búntag", "dínhi"]);
    expect(within(rowOf("búntag")).getByText("today")).toBeTruthy();
    expect(within(rowOf("dínhi")).getByText("in 2d")).toBeTruthy();
    expect(view.getByRole("tab", { name: "Understand · 2" })).toBeTruthy();
    expect(view.getByRole("tab", { name: "Say it · 1" })).toBeTruthy();
  });

  it("hides the meaning behind the same short placeholder until it is tapped", async () => {
    // Owner, 2026-11-21: a blur of the real text gives away its length; every hidden
    // answer blurs one fixed stand-in, whatever its length, and the text is not in the page.
    await ready();
    const gloss = within(rowOf("búntag")).getByRole("button", { name: "Show the meaning" });
    expect(gloss.textContent).toBe("xxxxx xxxx");
    expect(gloss.classList.contains("veiled")).toBe(true); // blurred: the owner wants the blur kept
    expect(rowOf("búntag").textContent).not.toContain("morning");
    expect(
      within(rowOf("dínhi")).getByRole("button", { name: "Show the meaning" }).textContent,
    ).toBe("xxxxx xxxx");
    await fireEvent.click(gloss);
    expect(gloss.textContent).toBe("morning");
    expect(gloss.classList.contains("veiled")).toBe(false);
  });

  it("nothing is graded until tapped, and tapping the chosen grade clears it", async () => {
    const view = await ready();
    const good = within(rowOf("búntag")).getByRole("button", { name: "Good" });
    expect(good.getAttribute("aria-pressed")).toBe("false");
    expect(view.getByRole("button", { name: /^Save/ }).textContent).toContain("0 grades");
    await fireEvent.click(good);
    expect(good.getAttribute("aria-pressed")).toBe("true");
    expect(view.getByRole("button", { name: /^Save/ }).textContent).toContain("1 grade ");
    await fireEvent.click(good);
    expect(good.getAttribute("aria-pressed")).toBe("false");
  });
});

describe("GradePage — Say it", () => {
  it("shows the card's line with it hidden; a tap reveals it and offers the grades", async () => {
    const view = await ready();
    await fireEvent.click(view.getByRole("tab", { name: /Say it/ }));
    const row = rowOf("Nia");
    expect(row.textContent).toContain("mi");
    expect(within(row).queryByRole("group", { name: "Grade" })).toBeNull();
    const hidden = within(row).getByRole("button", { name: "Show the hidden word" });
    expect(hidden.classList.contains("shown")).toBe(false);
    expect(hidden.textContent).toBe("xxxxx xxxx");
    await fireEvent.click(hidden);
    expect(hidden.classList.contains("shown")).toBe(true);
    expect(hidden.textContent).not.toBe("xxxxx xxxx");
    await fireEvent.click(within(row).getByRole("button", { name: "Hard" }));
    expect(within(row).getByRole("button", { name: "Hard" }).getAttribute("aria-pressed")).toBe(
      "true",
    );
    expect(row.textContent).toContain("is here");
  });

  it("draws the line in its sentence card's spelling, Wolff's marks and all (tunatale-sdhu)", async () => {
    getPlan.mockResolvedValue(plan({ line_spellings: { "Nia mi": "Nîa mi" } }));
    const view = await ready();
    await fireEvent.click(view.getByRole("tab", { name: /Say it/ }));
    const row = rowOf("Nia");
    const hidden = within(row).getByRole("button", { name: "Show the hidden word" });
    await fireEvent.click(hidden);
    expect(hidden.textContent).toBe("Nîa");
    expect(row.textContent).not.toContain("Nia");
  });

  it("blurs the English until it is tapped, without revealing the word", async () => {
    const view = await ready();
    await fireEvent.click(view.getByRole("tab", { name: /Say it/ }));
    const row = rowOf("Nia");
    const english = within(row).getByRole("button", { name: "Show the English" });
    expect(english.textContent).toBe("xxxxx xxxx");
    expect(row.textContent).not.toContain("is here");
    await fireEvent.click(english);
    expect(english.textContent).toContain("is here");
    expect(
      within(row).getByRole("button", { name: "Show the hidden word" }).classList.contains("shown"),
    ).toBe(false);
    expect(within(row).queryByRole("group", { name: "Grade" })).toBeNull();
  });

  it("revealing the hidden word also shows the English", async () => {
    const view = await ready();
    await fireEvent.click(view.getByRole("tab", { name: /Say it/ }));
    const row = rowOf("Nia");
    const english = within(row).queryByRole("button", { name: "Show the English" });
    expect(english?.textContent).toBe("xxxxx xxxx");
    await fireEvent.click(within(row).getByRole("button", { name: "Show the hidden word" }));
    expect(english?.textContent).toContain("is here");
  });

  it("shows a drill card's prompt above its hidden answer", async () => {
    const drill = {
      kind: "substitution" as const,
      step: 1,
      of: 16,
      cue: "sila",
      answer: "Nia sila dinhi.",
      english: "They are here.",
      before: "Nia siya dinhi.",
      before_cue: null,
      answer_audio_url: null,
      before_audio_url: null,
      before_cue_audio_url: null,
      ...NO_EXERCISE,
      cue_audio_url: null,
    };
    getPlan.mockResolvedValue(
      plan({
        cards: [
          word,
          makeGradePlanCard({
            item_id: 8,
            kind: "drill",
            direction: "production",
            text: "Nia sila dinhi.",
            drill,
          }),
        ],
      }),
    );
    const view = await ready();
    await fireEvent.click(view.getByRole("tab", { name: /Say it/ }));
    const row = rowOf("Nia sila dinhi.");
    expect([...row.querySelectorAll(".prompt")].map((p) => p.textContent)).toEqual([
      "Nia siya dinhi.",
      "+ sila",
    ]);
    expect(row.querySelector(".step")?.textContent).toBe("step 1 of 16");
    expect(row.querySelector(".english")?.textContent).toBe("xxxxx xxxx");
    await fireEvent.click(within(row).getByRole("button", { name: "Show the English" }));
    expect(row.querySelector(".english")?.textContent).toBe("They are here.");
  });

  it("shows a drill's prompt English with the answer's English, only once it is shown", async () => {
    // tunatale-h0q3.79 (owner, 2026-12-06): the sentence before, then the cue's gloss.
    const drill = {
      kind: "substitution" as const,
      step: 6,
      of: 6,
      cue: "ganiha",
      answer: "Migawas ko ganiha.",
      english: "I went out earlier today.",
      before: "Mogawas ko unya.",
      before_cue: null,
      answer_audio_url: null,
      before_audio_url: null,
      before_cue_audio_url: null,
      ...NO_EXERCISE,
      before_english: "I'll go out later.",
      cue_english: "earlier today",
      cue_audio_url: null,
    };
    getPlan.mockResolvedValue(
      plan({
        cards: [
          word,
          makeGradePlanCard({
            item_id: 8,
            kind: "drill",
            direction: "production",
            text: "Migawas ko ganiha.",
            drill,
          }),
        ],
      }),
    );
    const view = await ready();
    await fireEvent.click(view.getByRole("tab", { name: /Say it/ }));
    const row = rowOf("Migawas ko ganiha.");
    expect(row.querySelector(".prompt-english")).toBeNull();
    expect(row.textContent).not.toContain("earlier today");
    await fireEvent.click(within(row).getByRole("button", { name: "Show the English" }));
    expect([...row.querySelectorAll(".prompt-english > span")].map((p) => p.textContent)).toEqual([
      "Mogawas ko unya.",
      "I'll go out later.",
      "+ ganiha",
      "earlier today",
    ]);
  });

  it("a choice step: picture, who, choices, the sentence with gaps; the answer marked once shown", async () => {
    // tunatale-h0q3.83, as mocked (tt-grade): the gaps are elements, the hidden words stay hidden.
    getPlan.mockResolvedValue(
      plan({
        cards: [
          word,
          makeGradePlanCard({
            item_id: 30,
            kind: "drill",
            direction: "production",
            text: "Hun er her i dag.",
            drill: makeChoiceDrill(),
          }),
          makeGradePlanCard({
            item_id: 31,
            kind: "drill",
            direction: "production",
            text: "Nei.",
            drill: makeQuestionDrill(),
          }),
        ],
      }),
    );
    const view = await ready();
    await fireEvent.click(view.getByRole("tab", { name: /Say it/ }));
    const row = rowOf("Hun er her i dag.");
    expect(row.querySelector(".step")?.textContent).toBe("step 1 of 3");
    expect(row.querySelector("img.lineart")?.getAttribute("src")).toBe(
      "/api/srs/media/ex-picture.png",
    );
    expect(row.querySelector(".who")?.textContent).toBe("C → A");
    expect([...row.querySelectorAll(".choice")].map((c) => c.textContent)).toEqual([
      "han",
      "hun",
      "her",
      "der",
    ]);
    const say = row.querySelector(".say")!;
    expect(say.querySelectorAll(".gap")).toHaveLength(2);
    // tunatale-5i1p.15 (owner, 2026-12-04: "Clicking on underlines to answer is less
    // intuitive than clicking on blurs"): a gap is the sentence rows' blurred stand-in.
    for (const gap of say.querySelectorAll(".gap")) {
      expect(gap.classList.contains("hidden-word")).toBe(true);
      expect(gap.textContent).toBe("xxxxx xxxx");
    }
    expect(say.textContent!.replace(/\s+/g, " ").trim()).toBe("xxxxx xxxx er xxxxx xxxx i dag.");
    expect(row.querySelector("mark")).toBeNull();
    expect(row.querySelector(".also")).toBeNull();
    expect(row.querySelector(".row-grades")).toBeNull();

    // Any gap opens the answer: each hidden word marked in place, then "also".
    await fireEvent.click(within(row).getAllByRole("button", { name: "Show the hidden word" })[1]);
    expect(say.querySelector(".gap")).toBeNull();
    expect([...say.querySelectorAll("mark.cloze-answer")].map((m) => m.textContent)).toEqual([
      "Hun",
      "her",
    ]);
    expect(say.textContent!.replace(/\s+/g, " ").trim()).toBe("Hun er her i dag.");
    expect(row.querySelector(".also")?.textContent).toBe("also der");
    expect(row.querySelector(".english")?.textContent).toBe("She is here today.");
    expect(row.querySelector(".row-grades")).not.toBeNull();

    // A question: prompted above the choices, its whole answer one gap; no picture, no who.
    const q = rowOf("Nei.");
    expect(q.querySelector(".prompt")?.textContent).toBe("Er han her?");
    expect(q.querySelectorAll(".say .gap")).toHaveLength(1);
    expect(q.querySelector("img")).toBeNull();
    expect(q.querySelector(".who")).toBeNull();
    expect(q.textContent).not.toContain("Nei.");
  });

  it("a whole line hidden shows its cue above it, and with no cue its English openly", async () => {
    // Owner, 2026-11-21: "Full sentences need a cue or they're impossible."
    getPlan.mockResolvedValue(
      plan({
        cards: [
          word,
          makeGradePlanCard({
            item_id: 20,
            kind: "sentence",
            direction: "production",
            text: "Maáyong búntag.",
            gloss: "Good morning.",
            cue: { speaker: "Inday", text: "Maáyo." },
          }),
          makeGradePlanCard({
            item_id: 21,
            kind: "sentence",
            direction: "production",
            // Not "Maáyo.": a row whose sentence is another row's cue waits (tunatale-o1ta).
            text: "Dayón lang.",
            gloss: "Come on in.",
          }),
        ],
      }),
    );
    const view = await ready();
    await fireEvent.click(view.getByRole("tab", { name: /Say it/ }));
    const cued = rowOf("Maáyong búntag.");
    expect(cued.querySelector(".prompt")?.textContent).toBe("Inday: Maáyo.");
    expect(within(cued).getByRole("button", { name: "Show the English" }).textContent).toBe(
      "xxxxx xxxx",
    );
    const opener = rowOf("Dayón lang.");
    expect(opener.querySelector(".english")?.textContent).toBe("Come on in.");
    expect(within(opener).getByRole("button", { name: "Show the hidden word" }).textContent).toBe(
      "xxxxx xxxx",
    );
  });

  it("shows one blank of a sentence a day: the others wait, and no row carries another's veil", async () => {
    // tunatale-o1ta (owner, 2026-12-10): related rows gave answers away, and a sentence with
    // several blurred blanks could not be unblurred. Rule A: one row per sentence and its cue.
    const text = "Mag-uná lang ko níya.";
    const blank = (item_id: number, blank_start: number, blank_end: number) =>
      makeGradePlanCard({
        item_id,
        kind: "sentence",
        direction: "production",
        text,
        gloss: "Good-by.",
        line_key: "L9",
        blank_start,
        blank_end,
      });
    getPlan.mockResolvedValue(plan({ cards: [word, blank(30, 0, 7), blank(31, 16, 20)] }));
    const view = await ready();
    await fireEvent.click(view.getByRole("tab", { name: "Say it · 1" }));
    const rows = document.querySelectorAll<HTMLElement>(`[data-row-text="${text}"]`);
    expect(rows).toHaveLength(1);
    const said = rows[0].querySelector(".say")!.textContent!;
    expect(said).toContain("lang ko níya."); // the other blank's answer shows: its row waits
    expect(said).not.toContain("Mag-uná");
    expect(rows[0].querySelectorAll(".hidden-word")).toHaveLength(1);
    expect(
      view.getByText("1 more waits for another day: a row above shows its answer."),
    ).toBeTruthy();
    await fireEvent.click(view.getByRole("tab", { name: /Understand/ }));
    expect(view.queryByText(/waits? for another day/)).toBeNull();
  });

  it("a row with no English has no English chip to tap", async () => {
    // A drill step the lesson gives no English (h0q3.63): a chip would reveal nothing.
    getPlan.mockResolvedValue(
      plan({
        cards: [
          word,
          makeGradePlanCard({
            item_id: 22,
            kind: "sentence",
            direction: "production",
            text: "Nia sila dinhi.",
            gloss: "",
            cue: { speaker: "Inday", text: "Nia siya dinhi." },
          }),
        ],
      }),
    );
    const view = await ready();
    await fireEvent.click(view.getByRole("tab", { name: /Say it/ }));
    expect(rowOf("Nia sila dinhi.").querySelector(".english")).toBeNull();
  });

  it("a word in no transcript line is hidden under its meaning", async () => {
    getTranscript.mockResolvedValueOnce({ ...transcript, dialogue_lines: [] });
    const view = await ready();
    await fireEvent.click(view.getByRole("tab", { name: /Say it/ }));
    // Nothing else of a line is shown, so its English is the cue, in the open.
    expect(rowOf("Nia").textContent).toContain("is here");
  });
});

describe("GradePage — New cards", () => {
  const suggestions = {
    words: [
      { key: "lang", text: "lang", gloss: "just", will_create: true },
      { key: "kuan", text: "kùán", gloss: "what's-it", will_create: false },
    ],
    contrast: [{ form: "miadto", root: "adto", english: "went", model: [], will_create: true }],
    drills: [],
    sentences: [],
    sentence_budget: 0,
    budget: noUse,
  };

  it("lists suggestions on when they fit the budget, off past it", async () => {
    getPlan.mockResolvedValue(plan({ suggestions }));
    const view = await ready();
    await fireEvent.click(view.getByRole("tab", { name: "New cards · 2" }));
    const toggle = (text: string) => within(rowOf(text)).getByRole("button");
    expect(toggle("lang").getAttribute("aria-pressed")).toBe("true");
    expect(toggle("kùán").getAttribute("aria-pressed")).toBe("false");
    expect(toggle("kùán").textContent).toBe("Not today");
    expect(toggle("miadto").getAttribute("aria-pressed")).toBe("true");
    expect(view.queryByRole("group", { name: "Due range" })).toBeNull();
  });

  it("Save sends what was turned off and what was opted past the budget", async () => {
    getPlan.mockResolvedValue(plan({ suggestions }));
    const view = await ready();
    await fireEvent.click(view.getByRole("tab", { name: /New cards/ }));
    await fireEvent.click(within(rowOf("lang")).getByRole("button"));
    await fireEvent.click(within(rowOf("kùán")).getByRole("button"));
    await fireEvent.click(within(rowOf("miadto")).getByRole("button"));
    expect(within(rowOf("lang")).getByRole("button").textContent).toBe("Off");
    await fireEvent.click(view.getByRole("button", { name: /^Save/ }));
    await waitFor(() => expect(save).toHaveBeenCalled());
    expect(save.mock.calls[0][1]).toEqual({
      card_grades: [],
      declined: [
        { kind: "word", key: "lang" },
        { kind: "contrast", key: "miadto" },
      ],
      over_cap: [{ kind: "word", key: "kuan" }],
      sentence_edits: [],
    });
    // A turned-off word goes on the ignore list, so the notice says so (Fable, PR #425).
    expect(await view.findByText("Saved: 2 turned off · counted as studied")).toBeTruthy();
  });

  // tunatale-5i1p.12 (owner, 2026-12-05): the lesson's drill cards are suggestions like the rest.
  const drills = {
    words: [],
    contrast: [],
    drills: [
      makeDrillSuggestion({ key: "sent:w1p2:ex-1", drill: { answer: "Nía kamí dínhi." } }),
      makeDrillSuggestion({ key: "sent:w1p2:ex-2", drill: { answer: "Túa siyá." } }),
      makeDrillSuggestion({
        key: "sent:w1p2:ex-3",
        will_create: false,
        drill: { answer: "Ánhi ka." },
      }),
    ],
    sentences: [],
    sentence_budget: 0,
    budget: noUse,
  };

  it("lists the lesson's drill cards before the first Save, and counts them on the tab and the button", async () => {
    getPlan.mockResolvedValue(plan({ studied: false, suggestions: drills }));
    const view = await ready();
    await fireEvent.click(view.getByRole("tab", { name: "New cards · 2" }));
    expect(view.getByRole("heading", { name: "Drill cards" })).toBeTruthy();
    expect(within(rowOf("Ánhi ka.")).getByRole("button").textContent).toBe("Later");
    expect(view.getByRole("button", { name: "Save · 0 grades · 2 new cards" })).toBeTruthy();
  });

  it("turning a drill card off lowers the count, and Save sends it as declined", async () => {
    getPlan.mockResolvedValue(plan({ studied: false, suggestions: drills }));
    const view = await ready();
    await fireEvent.click(view.getByRole("tab", { name: /New cards/ }));
    await fireEvent.click(within(rowOf("Túa siyá.")).getByRole("button"));
    await fireEvent.click(within(rowOf("Ánhi ka.")).getByRole("button"));
    await fireEvent.click(within(rowOf("Nía kamí dínhi.")).getByRole("button"));
    expect(view.getByRole("button", { name: "Save · 0 grades · 1 new card" })).toBeTruthy();
    await fireEvent.click(view.getByRole("button", { name: /^Save/ }));
    await waitFor(() => expect(save).toHaveBeenCalled());
    expect(save.mock.calls[0][1]).toMatchObject({
      declined: [
        { kind: "drill", key: "sent:w1p2:ex-1" },
        { kind: "drill", key: "sent:w1p2:ex-2" },
      ],
      over_cap: [{ kind: "drill", key: "sent:w1p2:ex-3" }],
    });
  });

  it("a drill card turned off on an earlier Save comes back shown Off, and turning it on opts it in", async () => {
    // Owner 2026-12-06 (tunatale-5i1p.17): turn a drill card back on at the next Grade.
    const back = {
      ...drills,
      drills: [
        makeDrillSuggestion({
          key: "sent:w1p2:ex-4",
          will_create: false,
          turned_off: true,
          drill: { answer: "Dínhi ra." },
        }),
      ],
    };
    getPlan.mockResolvedValue(plan({ studied: true, listen_count: 1, suggestions: back }));
    const view = await ready();
    await fireEvent.click(view.getByRole("tab", { name: /New cards/ }));
    const toggle = within(rowOf("Dínhi ra.")).getByRole("button");
    expect(toggle.textContent).toBe("Off");
    expect(toggle.getAttribute("aria-pressed")).toBe("false");
    await fireEvent.click(toggle);
    expect(toggle.textContent).toBe("Add ✓");
    await fireEvent.click(view.getByRole("button", { name: /^Save/ }));
    await waitFor(() => expect(save).toHaveBeenCalled());
    expect(save.mock.calls[0][1]).toMatchObject({
      declined: [],
      over_cap: [{ kind: "drill", key: "sent:w1p2:ex-4" }],
    });
  });

  it("says when there is nothing to add", async () => {
    const view = await ready();
    await fireEvent.click(view.getByRole("tab", { name: /New cards/ }));
    expect(view.getByText("Nothing new to add from this lesson.")).toBeTruthy();
  });
});

describe("GradePage — Save", () => {
  it("sends only the rows tapped, then reloads the plan and the counts", async () => {
    save.mockResolvedValue({ ...ok, applied: 2 });
    const view = await ready();
    await fireEvent.click(within(rowOf("dínhi")).getByRole("button", { name: "Easy" }));
    await fireEvent.click(view.getByRole("tab", { name: /Say it/ }));
    await fireEvent.click(
      within(rowOf("Nia")).getByRole("button", { name: "Show the hidden word" }),
    );
    await fireEvent.click(within(rowOf("Nia")).getByRole("button", { name: "Again" }));
    await fireEvent.click(view.getByRole("button", { name: /^Save/ }));
    await waitFor(() => expect(save).toHaveBeenCalledTimes(1));
    expect(save.mock.calls[0]).toEqual([
      "l1",
      {
        card_grades: [
          { item_id: 2, direction: "recognition", rating: "easy" },
          { item_id: 3, direction: "production", rating: "again" },
        ],
        declined: [],
        over_cap: [],
        sentence_edits: [],
      },
    ]);
    expect(await view.findByText("Saved: 2 graded · counted as studied")).toBeTruthy();
    expect(getPlan).toHaveBeenCalledTimes(2);
    expect(listenedStore.refresh).toHaveBeenCalled();
    expect(queueStatsStore.refresh).toHaveBeenCalled();
    expect(view.getByRole("button", { name: /^Save/ }).textContent).toContain("0 grades");
  });

  it("a grade on a row the range has since hidden is not sent", async () => {
    const view = await ready();
    await fireEvent.click(within(rowOf("dínhi")).getByRole("button", { name: "Good" }));
    getPlan.mockResolvedValue(plan({ cards: [word, say] }));
    await fireEvent.click(view.getByRole("button", { name: "now" }));
    await waitFor(() => expect(rowOf("dínhi")).toBeNull());
    await fireEvent.click(view.getByRole("button", { name: /^Save/ }));
    await waitFor(() => expect(save).toHaveBeenCalled());
    expect(save.mock.calls[0][1].card_grades).toEqual([]);
  });

  it("on a studied lesson, Save with nothing graded counts another study, and says so first", async () => {
    // Owner 2026-12-06 (tunatale-h0q3.72, option B): no checkbox; every Save is a study.
    getPlan.mockResolvedValue(
      plan({ studied: true, listen_count: 2, last_studied_at: "2026-12-04T19:00:00+00:00" }),
    );
    save.mockResolvedValue({ ...ok, listen_count: 3 });
    const view = await ready();
    expect(view.queryByRole("checkbox")).toBeNull();
    const line = view.getByText(/^Studied 2 times, last on /);
    expect(line.textContent).toContain("Saving counts as studying it again today.");
    expect(line.textContent).toContain(
      new Date("2026-12-04T19:00:00+00:00").toLocaleDateString(undefined, {
        month: "short",
        day: "numeric",
      }),
    );
    const button = view.getByRole("button", { name: /^Save/ }) as HTMLButtonElement;
    expect(button.disabled).toBe(false);
    await fireEvent.click(button);
    await waitFor(() => expect(save).toHaveBeenCalled());
    expect(save.mock.calls[0][1]).not.toHaveProperty("studied");
    expect(await view.findByText("Saved: counted as studied")).toBeTruthy();
  });

  it("the studied line's date follows the sentence's language, not the app's (owner's phone, 12-10)", async () => {
    // The phone showed "last on 10. des.." in an English sentence: the date took the app
    // language's locale, and that format's own full stop met the sentence's.
    const key = "gradePage.studiedAgain" as MessageKey;
    registerCatalog("sl", {
      [key]: {
        one: "{count} {date}",
        two: "{count} {date}",
        few: "{count} {date}",
        other: "{count} {date}",
      },
    });
    setLocale("sl");
    try {
      getPlan.mockResolvedValue(
        plan({ studied: true, listen_count: 2, last_studied_at: "2026-12-04T19:00:00+00:00" }),
      );
      const english = new Date("2026-12-04T19:00:00+00:00").toLocaleDateString("en", {
        month: "short",
        day: "numeric",
      });
      const view = await ready();
      const line = view.getByText(/^Studied 2 times, last on /);
      expect(line.textContent).toContain(`last on ${english}. Saving`);
      // Switched, the sentence is Slovene and so is its date.
      setSwitched(new Set([key]));
      const slovene = new Date("2026-12-04T19:00:00+00:00").toLocaleDateString("sl", {
        month: "short",
        day: "numeric",
      });
      await waitFor(() => expect(view.getByText(`2 ${slovene}`)).toBeTruthy());
    } finally {
      setLocale("en");
      setSwitched(new Set());
    }
  });

  it("after today's study, the page and a second Save say it counts no more (review 12-10 F1)", async () => {
    // tunatale-zkgh: a second Save the same learner day records no study (u3th), so the page no
    // longer promises one, and the Saved line does not claim one.
    getPlan.mockResolvedValue(
      plan({
        studied: true,
        studied_today: true,
        listen_count: 1,
        last_studied_at: "2026-12-04T19:00:00+00:00",
      }),
    );
    save.mockResolvedValue({ ...ok, applied: 1, study_counted: false });
    const view = await ready();
    const line = view.getByText(/^Studied 1 time, last on /);
    expect(line.textContent).toContain("Today's study is already counted; saving again adds none.");
    expect(line.textContent).not.toContain("Saving counts as studying it again today.");
    expect(line.textContent).toContain(
      new Date("2026-12-04T19:00:00+00:00").toLocaleDateString(undefined, {
        month: "short",
        day: "numeric",
      }),
    );
    await fireEvent.click(view.getByRole("button", { name: /^Save/ }));
    await waitFor(() => expect(save).toHaveBeenCalled());
    expect(await view.findByText("Saved: 1 graded")).toBeTruthy();
    expect(view.queryByText(/counted as studied/)).toBeNull();
  });

  it("a second Save the same day with nothing in it says only Saved", async () => {
    getPlan.mockResolvedValue(
      plan({
        studied: true,
        studied_today: true,
        listen_count: 1,
        last_studied_at: "2026-12-04T19:00:00+00:00",
      }),
    );
    save.mockResolvedValue({ ...ok, study_counted: false });
    const view = await ready();
    await fireEvent.click(view.getByRole("button", { name: /^Save/ }));
    await waitFor(() => expect(save).toHaveBeenCalled());
    expect((await view.findByRole("status")).textContent).toBe("Saved");
  });

  it("the studied line names one study in the singular", async () => {
    getPlan.mockResolvedValue(
      plan({ studied: true, listen_count: 1, last_studied_at: "2026-12-04T19:00:00+00:00" }),
    );
    const view = await ready();
    expect(view.getByText(/^Studied 1 time, last on /)).toBeTruthy();
  });

  it("an unstudied lesson can be saved with nothing graded: that is the study mark", async () => {
    save.mockResolvedValue({ ...ok, created: 3 });
    const view = await ready();
    expect(view.queryByText(/^Studied \d/)).toBeNull();
    // Said before the tap, not only after it.
    expect(view.getByText("Saving marks this lesson studied.")).toBeTruthy();
    const button = view.getByRole("button", { name: /^Save/ }) as HTMLButtonElement;
    expect(button.disabled).toBe(false);
    await fireEvent.click(button);
    expect(await view.findByText("Saved: 3 new cards · counted as studied")).toBeTruthy();
  });

  it("a stale plan (409) refetches and keeps the grades still on screen", async () => {
    save.mockRejectedValueOnce(Object.assign(new Error("stale"), { status: 409 }));
    const view = await ready();
    await fireEvent.click(within(rowOf("búntag")).getByRole("button", { name: "Good" }));
    await fireEvent.click(view.getByRole("button", { name: /^Save/ }));
    expect(
      await view.findByText(
        "Some cards changed since this page loaded. The list is refreshed; check it and save again.",
      ),
    ).toBeTruthy();
    expect(getPlan).toHaveBeenCalledTimes(2);
    expect(
      within(rowOf("búntag")).getByRole("button", { name: "Good" }).getAttribute("aria-pressed"),
    ).toBe("true");
  });

  it("any other failure is shown and nothing is cleared", async () => {
    save.mockRejectedValueOnce(new Error("server down"));
    const view = await ready();
    await fireEvent.click(within(rowOf("búntag")).getByRole("button", { name: "Good" }));
    await fireEvent.click(view.getByRole("button", { name: /^Save/ }));
    expect(await view.findByText("server down")).toBeTruthy();
    expect(getPlan).toHaveBeenCalledTimes(1);
    expect(
      within(rowOf("búntag")).getByRole("button", { name: "Good" }).getAttribute("aria-pressed"),
    ).toBe("true");
  });

  it("links back to where it was opened from, under a heading that names the lesson", async () => {
    const view = await ready();
    expect(view.getByRole("link", { name: "← Back" }).getAttribute("href")).toBe("/c/c1/l/l1");
    // Owner, 2026-11-21 (layout A): the lesson is the heading, "Grade" a label above it.
    expect(view.getByRole("heading", { level: 1 }).textContent).toBe("Wolff 1");
    expect(view.container.querySelector(".eyebrow")?.textContent).toBe("Grade");
  });

  it("with no lesson name the heading is Grade, with no label above it", async () => {
    getPlan.mockResolvedValue(plan());
    const view = render(GradePage, { props: { contentId: "l1", title: "", backHref: "/" } });
    expect(view.getByRole("heading", { level: 1 }).textContent).toBe("Grade");
    expect(view.container.querySelector(".eyebrow")).toBeNull();
  });

  it("shows a failure that is not an Error as text", async () => {
    const view = renderPage();
    await view.findByText("búntag");
    save.mockRejectedValueOnce("refused");
    getPlan.mockResolvedValue(plan());
    await fireEvent.click(view.getByRole("button", { name: "now" }));
    await view.findByText("búntag");
    await fireEvent.click(view.getByRole("button", { name: /^Save/ }));
    expect(await view.findByText("refused")).toBeTruthy();
  });
});

describe("GradePage — tabs", () => {
  it("returns to Understand from another tab", async () => {
    const view = await ready();
    await fireEvent.click(view.getByRole("tab", { name: /Say it/ }));
    expect(rowOf("búntag")).toBeNull();
    await fireEvent.click(view.getByRole("tab", { name: /Understand/ }));
    expect(rowOf("búntag")).toBeTruthy();
  });

  it("New cards says how many of the lesson's cards are still new", async () => {
    getPlan.mockResolvedValue(plan({ waiting_new: 5 }));
    const view = await ready();
    await fireEvent.click(view.getByRole("tab", { name: /New cards/ }));
    expect(
      view.getByText("5 cards from this lesson are still new; card reviews introduce them."),
    ).toBeTruthy();
  });
});

describe("GradePage — New cards › Sentences (tunatale-h0q3.67)", () => {
  const tok = (start: number, end: number, over = {}) => ({
    start,
    end,
    part: null,
    state: "off" as const,
    origin: "mine" as const,
    reviewed: false,
    gloss: "",
    in_deck: false,
    suggested: false,
    ...over,
  });
  const carded = {
    line_key: "sent:test-01:3",
    speaker: "Kari",
    text: "Bra, takk, og du?",
    english: "Fine, thanks, and you?",
    linked: false,
    tokens: [
      tok(0, 3, { gloss: "fine" }),
      tok(5, 9, { state: "on", origin: "lesson" }),
      tok(11, 13),
      tok(14, 16),
    ],
    whole: tok(0, 17),
  };
  const bare = (n: number) => ({
    ...carded,
    line_key: `sent:test-01:${n}`,
    text: "Hei!",
    english: "Hi!",
    tokens: [tok(0, 3)],
    whole: tok(0, 4),
  });
  const withLines = (sentences: unknown[], over = {}) =>
    plan({
      studied: true,
      listen_count: 1,
      suggestions: {
        words: [],
        contrast: [],
        drills: [],
        sentences,
        sentence_budget: 0,
        budget: noUse,
      },
      ...over,
    });
  const openNew = async () => {
    const view = await ready();
    await fireEvent.click(view.getByRole("tab", { name: /New cards/ }));
    return view;
  };

  it("opens the lines with cards and folds the rest behind one button", async () => {
    getPlan.mockResolvedValue(withLines([carded, bare(4), bare(5)]));
    const view = await openNew();
    expect(view.getByText("Sentences")).toBeTruthy();
    expect(view.getByText("3 lines · 1 card")).toBeTruthy();
    expect(view.queryByText("Nothing new to add from this lesson.")).toBeNull();
    expect(document.querySelectorAll("[data-line-key]").length).toBe(1);
    await fireEvent.click(view.getByRole("button", { name: "Show 2 more lines ›" }));
    expect(document.querySelectorAll("[data-line-key]").length).toBe(3);
    expect(view.queryByRole("button", { name: /Show/ })).toBeNull();
  });

  // The day's pattern forms (tunatale-ve4p.37, design § 8; owner 2026-11-22: on up to the budget).
  const verbs = (n: number) => ({
    ...carded,
    line_key: `sent:lesson-1:${n}`,
    text: "Molakaw ko.",
    english: "I will go.",
    tokens: [tok(0, 7, { suggested: true, gloss: "will go" }), tok(8, 10)],
    whole: tok(0, 11),
  });
  const withBudget = (budget: number, sentences: unknown[]) =>
    plan({
      studied: true,
      listen_count: 1,
      suggestions: {
        words: [],
        contrast: [],
        drills: [],
        sentences,
        sentence_budget: budget,
        budget: noUse,
      },
    });

  it("the suggestions the day's budget reaches start on, the rest wait as dashed hints", async () => {
    getPlan.mockResolvedValue(withBudget(1, [verbs(1), verbs(2)]));
    const view = await openNew();
    expect(view.getByRole("tab", { name: "New cards · 1" })).toBeTruthy();
    expect(view.getByText("will go")).toBeTruthy(); // the offered blank's meaning, as an added blank's
    await fireEvent.click(view.getByRole("button", { name: /Show 1 more line/ }));
    const [first, second] = view.getAllByRole("button", { name: "Molakaw" });
    expect(first.className).toContain("on");
    expect(second.className).toContain("suggest");
    expect(second.className).not.toContain("on");
    await fireEvent.click(view.getByRole("button", { name: /^Save/ }));
    await waitFor(() => expect(save).toHaveBeenCalledTimes(1));
    expect(save.mock.calls[0][1].sentence_edits).toEqual([
      { line_key: "sent:lesson-1:1", on: [[0, 7]], off: [], confirm: false },
    ]);
  });

  it("an offered suggestion turned off is sent as declined", async () => {
    getPlan.mockResolvedValue(withBudget(1, [verbs(1)]));
    const view = await openNew();
    await fireEvent.click(view.getByRole("button", { name: "Molakaw" }));
    expect(view.getByRole("tab", { name: "New cards · 0" })).toBeTruthy();
    await fireEvent.click(view.getByRole("button", { name: /^Save/ }));
    await waitFor(() => expect(save).toHaveBeenCalledTimes(1));
    expect(save.mock.calls[0][1].sentence_edits).toEqual([
      { line_key: "sent:lesson-1:1", on: [], off: [[0, 7]], confirm: false },
    ]);
  });

  it("a lesson none of whose lines has a card shows them all behind the button", async () => {
    getPlan.mockResolvedValue(withLines([bare(1)]));
    const view = await openNew();
    expect(view.getByRole("button", { name: "Show the lesson's 1 line ›" })).toBeTruthy();
  });

  it("a tapped word counts as a new card and Save sends it as the line's edit", async () => {
    getPlan.mockResolvedValue(withLines([carded]));
    const view = await openNew();
    await fireEvent.click(view.getByRole("button", { name: "og" }));
    expect(view.getByRole("tab", { name: "New cards · 1" })).toBeTruthy();
    await fireEvent.click(view.getByRole("button", { name: "takk" }));
    await fireEvent.click(view.getByRole("button", { name: /^Save/ }));
    await waitFor(() => expect(save).toHaveBeenCalledTimes(1));
    expect(save.mock.calls[0][1].sentence_edits).toEqual([
      { line_key: "sent:test-01:3", on: [[11, 13]], off: [[5, 9]], confirm: false },
    ]);
    await waitFor(() => expect(view.getByRole("status").textContent).toContain("1 turned off"));
  });

  it("names the blanks the Save could not make, loudly", async () => {
    getPlan.mockResolvedValue(withLines([carded]));
    save.mockResolvedValue({
      ...ok,
      not_made: [{ line_key: "sent:test-01:3", start: 11, end: 13, word: "og" }],
    });
    const view = await openNew();
    await fireEvent.click(view.getByRole("button", { name: "og" }));
    await fireEvent.click(view.getByRole("button", { name: /^Save/ }));
    await waitFor(() =>
      expect(view.getByRole("alert").textContent).toBe(
        "Not made, no meaning found: og. Everything else was saved.",
      ),
    );
  });

  it("after a Save the staged lines start again from the new plan", async () => {
    getPlan.mockResolvedValue(withLines([carded]));
    const view = await openNew();
    await fireEvent.click(view.getByRole("button", { name: "og" }));
    getPlan.mockResolvedValue(
      withLines([
        {
          ...carded,
          tokens: [...carded.tokens.slice(0, 2), tok(11, 13, { state: "on" }), tok(14, 16)],
        },
      ]),
    );
    await fireEvent.click(view.getByRole("button", { name: /^Save/ }));
    await waitFor(() => expect(view.getByText("1 line · 2 cards")).toBeTruthy());
    expect(view.getByRole("tab", { name: "New cards · 0" })).toBeTruthy();
  });

  it("a refused sentence edit says why and does not refetch as if the plan were stale", async () => {
    getPlan.mockResolvedValue(withLines([carded]));
    const view = await openNew();
    const calls = getPlan.mock.calls.length;
    save.mockRejectedValueOnce(
      Object.assign(new Error("409"), {
        status: 409,
        detail: "'sent:test-01:3' is in Anki and keeps at least one card",
      }),
    );
    await fireEvent.click(view.getByRole("button", { name: "takk" }));
    await fireEvent.click(view.getByRole("button", { name: /^Save/ }));
    await waitFor(() =>
      expect(view.getByRole("alert").textContent).toBe(
        "A sentence change was not saved, and nothing else was either: 'sent:test-01:3' is in Anki and keeps at least one card",
      ),
    );
    expect(getPlan.mock.calls.length).toBe(calls);
  });

  it("a reviewed card the server would not turn off without a confirm is named the same way", async () => {
    getPlan.mockResolvedValue(withLines([carded]));
    const view = await openNew();
    save.mockRejectedValueOnce(
      Object.assign(new Error("409"), {
        status: 409,
        detail: { message: "takk has history", needs_confirm: ["k"] },
      }),
    );
    await fireEvent.click(view.getByRole("button", { name: "takk" }));
    await fireEvent.click(view.getByRole("button", { name: /^Save/ }));
    await waitFor(() => expect(view.getByRole("alert").textContent).toContain("takk has history"));
  });

  it("a stale grade plan (its 409 names rows) still refetches", async () => {
    getPlan.mockResolvedValue(withLines([carded]));
    const view = await openNew();
    save.mockRejectedValueOnce(
      Object.assign(new Error("409"), { status: 409, detail: { message: "m", rows: [] } }),
    );
    await fireEvent.click(view.getByRole("button", { name: "takk" }));
    await fireEvent.click(view.getByRole("button", { name: /^Save/ }));
    await waitFor(() =>
      expect(view.getByRole("status").textContent).toContain("Some cards changed"),
    );
  });
});

describe("how well the learner knows the dialogue (tunatale-h0q3.121)", () => {
  const setAnswer = vi.mocked(api.setDialogueFamiliarity);
  const dialogue = { curriculum_id: "c1", day: 4, familiarity: "well" as const };
  const QUESTION = "How well do you know this dialogue?";
  const pressed = (view: ReturnType<typeof renderPage>) =>
    within(view.getByRole("group", { name: QUESTION }))
      .getAllByRole("button")
      .filter((b) => b.getAttribute("aria-pressed") === "true")
      .map((b) => b.textContent);

  it("shows the stored answer, in the foot, above Save", async () => {
    getPlan.mockResolvedValue(plan({ dialogue }));
    const view = await ready();
    expect(pressed(view)).toEqual(["Know it well1 round in 3"]);
    const foot = view.getByRole("button", { name: /^Save/ }).closest("footer")!;
    expect(within(foot).getByText(QUESTION)).toBeTruthy();
  });

  it("saves on tap, and never as a Save: a changed answer is no study", async () => {
    getPlan.mockResolvedValue(plan({ dialogue }));
    setAnswer.mockResolvedValue({ day: 4, familiarity: "by_heart" });
    const view = await ready();
    await fireEvent.click(view.getByRole("button", { name: /By heart/ }));
    expect(setAnswer).toHaveBeenCalledWith("c1", 4, "by_heart");
    expect(pressed(view)).toEqual(["By heartrests"]);
    expect(save).not.toHaveBeenCalled();
    expect(listenedStore.refresh).not.toHaveBeenCalled();
    // A plan asked for before the tap still holds the old answer; it must not come back.
    await fireEvent.click(view.getByRole("button", { name: "7 days" }));
    await waitFor(() => expect(getPlan).toHaveBeenLastCalledWith("l1", 7));
    await waitFor(() => expect(pressed(view)).toEqual(["By heartrests"]));
  });

  it("puts the old answer back and says so when the tap could not be saved", async () => {
    getPlan.mockResolvedValue(plan({ dialogue }));
    setAnswer.mockRejectedValueOnce(new Error("offline"));
    const view = await ready();
    await fireEvent.click(view.getByRole("button", { name: /By heart/ }));
    await waitFor(() =>
      expect(view.getByRole("alert").textContent).toBe("Couldn't save that. Tap it again."),
    );
    expect(pressed(view)).toEqual(["Know it well1 round in 3"]);
    setAnswer.mockResolvedValue({ day: 4, familiarity: "by_heart" });
    await fireEvent.click(view.getByRole("button", { name: /By heart/ }));
    await waitFor(() => expect(view.queryByRole("alert")).toBeNull());
    expect(pressed(view)).toEqual(["By heartrests"]);
  });

  it("a failed tap does not undo a later one that saved", async () => {
    getPlan.mockResolvedValue(plan({ dialogue }));
    let fail!: () => void;
    setAnswer.mockReturnValueOnce(new Promise((_, no) => (fail = () => no(new Error("late")))));
    setAnswer.mockResolvedValueOnce({ day: 4, familiarity: "learning" });
    const view = await ready();
    await fireEvent.click(view.getByRole("button", { name: /By heart/ }));
    await fireEvent.click(view.getByRole("button", { name: /Still learning/ }));
    fail();
    await Promise.resolve();
    await waitFor(() => expect(pressed(view)).toEqual(["Still learningevery round"]));
    expect(view.queryByRole("alert")).toBeNull();
  });

  it("is not asked on a lesson without a dialogue", async () => {
    getPlan.mockResolvedValue(plan());
    const view = await ready();
    expect(view.queryByText(QUESTION)).toBeNull();
  });
});
