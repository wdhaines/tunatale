/**
 * Tests for Tooltip.svelte — interactive hover popover.
 */
import { describe, it, expect, vi, afterEach, beforeEach } from "vitest";
import { render, fireEvent, waitFor } from "@testing-library/svelte";
import { renderHovered } from "../../test/hoverWords";
import { tick, createRawSnippet } from "svelte";
import Tooltip from "./Tooltip.svelte";
import TooltipTest from "./TooltipTest.svelte";
import { registerCatalog, setLocale, setSwitched, type MessageKey } from "#lib/i18n/i18n.svelte.js";
import { startLabelReveal } from "#lib/i18n/labelReveal.js";
import { makeWordToken } from "../../test/factories";

describe("Tooltip", () => {
  it("renders the child content", () => {
    const { getByText } = renderHovered(TooltipTest, {
      props: { translation: null, childText: "zdravo" },
    });
    expect(getByText("zdravo")).toBeTruthy();
  });

  it("renders translation text when provided", () => {
    const { getByRole } = renderHovered(TooltipTest, {
      props: { translation: "hello", childText: "zdravo" },
    });
    const tooltip = getByRole("tooltip");
    expect(tooltip.textContent).toContain("hello");
  });

  it("renders the card's translation on its own line when given one", () => {
    const { getByRole } = renderHovered(TooltipTest, {
      props: { translation: "time", cardTranslation: "hall", childText: "gang" },
    });
    const tooltip = getByRole("tooltip");
    expect(tooltip.querySelector(".tt-translation")!.textContent).toBe("time");
    expect(tooltip.querySelector(".tt-card-translation")!.textContent).toBe("card: hall");
  });

  // tunatale-h0q3.26: a Cebuano verb glossed by its parts, under the gloss.
  it("renders the word's parts on their own line", () => {
    const word = makeWordToken({ surface: "moadto", parts: "mo- will + ádto there · go" });
    const { getByRole } = renderHovered(TooltipTest, {
      props: { translation: "will go", word, childText: "moadto" },
    });
    const tooltip = getByRole("tooltip");
    expect(tooltip.querySelector(".tt-translation")!.textContent).toBe("will go");
    expect(tooltip.querySelector(".tt-parts")!.textContent).toBe("mo- will + ádto there · go");
  });

  it("opens for the parts alone when the word has no gloss", () => {
    const word = makeWordToken({ surface: "moadto", parts: "mo- will + ádto there · go" });
    const { getByRole } = renderHovered(TooltipTest, {
      props: { translation: null, word, childText: "moadto" },
    });
    expect(getByRole("tooltip").querySelector(".tt-parts")!.textContent).toBe(
      "mo- will + ádto there · go",
    );
  });

  // tunatale-h0q3.47: the form's place in the verb chart, and a link that opens it there.
  it("names the form's place in the chart and links there", () => {
    const word = makeWordToken({
      surface: "miabot",
      parts: "mi- did + abót arrive",
      chart: { row: "agent-mo", affixes: ["mi-"], label: "Agent · Perfective · Realis" },
    });
    const { getByRole } = renderHovered(TooltipTest, {
      props: { translation: "arrived", word, childText: "miabot" },
    });
    const tooltip = getByRole("tooltip");
    expect(tooltip.querySelector(".tt-chart-place")!.textContent).toBe(
      "Agent · Perfective · Realis",
    );
    const link = tooltip.querySelector<HTMLAnchorElement>("a.tt-chart-link")!;
    expect(link.getAttribute("href")).toBe("/reference/verb-chart?row=agent-mo&affix=mi-");
    expect(link.textContent).toBe("Verb chart ›");
  });

  it("has no chart link for a word with no place in the chart", () => {
    const word = makeWordToken({
      surface: "moadto",
      parts: "mo- will + ádto there · go",
      chart: null,
    });
    const { getByRole } = renderHovered(TooltipTest, {
      props: { translation: "will go", word, childText: "moadto" },
    });
    expect(getByRole("tooltip").querySelector(".tt-chart")).toBeNull();
  });

  it("renders no parts line for a word without one", () => {
    const word = makeWordToken({ surface: "gang", parts: null });
    const { getByRole } = renderHovered(TooltipTest, {
      props: { translation: "time", word, childText: "gang" },
    });
    expect(getByRole("tooltip").querySelector(".tt-parts")).toBeNull();
  });

  it("renders no card line when none is given", () => {
    const { getByRole } = renderHovered(TooltipTest, {
      props: { translation: "time", childText: "gang" },
    });
    expect(getByRole("tooltip").querySelector(".tt-card-translation")).toBeNull();
  });

  // bd tunatale-dvdm.4: a dashed "no card" produce rail offers the card; once
  // asked, the popover says a sync will add it instead of offering again.
  describe("make a production card", () => {
    const offered = makeWordToken({ surface: "hus", srs_item_id: 4, production_request: "offer" });

    it("offers it on a word whose produce rail the sync can fill", async () => {
      const onRequestProduction = vi.fn();
      const { getByRole } = renderHovered(TooltipTest, {
        props: { translation: "house", word: offered, actions: { onRequestProduction } },
      });
      await getByRole("button", { name: "Make a production card" }).click();
      expect(onRequestProduction).toHaveBeenCalledWith(offered);
    });

    it("says a sync will add it once asked, and offers nothing", () => {
      const asked = makeWordToken({ surface: "hus", srs_item_id: 4, production_request: "asked" });
      const { getByRole, queryByRole } = renderHovered(TooltipTest, {
        props: { word: asked, actions: { onRequestProduction: vi.fn() } },
      });
      expect(getByRole("tooltip").querySelector(".tt-production-asked")?.textContent).toBe(
        "Production card asked for: a sync will add it",
      );
      expect(queryByRole("button", { name: "Make a production card" })).toBeNull();
    });

    // PR #582 review F7: a phrase popover is handed its first word but no actions;
    // it must not speak for that word's production card.
    it("says nothing about the ask where no action is wired (a phrase popover)", () => {
      const asked = makeWordToken({ surface: "hus", srs_item_id: 4, production_request: "asked" });
      const { getByRole } = renderHovered(TooltipTest, {
        props: { translation: "the house", word: asked },
      });
      expect(getByRole("tooltip").querySelector(".tt-production-asked")).toBeNull();
    });

    it("offers nothing on a word with no request state", () => {
      const plain = makeWordToken({ surface: "hus", srs_item_id: 4 });
      const { getByRole, queryByRole } = renderHovered(TooltipTest, {
        props: { translation: "house", word: plain, actions: { onRequestProduction: vi.fn() } },
      });
      expect(queryByRole("button", { name: "Make a production card" })).toBeNull();
      expect(getByRole("tooltip").querySelector(".tt-production-asked")).toBeNull();
    });

    it("stays in view beside the grade button while two utilities fold behind More…", () => {
      const { getByRole } = renderHovered(TooltipTest, {
        props: {
          translation: "house",
          word: makeWordToken({ ...offered, active_state: "learning" }),
          gradeLabel: "Start learning",
          onGrade: vi.fn(),
          actions: { onRequestProduction: vi.fn(), onUntrack: vi.fn(), onSetState: vi.fn() },
        },
      });
      expect(getByRole("button", { name: "More…" })).toBeTruthy();
      expect(getByRole("button", { name: "Make a production card" })).toBeTruthy();
    });

    it("offers nothing when the page wires no action", () => {
      const { queryByRole } = renderHovered(TooltipTest, {
        props: { translation: "house", word: offered },
      });
      expect(queryByRole("button", { name: "Make a production card" })).toBeNull();
    });
  });

  // bd tunatale-ceuc, slice 4: the card line is where the learner sees that the
  // card means something else, so the way to make a second card sits with it.
  describe("different meaning", () => {
    const word = makeWordToken({
      surface: "gang",
      lemma: "gang",
      srs_item_id: 3,
      gloss: "time",
      translation: "hall",
    });
    const sentence = "Jeg kommer med en gang.";

    it("offers a second card where the card disagrees with the lesson", async () => {
      const onCreateSense = vi.fn();
      const { getByRole } = renderHovered(TooltipTest, {
        props: {
          translation: "time",
          cardTranslation: "hall",
          word,
          sentence,
          actions: { onCreateSense },
        },
      });
      await getByRole("button", { name: "Different meaning" }).click();
      expect(onCreateSense).toHaveBeenCalledWith(word, sentence);
    });

    it("passes an empty sentence when the popover was given none", async () => {
      const onCreateSense = vi.fn();
      const { getByRole } = renderHovered(TooltipTest, {
        props: { translation: "time", cardTranslation: "hall", word, actions: { onCreateSense } },
      });
      await getByRole("button", { name: "Different meaning" }).click();
      expect(onCreateSense).toHaveBeenCalledWith(word, "");
    });

    it("does not offer it where the card and the lesson agree", () => {
      const { queryByRole } = renderHovered(TooltipTest, {
        props: { translation: "hall", word, sentence, actions: { onCreateSense: vi.fn() } },
      });
      expect(queryByRole("button", { name: "Different meaning" })).toBeNull();
    });

    it("does not offer it without a word to make the card for", () => {
      const { queryByRole } = renderHovered(TooltipTest, {
        props: {
          translation: "time",
          cardTranslation: "hall",
          actions: { onCreateSense: vi.fn() },
        },
      });
      expect(queryByRole("button", { name: "Different meaning" })).toBeNull();
    });

    it("does not offer it on a surface that cannot make cards", () => {
      const { queryByRole } = renderHovered(TooltipTest, {
        props: { translation: "time", cardTranslation: "hall", word, sentence, actions: {} },
      });
      expect(queryByRole("button", { name: "Different meaning" })).toBeNull();
    });
  });

  it('renders "Due" when word is due', () => {
    const word = makeWordToken({ is_due: true, srs_item_id: 1 });
    const { getByRole } = renderHovered(TooltipTest, {
      props: { translation: null, word, childText: "zdravo" },
    });
    expect(getByRole("tooltip").textContent).toContain("Due");
  });

  it("says in how many days a word is due", () => {
    const word = makeWordToken({ is_due: false, due_in_days: 8, translation: "x" });
    const { getByRole } = renderHovered(TooltipTest, { props: { translation: "x", word } });
    expect(getByRole("tooltip").querySelector(".tt-state")!.textContent).toBe("Not Due · in 8d");
  });

  it('renders "Not Due" when word is not due', () => {
    const word = makeWordToken({ is_due: false, srs_item_id: 1 });
    const { getByRole } = renderHovered(TooltipTest, {
      props: { translation: null, word, childText: "zdravo" },
    });
    expect(getByRole("tooltip").textContent).toContain("Not Due");
  });

  it("does not render due label when word is not provided", () => {
    const { queryByRole } = renderHovered(TooltipTest, {
      props: { translation: "hello", childText: "zdravo" },
    });
    const tooltip = queryByRole("tooltip");
    expect(tooltip?.textContent).not.toContain("Due");
  });

  it("renders no tooltip when both translation and state are null and no actions apply", () => {
    const { queryByRole } = renderHovered(TooltipTest, {
      props: { translation: null, childText: "zdravo" },
    });
    expect(queryByRole("tooltip")).toBeNull();
  });

  it("renders no tooltip when suppressed, even though content would otherwise show", () => {
    const word = makeWordToken({ is_due: true, srs_item_id: 1 });
    const { queryByRole, getByText } = renderHovered(TooltipTest, {
      props: { translation: "hello", word, childText: "zdravo", suppressed: true },
    });
    // Child still renders (the word itself), but the popover is fully suppressed.
    expect(getByText("zdravo")).toBeTruthy();
    expect(queryByRole("tooltip")).toBeNull();
  });

  it("renders both translation and due label when both provided", () => {
    const word = makeWordToken({ is_due: true, srs_item_id: 1 });
    const { getByRole } = renderHovered(TooltipTest, {
      props: { translation: "hello", word, childText: "zdravo" },
    });
    const tooltip = getByRole("tooltip");
    expect(tooltip.textContent).toContain("hello");
    expect(tooltip.textContent).toContain("Due");
  });

  it('has role="tooltip" on the tooltip element', () => {
    const { getByRole } = renderHovered(TooltipTest, {
      props: { translation: "hello", childText: "zdravo" },
    });
    expect(getByRole("tooltip")).toBeTruthy();
  });

  // --- Action buttons ---

  it('shows "Inflect" button when word is inflectable', () => {
    const word = makeWordToken({ inflectable: true, active_state: "new", srs_item_id: 1 });
    const actions = { onCreateInflection: vi.fn() };
    const { getByRole } = renderHovered(TooltipTest, {
      props: { word, actions, childText: "test" },
    });
    expect(getByRole("button", { name: "Inflect" })).toBeTruthy();
  });

  it('does not show "Inflect" when word is not inflectable', () => {
    const word = makeWordToken({ inflectable: false, active_state: "new", srs_item_id: 1 });
    const actions = { onCreateInflection: vi.fn() };
    const { queryByRole } = renderHovered(TooltipTest, {
      props: { word, actions, childText: "test" },
    });
    expect(queryByRole("button", { name: "Inflect" })).toBeNull();
  });

  it("shows Ignore button for tracked states", () => {
    const word = makeWordToken({ active_state: "learning", srs_item_id: 5 });
    const actions = { onUntrack: vi.fn() };
    const { getByRole } = renderHovered(TooltipTest, {
      props: { word, actions, childText: "test" },
    });
    expect(getByRole("button", { name: /ignore/i })).toBeTruthy();
  });

  it("does not show Ignore for unknown words without srs_item_id", () => {
    const word = makeWordToken({ active_state: "unknown", srs_item_id: null });
    const actions = { onUntrack: vi.fn() };
    const { queryByRole } = renderHovered(TooltipTest, {
      props: { word, actions, childText: "test" },
    });
    expect(queryByRole("button", { name: /ignore/i })).toBeNull();
  });

  it('shows "Un-ignore" for suspended state', () => {
    const word = makeWordToken({ active_state: "suspended", srs_item_id: 5 });
    const actions = { onSetState: vi.fn() };
    const { getByRole } = renderHovered(TooltipTest, {
      props: { word, actions, childText: "test" },
    });
    expect(getByRole("button", { name: /un-ignore/i })).toBeTruthy();
  });

  it("shows Known button for learning/review/relearning", () => {
    const word = makeWordToken({ active_state: "learning", srs_item_id: 5 });
    const actions = { onSetState: vi.fn() };
    const { getByRole } = renderHovered(TooltipTest, {
      props: { word, actions, childText: "test" },
    });
    expect(getByRole("button", { name: /^known$/i })).toBeTruthy();
  });

  it("does not show Known button for known state", () => {
    const word = makeWordToken({ active_state: "known", srs_item_id: 5 });
    const actions = { onSetState: vi.fn() };
    const { queryByRole } = renderHovered(TooltipTest, {
      props: { word, actions, childText: "test" },
    });
    expect(queryByRole("button", { name: /^known$/i })).toBeNull();
  });

  it('shows "Un-mark known" (not "Known") when known_marked is true', () => {
    const word = makeWordToken({ active_state: "learning", srs_item_id: 5, known_marked: true });
    const actions = { onRestoreKnown: vi.fn() };
    const { getByRole, queryByRole } = renderHovered(TooltipTest, {
      props: { word, actions, childText: "test" },
    });
    expect(getByRole("button", { name: /un-mark known/i })).toBeTruthy();
    expect(queryByRole("button", { name: /^known$/i })).toBeNull();
  });

  it('does NOT show "Un-mark known" when known_marked is false', () => {
    const word = makeWordToken({ active_state: "learning", srs_item_id: 5, known_marked: false });
    const actions = { onRestoreKnown: vi.fn() };
    const { queryByRole } = renderHovered(TooltipTest, {
      props: { word, actions, childText: "test" },
    });
    expect(queryByRole("button", { name: /un-mark known/i })).toBeNull();
  });

  it('calls onRestoreKnown with srs_item_id when "Un-mark known" clicked', async () => {
    const word = makeWordToken({ active_state: "learning", srs_item_id: 10, known_marked: true });
    const onRestoreKnown = vi.fn();
    const { getByRole } = renderHovered(TooltipTest, {
      props: { word, actions: { onRestoreKnown }, childText: "test" },
    });
    await getByRole("button", { name: /un-mark known/i }).click();
    expect(onRestoreKnown).toHaveBeenCalledWith(10);
  });

  it("shows Reset button for learning/review/relearning/known", () => {
    const word = makeWordToken({ active_state: "review", srs_item_id: 5 });
    const actions = { onSetState: vi.fn() };
    const { getByRole } = renderHovered(TooltipTest, {
      props: { word, actions, childText: "test" },
    });
    expect(getByRole("button", { name: /^reset$/i })).toBeTruthy();
  });

  it("does not show Reset for new state", () => {
    const word = makeWordToken({ active_state: "new", srs_item_id: 5 });
    const actions = { onSetState: vi.fn() };
    const { queryByRole } = renderHovered(TooltipTest, {
      props: { word, actions, childText: "test" },
    });
    expect(queryByRole("button", { name: /^reset$/i })).toBeNull();
  });

  it("calls onCreateInflection with word and sentence when button clicked", async () => {
    const word = makeWordToken({ inflectable: true, active_state: "new", srs_item_id: 1 });
    const onCreateInflection = vi.fn();
    const { getByRole } = renderHovered(TooltipTest, {
      props: {
        word,
        sentence: "to be or not to be",
        actions: { onCreateInflection },
        childText: "test",
      },
    });
    await getByRole("button", { name: "Inflect" }).click();
    expect(onCreateInflection).toHaveBeenCalledWith(word, "to be or not to be");
  });

  it("calls onUntrack with srs_item_id when Ignore clicked", async () => {
    const word = makeWordToken({ active_state: "learning", srs_item_id: 42 });
    const onUntrack = vi.fn();
    const { getByRole } = renderHovered(TooltipTest, {
      props: { word, actions: { onUntrack }, childText: "test" },
    });
    await getByRole("button", { name: /ignore/i }).click();
    expect(onUntrack).toHaveBeenCalledWith(42);
  });

  it("calls onUnignore with id when Un-ignore clicked", async () => {
    const word = makeWordToken({ active_state: "suspended", srs_item_id: 7 });
    const onUnignore = vi.fn();
    const { getByRole } = renderHovered(TooltipTest, {
      props: { word, actions: { onUnignore }, childText: "test" },
    });
    await getByRole("button", { name: /un-ignore/i }).click();
    expect(onUnignore).toHaveBeenCalledWith(7);
  });

  it("calls onSetState with id and 'known' when Known clicked", async () => {
    const word = makeWordToken({ active_state: "learning", srs_item_id: 10 });
    const onSetState = vi.fn();
    const { getByRole } = renderHovered(TooltipTest, {
      props: { word, actions: { onSetState }, childText: "test" },
    });
    await getByRole("button", { name: /^known$/i }).click();
    expect(onSetState).toHaveBeenCalledWith(10, "known");
  });

  it('shows "Ignore" button for unknown word when onIgnoreLemma is provided', () => {
    const word = makeWordToken({ active_state: "unknown", srs_item_id: null });
    const actions = { onIgnoreLemma: vi.fn() };
    const { getByRole } = renderHovered(TooltipTest, {
      props: { word, actions, childText: "test" },
    });
    expect(getByRole("button", { name: /ignore/i })).toBeTruthy();
  });

  it("calls onIgnoreLemma with lemma when Ignore clicked on unknown word", async () => {
    const word = makeWordToken({ active_state: "unknown", srs_item_id: null, lemma: "banka" });
    const onIgnoreLemma = vi.fn();
    const { getByRole } = renderHovered(TooltipTest, {
      props: { word, actions: { onIgnoreLemma }, childText: "test" },
    });
    await getByRole("button", { name: /ignore/i }).click();
    expect(onIgnoreLemma).toHaveBeenCalledWith("banka");
  });

  it('shows "Un-ignore" button for card-less ignored word when onUnignoreLemma is provided', () => {
    const word = makeWordToken({ active_state: "ignored", srs_item_id: null });
    const actions = { onUnignoreLemma: vi.fn() };
    const { getByRole } = renderHovered(TooltipTest, {
      props: { word, actions, childText: "test" },
    });
    expect(getByRole("button", { name: /un-ignore/i })).toBeTruthy();
  });

  it("calls onUnignoreLemma with lemma when Un-ignore clicked on card-less ignored word", async () => {
    const word = makeWordToken({ active_state: "ignored", srs_item_id: null, lemma: "banka" });
    const onUnignoreLemma = vi.fn();
    const { getByRole } = renderHovered(TooltipTest, {
      props: { word, actions: { onUnignoreLemma }, childText: "test" },
    });
    await getByRole("button", { name: /un-ignore/i }).click();
    expect(onUnignoreLemma).toHaveBeenCalledWith("banka");
  });

  it('does NOT show "Un-ignore" for unknown word', () => {
    const word = makeWordToken({ active_state: "unknown", srs_item_id: null });
    const actions = { onUnignoreLemma: vi.fn() };
    const { queryByRole } = renderHovered(TooltipTest, {
      props: { word, actions, childText: "test" },
    });
    expect(queryByRole("button", { name: /un-ignore/i })).toBeNull();
  });

  it("calls onSetState with id and 'new' when Reset clicked", async () => {
    const word = makeWordToken({ active_state: "review", srs_item_id: 15 });
    const onSetState = vi.fn();
    const { getByRole } = renderHovered(TooltipTest, {
      props: { word, actions: { onSetState }, childText: "test" },
    });
    await getByRole("button", { name: /^reset$/i }).click();
    expect(onSetState).toHaveBeenCalledWith(15, "new");
  });

  // --- Mastery label ---

  describe("mastery label", () => {
    it("renders masteryLabel when provided", () => {
      const word = makeWordToken({ active_state: "unknown", srs_item_id: null });
      const { getByRole } = renderHovered(TooltipTest, {
        props: { translation: "hello", word, childText: "zdravo", masteryLabel: "not tracked" },
      });
      expect(getByRole("tooltip").textContent).toContain("not tracked");
    });

    it('renders "known" for known words', () => {
      const word = makeWordToken({ active_state: "known", srs_item_id: 1 });
      const { getByRole } = renderHovered(TooltipTest, {
        props: { translation: "hello", word, childText: "zdravo", masteryLabel: "known" },
      });
      expect(getByRole("tooltip").textContent).toContain("known");
    });

    it('renders "ignored" for ignored words', () => {
      const word = makeWordToken({ active_state: "ignored", srs_item_id: null });
      const { getByRole } = renderHovered(TooltipTest, {
        props: { translation: "hello", word, childText: "zdravo", masteryLabel: "ignored" },
      });
      expect(getByRole("tooltip").textContent).toContain("ignored");
    });

    it("renders percentage for words with numeric progress", () => {
      const word = makeWordToken({ active_state: "learning", progress: 0.5, srs_item_id: 1 });
      const { getByRole } = renderHovered(TooltipTest, {
        props: { translation: "hello", word, childText: "zdravo", masteryLabel: "50%" },
      });
      expect(getByRole("tooltip").textContent).toContain("50%");
    });

    it("does not render mastery line when masteryLabel is null", () => {
      const word = makeWordToken({ active_state: "suspended", progress: null, srs_item_id: 1 });
      const { getByRole } = renderHovered(TooltipTest, {
        props: { translation: "hello", word, childText: "zdravo", masteryLabel: null },
      });
      const tooltip = getByRole("tooltip");
      expect(tooltip.textContent).not.toContain("not tracked");
      expect(tooltip.textContent).not.toContain("known");
      expect(tooltip.textContent).not.toMatch(/\d+%/);
    });
  });

  // --- Mastery sides (twin-rail popover) ---

  describe("masterySides", () => {
    it("renders both lines in order", () => {
      const sides: readonly [string, string] = [
        "Understand: Months · holds ~3 months",
        "Produce: No card",
      ];
      const { getByRole } = renderHovered(TooltipTest, {
        props: { translation: "hello", childText: "zdravo", masterySides: sides },
      });
      const tooltip = getByRole("tooltip");
      expect(tooltip.textContent).toContain("Understand: Months · holds ~3 months");
      expect(tooltip.textContent).toContain("Produce: No card");
      const ttSides = tooltip.querySelector(".tt-sides");
      expect(ttSides).not.toBeNull();
      const spans = ttSides!.querySelectorAll(".tt-side");
      expect(spans.length).toBe(2);
      expect(spans[0].textContent).toBe("Understand: Months · holds ~3 months");
      expect(spans[1].textContent).toBe("Produce: No card");
    });

    it("renders nothing when null", () => {
      const { getByRole } = renderHovered(TooltipTest, {
        props: { translation: "hello", childText: "zdravo", masterySides: null },
      });
      const tooltip = getByRole("tooltip");
      expect(tooltip.querySelector(".tt-sides")).toBeNull();
    });
  });

  // --- Grade button (all grading lives in the popover) ---

  describe("grade button", () => {
    it("renders the grade button with the given label when gradeLabel and onGrade are set", () => {
      const word = makeWordToken({ is_due: true, srs_item_id: 1 });
      const { getByRole } = renderHovered(TooltipTest, {
        props: { word, childText: "test", gradeLabel: "Undo ↩", onGrade: vi.fn() },
      });
      expect(getByRole("button", { name: "Undo ↩" })).toBeTruthy();
    });

    it("calls onGrade when the grade button is clicked, and keeps the popover open", async () => {
      const word = makeWordToken({ is_due: true, srs_item_id: 1 });
      const onGrade = vi.fn();
      const { getByRole, getByText, container } = renderHovered(TooltipTest, {
        props: { word, childText: "test", gradeLabel: "Undo ↩", onGrade },
      });
      const wrap = container.querySelector(".tt-wrap")!;

      await fireEvent.click(getByText("test"));
      expect(wrap.className).toContain("open");

      await fireEvent.click(getByRole("button", { name: "Undo ↩" }));
      expect(onGrade).toHaveBeenCalledTimes(1);
      // Stays open so the user can watch the state advance (cycle) and keep acting.
      expect(wrap.className).toContain("open");
    });

    it("does not render a grade button when gradeLabel is null", () => {
      const word = makeWordToken({ is_due: true, srs_item_id: 1 });
      const { queryByRole } = renderHovered(TooltipTest, {
        props: { word, childText: "test", gradeLabel: null, onGrade: vi.fn() },
      });
      expect(queryByRole("button", { name: /got it|start learning/i })).toBeNull();
    });

    it("does not render a grade button when onGrade is null", () => {
      const word = makeWordToken({ is_due: true, srs_item_id: 1 });
      const { queryByRole } = renderHovered(TooltipTest, {
        props: { word, childText: "test", gradeLabel: "Undo ↩", onGrade: null },
      });
      expect(queryByRole("button", { name: /got it/i })).toBeNull();
    });

    // The grade button's old variant-class feature is gone (bd tunatale-8jgb):
    // the read-ahead "ahead" variant is replaced by the four-rating row below,
    // and the plain grade button no longer has a variant to distinguish it.
    it("renders the four ratings in a .grade-popover row when ratings is set", () => {
      const word = makeWordToken({ is_due: true, srs_item_id: 1 });
      const { container } = renderHovered(TooltipTest, {
        props: { word, childText: "test", ratings: { onRate: vi.fn() } },
      });
      const row = container.querySelector(".grade-popover")!;
      expect(row).toBeTruthy();
      const labels = Array.from(row.querySelectorAll("button")).map((b) =>
        (b.textContent ?? "").trim(),
      );
      expect(labels).toEqual(["Again", "Hard", "Good", "Easy"]);
    });

    it("waits, busy, while a rating saves, and takes no second one", async () => {
      let saved!: () => void;
      const onRate = vi.fn(() => new Promise<void>((r) => (saved = r)));
      const word = makeWordToken({ is_due: true, srs_item_id: 1 });
      const { container, getByRole } = renderHovered(TooltipTest, {
        props: { word, childText: "test", ratings: { onRate } },
      });
      const good = getByRole("button", { name: "Good" }) as HTMLButtonElement;
      await fireEvent.click(good);
      const buttons = [...container.querySelectorAll<HTMLButtonElement>(".grade-popover button")];
      expect(buttons.every((b) => b.disabled)).toBe(true);
      good.click(); // a real click: a disabled button takes none
      expect(onRate).toHaveBeenCalledOnce();
      saved();
      await waitFor(() => expect(buttons.every((b) => !b.disabled)).toBe(true));
    });

    it("renders no rating row for the plain grade button (ratings is null)", () => {
      const word = makeWordToken({ is_due: true, srs_item_id: 1 });
      const { container } = renderHovered(TooltipTest, {
        props: { word, childText: "test", gradeLabel: "Undo ↩", onGrade: vi.fn() },
      });
      expect(container.querySelector(".grade-popover")).toBeNull();
    });

    it("grade button alone makes the popover renderable (counts as content)", () => {
      const { getByRole } = renderHovered(TooltipTest, {
        props: {
          translation: null,
          childText: "test",
          gradeLabel: "Start learning",
          onGrade: vi.fn(),
        },
      });
      expect(getByRole("tooltip")).toBeTruthy();
      expect(getByRole("button", { name: "Start learning" })).toBeTruthy();
    });
  });

  // --- "More…" disclosure (progressive disclosure of the utility actions) ---

  describe("More… disclosure", () => {
    // A tracked learning word with a primary action (the ratings) and three
    // utilities (Ignore / Known / Reset) collapses the utilities behind More….
    function props() {
      return {
        word: makeWordToken({ is_due: true, srs_item_id: 5 }),
        childText: "tap-me",
        ratings: { onRate: vi.fn() },
        actions: { onUntrack: vi.fn(), onSetState: vi.fn() },
      };
    }

    it("hides the utilities behind More… until it is clicked", async () => {
      const { getByRole, queryByRole } = renderHovered(TooltipTest, { props: props() });
      expect(queryByRole("button", { name: /^ignore$/i })).toBeNull();
      await fireEvent.click(getByRole("button", { name: /more…/i }));
      expect(getByRole("button", { name: /^ignore$/i })).toBeTruthy();
      expect(queryByRole("button", { name: /more…/i })).toBeNull();
    });

    it("goes back to collapsed when the popover is closed and reopened", async () => {
      const { getByText, getByRole, queryByRole } = renderHovered(TooltipTest, { props: props() });
      await fireEvent.click(getByText("tap-me"));
      await fireEvent.click(getByRole("button", { name: /more…/i }));
      expect(getByRole("button", { name: /^ignore$/i })).toBeTruthy();

      await fireEvent.click(getByText("tap-me"));
      await tick();
      expect(queryByRole("button", { name: /^ignore$/i })).toBeNull();
      expect(getByRole("button", { name: /more…/i })).toBeTruthy();
    });

    it("goes back to collapsed when the pointer leaves the popover", async () => {
      const { container, getByRole, queryByRole } = renderHovered(TooltipTest, { props: props() });
      const wrap = container.querySelector(".tt-wrap")!;
      await fireEvent.click(getByRole("button", { name: /more…/i }));
      expect(getByRole("button", { name: /^ignore$/i })).toBeTruthy();

      await fireEvent.pointerLeave(wrap);
      await fireEvent.pointerEnter(wrap);
      expect(queryByRole("button", { name: /^ignore$/i })).toBeNull();
      expect(getByRole("button", { name: /more…/i })).toBeTruthy();
    });
  });

  // --- Drill-in button (touch path into a phrase's individual words) ---

  describe("drill-in button", () => {
    it('renders "Words…" when onDrillIn is provided and calls it on click', async () => {
      const onDrillIn = vi.fn();
      const { getByRole } = renderHovered(TooltipTest, {
        props: { translation: "good day", childText: "phrase", onDrillIn },
      });
      await fireEvent.click(getByRole("button", { name: /words…/i }));
      expect(onDrillIn).toHaveBeenCalledTimes(1);
    });

    it('does not render "Words…" when onDrillIn is absent', () => {
      const { queryByRole } = renderHovered(TooltipTest, {
        props: { translation: "good day", childText: "phrase" },
      });
      expect(queryByRole("button", { name: /words…/i })).toBeNull();
    });
  });

  // tunatale-xnv9.18: a long lesson has 300 words, and drawing every word's hidden popover with it
  // was half of the time it took to open.
  describe("the popover is drawn only while it can be seen", () => {
    const props = { translation: "hello", childText: "zdravo", gradeLabel: "Go", onGrade: vi.fn() };
    const popover = (container: HTMLElement) => container.querySelector(".tt");

    it("is not in the page until the word is opened, and leaves when it closes", async () => {
      const { container, getByText } = render(TooltipTest, { props });
      expect(popover(container)).toBeNull();
      await fireEvent.click(getByText("zdravo"));
      expect(popover(container)!.textContent).toContain("hello");
      await fireEvent.click(getByText("zdravo"));
      expect(popover(container)).toBeNull();
    });

    it("is drawn while the pointer is over the word", async () => {
      const { container } = render(TooltipTest, { props });
      const wrap = container.querySelector(".tt-wrap")!;
      await fireEvent.pointerEnter(wrap);
      expect(popover(container)).not.toBeNull();
      await fireEvent.pointerLeave(wrap);
      expect(popover(container)).toBeNull();
    });

    it("is drawn while the focus is on the word or inside the popover", async () => {
      const { container, getByText, getByRole } = render(TooltipTest, { props });
      const child = getByText("zdravo");
      await fireEvent.focusIn(child);
      const button = getByRole("button", { name: "Go" });
      // Tab, from the word to its popover's button: the button must still be there to take it.
      await fireEvent.focusOut(child, { relatedTarget: button });
      expect(button.isConnected).toBe(true);
      await fireEvent.focusOut(button, { relatedTarget: null });
      expect(popover(container)).toBeNull();
    });
  });

  describe("long-press to open / tap to grade", () => {
    it("tooltip is hidden by default (no hover/press)", () => {
      const word = makeWordToken({ is_due: true, srs_item_id: 1 });
      const { container } = renderHovered(TooltipTest, {
        props: { translation: "hello", word, childText: "zdravo" },
      });
      const wrap = container.querySelector(".tt-wrap")!;
      expect(wrap.className).not.toContain("open");
    });

    it("a plain tap OPENS the popover (click-to-open) without suppressing child handlers", async () => {
      const word = makeWordToken({ is_due: true, srs_item_id: 1 });
      const onChildClick = vi.fn();
      const { getByText, container } = renderHovered(TooltipTest, {
        props: { translation: "hello", word, childText: "tap-me", onChildClick },
      });
      const child = getByText("tap-me");
      const wrap = container.querySelector(".tt-wrap")!;

      await fireEvent.pointerDown(child);
      await fireEvent.pointerUp(child);
      await fireEvent.click(child);

      expect(wrap.className).toContain("open");
      expect(onChildClick).toHaveBeenCalledTimes(1);
    });

    it("a second tap closes the popover (toggle)", async () => {
      const word = makeWordToken({ is_due: true, srs_item_id: 1 });
      const { getByText, container } = renderHovered(TooltipTest, {
        props: { translation: "hello", word, childText: "tap-me" },
      });
      const child = getByText("tap-me");
      const wrap = container.querySelector(".tt-wrap")!;

      await fireEvent.click(child);
      expect(wrap.className).toContain("open");

      await fireEvent.click(child);
      expect(wrap.className).not.toContain("open");
    });

    it("a click inside the popover body does not toggle it closed", async () => {
      const word = makeWordToken({ is_due: true, srs_item_id: 1 });
      const { getByText, getByRole, container } = renderHovered(TooltipTest, {
        props: { translation: "hello", word, childText: "tap-me" },
      });
      const wrap = container.querySelector(".tt-wrap")!;

      await fireEvent.click(getByText("tap-me"));
      expect(wrap.className).toContain("open");

      await fireEvent.click(getByRole("tooltip"));
      expect(wrap.className).toContain("open");
    });

    it("a long-press opens the tooltip and suppresses the grade click", async () => {
      vi.useFakeTimers();
      try {
        const word = makeWordToken({ is_due: true, srs_item_id: 1 });
        const onChildClick = vi.fn();
        const { getByText, container } = renderHovered(TooltipTest, {
          props: { translation: "hello", word, childText: "hold-me", onChildClick },
        });
        const child = getByText("hold-me");
        const wrap = container.querySelector(".tt-wrap")!;

        await fireEvent.pointerDown(child);
        vi.advanceTimersByTime(500);
        await tick();
        expect(wrap.className).toContain("open");

        // The click a long-press fires on release must be swallowed (no grade).
        await fireEvent.pointerUp(child);
        await fireEvent.click(child);
        expect(onChildClick).not.toHaveBeenCalled();
      } finally {
        vi.useRealTimers();
      }
    });

    it("pointer movement beyond the jitter threshold cancels the long-press (no open)", async () => {
      vi.useFakeTimers();
      try {
        const word = makeWordToken({ is_due: true, srs_item_id: 1 });
        const { getByText, container } = renderHovered(TooltipTest, {
          props: { translation: "hello", word, childText: "drag-me" },
        });
        const child = getByText("drag-me");
        const wrap = container.querySelector(".tt-wrap")!;

        await fireEvent.pointerDown(child, { clientX: 10, clientY: 10 });
        await fireEvent.pointerMove(child, { clientX: 40, clientY: 10 });
        vi.advanceTimersByTime(500);

        expect(wrap.className).not.toContain("open");
      } finally {
        vi.useRealTimers();
      }
    });

    it("small finger jitter does NOT cancel the long-press (touch tremor)", async () => {
      vi.useFakeTimers();
      try {
        const word = makeWordToken({ is_due: true, srs_item_id: 1 });
        const { getByText, container } = renderHovered(TooltipTest, {
          props: { translation: "hello", word, childText: "hold-me" },
        });
        const child = getByText("hold-me");
        const wrap = container.querySelector(".tt-wrap")!;

        await fireEvent.pointerDown(child, { clientX: 10, clientY: 10 });
        await fireEvent.pointerMove(child, { clientX: 14, clientY: 12 });
        vi.advanceTimersByTime(500);
        await tick();

        expect(wrap.className).toContain("open");
      } finally {
        vi.useRealTimers();
      }
    });

    it("pointer movement with no active press is a no-op", async () => {
      vi.useFakeTimers();
      try {
        const word = makeWordToken({ is_due: true, srs_item_id: 1 });
        const { getByText, container } = renderHovered(TooltipTest, {
          props: { translation: "hello", word, childText: "move-me" },
        });
        const child = getByText("move-me");
        const wrap = container.querySelector(".tt-wrap")!;

        await fireEvent.pointerMove(child, { clientX: 100, clientY: 100 });
        vi.advanceTimersByTime(500);

        expect(wrap.className).not.toContain("open");
      } finally {
        vi.useRealTimers();
      }
    });

    it("pointercancel (browser takes over for scrolling) cancels the long-press", async () => {
      vi.useFakeTimers();
      try {
        const word = makeWordToken({ is_due: true, srs_item_id: 1 });
        const { getByText, container } = renderHovered(TooltipTest, {
          props: { translation: "hello", word, childText: "scroll-me" },
        });
        const child = getByText("scroll-me");
        const wrap = container.querySelector(".tt-wrap")!;

        await fireEvent.pointerDown(child);
        await fireEvent.pointerCancel(child);
        vi.advanceTimersByTime(500);

        expect(wrap.className).not.toContain("open");
      } finally {
        vi.useRealTimers();
      }
    });

    it("a non-primary-button press (right-click) never starts a long-press", async () => {
      vi.useFakeTimers();
      try {
        const word = makeWordToken({ is_due: true, srs_item_id: 1 });
        const { getByText, container } = renderHovered(TooltipTest, {
          props: { translation: "hello", word, childText: "right-click-me" },
        });
        const child = getByText("right-click-me");
        const wrap = container.querySelector(".tt-wrap")!;

        await fireEvent.pointerDown(child, { button: 2 });
        vi.advanceTimersByTime(500);

        expect(wrap.className).not.toContain("open");
      } finally {
        vi.useRealTimers();
      }
    });

    it("suppresses the OS context menu while a press is pending (Android long-press)", async () => {
      vi.useFakeTimers();
      try {
        const word = makeWordToken({ is_due: true, srs_item_id: 1 });
        const { getByText } = renderHovered(TooltipTest, {
          props: { translation: "hello", word, childText: "hold-me" },
        });
        const child = getByText("hold-me");

        await fireEvent.pointerDown(child);
        const notPrevented = await fireEvent.contextMenu(child);
        expect(notPrevented).toBe(false);
      } finally {
        vi.useRealTimers();
      }
    });

    it("suppresses the OS context menu after the long-press completes", async () => {
      vi.useFakeTimers();
      try {
        const word = makeWordToken({ is_due: true, srs_item_id: 1 });
        const { getByText } = renderHovered(TooltipTest, {
          props: { translation: "hello", word, childText: "hold-me" },
        });
        const child = getByText("hold-me");

        await fireEvent.pointerDown(child);
        vi.advanceTimersByTime(500);
        await tick();

        const notPrevented = await fireEvent.contextMenu(child);
        expect(notPrevented).toBe(false);
      } finally {
        vi.useRealTimers();
      }
    });

    it("does NOT suppress the context menu when no press is active (desktop right-click)", async () => {
      const word = makeWordToken({ is_due: true, srs_item_id: 1 });
      const { getByText } = renderHovered(TooltipTest, {
        props: { translation: "hello", word, childText: "right-click-me" },
      });
      const child = getByText("right-click-me");

      const notPrevented = await fireEvent.contextMenu(child);
      expect(notPrevented).toBe(true);
    });

    it("tap-outside (pointerdown) closes an open tooltip", async () => {
      vi.useFakeTimers();
      try {
        const word = makeWordToken({ is_due: true, srs_item_id: 1 });
        const { getByText, container } = renderHovered(TooltipTest, {
          props: { translation: "hello", word, childText: "hold-me" },
        });
        const child = getByText("hold-me");
        const wrap = container.querySelector(".tt-wrap")!;

        await fireEvent.pointerDown(child);
        vi.advanceTimersByTime(500);
        await tick();
        expect(wrap.className).toContain("open");

        await fireEvent.pointerDown(document.body);
        expect(wrap.className).not.toContain("open");
      } finally {
        vi.useRealTimers();
      }
    });

    it("pointerdown inside the open tooltip does NOT close it", async () => {
      vi.useFakeTimers();
      try {
        const word = makeWordToken({ is_due: true, srs_item_id: 1 });
        const { getByText, container } = renderHovered(TooltipTest, {
          props: { translation: "hello", word, childText: "hold-me" },
        });
        const child = getByText("hold-me");
        const wrap = container.querySelector(".tt-wrap")!;

        await fireEvent.pointerDown(child);
        vi.advanceTimersByTime(500);
        await tick();
        expect(wrap.className).toContain("open");

        await fireEvent.pointerDown(child);
        expect(wrap.className).toContain("open");
      } finally {
        vi.useRealTimers();
      }
    });

    it("tapping a DIFFERENT word's wrapper closes this tooltip (scoped outside-check)", async () => {
      vi.useFakeTimers();
      try {
        const word = makeWordToken({ is_due: true, srs_item_id: 1 });
        const first = renderHovered(TooltipTest, {
          props: { translation: "hello", word, childText: "first-word" },
        });
        const second = renderHovered(TooltipTest, {
          props: { translation: "world", word, childText: "second-word" },
        });
        const firstWrap = first.container.querySelector(".tt-wrap")!;

        await fireEvent.pointerDown(first.getByText("first-word"));
        vi.advanceTimersByTime(500);
        await tick();
        expect(firstWrap.className).toContain("open");

        // The old closest('.tt-wrap') check matched ANY wrapper, leaving stale
        // popovers open when the user tapped the next word on touch.
        await fireEvent.pointerDown(second.getByText("second-word"));
        expect(firstWrap.className).not.toContain("open");
      } finally {
        vi.useRealTimers();
      }
    });
  });

  // jsdom has no layout, so the two groups below say what each box measures. By class, not on the
  // element: a popover is measured the moment it is drawn, before a test could reach it.
  const boxes: Record<"tt" | "tt-wrap", (() => DOMRect) | null> = { tt: null, "tt-wrap": null };
  function mockBoxes() {
    const real = Element.prototype.getBoundingClientRect;
    beforeEach(() => {
      vi.spyOn(Element.prototype, "getBoundingClientRect").mockImplementation(function (
        this: Element,
      ) {
        const box = this.classList.contains("tt")
          ? boxes.tt
          : this.classList.contains("tt-wrap")
            ? boxes["tt-wrap"]
            : null;
        return box ? box() : real.call(this);
      });
    });
    afterEach(() => {
      vi.restoreAllMocks();
      boxes.tt = boxes["tt-wrap"] = null;
    });
  }

  describe("viewport edge clamping", () => {
    mockBoxes();

    /** Long-press open with a mocked tooltip rect, then return the tooltip el. */
    async function openWithRect(rect: { left: number; right: number } | null) {
      const word = makeWordToken({ is_due: true, srs_item_id: 1 });
      const { getByText, container } = render(TooltipTest, {
        props: { translation: "hello", word, childText: "clamp-me" },
      });
      const tt = () => container.querySelector<HTMLElement>(".tt")!;
      if (rect) {
        boxes.tt = () =>
          ({
            ...rect,
            top: 0,
            bottom: 20,
            width: rect.right - rect.left,
            height: 20,
            x: rect.left,
            y: 0,
            toJSON: () => ({}),
          }) as DOMRect;
      }
      await fireEvent.pointerDown(getByText("clamp-me"));
      vi.advanceTimersByTime(500);
      await tick();
      return { tt, container };
    }

    /** Hover-reveal (F-8) with a mocked tooltip rect — `open` stays false, like
     * the real `@media (hover: hover)` reveal path. */
    async function hoverWithRect(rect: { left: number; right: number } | null) {
      const word = makeWordToken({ is_due: true, srs_item_id: 1 });
      const { container } = render(TooltipTest, {
        props: { translation: "hello", word, childText: "hover-clamp" },
      });
      const tt = () => container.querySelector<HTMLElement>(".tt")!;
      if (rect) {
        boxes.tt = () =>
          ({
            ...rect,
            top: 0,
            bottom: 20,
            width: rect.right - rect.left,
            height: 20,
            x: rect.left,
            y: 0,
            toJSON: () => ({}),
          }) as DOMRect;
      }
      await fireEvent.pointerEnter(container.querySelector(".tt-wrap")!);
      await tick();
      return { tt, container };
    }

    it("shifts right when the popover would clip the left viewport edge", async () => {
      vi.useFakeTimers();
      try {
        const { tt } = await openWithRect({ left: -20, right: 100 });
        expect(tt().style.transform).toBe("translateX(calc(-50% + 28px))");
      } finally {
        vi.useRealTimers();
      }
    });

    it("shifts left when the popover would clip the right viewport edge", async () => {
      vi.useFakeTimers();
      try {
        // jsdom window.innerWidth is 1024; margin 8 → max right edge 1016.
        const { tt } = await openWithRect({ left: 900, right: 1020 });
        expect(tt().style.transform).toBe("translateX(calc(-50% - 4px))");
      } finally {
        vi.useRealTimers();
      }
    });

    it("applies no shift when the popover fits", async () => {
      vi.useFakeTimers();
      try {
        const { tt } = await openWithRect({ left: 100, right: 200 });
        expect(tt().style.transform).toBe("translateX(calc(-50% + 0px))");
      } finally {
        vi.useRealTimers();
      }
    });

    it("shifts to clamp a HOVER-revealed popover even though open is false", async () => {
      vi.useFakeTimers();
      try {
        // jsdom window.innerWidth is 1024; margin 8 → max right edge 1016.
        const { tt } = await hoverWithRect({ left: 900, right: 1020 });
        expect(tt().style.transform).toBe("translateX(calc(-50% - 4px))");
      } finally {
        vi.useRealTimers();
      }
    });

    it("applies no shift when a HOVER-revealed popover fits", async () => {
      vi.useFakeTimers();
      try {
        const { tt } = await hoverWithRect({ left: 100, right: 200 });
        expect(tt().style.transform).toBe("translateX(calc(-50% + 0px))");
      } finally {
        vi.useRealTimers();
      }
    });

    it("clears the clamp when the pointer leaves a hovered wrap", async () => {
      vi.useFakeTimers();
      try {
        const { tt, container } = await hoverWithRect({ left: 900, right: 1020 });
        expect(tt().style.transform).toBe("translateX(calc(-50% - 4px))");

        await fireEvent.pointerLeave(container.querySelector(".tt-wrap")!);
        expect(tt()).toBeNull();
        boxes.tt = null; // nothing to measure, so a placement left over would show
        await fireEvent.pointerEnter(container.querySelector(".tt-wrap")!);
        expect(tt().style.transform).toBe("translateX(calc(-50% + 0px))");
      } finally {
        vi.useRealTimers();
      }
    });

    it("clamps against a horizontally-clipping ancestor instead of the viewport", async () => {
      vi.useFakeTimers();
      try {
        const word = makeWordToken({ is_due: true, srs_item_id: 1 });
        const { getByText, container } = render(TooltipTest, {
          props: { translation: "hello", word, childText: "clamp-me" },
        });
        const tt = () => container.querySelector<HTMLElement>(".tt")!;
        // jsdom reports inline overflow-x through getComputedStyle, so the
        // render container stands in for .transcript-wrapper.
        container.style.overflowX = "hidden";
        container.getBoundingClientRect = () =>
          ({
            left: 50,
            right: 500,
            top: 0,
            bottom: 400,
            width: 450,
            height: 400,
            x: 50,
            y: 0,
            toJSON: () => ({}),
          }) as DOMRect;
        boxes.tt = () =>
          ({
            left: 10,
            right: 200,
            top: 0,
            bottom: 20,
            width: 190,
            height: 20,
            x: 10,
            y: 0,
            toJSON: () => ({}),
          }) as DOMRect;

        await fireEvent.pointerDown(getByText("clamp-me"));
        vi.advanceTimersByTime(500);
        await tick();

        // minLeft = 50 + 8 = 58; tooltip left 10 < 58 → shiftX = 58 - 10 = 48.
        expect(tt().style.transform).toBe("translateX(calc(-50% + 48px))");
      } finally {
        vi.useRealTimers();
      }
    });

    // bd tunatale-nvbm. The mocks above return one fixed rect, which is what a
    // browser reports only the FIRST time the clamp runs. Once a shift is
    // applied the popover has moved, so a second measurement includes it. These
    // mocks follow the applied transform, and report an all-zero rect while the
    // popover is not displayed (`display: none` has no box).
    function mockLiveRect(
      tt: () => HTMLElement,
      natural: { left: number; right: number },
      displayed: () => boolean,
    ) {
      boxes.tt = () => {
        // jsdom 31 serializes calc() as browsers do: `-50% + -4px` reads back
        // as `-50% - 4px`, so the sign is the operator, not part of the number.
        const m = /([+-]) ([\d.]+)px/.exec(tt().style.transform);
        const applied = m ? Number(m[2]) * (m[1] === "-" ? -1 : 1) : 0;
        const left = displayed() ? natural.left + applied : 0;
        const right = displayed() ? natural.right + applied : 0;
        return {
          left,
          right,
          top: 0,
          bottom: displayed() ? 20 : 0,
          width: right - left,
          height: displayed() ? 20 : 0,
          x: left,
          y: 0,
          toJSON: () => ({}),
        } as DOMRect;
      };
    }

    it("a long-press held on a touch screen clamps from where the popover really is", async () => {
      vi.useFakeTimers();
      try {
        const word = makeWordToken({ is_due: true, srs_item_id: 1 });
        const { getByText, container } = render(TooltipTest, {
          props: { translation: "hello", word, childText: "press-me" },
        });
        const tt = () => container.querySelector<HTMLElement>(".tt")!;
        const wrap = container.querySelector<HTMLElement>(".tt-wrap")!;
        // Coarse pointer: nothing is displayed on hover, only once `open`.
        mockLiveRect(tt, { left: -80, right: 220 }, () => wrap.classList.contains("open"));

        // A finger going down enters the wrap, and stays there for the hold.
        await fireEvent.pointerEnter(wrap);
        await tick();
        // Not displayed yet, so there is nothing to clamp.
        expect(tt().style.transform).toBe("translateX(calc(-50% + 0px))");

        await fireEvent.pointerDown(getByText("press-me"));
        vi.advanceTimersByTime(500);
        await tick();

        // minLeft 8, natural left -80 → shift 88, popover left lands ON the margin.
        expect(tt().style.transform).toBe("translateX(calc(-50% + 88px))");
        expect(tt().getBoundingClientRect().left).toBe(8);
      } finally {
        vi.useRealTimers();
      }
    });

    it("clicking a hover-clamped popover open keeps it clamped", async () => {
      vi.useFakeTimers();
      try {
        const word = makeWordToken({ is_due: true, srs_item_id: 1 });
        const { container } = render(TooltipTest, {
          props: { translation: "hello", word, childText: "hover-then-click" },
        });
        const tt = () => container.querySelector<HTMLElement>(".tt")!;
        const wrap = container.querySelector<HTMLElement>(".tt-wrap")!;
        // Fine pointer: the hover reveal IS displayed.
        mockLiveRect(tt, { left: 900, right: 1020 }, () => true);

        await fireEvent.pointerEnter(wrap);
        await tick();
        expect(tt().style.transform).toBe("translateX(calc(-50% - 4px))");

        await fireEvent.click(wrap);
        await tick();
        expect(wrap.classList.contains("open")).toBe(true);
        // Still clamped: re-measuring an already-shifted popover must not undo it.
        expect(tt().style.transform).toBe("translateX(calc(-50% - 4px))");
        expect(tt().getBoundingClientRect().right).toBe(1016);
      } finally {
        vi.useRealTimers();
      }
    });

    it("opening with no tooltip content (suppressed/empty) does not crash the clamp", async () => {
      vi.useFakeTimers();
      try {
        const { getByText, container, queryByRole } = render(TooltipTest, {
          props: { translation: null, childText: "empty-me" },
        });
        const wrap = container.querySelector(".tt-wrap")!;

        await fireEvent.pointerDown(getByText("empty-me"));
        vi.advanceTimersByTime(500);
        await tick();

        expect(wrap.className).toContain("open");
        expect(queryByRole("tooltip")).toBeNull();
      } finally {
        vi.useRealTimers();
      }
    });
  });

  describe("vertical flip when there is no room above", () => {
    mockBoxes();

    /* The popover is `bottom: 100%` — always above the word. A word at the top
     * of the visible area therefore pushed its popover off-screen: measured on
     * the real page, a word at y=8 put the popover at y=-83 of 91px tall, i.e.
     * 91% invisible. A second cause sits just below that: `nav.global-nav` is
     * sticky with z-index 50 while `.tt` is 30, so a popover that DOES fit can
     * still be painted under the nav. `--tt-safe-top` is how the layout tells
     * the popover where the chrome ends; the flip uses it as the ceiling. */
    function openAt(anchorTop: number, ttHeight: number, safeTop = 0) {
      document.documentElement.style.setProperty("--tt-safe-top", `${safeTop}px`);
      const word = makeWordToken({ is_due: true, srs_item_id: 1 });
      const { container } = render(TooltipTest, {
        props: { translation: "hello", word, childText: "flip-me" },
      });
      const tt = () => container.querySelector<HTMLElement>(".tt")!;
      const wrap = container.querySelector<HTMLElement>(".tt-wrap")!;
      boxes.tt = () =>
        ({
          left: 100,
          right: 300,
          top: anchorTop - ttHeight,
          bottom: anchorTop,
          width: 200,
          height: ttHeight,
          x: 100,
          y: anchorTop - ttHeight,
          toJSON: () => ({}),
        }) as DOMRect;
      boxes["tt-wrap"] = () =>
        ({
          left: 100,
          right: 300,
          top: anchorTop,
          bottom: anchorTop + 18,
          width: 200,
          height: 18,
          x: 100,
          y: anchorTop,
          toJSON: () => ({}),
        }) as DOMRect;
      return { tt, wrap, container };
    }

    afterEach(() => document.documentElement.style.removeProperty("--tt-safe-top"));

    it("stays above the word when there is room", async () => {
      const { tt, container } = openAt(500, 91);
      await fireEvent.pointerEnter(container.querySelector(".tt-wrap")!);
      await tick();
      expect(tt().className).not.toContain("tt-below");
    });

    it("flips below when the popover would clear the top of the screen", async () => {
      const { tt, container } = openAt(8, 91);
      await fireEvent.pointerEnter(container.querySelector(".tt-wrap")!);
      await tick();
      expect(tt().className).toContain("tt-below");
    });

    // The real regression: the word fits on screen, but not above the sticky nav.
    it("flips below when the space above is taken by sticky chrome", async () => {
      const { tt, container } = openAt(100, 91, 56);
      await fireEvent.pointerEnter(container.querySelector(".tt-wrap")!);
      await tick();
      expect(tt().className).toContain("tt-below");
    });

    it("does not flip when the chrome still leaves room", async () => {
      const { tt, container } = openAt(200, 91, 56);
      await fireEvent.pointerEnter(container.querySelector(".tt-wrap")!);
      await tick();
      expect(tt().className).not.toContain("tt-below");
    });

    /* bd tunatale-dmw4: on a phone, opening More… could leave the popover cut
     * off (Cebuano lesson 5, the first "ko"). The flip and the clamp were
     * measured when the popover opened, short; expanding it made it taller and
     * wider, and neither placement ran again. */
    function moreProps() {
      return {
        translation: "my",
        word: makeWordToken({ is_due: true, srs_item_id: 5 }),
        childText: "ko",
        ratings: { onRate: vi.fn() },
        actions: { onUntrack: vi.fn(), onSetState: vi.fn() },
      };
    }

    it("flips below when More… makes the popover too tall for the room above", async () => {
      let ttHeight = 91;
      const anchorTop = 200;
      const { container, getByRole } = render(TooltipTest, { props: moreProps() });
      const tt = () => container.querySelector<HTMLElement>(".tt")!;
      const wrap = container.querySelector<HTMLElement>(".tt-wrap")!;
      boxes.tt = () =>
        ({
          left: 100,
          right: 300,
          top: anchorTop - ttHeight,
          bottom: anchorTop,
          width: 200,
          height: ttHeight,
          x: 100,
          y: anchorTop - ttHeight,
          toJSON: () => ({}),
        }) as DOMRect;
      boxes["tt-wrap"] = () =>
        ({
          left: 100,
          right: 300,
          top: anchorTop,
          bottom: anchorTop + 18,
          width: 200,
          height: 18,
          x: 100,
          y: anchorTop,
          toJSON: () => ({}),
        }) as DOMRect;

      await fireEvent.pointerEnter(wrap);
      await tick();
      expect(tt().className).not.toContain("tt-below");

      ttHeight = 260; // the utilities are in: 192px of room above is no longer enough
      await fireEvent.click(getByRole("button", { name: /more…/i }));
      await tick();
      expect(tt().className).toContain("tt-below");
    });

    it("clamps again when More… makes the popover wider", async () => {
      let natural = { left: 100, right: 300 };
      const { container, getByRole } = render(TooltipTest, { props: moreProps() });
      const tt = () => container.querySelector<HTMLElement>(".tt")!;
      const wrap = container.querySelector<HTMLElement>(".tt-wrap")!;
      boxes.tt = () => {
        // jsdom 31 serializes calc() as browsers do: `-50% + -4px` reads back
        // as `-50% - 4px`, so the sign is the operator, not part of the number.
        const m = /([+-]) ([\d.]+)px/.exec(tt().style.transform);
        const applied = m ? Number(m[2]) * (m[1] === "-" ? -1 : 1) : 0;
        const left = natural.left + applied;
        const right = natural.right + applied;
        return {
          left,
          right,
          top: 0,
          bottom: 20,
          width: right - left,
          height: 20,
          x: left,
          y: 0,
          toJSON: () => ({}),
        } as DOMRect;
      };

      await fireEvent.pointerEnter(wrap);
      await tick();
      expect(tt().style.transform).toBe("translateX(calc(-50% + 0px))");

      natural = { left: 800, right: 1100 }; // jsdom's 1024px viewport: maxRight 1016
      await fireEvent.click(getByRole("button", { name: /more…/i }));
      await tick();
      expect(tt().style.transform).toBe("translateX(calc(-50% - 84px))");
    });

    it("clears the flip when the popover is dismissed", async () => {
      const { tt, container } = openAt(8, 91);
      const wrap = container.querySelector<HTMLElement>(".tt-wrap")!;
      await fireEvent.pointerEnter(wrap);
      await tick();
      expect(tt().className).toContain("tt-below");
      await fireEvent.pointerLeave(wrap);
      expect(tt()).toBeNull();
      boxes["tt-wrap"] = () => new DOMRect(100, 500, 200, 18);
      await fireEvent.pointerEnter(wrap);
      expect(tt().className).not.toContain("tt-below");
    });
  });

  // --- "Phrase…" (bd tunatale-1409): start a phrase at this word. Its own
  // callback prop (not a TooltipActions entry) because it is a reader action,
  // like onDrillIn. It is a UTILITY, so it collapses behind More… by default.
  // Rendered directly (not through TooltipTest) so the harness stays untouched.
  describe("Phrase… utility", () => {
    const child = (text: string) =>
      createRawSnippet(() => ({ render: () => `<span>${text}</span>` }));

    it("is absent when onStartPhrase is not given", () => {
      const { queryByRole } = renderHovered(Tooltip, {
        props: { translation: "hello", children: child("hi") },
      });
      expect(queryByRole("button", { name: /phrase…/i })).toBeNull();
    });

    it("renders directly when it is the only utility", () => {
      const { getByRole } = renderHovered(Tooltip, {
        props: { translation: "hello", onStartPhrase: vi.fn(), children: child("hi") },
      });
      expect(getByRole("button", { name: /phrase…/i })).toBeTruthy();
    });

    it("collapses behind More… when a primary action shares it with another utility", async () => {
      // A due tracked word gives the ratings row (a primary action) and two
      // utilities (Ignore, Reset), so adding Phrase… makes three — More….
      const { getByRole, queryByRole } = renderHovered(Tooltip, {
        props: {
          word: makeWordToken({ is_due: true, srs_item_id: 5 }),
          ratings: { onRate: vi.fn() },
          actions: { onUntrack: vi.fn(), onSetState: vi.fn() },
          onStartPhrase: vi.fn(),
          children: child("hi"),
        },
      });
      expect(queryByRole("button", { name: /phrase…/i })).toBeNull();
      await fireEvent.click(getByRole("button", { name: /more…/i }));
      expect(getByRole("button", { name: /phrase…/i })).toBeTruthy();
    });

    it("keeps the expanded utilities when the pointer leaves a click-opened popover", async () => {
      // A touch tap fires pointerleave right after pointerup and before the
      // synthesized click (bd tunatale-1409): collapsing More… there re-rendered
      // the row and the tap landed on the wrong button. So a pointerleave on a
      // CLICK-OPENED popover must leave the expanded set alone; only the hover
      // path (open === false) collapses on leave.
      const { container, getByText, getByRole, queryByRole } = renderHovered(Tooltip, {
        props: {
          word: makeWordToken({ is_due: true, srs_item_id: 5 }),
          ratings: { onRate: vi.fn() },
          actions: { onUntrack: vi.fn(), onSetState: vi.fn() },
          onStartPhrase: vi.fn(),
          children: child("open-me"),
        },
      });
      const wrap = container.querySelector<HTMLElement>(".tt-wrap")!;
      await fireEvent.click(getByText("open-me"));
      await fireEvent.click(getByRole("button", { name: /more…/i }));
      expect(getByRole("button", { name: /phrase…/i })).toBeTruthy();

      await fireEvent.pointerLeave(wrap);
      expect(getByRole("button", { name: /phrase…/i })).toBeTruthy();
      expect(queryByRole("button", { name: /more…/i })).toBeNull();
    });

    it("calls onStartPhrase and closes the popover when clicked", async () => {
      const onStartPhrase = vi.fn();
      const { container, getByText, getByRole } = renderHovered(Tooltip, {
        props: { translation: "hi", onStartPhrase, children: child("open-me") },
      });
      const wrap = container.querySelector<HTMLElement>(".tt-wrap")!;
      await fireEvent.click(getByText("open-me"));
      expect(wrap.classList.contains("open")).toBe(true);

      await fireEvent.click(getByRole("button", { name: /phrase…/i }));
      expect(onStartPhrase).toHaveBeenCalledTimes(1);
      expect(wrap.classList.contains("open")).toBe(false);
    });
  });

  // --- "Cloze…" (tunatale-h0q3.69): open the line editor under this word's line.
  // A reader action like Phrase…, and a UTILITY: it counts toward More… (design § 6).
  describe("Cloze… utility", () => {
    const child = (text: string) =>
      createRawSnippet(() => ({ render: () => `<span>${text}</span>` }));

    it("is absent when onCloze is not given", () => {
      const { queryByRole } = renderHovered(Tooltip, {
        props: { translation: "hello", children: child("hi") },
      });
      expect(queryByRole("button", { name: /cloze…/i })).toBeNull();
    });

    it("counts as a utility: a primary action plus Cloze… and one more hides both behind More…", async () => {
      // Ratings (primary) + Phrase… + Cloze… = two utilities: collapsed. Without Cloze… the one
      // utility (Phrase…) would render directly, so this fails if Cloze… is not counted.
      const { getByRole, queryByRole } = renderHovered(Tooltip, {
        props: {
          translation: "hi",
          ratings: { onRate: vi.fn() },
          onStartPhrase: vi.fn(),
          onCloze: vi.fn(),
          children: child("hi"),
        },
      });
      expect(queryByRole("button", { name: /cloze…/i })).toBeNull();
      expect(queryByRole("button", { name: /phrase…/i })).toBeNull();
      await fireEvent.click(getByRole("button", { name: /more…/i }));
      expect(getByRole("button", { name: /cloze…/i })).toBeTruthy();
    });

    it("renders directly when it is the only utility beside a primary action", () => {
      const { getByRole, queryByRole } = renderHovered(Tooltip, {
        props: {
          translation: "hi",
          ratings: { onRate: vi.fn() },
          onCloze: vi.fn(),
          children: child("hi"),
        },
      });
      expect(getByRole("button", { name: /cloze…/i })).toBeTruthy();
      expect(queryByRole("button", { name: /more…/i })).toBeNull();
    });

    it("calls onCloze and closes the popover when clicked", async () => {
      const onCloze = vi.fn();
      const { container, getByText, getByRole } = renderHovered(Tooltip, {
        props: { translation: "hi", onCloze, children: child("open-me") },
      });
      const wrap = container.querySelector<HTMLElement>(".tt-wrap")!;
      await fireEvent.click(getByText("open-me"));
      await fireEvent.click(getByRole("button", { name: /cloze…/i }));
      expect(onCloze).toHaveBeenCalledTimes(1);
      expect(wrap.classList.contains("open")).toBe(false);
    });
  });
});

// tunatale-v7c4.2: the word has its own long-press (it opens the popover), so a press on
// it shows no English; the labels inside the popover do, like every other label.
describe("long-press on a switched label inside the popover", () => {
  const KNOWN = "tooltip.known" as MessageKey;
  const DUE = "tooltip.due" as MessageKey;
  let stop: () => void;

  beforeEach(() => {
    vi.useFakeTimers();
    registerCatalog("ceb", { [KNOWN]: "Nahibal-an", [DUE]: "Atol na" });
    setLocale("ceb");
    setSwitched(new Set([KNOWN, DUE]));
    stop = startLabelReveal();
  });
  afterEach(() => {
    stop();
    vi.useRealTimers();
    setSwitched(new Set());
    setLocale("en");
  });

  const bubble = () => document.querySelector("[data-label-reveal]")?.textContent ?? null;
  async function hold(el: Element) {
    await fireEvent.pointerDown(el);
    vi.advanceTimersByTime(450);
    await tick();
  }
  async function release(el: Element) {
    await fireEvent.pointerUp(el);
    await fireEvent.click(el);
  }

  async function open(childText = "balay") {
    const onSetState = vi.fn().mockResolvedValue(undefined);
    const word = makeWordToken({
      srs_item_id: 1,
      active_state: "learning",
      is_due: true,
      known_marked: false,
    });
    const r = renderHovered(TooltipTest, {
      props: { translation: "house", word, childText, actions: { onSetState } },
    });
    const child = r.container.querySelector(".tt-wrap > span")!;
    expect(child.textContent).toBe(childText);
    await hold(child);
    const onWord = bubble();
    await release(child);
    expect(r.container.querySelector(".tt-wrap.open")).toBeTruthy();
    return { ...r, onSetState, onWord };
  }

  it("shows a button's English, and does not press it; a tap then does", async () => {
    const { getByText, onSetState } = await open();
    const known = getByText("Nahibal-an");
    await hold(known);
    expect(bubble()).toBe("Known");
    await release(known);
    expect(bubble()).toBeNull();
    expect(onSetState).not.toHaveBeenCalled();
    await fireEvent.pointerDown(known);
    await release(known);
    expect(onSetState).toHaveBeenCalledTimes(1);
  });

  it("shows the English of a line that is no button", async () => {
    const { getByText } = await open();
    await hold(getByText("Atol na"));
    expect(bubble()).toBe("Due");
  });

  it("leaves the word's own press alone, even when the word reads like a label", async () => {
    const { onWord } = await open("Atol na");
    expect(onWord).toBeNull();
    expect(bubble()).toBeNull();
  });
});
