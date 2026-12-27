/**
 * Tests for Transcript.svelte component.
 */
import { describe, it, expect, vi, beforeEach } from "vitest";
import { fireEvent, waitFor } from "@testing-library/svelte";
import { renderHovered as render } from "../../test/hoverWords";
import Transcript from "./Transcript.svelte";
import { tick } from "svelte";
import { readerEnglishPref } from "#lib/stores/readerEnglishPref.svelte.js";
import { api } from "#lib/api.js";
import type { Cue, LessonDetail, TranscriptData, WordToken } from "#lib/api.js";
import type { PlaybackController } from "#lib/playback/playbackController.svelte.js";
import type { MessageKey } from "#lib/i18n/i18n.svelte.js";
import { registerCatalog, setLocale, setSwitched } from "#lib/i18n/i18n.svelte.js";

vi.mock("#lib/api.js", () => ({
  api: { translateTerm: vi.fn() },
}));

const baseTranscript: TranscriptData = {
  lesson_id: "l1",
  key_phrases: [],
  dialogue_lines: [],
};

const transcriptWithPhrases: TranscriptData = {
  lesson_id: "l1",
  key_phrases: [
    { phrase: "dober dan", translation: "good day" },
    { phrase: "hvala", translation: "thank you" },
  ],
  dialogue_lines: [],
};

const transcriptWithDialogue: TranscriptData = {
  lesson_id: "l1",
  key_phrases: [],
  dialogue_lines: [
    {
      role: "Petra",
      sentence: "",
      words: [
        {
          surface: "zdravo",
          lemma: "zdravo",
          srs_state: "new",
          srs_item_id: null,
          translation: null,
          collocation_span_id: null,
          collocation_start: false,
          collocation_srs_state: null,
          collocation_lemma: null,
          collocation_translation: null,
          card_type: null,
          active_state: "new",
          active_direction: null,
          is_due: false,
          progress: null,
          inflectable: false,
          inflection_feature: null,
          known_marked: false,
        },
      ],
    },
  ],
};

const transcriptWithCollocation: TranscriptData = {
  lesson_id: "l1",
  key_phrases: [],
  dialogue_lines: [
    {
      role: "Petra",
      sentence: "",
      words: [
        {
          surface: "dober",
          lemma: "dober",
          srs_state: "new",
          srs_item_id: null,
          translation: "good",
          collocation_span_id: 99,
          collocation_is_due: true,
          collocation_start: true,
          collocation_srs_state: "learning",
          collocation_lemma: "dober dan",
          collocation_translation: "good day",
          card_type: null,
          active_state: "new",
          active_direction: null,
          is_due: false,
          progress: null,
          inflectable: false,
          inflection_feature: null,
          known_marked: false,
        },
        {
          surface: "dan",
          lemma: "dan",
          srs_state: "new",
          srs_item_id: null,
          translation: "day",
          collocation_span_id: 99,
          collocation_is_due: true,
          collocation_start: false,
          collocation_srs_state: "learning",
          collocation_lemma: "dober dan",
          collocation_translation: "good day",
          card_type: null,
          active_state: "new",
          active_direction: null,
          is_due: false,
          progress: null,
          inflectable: false,
          inflection_feature: null,
          known_marked: false,
        },
        {
          surface: "hvala",
          lemma: "hvala",
          srs_state: "unknown",
          srs_item_id: null,
          translation: null,
          collocation_span_id: null,
          collocation_start: false,
          collocation_srs_state: null,
          collocation_lemma: null,
          collocation_translation: null,
          card_type: null,
          active_state: "new",
          active_direction: null,
          is_due: false,
          progress: null,
          inflectable: false,
          inflection_feature: null,
          known_marked: false,
        },
      ],
    },
  ],
};

const baseWord = {
  srs_state: "new",
  srs_item_id: null,
  translation: null,
  collocation_span_id: null,
  collocation_start: false,
  collocation_srs_state: null,
  collocation_lemma: null,
  collocation_translation: null,
  card_type: null,
  active_state: "new",
  active_direction: null,
  is_due: false,
  progress: null,
  inflectable: false,
  inflection_feature: null,
  known_marked: false,
} as const;

function makeWord(surface: string, overrides: Record<string, unknown> = {}) {
  return { ...baseWord, surface, lemma: surface, ...overrides };
}

const transcriptMultiWord: TranscriptData = {
  lesson_id: "l1",
  key_phrases: [],
  dialogue_lines: [
    {
      role: "Petra",
      sentence: "",
      words: [makeWord("Han"), makeWord("gikk"), makeWord("mot")],
    },
  ],
};

const transcriptCollocationInnerWords: TranscriptData = {
  lesson_id: "l1",
  key_phrases: [],
  dialogue_lines: [
    {
      role: "Petra",
      sentence: "",
      words: [
        makeWord("mot", {
          collocation_span_id: 1,
          collocation_start: true,
          collocation_srs_state: "learning",
          collocation_lemma: "mot, imot",
          collocation_translation: "towards",
          collocation_is_due: true,
        }),
        makeWord("imot", {
          collocation_span_id: 1,
          collocation_start: false,
          collocation_srs_state: "learning",
          collocation_lemma: "mot, imot",
          collocation_translation: "towards",
          collocation_is_due: true,
        }),
      ],
    },
  ],
};

function defaultProps(overrides = {}) {
  return {
    transcript: baseTranscript,
    onWordClick: vi.fn(),
    ...overrides,
  };
}

describe("Transcript", () => {
  beforeEach(() => {
    readerEnglishPref.set("off");
  });

  it("renders key phrases when present", () => {
    const { getByText } = render(Transcript, {
      props: defaultProps({ transcript: transcriptWithPhrases }),
    });
    expect(getByText("Key Phrases")).toBeTruthy();
    expect(getByText("dober dan")).toBeTruthy();
    expect(getByText("good day")).toBeTruthy();
  });

  it("does not render Key Phrases section when empty", () => {
    const { queryByText } = render(Transcript, { props: defaultProps() });
    expect(queryByText("Key Phrases")).toBeFalsy();
  });

  it("renders dialogue lines when present", () => {
    const { getByText, container } = render(Transcript, {
      props: defaultProps({ transcript: transcriptWithDialogue }),
    });
    expect(getByText("Dialogue")).toBeTruthy();
    const chip = container.querySelector(".dialogue-role-chip") as HTMLElement;
    expect(chip).toBeTruthy();
    expect(chip.getAttribute("title")).toBe("Petra");
  });

  it("does not render Dialogue section when empty", () => {
    const { queryByText } = render(Transcript, { props: defaultProps() });
    expect(queryByText("Dialogue")).toBeFalsy();
  });

  it("wraps collocation tokens in a collocation-span container", () => {
    const { container } = render(Transcript, {
      props: defaultProps({ transcript: transcriptWithCollocation }),
    });
    const spans = container.querySelectorAll(".collocation-span");
    expect(spans.length).toBe(1);
  });

  it("collocation-span contains both tokens", () => {
    const { container } = render(Transcript, {
      props: defaultProps({ transcript: transcriptWithCollocation }),
    });
    const span = container.querySelector(".collocation-span");
    expect(span).not.toBeNull();
    expect(span!.textContent).toContain("dober");
    expect(span!.textContent).toContain("dan");
  });

  it("word outside collocation is not inside a collocation-span", () => {
    const { container } = render(Transcript, {
      props: defaultProps({ transcript: transcriptWithCollocation }),
    });
    // 'hvala' should not be inside .collocation-span
    const spans = container.querySelectorAll(".collocation-span");
    for (const span of spans) {
      expect(span.textContent).not.toContain("hvala");
    }
  });

  describe("collocation click behavior", () => {
    it("plain click on collocation wrapper does NOT grade (grading lives in the popover)", async () => {
      const onCollocationStateChange = vi.fn();
      const { container } = render(Transcript, {
        props: defaultProps({
          transcript: transcriptWithCollocation,
          onCollocationStateChange,
        }),
      });
      const span = container.querySelector(".collocation-span") as HTMLElement;
      await fireEvent.click(span);
      expect(onCollocationStateChange).not.toHaveBeenCalled();
    });

    it("a due phrase's popover shows the four ratings and 'Words…', and a rating fires onCollocationStateChange", async () => {
      const onCollocationStateChange = vi.fn();
      const { getByRole, getByText, queryByRole } = render(Transcript, {
        props: defaultProps({
          transcript: transcriptWithCollocation,
          onCollocationStateChange,
        }),
      });
      // collocation_is_due → the four ratings, in the review card's order.
      for (const label of ["Again", "Hard", "Good", "Easy"]) expect(getByText(label)).toBeTruthy();
      expect(getByRole("button", { name: /words…/i })).toBeTruthy();
      // The undo affordance is not the phrasing here — these are live ratings.
      expect(queryByRole("button", { name: "Undo ↩" })).toBeNull();

      await fireEvent.click(getByText("Hard"));
      expect(onCollocationStateChange).toHaveBeenCalledWith(99, "hard");
    });

    it("shows no collocation grade button when onCollocationStateChange is not provided", () => {
      const { queryByRole } = render(Transcript, {
        props: defaultProps({
          transcript: transcriptWithCollocation,
          onCollocationStateChange: undefined,
        }),
      });
      expect(queryByRole("button", { name: "Again" })).toBeNull();
    });

    it("a phrase's popover says nothing of its first word: no Due of the word's, no Ignore or Known", () => {
      // They acted on the first word, and with no handler passed they threw (2026-12-25).
      const data: TranscriptData = JSON.parse(JSON.stringify(transcriptWithCollocation));
      const first = data.dialogue_lines[0].words.find((w) => w.collocation_span_id !== null)!;
      Object.assign(first, { is_due: true, srs_item_id: 772, active_state: "review" });
      const { container } = render(Transcript, { props: defaultProps({ transcript: data }) });
      const popover = container
        .querySelector(".collocation-span")!
        .parentElement!.querySelector(":scope > .tt")!;
      expect(popover.querySelector(".tt-translation")!.textContent).toBe("good day");
      expect(popover.querySelector(".tt-state")).toBeNull();
      expect([...popover.querySelectorAll("button")].map((b) => b.textContent)).toEqual(["Words…"]);
    });

    it("shows no grade button when the collocation is not due (parity with words)", () => {
      const notDue: TranscriptData = JSON.parse(JSON.stringify(transcriptWithCollocation));
      for (const w of notDue.dialogue_lines[0].words) {
        if (w.collocation_span_id !== null) w.collocation_is_due = false;
      }
      const { queryByRole } = render(Transcript, {
        props: defaultProps({
          transcript: notDue,
          onCollocationStateChange: vi.fn(),
        }),
      });
      expect(queryByRole("button", { name: "Again" })).toBeNull();
    });

    it('phrase popover shows "Undo ↩" when undoableItemId matches the span, and fires onCollocationUndo', async () => {
      const onCollocationStateChange = vi.fn();
      const onCollocationUndo = vi.fn();
      const { getByRole, queryByRole } = render(Transcript, {
        props: defaultProps({
          transcript: transcriptWithCollocation,
          onCollocationStateChange,
          onCollocationUndo,
          undoableItemId: 99,
        }),
      });
      await fireEvent.click(getByRole("button", { name: "Undo ↩" }));
      expect(onCollocationUndo).toHaveBeenCalledWith(99);
      expect(onCollocationStateChange).not.toHaveBeenCalled();
      // Undo replaces the rating row entirely — no ratings beside it.
      for (const label of ["Again", "Hard", "Good", "Easy"])
        expect(queryByRole("button", { name: label })).toBeNull();
    });

    it("phrase popover shows the normal grade button when undoableItemId is a different id", () => {
      const { queryByRole, getByText } = render(Transcript, {
        props: defaultProps({
          transcript: transcriptWithCollocation,
          onCollocationStateChange: vi.fn(),
          onCollocationUndo: vi.fn(),
          undoableItemId: 12345,
        }),
      });
      expect(getByText("Again")).toBeTruthy();
      expect(queryByRole("button", { name: "Undo ↩" })).toBeNull();
    });

    it('clicking "Words…" switches the phrase to per-word popovers (like Alt)', async () => {
      const { container, getByRole, queryByText } = render(Transcript, {
        props: defaultProps({ transcript: transcriptWithCollocation }),
      });
      const collSpan = container.querySelector(".collocation-span") as HTMLElement;
      const outerWrap = collSpan.parentElement as HTMLElement;
      const groupTooltip = () =>
        Array.from(outerWrap.children).find((el) => el.getAttribute("role") === "tooltip") ?? null;

      // Default: group tooltip exists, no per-word tooltip content.
      expect(groupTooltip()).not.toBeNull();
      expect(queryByText("good")).toBeNull();

      await fireEvent.click(getByRole("button", { name: /words…/i }));

      // Drilled in: group tooltip suppressed, inner word tooltip ("good") present.
      expect(groupTooltip()).toBeNull();
      expect(queryByText("good")).not.toBeNull();
    });

    it("tapping outside the phrase exits drill-in mode", async () => {
      const { getByRole, queryByText } = render(Transcript, {
        props: defaultProps({ transcript: transcriptWithCollocation }),
      });

      await fireEvent.click(getByRole("button", { name: /words…/i }));
      expect(queryByText("good")).not.toBeNull();

      await fireEvent.pointerDown(document.body);
      expect(queryByText("good")).toBeNull();
    });

    it("tapping an inner word stays in drill-in mode", async () => {
      const { getByRole, getByText, queryByText } = render(Transcript, {
        props: defaultProps({ transcript: transcriptWithCollocation }),
      });

      await fireEvent.click(getByRole("button", { name: /words…/i }));
      await fireEvent.pointerDown(getByText("dober"));
      expect(queryByText("good")).not.toBeNull();
    });

    it("Enter key on collocation wrapper fires onCollocationStateChange", async () => {
      const onCollocationStateChange = vi.fn();
      const { container } = render(Transcript, {
        props: defaultProps({
          transcript: transcriptWithCollocation,
          onCollocationStateChange,
        }),
      });
      const span = container.querySelector(".collocation-span") as HTMLElement;
      await fireEvent.keyDown(span, { key: "Enter" });
      expect(onCollocationStateChange).toHaveBeenCalledWith(99);
    });

    it("plain click inside collocation grades nothing (word nor collocation)", async () => {
      const onWordClick = vi.fn();
      const onCollocationStateChange = vi.fn();
      const { getByText } = render(Transcript, {
        props: defaultProps({
          transcript: transcriptWithCollocation,
          onWordClick,
          onCollocationStateChange,
        }),
      });
      await fireEvent.click(getByText("dober"));
      expect(onWordClick).not.toHaveBeenCalled();
      expect(onCollocationStateChange).not.toHaveBeenCalled();
    });

    it("Alt reveals per-word popovers whose grade button fires word-level onWordClick", async () => {
      const onWordClick = vi.fn();
      // Make the inner word gradeable (unknown → "Start learning").
      const transcriptUnknownInner: TranscriptData = JSON.parse(
        JSON.stringify(transcriptWithCollocation),
      );
      transcriptUnknownInner.dialogue_lines[0].words[0].active_state = "unknown";
      const { getByRole } = render(Transcript, {
        props: defaultProps({
          transcript: transcriptUnknownInner,
          onWordClick,
          onCollocationStateChange: vi.fn(),
        }),
      });
      await fireEvent.keyDown(window, { key: "Alt" });
      await fireEvent.click(getByRole("button", { name: "Start learning" }));
      expect(onWordClick).toHaveBeenCalledWith(expect.objectContaining({ lemma: "dober" }), 0);
    });

    it("plain click on word outside collocation grades nothing", async () => {
      const onWordClick = vi.fn();
      const onCollocationStateChange = vi.fn();
      const { getByText } = render(Transcript, {
        props: defaultProps({
          transcript: transcriptWithCollocation,
          onWordClick,
          onCollocationStateChange,
        }),
      });
      await fireEvent.click(getByText("hvala"));
      expect(onWordClick).not.toHaveBeenCalled();
      expect(onCollocationStateChange).not.toHaveBeenCalled();
    });

    it("collocation span no longer tints its background (twin rails replaced the color)", () => {
      const { container } = render(Transcript, {
        props: defaultProps({ transcript: transcriptWithCollocation }),
      });
      const span = container.querySelector(".collocation-span") as HTMLElement;
      // Rail custom properties are the only inline style a span may carry; a
      // background-color here would be the old mastery tint coming back.
      expect(span.getAttribute("style")).not.toContain("background");
      expect(span.className).not.toContain("coll-bg-ignored");
    });

    it("collocation wrapper has role=button and is keyboard-reachable", () => {
      const { container } = render(Transcript, {
        props: defaultProps({ transcript: transcriptWithCollocation }),
      });
      const span = container.querySelector(".collocation-span") as HTMLElement;
      expect(span.getAttribute("role")).toBe("button");
      expect(span.getAttribute("tabindex")).toBe("0");
    });

    it("suppresses the group tooltip and shows per-word tooltips while Alt is held", async () => {
      const { container, queryByText } = render(Transcript, {
        props: defaultProps({ transcript: transcriptWithCollocation }),
      });
      const collSpan = container.querySelector(".collocation-span") as HTMLElement;
      const outerWrap = collSpan.parentElement as HTMLElement;
      // The group tooltip is the role=tooltip element that is a direct sibling of
      // the collocation span (per-word tooltips are nested deeper, inside the span).
      const groupTooltip = () =>
        Array.from(outerWrap.children).find((el) => el.getAttribute("role") === "tooltip") ?? null;

      // Default: the group tooltip element exists; per-word tooltips do not.
      expect(groupTooltip()).not.toBeNull();
      expect(queryByText("good")).toBeNull();

      await fireEvent.keyDown(window, { key: "Alt" });

      // Alt held: the whole group tooltip is gone (not just its translation), and the
      // individual word tooltip ("good") appears — so only one popover shows.
      expect(groupTooltip()).toBeNull();
      expect(queryByText("good")).not.toBeNull();

      await fireEvent.keyUp(window, { key: "Alt" });
      expect(groupTooltip()).not.toBeNull();
    });

    it("forwards sentence + tooltipActions to collocation inner words, reactively", async () => {
      const makeColl = (sentence: string): TranscriptData => ({
        lesson_id: "l1",
        key_phrases: [],
        dialogue_lines: [
          {
            role: "Petra",
            sentence,
            words: [
              {
                ...transcriptWithCollocation.dialogue_lines[0].words[0],
                surface: "centru",
                lemma: "center",
                translation: "center",
                srs_item_id: 867,
                active_state: "review",
                inflectable: true,
                inflection_feature: "noun:loc:sg",
                collocation_lemma: "centru mesta",
                collocation_translation: "city center",
              },
              {
                ...transcriptWithCollocation.dialogue_lines[0].words[1],
                surface: "mesta",
                lemma: "mesto",
                translation: "city",
                srs_item_id: 260,
                active_state: "review",
                collocation_lemma: "centru mesta",
                collocation_translation: "city center",
              },
            ],
          },
        ],
      });
      const onCreateInflection = vi.fn();
      const { queryByText, getByText, rerender } = render(Transcript, {
        props: defaultProps({
          transcript: makeColl("v centru mesta"),
          tooltipActions: { onCreateInflection },
        }),
      });
      // Suppressed by default — the action button is not rendered yet.
      expect(queryByText("Inflect")).toBeNull();

      // The per-word sentence binding must track the line reactively.
      await rerender(
        defaultProps({
          transcript: makeColl("blizu centra mesta"),
          tooltipActions: { onCreateInflection },
        }),
      );

      await fireEvent.keyDown(window, { key: "Alt" });

      // With Alt held, the inner word's populated popover exposes its action,
      // wired with the current line sentence.
      await fireEvent.click(getByText("Inflect"));
      expect(onCreateInflection).toHaveBeenCalledWith(
        expect.objectContaining({ lemma: "center" }),
        "blizu centra mesta",
      );
    });

    it("collocation wrapper has no title attribute", () => {
      const { container } = render(Transcript, {
        props: defaultProps({ transcript: transcriptWithCollocation }),
      });
      const span = container.querySelector(".collocation-span") as HTMLElement;
      expect(span.getAttribute("title")).toBeNull();
    });

    it("collocation tooltip shows collocation_translation in DOM", () => {
      const { container } = render(Transcript, {
        props: defaultProps({ transcript: transcriptWithCollocation }),
      });
      const tooltip = container
        .querySelector(".collocation-span")!
        .closest(".tt-wrap")!
        .querySelector('[role="tooltip"]');
      expect(tooltip).not.toBeNull();
      expect(tooltip!.textContent).toContain("good day");
    });

    it("a phrase card with no translation still opens on its Words… button", () => {
      const noTranslationColl: TranscriptData = {
        lesson_id: "l1",
        key_phrases: [],
        dialogue_lines: [
          {
            role: "Petra",
            words: [
              {
                surface: "dober",
                lemma: "dober",
                srs_state: "new",
                srs_item_id: null,
                translation: null,
                collocation_span_id: 1,
                collocation_start: true,
                collocation_srs_state: "learning",
                collocation_lemma: "dober dan",
                collocation_translation: null,
                card_type: null,
                active_state: "new",
                active_direction: null,
                is_due: false,
                progress: null,
                inflectable: false,
                inflection_feature: null,
                known_marked: false,
              },
              {
                surface: "dan",
                lemma: "dan",
                srs_state: "new",
                srs_item_id: null,
                translation: null,
                collocation_span_id: 1,
                collocation_start: false,
                collocation_srs_state: "learning",
                collocation_lemma: "dober dan",
                collocation_translation: null,
                card_type: null,
                active_state: "new",
                active_direction: null,
                is_due: false,
                progress: null,
                inflectable: false,
                inflection_feature: null,
                known_marked: false,
              },
            ],
          },
        ],
      };
      const { container } = render(Transcript, {
        props: defaultProps({ transcript: noTranslationColl }),
      });
      const tooltip = container
        .querySelector(".collocation-span")!
        .closest(".tt-wrap")!
        .querySelector('[role="tooltip"]');
      expect(tooltip).not.toBeNull();
      expect(tooltip!.textContent!.trim()).toBe("Words…");
    });

    it("Space key on collocation wrapper fires onCollocationStateChange", async () => {
      const onCollocationStateChange = vi.fn();
      const { container } = render(Transcript, {
        props: defaultProps({ transcript: transcriptWithCollocation, onCollocationStateChange }),
      });
      await fireEvent.keyDown(container.querySelector(".collocation-span") as HTMLElement, {
        key: " ",
      });
      expect(onCollocationStateChange).toHaveBeenCalled();
    });

    it("other keys on collocation wrapper do not fire", async () => {
      const onCollocationStateChange = vi.fn();
      const { container } = render(Transcript, {
        props: defaultProps({ transcript: transcriptWithCollocation, onCollocationStateChange }),
      });
      await fireEvent.keyDown(container.querySelector(".collocation-span") as HTMLElement, {
        key: "Tab",
      });
      expect(onCollocationStateChange).not.toHaveBeenCalled();
    });
  });

  describe("collocation alt-key behavior (svelte:window listeners)", () => {
    // When altHeld=false: collocation Tooltip shows "good day"; word-level Tooltips are hidden.
    // When altHeld=true: collocation Tooltip is gone; word-level Tooltips appear inside the wrapper.
    // So we check for the collocation tooltip by its specific content ("good day").
    function hasCollocationTooltip(container: HTMLElement) {
      return Array.from(container.querySelectorAll('[role="tooltip"]')).some((el) =>
        el.textContent?.includes("good day"),
      );
    }

    it("alt keydown hides collocation tooltip", async () => {
      const { container } = render(Transcript, {
        props: defaultProps({ transcript: transcriptWithCollocation }),
      });

      expect(hasCollocationTooltip(container)).toBe(true);

      await fireEvent.keyDown(window, { key: "Alt", altKey: true });

      expect(hasCollocationTooltip(container)).toBe(false);
    });

    it("non-alt keydown does not hide collocation tooltip", async () => {
      const { container } = render(Transcript, {
        props: defaultProps({ transcript: transcriptWithCollocation }),
      });

      await fireEvent.keyDown(window, { key: "Control" });

      expect(hasCollocationTooltip(container)).toBe(true);
    });

    it("alt keyup restores collocation tooltip", async () => {
      const { container } = render(Transcript, {
        props: defaultProps({ transcript: transcriptWithCollocation }),
      });

      await fireEvent.keyDown(window, { key: "Alt", altKey: true });
      expect(hasCollocationTooltip(container)).toBe(false);

      await fireEvent.keyUp(window, { key: "Alt" });
      expect(hasCollocationTooltip(container)).toBe(true);
    });
  });

  describe("collocation rails (twin-rail era)", () => {
    function makeCollTranscript(
      state: string,
      opts: { progress?: number | null; uBand?: string | null; pBand?: string | null } = {},
    ): TranscriptData {
      const uBand = opts.uBand ?? null;
      const pBand = opts.pBand ?? null;
      return {
        lesson_id: "l1",
        key_phrases: [],
        dialogue_lines: [
          {
            role: "Petra",
            words: [
              {
                surface: "dober",
                lemma: "dober",
                srs_state: "new",
                srs_item_id: null,
                translation: null,
                collocation_span_id: 1,
                collocation_start: true,
                collocation_srs_state: state,
                collocation_lemma: "dober dan",
                collocation_translation: null,
                collocation_progress: opts.progress ?? null,
                collocation_understand_band: uBand,
                collocation_produce_band: pBand,
                card_type: null,
                active_state: "new",
                active_direction: null,
                is_due: false,
                progress: null,
                inflectable: false,
                inflection_feature: null,
                known_marked: false,
              },
              {
                surface: "dan",
                lemma: "dan",
                srs_state: "new",
                srs_item_id: null,
                translation: null,
                collocation_span_id: 1,
                collocation_start: false,
                collocation_srs_state: state,
                collocation_lemma: "dober dan",
                collocation_translation: null,
                collocation_progress: opts.progress ?? null,
                collocation_understand_band: uBand,
                collocation_produce_band: pBand,
                card_type: null,
                active_state: "new",
                active_direction: null,
                is_due: false,
                progress: null,
                inflectable: false,
                inflection_feature: null,
                known_marked: false,
              },
            ],
          },
        ],
      };
    }

    // A span always resolves to a collocation card, so the backend always
    // sends both bands — null here is a defensive shape, not a real one, and
    // it now reads as "no card on either side" rather than painting nothing.
    it("paints dashed no-card rails when bands are null (off-band span)", () => {
      const { container } = render(Transcript, {
        props: defaultProps({ transcript: makeCollTranscript("review", { progress: 1 }) }),
      });
      const span = container.querySelector(".collocation-span") as HTMLElement;
      expect(span.className).toContain("paint-rails");
      expect(span.style.getPropertyValue("--rail-u-track")).toContain("repeating-linear-gradient");
      expect(span.style.getPropertyValue("--rail-p-track")).toContain("repeating-linear-gradient");
    });

    it("paints a rail pair filled from the collocation bands", () => {
      const { container } = render(Transcript, {
        props: defaultProps({
          transcript: makeCollTranscript("review", {
            progress: 0.5,
            uBand: "weeks",
            pBand: "solid",
          }),
        }),
      });
      const span = container.querySelector(".collocation-span") as HTMLElement;
      expect(span.className).toContain("paint-rails");
      expect(span.style.getPropertyValue("--rail-u-fill")).toBe("var(--band-weeks)");
      expect(span.style.getPropertyValue("--rail-u-pct")).toBe("60%");
      expect(span.style.getPropertyValue("--rail-p-fill")).toBe("var(--band-solid)");
      expect(span.style.getPropertyValue("--rail-p-pct")).toBe("100%");
    });

    // A sentence cloze (Unsa may ato?) is a phrase with a Produce card only.
    it.each([
      ["none", true],
      ["weeks", false],
    ])("a phrase whose Understand band is %s paints one rail: %s", (uBand, single) => {
      const { container } = render(Transcript, {
        props: defaultProps({ transcript: makeCollTranscript("review", { uBand, pBand: "days" }) }),
      });
      const span = container.querySelector(".collocation-span") as HTMLElement;
      expect(span.classList.contains("produce-only")).toBe(single);
    });

    it("paints a dashed no-card produce rail when the produce band is null", () => {
      const { container } = render(Transcript, {
        props: defaultProps({ transcript: makeCollTranscript("review", { uBand: "days" }) }),
      });
      const span = container.querySelector(".collocation-span") as HTMLElement;
      expect(span.style.getPropertyValue("--rail-u-fill")).toBe("var(--band-days)");
      expect(span.style.getPropertyValue("--rail-p-fill")).toBe("transparent");
      expect(span.style.getPropertyValue("--rail-p-pct")).toBe("0%");
      expect(span.style.getPropertyValue("--rail-p-track")).toContain("repeating-linear-gradient");
    });

    it("draws an empty unfilled produce track for a suspended produce band", () => {
      const { container } = render(Transcript, {
        props: defaultProps({
          transcript: makeCollTranscript("review", { uBand: "learning", pBand: "suspended" }),
        }),
      });
      const span = container.querySelector(".collocation-span") as HTMLElement;
      expect(span.style.getPropertyValue("--rail-u-fill")).toBe("var(--band-learning)");
      expect(span.style.getPropertyValue("--rail-p-fill")).toBe("transparent");
      expect(span.style.getPropertyValue("--rail-p-pct")).toBe("0%");
      expect(span.style.getPropertyValue("--rail-p-track")).not.toContain(
        "repeating-linear-gradient",
      );
    });

    it('draws a dashed track for the "none" (no card) band', () => {
      const { container } = render(Transcript, {
        props: defaultProps({ transcript: makeCollTranscript("review", { uBand: "none" }) }),
      });
      const span = container.querySelector(".collocation-span") as HTMLElement;
      expect(span.style.getPropertyValue("--rail-u-fill")).toBe("transparent");
      expect(span.style.getPropertyValue("--rail-u-pct")).toBe("0%");
      expect(span.style.getPropertyValue("--rail-u-track")).toContain("repeating-linear-gradient");
    });

    it("suspended state stays off the ramp → coll-bg-ignored class, rails only", () => {
      const { container } = render(Transcript, {
        props: defaultProps({
          transcript: makeCollTranscript("suspended", { progress: 0.9, uBand: "days" }),
        }),
      });
      const span = container.querySelector(".collocation-span") as HTMLElement;
      expect(span.className).toContain("coll-bg-ignored");
      // The inline style carries ONLY the painted-rail custom properties — no
      // mastery-ramp colour could leak in here (the ramp tint was removed with
      // the elements; the grey coll-bg-ignored is a class, not inline).
      const style = span.getAttribute("style") ?? "";
      for (const prop of [
        "--rail-u-fill",
        "--rail-u-pct",
        "--rail-u-track",
        "--rail-p-fill",
        "--rail-p-pct",
        "--rail-p-track",
      ]) {
        expect(style).toContain(prop);
      }
      expect(style).not.toContain("mastery");
    });

    it("ignored state stays off the ramp → coll-bg-ignored", () => {
      const { container } = render(Transcript, {
        props: defaultProps({ transcript: makeCollTranscript("ignored") }),
      });
      expect(container.querySelector(".collocation-span")!.className).toContain("coll-bg-ignored");
    });

    it("suppresses inner-word rails inside the collocation (span-level pair instead)", () => {
      const { container } = render(Transcript, {
        props: defaultProps({
          transcript: makeCollTranscript("review", { uBand: "months", pBand: "months" }),
        }),
      });
      const innerWords = [...container.querySelectorAll(".collocation-words .word")];
      expect(innerWords.length).toBeGreaterThan(0);
      for (const w of innerWords) expect(w.className).not.toContain("paint-rails");
      expect(container.querySelector(".collocation-span")!.className).toContain("paint-rails");
    });
  });

  describe('phrase creation — "+ New phrase" toggle and drag', () => {
    const transcriptForDrag: TranscriptData = {
      lesson_id: "l1",
      key_phrases: [],
      dialogue_lines: [
        {
          role: "Petra",
          words: [
            {
              surface: "centru",
              lemma: "centru",
              srs_state: "new",
              srs_item_id: null,
              translation: null,
              collocation_span_id: null,
              collocation_start: false,
              collocation_srs_state: null,
              collocation_lemma: null,
              collocation_translation: null,
              card_type: null,
              active_state: "new",
              active_direction: null,
              is_due: false,
              progress: null,
              inflectable: false,
              inflection_feature: null,
              known_marked: false,
            },
            {
              surface: "mesta",
              lemma: "mesto",
              srs_state: "new",
              srs_item_id: null,
              translation: null,
              collocation_span_id: null,
              collocation_start: false,
              collocation_srs_state: null,
              collocation_lemma: null,
              collocation_translation: null,
              card_type: null,
              active_state: "new",
              active_direction: null,
              is_due: false,
              progress: null,
              inflectable: false,
              inflection_feature: null,
              known_marked: false,
            },
            {
              surface: "hvala",
              lemma: "hvala",
              srs_state: "new",
              srs_item_id: null,
              translation: null,
              collocation_span_id: null,
              collocation_start: false,
              collocation_srs_state: null,
              collocation_lemma: null,
              collocation_translation: null,
              card_type: null,
              active_state: "new",
              active_direction: null,
              is_due: false,
              progress: null,
              inflectable: false,
              inflection_feature: null,
              known_marked: false,
            },
          ],
        },
      ],
    };

    const transcriptTwoLines: TranscriptData = {
      lesson_id: "l1",
      key_phrases: [],
      dialogue_lines: [
        {
          role: "Petra",
          words: [
            {
              surface: "centru",
              lemma: "centru",
              srs_state: "new",
              srs_item_id: null,
              translation: null,
              collocation_span_id: null,
              collocation_start: false,
              collocation_srs_state: null,
              collocation_lemma: null,
              collocation_translation: null,
              card_type: null,
              active_state: "new",
              active_direction: null,
              is_due: false,
              progress: null,
              inflectable: false,
              inflection_feature: null,
              known_marked: false,
            },
            {
              surface: "mesta",
              lemma: "mesto",
              srs_state: "new",
              srs_item_id: null,
              translation: null,
              collocation_span_id: null,
              collocation_start: false,
              collocation_srs_state: null,
              collocation_lemma: null,
              collocation_translation: null,
              card_type: null,
              active_state: "new",
              active_direction: null,
              is_due: false,
              progress: null,
              inflectable: false,
              inflection_feature: null,
              known_marked: false,
            },
          ],
        },
        {
          role: "Ana",
          sentence: "",
          words: [
            {
              surface: "hvala",
              lemma: "hvala",
              srs_state: "new",
              srs_item_id: null,
              translation: null,
              collocation_span_id: null,
              collocation_start: false,
              collocation_srs_state: null,
              collocation_lemma: null,
              collocation_translation: null,
              card_type: null,
              active_state: "new",
              active_direction: null,
              is_due: false,
              progress: null,
              inflectable: false,
              inflection_feature: null,
              known_marked: false,
            },
          ],
        },
      ],
    };

    it("pointerup without prior pointerdown does not show confirm bar", async () => {
      const { container } = render(Transcript, {
        props: defaultProps({ transcript: transcriptForDrag }),
      });
      const mestaSpan = container.querySelector('[data-word-index="1"]') as HTMLElement;
      // pointerUp fires without isDragging being set
      await fireEvent.pointerUp(mestaSpan);
      expect(container.querySelector(".phrase-confirm-bar")).toBeFalsy();
    });

    it("pointermove without prior pointerdown does not show confirm bar", async () => {
      const { container } = render(Transcript, {
        props: defaultProps({ transcript: transcriptForDrag }),
      });
      const mestaSpan = container.querySelector('[data-word-index="1"]') as HTMLElement;
      await fireEvent.pointerMove(mestaSpan);
      expect(container.querySelector(".phrase-confirm-bar")).toBeFalsy();
    });

    it("pointerdown on container (not on a word) does not start drag", async () => {
      const { container } = render(Transcript, {
        props: defaultProps({ transcript: transcriptForDrag }),
      });
      const wordsContainer = container.querySelector(".dialogue-words") as HTMLElement;
      // Fire directly on the container — resolveWordTarget returns null
      await fireEvent.pointerDown(wordsContainer);
      const mestaSpan = container.querySelector('[data-word-index="1"]') as HTMLElement;
      await fireEvent.pointerMove(mestaSpan);
      await fireEvent.pointerUp(mestaSpan);
      expect(container.querySelector(".phrase-confirm-bar")).toBeFalsy();
    });

    it("drag: pointerdown + pointermove + pointerup over 2 words shows confirm bar", async () => {
      const { container } = render(Transcript, {
        props: defaultProps({ transcript: transcriptForDrag }),
      });
      const centruSpan = container.querySelector('[data-word-index="0"]') as HTMLElement;
      const mestaSpan = container.querySelector('[data-word-index="1"]') as HTMLElement;

      // Fire events directly on word spans so e.target resolves correctly
      await fireEvent.pointerDown(centruSpan);
      await fireEvent.pointerMove(mestaSpan);
      await fireEvent.pointerUp(mestaSpan);

      expect(container.querySelector(".phrase-confirm-bar")).toBeTruthy();
      expect(container.querySelector(".phrase-confirm-bar")!.textContent).toContain("centru mesta");
    });

    it("drag with anchor == endpoint (single word) does not show confirm bar", async () => {
      const { container } = render(Transcript, {
        props: defaultProps({ transcript: transcriptForDrag }),
      });
      const centruSpan = container.querySelector('[data-word-index="0"]') as HTMLElement;

      await fireEvent.pointerDown(centruSpan);
      await fireEvent.pointerUp(centruSpan);

      expect(container.querySelector(".phrase-confirm-bar")).toBeFalsy();
    });

    it("finger jitter on a single word does NOT flash the confirm bar mid-press", async () => {
      const { container } = render(Transcript, {
        props: defaultProps({ transcript: transcriptForDrag }),
      });
      const centruSpan = container.querySelector('[data-word-index="0"]') as HTMLElement;

      // A touch tap fires pointermove over the SAME word before pointerup;
      // the bar must not appear for a single-word "drag".
      await fireEvent.pointerDown(centruSpan);
      await fireEvent.pointerMove(centruSpan);

      expect(container.querySelector(".phrase-confirm-bar")).toBeFalsy();
    });

    it("dragging out to a 2nd word and back to the anchor clears the selection", async () => {
      const { container } = render(Transcript, {
        props: defaultProps({ transcript: transcriptForDrag }),
      });
      const centruSpan = container.querySelector('[data-word-index="0"]') as HTMLElement;
      const mestaSpan = container.querySelector('[data-word-index="1"]') as HTMLElement;

      await fireEvent.pointerDown(centruSpan);
      await fireEvent.pointerMove(mestaSpan);
      expect(container.querySelector(".phrase-confirm-bar")).toBeTruthy();

      await fireEvent.pointerMove(centruSpan);
      expect(container.querySelector(".phrase-confirm-bar")).toBeFalsy();
    });

    it("pointercancel (browser claims the touch for scrolling) clears any pending selection", async () => {
      const { container } = render(Transcript, {
        props: defaultProps({ transcript: transcriptForDrag }),
      });
      const centruSpan = container.querySelector('[data-word-index="0"]') as HTMLElement;
      const mestaSpan = container.querySelector('[data-word-index="1"]') as HTMLElement;

      await fireEvent.pointerDown(centruSpan);
      await fireEvent.pointerMove(mestaSpan);
      expect(container.querySelector(".phrase-confirm-bar")).toBeTruthy();

      // No pointerup ever fires when the browser takes over for scrolling —
      // without cleanup the bar stuck open on every scroll that started on a word.
      await fireEvent.pointerCancel(mestaSpan);
      expect(container.querySelector(".phrase-confirm-bar")).toBeFalsy();

      // And the aborted drag must not leave a stale anchor behind.
      await fireEvent.pointerUp(mestaSpan);
      expect(container.querySelector(".phrase-confirm-bar")).toBeFalsy();
    });

    it("cross-line drag resets and shows no confirm bar", async () => {
      const { container } = render(Transcript, {
        props: defaultProps({ transcript: transcriptTwoLines }),
      });
      const centruSpan = container.querySelector(
        '[data-line-index="0"][data-word-index="0"]',
      ) as HTMLElement;
      const hvalaSpan = container.querySelector(
        '[data-line-index="1"][data-word-index="0"]',
      ) as HTMLElement;

      await fireEvent.pointerDown(centruSpan);
      await fireEvent.pointerUp(hvalaSpan);

      expect(container.querySelector(".phrase-confirm-bar")).toBeFalsy();
    });

    it("drag over a word with collocation_span_id aborts — no confirm bar", async () => {
      const transcriptWithExistingColl: TranscriptData = {
        lesson_id: "l1",
        key_phrases: [],
        dialogue_lines: [
          {
            role: "Petra",
            words: [
              {
                surface: "centru",
                lemma: "centru",
                srs_state: "new",
                srs_item_id: null,
                translation: null,
                collocation_span_id: 5,
                collocation_start: true,
                collocation_srs_state: "new",
                collocation_lemma: "centru mesta",
                collocation_translation: null,
                card_type: null,
                active_state: "new",
                active_direction: null,
                is_due: false,
                progress: null,
                inflectable: false,
                inflection_feature: null,
                known_marked: false,
              },
              {
                surface: "mesta",
                lemma: "mesto",
                srs_state: "new",
                srs_item_id: null,
                translation: null,
                collocation_span_id: 5,
                collocation_start: false,
                collocation_srs_state: "new",
                collocation_lemma: "centru mesta",
                collocation_translation: null,
                card_type: null,
                active_state: "new",
                active_direction: null,
                is_due: false,
                progress: null,
                inflectable: false,
                inflection_feature: null,
                known_marked: false,
              },
              {
                surface: "hvala",
                lemma: "hvala",
                srs_state: "new",
                srs_item_id: null,
                translation: null,
                collocation_span_id: null,
                collocation_start: false,
                collocation_srs_state: null,
                collocation_lemma: null,
                collocation_translation: null,
                card_type: null,
                active_state: "new",
                active_direction: null,
                is_due: false,
                progress: null,
                inflectable: false,
                inflection_feature: null,
                known_marked: false,
              },
            ],
          },
        ],
      };
      const { container } = render(Transcript, {
        props: defaultProps({ transcript: transcriptWithExistingColl }),
      });
      // words 0 and 1 are inside a collocation-span wrapper, words rendered inside collocation
      // Try to drag from hvala (index 2) — but it can't overlap with collocation 5 unless we
      // start from inside the collocation. Start at word 0 (collocation), end at word 2.
      // Use the word-index data attributes on the inner WordSpan elements
      const word0Span = container.querySelector('[data-word-index="0"]') as HTMLElement;
      const hvalaSpan = container.querySelector('[data-word-index="2"]') as HTMLElement;

      await fireEvent.pointerDown(word0Span);
      await fireEvent.pointerMove(hvalaSpan);
      await fireEvent.pointerUp(hvalaSpan);

      expect(container.querySelector(".phrase-confirm-bar")).toBeFalsy();
    });

    it("clicking Create fires onCreatePhrase with correct args", async () => {
      const onCreatePhrase = vi.fn();
      const { container } = render(Transcript, {
        props: defaultProps({ transcript: transcriptForDrag, onCreatePhrase }),
      });
      const centruSpan = container.querySelector('[data-word-index="0"]') as HTMLElement;
      const mestaSpan = container.querySelector('[data-word-index="1"]') as HTMLElement;

      await fireEvent.pointerDown(centruSpan);
      await fireEvent.pointerMove(mestaSpan);
      await fireEvent.pointerUp(mestaSpan);

      const createBtn = container.querySelector(
        ".phrase-confirm-bar button.confirm-create",
      ) as HTMLElement;
      await fireEvent.click(createBtn);

      expect(onCreatePhrase).toHaveBeenCalledWith(
        expect.objectContaining({
          text: "centru mesta",
          word_count: 2,
          translation: "",
          lineIndex: 0,
          startIdx: 0,
          endIdx: 1,
          source_sentence: "centru mesta hvala",
          source_lesson_id: undefined,
          source_line_index: 0,
        }),
      );
    });

    it("clicking Cancel clears selection and fires no callback", async () => {
      const onCreatePhrase = vi.fn();
      const { container } = render(Transcript, {
        props: defaultProps({ transcript: transcriptForDrag, onCreatePhrase }),
      });
      const centruSpan = container.querySelector('[data-word-index="0"]') as HTMLElement;
      const mestaSpan = container.querySelector('[data-word-index="1"]') as HTMLElement;

      await fireEvent.pointerDown(centruSpan);
      await fireEvent.pointerMove(mestaSpan);
      await fireEvent.pointerUp(mestaSpan);

      const cancelBtn = container.querySelector(
        ".phrase-confirm-bar button.confirm-cancel",
      ) as HTMLElement;
      await fireEvent.click(cancelBtn);

      expect(onCreatePhrase).not.toHaveBeenCalled();
      expect(container.querySelector(".phrase-confirm-bar")).toBeFalsy();
    });

    it("selected words carry a word-selected highlight class during drag", async () => {
      const { container } = render(Transcript, {
        props: defaultProps({ transcript: transcriptForDrag }),
      });
      const centruSpan = container.querySelector('[data-word-index="0"]') as HTMLElement;
      const mestaSpan = container.querySelector('[data-word-index="1"]') as HTMLElement;

      await fireEvent.pointerDown(centruSpan);
      await fireEvent.pointerMove(mestaSpan);

      // Both centru (0) and mesta (1) should have word-selected
      expect(container.querySelector('[data-word-index="0"]')!.className).toContain(
        "word-selected",
      );
      expect(container.querySelector('[data-word-index="1"]')!.className).toContain(
        "word-selected",
      );
      // hvala (2) should not
      expect(container.querySelector('[data-word-index="2"]')!.className).not.toContain(
        "word-selected",
      );
    });

    it("scene grouping: renders scene header from lesson natural_speed narrator+en phrases", () => {
      const lesson: LessonDetail = {
        id: "l1",
        day: 1,
        title: "test",
        language_code: "sl",
        key_phrases: [],
        sections: [
          {
            type: "natural_speed",
            phrases: [
              { text: "Natural Speed", role: "narrator", language_code: "en", voice_id: "v" },
              {
                text: "At the City Information Office",
                role: "narrator",
                language_code: "en",
                voice_id: "v",
              },
              { text: "zdravo", role: "female-1", language_code: "sl", voice_id: "v" },
            ],
          },
          { type: "slow_speed", phrases: [] },
          { type: "translated", phrases: [] },
        ],
      };
      const transcriptData: TranscriptData = {
        lesson_id: "l1",
        key_phrases: [],
        dialogue_lines: [
          {
            role: "female-1",
            sentence: "",
            words: [
              {
                surface: "zdravo",
                lemma: "zdravo",
                srs_state: "new",
                srs_item_id: null,
                translation: null,
                collocation_span_id: null,
                collocation_start: false,
                collocation_srs_state: null,
                collocation_lemma: null,
                collocation_translation: null,
                card_type: null,
                active_state: "new",
                active_direction: null,
                is_due: false,
                progress: null,
                inflectable: false,
                inflection_feature: null,
                known_marked: false,
              },
            ],
          },
        ],
      };
      const { container, getByText } = render(Transcript, {
        props: defaultProps({ transcript: transcriptData, lesson }),
      });
      const sceneHeader = container.querySelector(".scene-header");
      expect(sceneHeader).not.toBeNull();
      expect(sceneHeader!.textContent).toContain("At the City Information Office");
      // Scene header text should NOT be rendered as a dialogue line
      expect(container.querySelectorAll(".dialogue-line").length).toBe(1);
      expect(getByText("zdravo")).toBeTruthy();
    });

    it("scene grouping: multiple scenes each produce a scene header", () => {
      const lesson: LessonDetail = {
        id: "l1",
        day: 1,
        title: "test",
        language_code: "sl",
        key_phrases: [],
        sections: [
          {
            type: "natural_speed",
            phrases: [
              { text: "Natural Speed", role: "narrator", language_code: "en", voice_id: "v" },
              { text: "At the Airport", role: "narrator", language_code: "en", voice_id: "v" },
              { text: "zdravo", role: "female-1", language_code: "sl", voice_id: "v" },
              { text: "At the Hotel", role: "narrator", language_code: "en", voice_id: "v" },
              { text: "hvala", role: "female-1", language_code: "sl", voice_id: "v" },
            ],
          },
          { type: "slow_speed", phrases: [] },
          { type: "translated", phrases: [] },
        ],
      };
      const transcriptData: TranscriptData = {
        lesson_id: "l1",
        key_phrases: [],
        dialogue_lines: [
          {
            role: "female-1",
            sentence: "",
            words: [
              {
                surface: "zdravo",
                lemma: "zdravo",
                srs_state: "new",
                srs_item_id: null,
                translation: null,
                collocation_span_id: null,
                collocation_start: false,
                collocation_srs_state: null,
                collocation_lemma: null,
                collocation_translation: null,
                card_type: null,
                active_state: "new",
                active_direction: null,
                is_due: false,
                progress: null,
                inflectable: false,
                inflection_feature: null,
                known_marked: false,
              },
            ],
          },
          {
            role: "female-1",
            sentence: "",
            words: [
              {
                surface: "hvala",
                lemma: "hvala",
                srs_state: "new",
                srs_item_id: null,
                translation: null,
                collocation_span_id: null,
                collocation_start: false,
                collocation_srs_state: null,
                collocation_lemma: null,
                collocation_translation: null,
                card_type: null,
                active_state: "new",
                active_direction: null,
                is_due: false,
                progress: null,
                inflectable: false,
                inflection_feature: null,
                known_marked: false,
              },
            ],
          },
        ],
      };
      const { container } = render(Transcript, {
        props: defaultProps({ transcript: transcriptData, lesson }),
      });
      const sceneHeaders = container.querySelectorAll(".scene-header");
      expect(sceneHeaders.length).toBe(2);
      expect(sceneHeaders[0].textContent).toContain("At the Airport");
      expect(sceneHeaders[1].textContent).toContain("At the Hotel");
    });

    it("scene grouping: does not show the section title (Natural Speed) as a scene header", () => {
      const lesson: LessonDetail = {
        id: "l1",
        day: 1,
        title: "test",
        language_code: "sl",
        key_phrases: [],
        sections: [
          {
            type: "natural_speed",
            phrases: [
              { text: "Natural Speed", role: "narrator", language_code: "en", voice_id: "v" },
              { text: "zdravo", role: "female-1", language_code: "sl", voice_id: "v" },
            ],
          },
          { type: "slow_speed", phrases: [] },
          { type: "translated", phrases: [] },
        ],
      };
      const transcriptData: TranscriptData = {
        lesson_id: "l1",
        key_phrases: [],
        dialogue_lines: [
          {
            role: "female-1",
            sentence: "",
            words: [
              {
                surface: "zdravo",
                lemma: "zdravo",
                srs_state: "new",
                srs_item_id: null,
                translation: null,
                collocation_span_id: null,
                collocation_start: false,
                collocation_srs_state: null,
                collocation_lemma: null,
                collocation_translation: null,
                card_type: null,
                active_state: "new",
                active_direction: null,
                is_due: false,
                progress: null,
                inflectable: false,
                inflection_feature: null,
                known_marked: false,
              },
            ],
          },
        ],
      };
      const { container } = render(Transcript, {
        props: defaultProps({ transcript: transcriptData, lesson }),
      });
      const sceneHeaders = container.querySelectorAll(".scene-header");
      expect(sceneHeaders.length).toBe(0);
    });

    it("never renders ellipsis 'slow' text and offers no Slow toggle", () => {
      const lesson: LessonDetail = {
        id: "l1",
        day: 1,
        title: "test",
        language_code: "sl",
        key_phrases: [],
        sections: [
          {
            type: "natural_speed",
            phrases: [{ text: "zdravo", role: "female-1", language_code: "sl", voice_id: "v" }],
          },
          {
            type: "slow_speed",
            phrases: [{ text: "zdra...vo", role: "female-1", language_code: "sl", voice_id: "v" }],
          },
          { type: "translated", phrases: [] },
        ],
      };
      const transcriptData: TranscriptData = {
        lesson_id: "l1",
        key_phrases: [],
        dialogue_lines: [
          {
            role: "female-1",
            sentence: "",
            words: [
              {
                surface: "zdravo",
                lemma: "zdravo",
                srs_state: "new",
                srs_item_id: null,
                translation: null,
                collocation_span_id: null,
                collocation_start: false,
                collocation_srs_state: null,
                collocation_lemma: null,
                collocation_translation: null,
                card_type: null,
                active_state: "new",
                active_direction: null,
                is_due: false,
                progress: null,
                inflectable: false,
                inflection_feature: null,
                known_marked: false,
              },
            ],
          },
        ],
      };
      const { container, queryByText } = render(Transcript, {
        props: defaultProps({ transcript: transcriptData, lesson }),
      });
      // The ellipsis slow text drives TTS only — it must never reach the DOM,
      // and there is no longer a "Slow" disclosure toggle to reveal it.
      expect(queryByText("zdra...vo")).toBeNull();
      expect(container.querySelector(".line-slow")).toBeNull();
      expect(queryByText("Slow")).toBeNull();
    });

    it("progressive disclosure: per-word gloss hidden by default, shown when English: Literal", async () => {
      const transcriptData: TranscriptData = {
        lesson_id: "l1",
        key_phrases: [],
        dialogue_lines: [
          {
            role: "female-1",
            sentence: "",
            words: [
              {
                surface: "zdravo",
                lemma: "zdravo",
                srs_state: "new",
                srs_item_id: null,
                translation: "hello",
                collocation_span_id: null,
                collocation_start: false,
                collocation_srs_state: null,
                collocation_lemma: null,
                collocation_translation: null,
                card_type: null,
                active_state: "new",
                active_direction: null,
                is_due: false,
                progress: null,
                inflectable: false,
                inflection_feature: null,
                known_marked: false,
              },
            ],
          },
        ],
      };
      const { container } = render(Transcript, {
        props: defaultProps({ transcript: transcriptData }),
      });
      expect(container.querySelector(".word-gloss")).toBeNull();
      readerEnglishPref.set("literal");
      await tick();
      const gloss = container.querySelector(".word-gloss");
      expect(gloss).not.toBeNull();
      expect(gloss!.textContent).toContain("hello");
    });

    it("progressive disclosure: interlinear L1 hidden by default, shown when English: Idiomatic", async () => {
      const lesson: LessonDetail = {
        id: "l1",
        day: 1,
        title: "test",
        language_code: "sl",
        key_phrases: [],
        sections: [
          {
            type: "natural_speed",
            phrases: [{ text: "zdravo", role: "female-1", language_code: "sl", voice_id: "v" }],
          },
          { type: "slow_speed", phrases: [] },
          {
            type: "translated",
            phrases: [
              { text: "zdravo", role: "female-1", language_code: "sl", voice_id: "v" },
              { text: "hello there", role: "narrator", language_code: "en", voice_id: "v" },
            ],
          },
        ],
      };
      const transcriptData: TranscriptData = {
        lesson_id: "l1",
        key_phrases: [],
        dialogue_lines: [
          {
            role: "female-1",
            sentence: "",
            words: [
              {
                surface: "zdravo",
                lemma: "zdravo",
                srs_state: "new",
                srs_item_id: null,
                translation: null,
                collocation_span_id: null,
                collocation_start: false,
                collocation_srs_state: null,
                collocation_lemma: null,
                collocation_translation: null,
                card_type: null,
                active_state: "new",
                active_direction: null,
                is_due: false,
                progress: null,
                inflectable: false,
                inflection_feature: null,
                known_marked: false,
              },
            ],
          },
        ],
      };
      const { container, queryByText } = render(Transcript, {
        props: defaultProps({ transcript: transcriptData, lesson }),
      });
      // Interlinear L1 not shown by default
      expect(queryByText("hello there")).toBeFalsy();
      expect(container.querySelector(".line-interlinear")).toBeNull();
      // Switch to English: Idiomatic
      readerEnglishPref.set("idiomatic");
      await tick();
      const interlinear = container.querySelector(".line-interlinear");
      expect(interlinear).not.toBeNull();
      expect(interlinear!.textContent).toContain("hello there");
    });

    it("progressive disclosure: English: Both shows gloss and line translation, back to Off shows neither", async () => {
      const lesson: LessonDetail = {
        id: "l1",
        day: 1,
        title: "test",
        language_code: "sl",
        key_phrases: [],
        sections: [
          {
            type: "natural_speed",
            phrases: [{ text: "zdravo", role: "female-1", language_code: "sl", voice_id: "v" }],
          },
          { type: "slow_speed", phrases: [] },
          {
            type: "translated",
            phrases: [
              { text: "zdravo", role: "female-1", language_code: "sl", voice_id: "v" },
              { text: "hello there", role: "narrator", language_code: "en", voice_id: "v" },
            ],
          },
        ],
      };
      const transcriptData: TranscriptData = {
        lesson_id: "l1",
        key_phrases: [],
        dialogue_lines: [
          {
            role: "female-1",
            sentence: "",
            words: [
              {
                surface: "zdravo",
                lemma: "zdravo",
                srs_state: "new",
                srs_item_id: null,
                translation: "hello",
                collocation_span_id: null,
                collocation_start: false,
                collocation_srs_state: null,
                collocation_lemma: null,
                collocation_translation: null,
                card_type: null,
                active_state: "new",
                active_direction: null,
                is_due: false,
                progress: null,
                inflectable: false,
                inflection_feature: null,
                known_marked: false,
              },
            ],
          },
        ],
      };
      const { container } = render(Transcript, {
        props: defaultProps({ transcript: transcriptData, lesson }),
      });
      readerEnglishPref.set("both");
      await tick();
      expect(container.querySelector(".word-gloss")).not.toBeNull();
      expect(container.querySelector(".line-interlinear")).not.toBeNull();
      readerEnglishPref.set("off");
      await tick();
      expect(container.querySelector(".word-gloss")).toBeNull();
      expect(container.querySelector(".line-interlinear")).toBeNull();
    });

    it("renders no Gloss, Interlinear, Produce, + New phrase or Add phrase… controls", () => {
      const { queryByText } = render(Transcript, {
        props: defaultProps(),
      });
      expect(queryByText("Gloss")).toBeNull();
      expect(queryByText("Interlinear")).toBeNull();
      expect(queryByText("Produce")).toBeNull();
      expect(queryByText("+ New phrase")).toBeNull();
      expect(queryByText("Add phrase…")).toBeNull();
    });

    it("translation input can be updated and is included in onCreatePhrase call", async () => {
      const onCreatePhrase = vi.fn();
      const { container } = render(Transcript, {
        props: defaultProps({ transcript: transcriptForDrag, onCreatePhrase }),
      });
      const centruSpan = container.querySelector('[data-word-index="0"]') as HTMLElement;
      const mestaSpan = container.querySelector('[data-word-index="1"]') as HTMLElement;

      await fireEvent.pointerDown(centruSpan);
      await fireEvent.pointerMove(mestaSpan);
      await fireEvent.pointerUp(mestaSpan);

      const translationInput = container.querySelector(
        ".phrase-translation-input",
      ) as HTMLInputElement;
      await fireEvent.input(translationInput, { target: { value: "city centre" } });

      await fireEvent.click(
        container.querySelector(".phrase-confirm-bar button.confirm-create") as HTMLElement,
      );

      expect(onCreatePhrase).toHaveBeenCalledWith(
        expect.objectContaining({ translation: "city centre" }),
      );
    });

    it("✨ button calls api.translateTerm and fills the translation input", async () => {
      const _mockTranslate = vi
        .mocked(api.translateTerm)
        .mockResolvedValue({ translation: "in the city centre" });
      const { container } = render(Transcript, {
        props: defaultProps({
          transcript: transcriptForDrag,
          lesson: { id: "l1", title: "t", language_code: "sl", key_phrases: [], sections: [] },
        }),
      });

      const centruSpan = container.querySelector('[data-word-index="0"]') as HTMLElement;
      const mestaSpan = container.querySelector('[data-word-index="1"]') as HTMLElement;
      await fireEvent.pointerDown(centruSpan);
      await fireEvent.pointerMove(mestaSpan);
      await fireEvent.pointerUp(mestaSpan);

      const translateBtn = container.querySelector(".phrase-translate-btn") as HTMLElement;
      expect(translateBtn).toBeTruthy();
      await fireEvent.click(translateBtn);

      await waitFor(() => {
        const input = container.querySelector(".phrase-translation-input") as HTMLInputElement;
        expect(input.value).toBe("in the city centre");
      });
    });

    it("✨ button is disabled while loading", async () => {
      let resolvePromise: (v: { translation: string }) => void;
      const pending = new Promise<{ translation: string }>((resolve) => {
        resolvePromise = resolve;
      });
      vi.mocked(api.translateTerm).mockReturnValue(pending);

      const { container } = render(Transcript, {
        props: defaultProps({
          transcript: transcriptForDrag,
          lesson: { id: "l1", title: "t", language_code: "sl", key_phrases: [], sections: [] },
        }),
      });

      const centruSpan = container.querySelector('[data-word-index="0"]') as HTMLElement;
      const mestaSpan = container.querySelector('[data-word-index="1"]') as HTMLElement;
      await fireEvent.pointerDown(centruSpan);
      await fireEvent.pointerMove(mestaSpan);
      await fireEvent.pointerUp(mestaSpan);

      const translateBtn = container.querySelector(".phrase-translate-btn") as HTMLElement;
      await fireEvent.click(translateBtn);

      expect(translateBtn.hasAttribute("disabled")).toBe(true);
      expect(translateBtn.textContent).toBe("…");

      resolvePromise!({ translation: "in the city centre" });
    });

    it("✨ button error shows error message and does not change translation input", async () => {
      vi.mocked(api.translateTerm).mockRejectedValue(new Error("LLM error"));

      const { container } = render(Transcript, {
        props: defaultProps({
          transcript: transcriptForDrag,
          lesson: { id: "l1", title: "t", language_code: "sl", key_phrases: [], sections: [] },
        }),
      });

      const centruSpan = container.querySelector('[data-word-index="0"]') as HTMLElement;
      const mestaSpan = container.querySelector('[data-word-index="1"]') as HTMLElement;
      await fireEvent.pointerDown(centruSpan);
      await fireEvent.pointerMove(mestaSpan);
      await fireEvent.pointerUp(mestaSpan);

      const translateBtn = container.querySelector(".phrase-translate-btn") as HTMLElement;
      await fireEvent.click(translateBtn);

      await waitFor(() => {
        const input = container.querySelector(".phrase-translation-input") as HTMLInputElement;
        expect(input.value).toBe("");
        const errorEl = container.querySelector(".phrase-error");
        expect(errorEl).toBeTruthy();
        expect(errorEl!.textContent).toContain("Translation failed");
      });
    });

    it("✨ after successful translate, edit then Create includes edited value", async () => {
      vi.mocked(api.translateTerm).mockResolvedValue({ translation: "in the city centre" });
      const onCreatePhrase = vi.fn();
      const { container } = render(Transcript, {
        props: defaultProps({
          transcript: transcriptForDrag,
          onCreatePhrase,
          lesson: { id: "l1", title: "t", language_code: "sl", key_phrases: [], sections: [] },
        }),
      });

      const centruSpan = container.querySelector('[data-word-index="0"]') as HTMLElement;
      const mestaSpan = container.querySelector('[data-word-index="1"]') as HTMLElement;
      await fireEvent.pointerDown(centruSpan);
      await fireEvent.pointerMove(mestaSpan);
      await fireEvent.pointerUp(mestaSpan);

      await fireEvent.click(container.querySelector(".phrase-translate-btn") as HTMLElement);
      await waitFor(() => {
        const input = container.querySelector(".phrase-translation-input") as HTMLInputElement;
        expect(input.value).toBe("in the city centre");
      });

      const translationInput = container.querySelector(
        ".phrase-translation-input",
      ) as HTMLInputElement;
      await fireEvent.input(translationInput, { target: { value: "custom edit" } });

      await fireEvent.click(
        container.querySelector(".phrase-confirm-bar button.confirm-create") as HTMLElement,
      );

      expect(onCreatePhrase).toHaveBeenCalledWith(
        expect.objectContaining({ translation: "custom edit" }),
      );
    });
  });

  describe("defensive guards (closing coverage gaps)", () => {
    const oneWord: TranscriptData = {
      lesson_id: "l1",
      key_phrases: [],
      dialogue_lines: [
        {
          role: "A",
          sentence: "",
          words: [
            {
              surface: "x",
              lemma: "x",
              srs_state: "new",
              srs_item_id: null,
              translation: null,
              collocation_span_id: null,
              collocation_start: false,
              collocation_srs_state: null,
              collocation_lemma: null,
              collocation_translation: null,
              card_type: null,
              active_state: "new",
              active_direction: null,
              is_due: false,
              progress: null,
              inflectable: false,
              inflection_feature: null,
              known_marked: false,
            },
          ],
        },
      ],
    };

    const twoLines: TranscriptData = {
      lesson_id: "l1",
      key_phrases: [],
      dialogue_lines: [
        {
          role: "A",
          sentence: "",
          words: [
            {
              surface: "first",
              lemma: "first",
              srs_state: "new",
              srs_item_id: null,
              translation: null,
              collocation_span_id: null,
              collocation_start: false,
              collocation_srs_state: null,
              collocation_lemma: null,
              collocation_translation: null,
              card_type: null,
              active_state: "new",
              active_direction: null,
              is_due: false,
              progress: null,
              inflectable: false,
              inflection_feature: null,
              known_marked: false,
            },
          ],
        },
        {
          role: "B",
          sentence: "",
          words: [
            {
              surface: "second",
              lemma: "second",
              srs_state: "new",
              srs_item_id: null,
              translation: null,
              collocation_span_id: null,
              collocation_start: false,
              collocation_srs_state: null,
              collocation_lemma: null,
              collocation_translation: null,
              card_type: null,
              active_state: "new",
              active_direction: null,
              is_due: false,
              progress: null,
              inflectable: false,
              inflection_feature: null,
              known_marked: false,
            },
          ],
        },
      ],
    };

    it("resolveWordTarget returns null when data-word-index is non-numeric", async () => {
      // Hits the `isNaN(wordIdx) || isNaN(lineIdx)` early return.
      // Render normally, then inject a malformed word-index span as a child of
      // the dialogue-words container so pointerdown bubbles to the line's handler.
      const { container } = render(Transcript, {
        props: defaultProps({ transcript: oneWord }),
      });
      const wordsContainer = container.querySelector(".dialogue-words") as HTMLElement;
      const malformed = document.createElement("span");
      malformed.setAttribute("data-word-index", "not-a-number");
      malformed.setAttribute("data-line-index", "also-bad");
      wordsContainer.appendChild(malformed);

      await fireEvent.pointerDown(malformed);
      await fireEvent.pointerUp(malformed);

      // No drag started → no phrase-confirm-bar
      expect(container.querySelector(".phrase-confirm-bar")).toBeFalsy();
    });

    it("handlePointerMove drops moves to a different line than the drag anchor", async () => {
      // Hits the `resolved.lineIndex !== dragAnchor.lineIndex` early return.
      const { container } = render(Transcript, {
        props: defaultProps({ transcript: twoLines }),
      });
      const word0Line0 = container.querySelector(
        '[data-line-index="0"][data-word-index="0"]',
      ) as HTMLElement;
      const word0Line1 = container.querySelector(
        '[data-line-index="1"][data-word-index="0"]',
      ) as HTMLElement;

      await fireEvent.pointerDown(word0Line0);
      await fireEvent.pointerMove(word0Line1); // ← exercises guard
      await fireEvent.pointerUp(word0Line1);

      // Cross-line drag does not produce a selection
      expect(container.querySelector(".phrase-confirm-bar")).toBeFalsy();
    });

    it("fetchTranslation early-returns when lesson is null (no api.translateTerm call)", async () => {
      // Hits the `if (!selection || !lesson) return` early return in fetchTranslation.
      vi.mocked(api.translateTerm).mockClear();
      const transcriptForSelect: TranscriptData = {
        lesson_id: "l1",
        key_phrases: [],
        dialogue_lines: [
          {
            role: "A",
            words: [
              {
                surface: "one",
                lemma: "one",
                srs_state: "new",
                srs_item_id: null,
                translation: null,
                collocation_span_id: null,
                collocation_start: false,
                collocation_srs_state: null,
                collocation_lemma: null,
                collocation_translation: null,
                card_type: null,
                active_state: "new",
                active_direction: null,
                is_due: false,
                progress: null,
                inflectable: false,
                inflection_feature: null,
                known_marked: false,
              },
              {
                surface: "two",
                lemma: "two",
                srs_state: "new",
                srs_item_id: null,
                translation: null,
                collocation_span_id: null,
                collocation_start: false,
                collocation_srs_state: null,
                collocation_lemma: null,
                collocation_translation: null,
                card_type: null,
                active_state: "new",
                active_direction: null,
                is_due: false,
                progress: null,
                inflectable: false,
                inflection_feature: null,
                known_marked: false,
              },
            ],
          },
        ],
      };
      const { container } = render(Transcript, {
        props: defaultProps({ transcript: transcriptForSelect, lesson: null }),
      });

      const w0 = container.querySelector('[data-word-index="0"]') as HTMLElement;
      const w1 = container.querySelector('[data-word-index="1"]') as HTMLElement;
      await fireEvent.pointerDown(w0);
      await fireEvent.pointerMove(w1);
      await fireEvent.pointerUp(w1);

      const translateBtn = container.querySelector(".phrase-translate-btn") as HTMLElement;
      expect(translateBtn).toBeTruthy();
      await fireEvent.click(translateBtn);

      expect(vi.mocked(api.translateTerm)).not.toHaveBeenCalled();
    });
  });

  describe("Dialogue help disclosure", () => {
    it("renders a '?' help toggle next to the Dialogue heading, closed by default", () => {
      const { container, queryByText } = render(Transcript, {
        props: defaultProps({ transcript: transcriptWithDialogue }),
      });
      const helpToggle = container.querySelector(".help-toggle") as HTMLButtonElement;
      expect(helpToggle).toBeTruthy();
      expect(helpToggle.getAttribute("aria-label")).toBe("How to use the transcript");
      expect(helpToggle.getAttribute("aria-expanded")).toBe("false");
      expect(container.querySelector(".help-panel")).toBeFalsy();
      // The old permanently-visible instruction wall is gone.
      expect(queryByText(/Drag across words to make a phrase card/)).toBeFalsy();
    });

    it("clicking the '?' toggle opens the help panel with instructions and a mastery legend", async () => {
      const { container } = render(Transcript, {
        props: defaultProps({ transcript: transcriptWithDialogue }),
      });
      const helpToggle = container.querySelector(".help-toggle") as HTMLButtonElement;
      await fireEvent.click(helpToggle);

      expect(helpToggle.getAttribute("aria-expanded")).toBe("true");
      const panel = container.querySelector(".help-panel");
      expect(panel).toBeTruthy();
      expect(panel!.textContent).toContain(
        "Drag across words, or use Phrase… in a word's popover, to make a phrase card",
      );
      // Tap-selection is gone (bd tunatale-685k): the help must not send the
      // learner looking for a button that no longer exists.
      expect(panel!.textContent).not.toContain("+ New phrase");
      expect(panel!.textContent).toContain("popover");
      expect(panel!.textContent).toContain("Alt+hover");

      // The legend describes what actually paints. It used to advertise a
      // red→green word-colour ramp that WordSpan stopped painting when the
      // twin rails landed — colour is now a single blue "not started" cue and
      // the ramp lives entirely in the rails.
      const legend = panel!.querySelector(".help-legend") as HTMLElement;
      expect(legend.textContent).toContain("New");
      expect(legend.textContent).toContain("Due");
      expect(legend.textContent).toContain("Skipped");
      expect(legend.textContent).toContain("Learning");
      expect(legend.textContent).toContain("Half a year +");
      // Both rail labels lead with "New" — the word the popover uses for
      // either of them — and only the parenthetical names the bar difference.
      expect(legend.textContent).toContain("New (no card yet)");
      expect(legend.textContent).toContain("New (card made)");

      // The word cues are samples carrying the reader's own cues.
      expect(legend.querySelector(".legend-word.is-unstarted")).toBeTruthy();
      expect(legend.querySelector(".legend-word.is-due")).toBeTruthy();
      expect(legend.querySelector(".legend-word.is-skipped")).toBeTruthy();

      // The rail swatches are painted by railPropsFor, the same function the
      // words use — so a legend swatch cannot drift from the rail it explains.
      const rails = [...legend.querySelectorAll(".legend-rail")] as HTMLElement[];
      expect(rails.length).toBe(5);
      expect(rails.map((r) => r.classList.contains("produce-only"))).toEqual([
        false,
        false,
        false,
        false,
        true,
      ]);
      expect(rails[4].parentElement!.textContent!.trim()).toBe("Produce");
      expect(rails[0].style.getPropertyValue("--rail-u-track")).toContain(
        "repeating-linear-gradient",
      );
      expect(rails[1].style.getPropertyValue("--rail-u-pct")).toBe("0%");
      expect(rails[2].style.getPropertyValue("--rail-u-fill")).toBe("var(--band-learning)");
      expect(rails[3].style.getPropertyValue("--rail-u-pct")).toBe("100%");

      // The dead red→green ramp is gone.
      expect(legend.querySelector(".legend-swatch")).toBeNull();
      expect(legend.textContent).not.toContain("Unknown");
    });

    it("clicking the '?' toggle again closes the help panel", async () => {
      const { container } = render(Transcript, {
        props: defaultProps({ transcript: transcriptWithDialogue }),
      });
      const helpToggle = container.querySelector(".help-toggle") as HTMLButtonElement;
      await fireEvent.click(helpToggle);
      expect(container.querySelector(".help-panel")).toBeTruthy();

      await fireEvent.click(helpToggle);
      expect(helpToggle.getAttribute("aria-expanded")).toBe("false");
      expect(container.querySelector(".help-panel")).toBeFalsy();
    });
  });

  describe("speaker label chips", () => {
    const transcriptTwoSpeakers: TranscriptData = {
      lesson_id: "l1",
      key_phrases: [],
      dialogue_lines: [
        {
          role: "female-1",
          sentence: "",
          words: [
            {
              surface: "zdravo",
              lemma: "zdravo",
              srs_state: "new",
              srs_item_id: null,
              translation: null,
              collocation_span_id: null,
              collocation_start: false,
              collocation_srs_state: null,
              collocation_lemma: null,
              collocation_translation: null,
              card_type: null,
              active_state: "new",
              active_direction: null,
              is_due: false,
              progress: null,
              inflectable: false,
              inflection_feature: null,
              known_marked: false,
            },
          ],
        },
        {
          role: "male-1",
          sentence: "",
          words: [
            {
              surface: "hvala",
              lemma: "hvala",
              srs_state: "new",
              srs_item_id: null,
              translation: null,
              collocation_span_id: null,
              collocation_start: false,
              collocation_srs_state: null,
              collocation_lemma: null,
              collocation_translation: null,
              card_type: null,
              active_state: "new",
              active_direction: null,
              is_due: false,
              progress: null,
              inflectable: false,
              inflection_feature: null,
              known_marked: false,
            },
          ],
        },
        {
          role: "female-1",
          sentence: "",
          words: [
            {
              surface: "prosim",
              lemma: "prosim",
              srs_state: "new",
              srs_item_id: null,
              translation: null,
              collocation_span_id: null,
              collocation_start: false,
              collocation_srs_state: null,
              collocation_lemma: null,
              collocation_translation: null,
              card_type: null,
              active_state: "new",
              active_direction: null,
              is_due: false,
              progress: null,
              inflectable: false,
              inflection_feature: null,
              known_marked: false,
            },
          ],
        },
      ],
    };

    it("maps distinct roles to letters A, B in order of first appearance, with raw role in title", () => {
      const { container } = render(Transcript, {
        props: defaultProps({ transcript: transcriptTwoSpeakers }),
      });
      const chips = container.querySelectorAll(".dialogue-role-chip");
      expect(chips.length).toBe(3);
      expect(chips[0].textContent?.trim()).toBe("A");
      expect(chips[0].getAttribute("title")).toBe("female-1");
      expect(chips[1].textContent?.trim()).toBe("B");
      expect(chips[1].getAttribute("title")).toBe("male-1");
    });

    it("the same role maps to the same letter on a later line", () => {
      const { container } = render(Transcript, {
        props: defaultProps({ transcript: transcriptTwoSpeakers }),
      });
      const chips = container.querySelectorAll(".dialogue-role-chip");
      expect(chips[2].textContent?.trim()).toBe("A");
      expect(chips[2].getAttribute("title")).toBe("female-1");
    });

    it("speaker chips carry distinct accent classes per speaker", () => {
      const { container } = render(Transcript, {
        props: defaultProps({ transcript: transcriptTwoSpeakers }),
      });
      const chips = container.querySelectorAll(".dialogue-role-chip");
      const classA = chips[0].className;
      const classB = chips[1].className;
      expect(classA).not.toBe(classB);
    });

    // A narration line is read by the narrator, so it is not a speaker: the
    // user read the first letter, "A", as the narrator when narration opened a
    // lesson in a character's role (2026-09-30).
    describe("narration lines", () => {
      const [femaleLine, maleLine] = transcriptTwoSpeakers.dialogue_lines;
      const withNarration: TranscriptData = {
        ...transcriptTwoSpeakers,
        dialogue_lines: [
          { ...femaleLine, role: "narration" },
          femaleLine,
          maleLine,
          { ...maleLine, role: "narration" },
        ],
      };

      it("take no speaker letter, so A is the first character to speak", () => {
        const { container } = render(Transcript, {
          props: defaultProps({ transcript: withNarration }),
        });
        const chips = [...container.querySelectorAll(".dialogue-role-chip")];
        expect(chips.map((c) => c.textContent?.trim())).toEqual(["N", "A", "B", "N"]);
      });

      it("are marked as the narrator's, not a speaker's", () => {
        const { container } = render(Transcript, {
          props: defaultProps({ transcript: withNarration }),
        });
        const chips = [...container.querySelectorAll(".dialogue-role-chip")];
        expect(chips[0].classList.contains("narration")).toBe(true);
        expect(chips[0].getAttribute("title")).toBe("Narrator");
        expect(chips[0].getAttribute("aria-label")).toBe("Narrator");
        expect([...chips[1].classList].some((c) => c.startsWith("speaker-"))).toBe(true);
        expect(chips[1].classList.contains("narration")).toBe(false);
      });
    });

    // A lesson whose story names its characters (Wolff's dialogues) shows the
    // name, as the Role tab does, at the head of each turn; a letter is only the
    // fallback for a lesson with no characters (tunatale-h0q3.97).
    describe("named characters", () => {
      const [femaleLine, maleLine] = transcriptTwoSpeakers.dialogue_lines;
      const named: TranscriptData = {
        ...transcriptTwoSpeakers,
        dialogue_lines: [
          { ...femaleLine, character: "Loling" },
          { ...maleLine, character: "Dodong" },
          { ...maleLine, character: "Dodong" },
          // One voice plays two characters (Kore is Loling and Lito on day 4).
          { ...femaleLine, character: "Lito" },
        ],
      };

      it("head each turn with the character's name, never a letter", () => {
        const { container } = render(Transcript, { props: defaultProps({ transcript: named }) });
        const lines = [...container.querySelectorAll(".dialogue-line")];
        const names = lines.map(
          (l) => l.querySelector(".dialogue-speaker-name")?.textContent?.trim() ?? null,
        );
        expect(names).toEqual(["Loling", "Dodong", null, "Lito"]);
        expect(container.querySelectorAll(".dialogue-role-chip").length).toBe(0);
      });

      it("give two characters on one voice their own colour", () => {
        const { container } = render(Transcript, { props: defaultProps({ transcript: named }) });
        const accent = (el: Element) => [...el.classList].find((c) => c.startsWith("speaker-"));
        const [loling, dodong, lito] = [...container.querySelectorAll(".dialogue-speaker-name")];
        expect(accent(loling)).toBeDefined();
        expect(accent(loling)).not.toBe(accent(lito));
        expect(accent(loling)).not.toBe(accent(dodong));
      });

      it("put the name above the line's words, in the line's body", () => {
        const { container } = render(Transcript, { props: defaultProps({ transcript: named }) });
        const body = container.querySelector(".dialogue-line .dialogue-line-body") as HTMLElement;
        expect(body.firstElementChild?.classList.contains("dialogue-speaker-name")).toBe(true);
      });

      it("name the speaker again under a new scene's heading", () => {
        const phrase = (text: string, role: string, language_code = "sl") => ({
          text,
          role,
          language_code,
          voice_id: "v",
        });
        const lesson: LessonDetail = {
          id: "l1",
          day: 1,
          title: "test",
          language_code: "sl",
          key_phrases: [],
          sections: [
            {
              type: "natural_speed",
              phrases: [
                phrase("Natural Speed", "narrator", "en"),
                phrase("At the door", "narrator", "en"),
                phrase("zdravo", "female-1"),
                phrase("Inside", "narrator", "en"),
                phrase("prosim", "female-1"),
              ],
            },
          ],
        };
        const transcript: TranscriptData = {
          ...transcriptTwoSpeakers,
          dialogue_lines: [
            { ...femaleLine, character: "Loling" },
            { ...maleLine, role: "female-1", character: "Loling" },
          ],
        };
        const { container } = render(Transcript, { props: defaultProps({ transcript, lesson }) });
        expect(container.querySelectorAll(".scene-header").length).toBe(2);
        const names = [...container.querySelectorAll(".dialogue-speaker-name")].map((n) =>
          n.textContent?.trim(),
        );
        expect(names).toEqual(["Loling", "Loling"]);
      });

      it("show a described character in the target language once its label is switched (h0q3.101)", async () => {
        const wife = "speaker.dodongsWife" as MessageKey;
        registerCatalog("ceb", { [wife]: "Asawa ni Dodong" });
        setLocale("ceb");
        try {
          const cast: TranscriptData = {
            ...transcriptTwoSpeakers,
            dialogue_lines: [
              { ...femaleLine, character: "Dodong's wife" },
              { ...maleLine, character: "Dodong" },
            ],
          };
          const { container } = render(Transcript, { props: defaultProps({ transcript: cast }) });
          const names = () =>
            [...container.querySelectorAll(".dialogue-speaker-name")].map((n) =>
              n.textContent?.trim(),
            );
          expect(names()).toEqual(["Dodong's wife", "Dodong"]);
          setSwitched(new Set([wife]));
          await tick();
          expect(names()).toEqual(["Asawa ni Dodong", "Dodong"]);
        } finally {
          setLocale("en");
          setSwitched(new Set());
        }
      });

      it("leave a line with no character its letter", () => {
        const mixed: TranscriptData = {
          ...transcriptTwoSpeakers,
          dialogue_lines: [{ ...femaleLine, character: "Loling" }, maleLine],
        };
        const { container } = render(Transcript, { props: defaultProps({ transcript: mixed }) });
        const chips = [...container.querySelectorAll(".dialogue-role-chip")];
        expect(chips.map((c) => c.textContent?.trim())).toEqual(["A"]);
      });
    });
  });

  // ─── Synced subtitle tests (Phase 3) ────────────────────────────────

  const phraseLineLesson: LessonDetail = {
    id: "l1",
    day: 1,
    title: "test",
    language_code: "sl",
    key_phrases: [],
    sections: [
      {
        type: "natural_speed",
        phrases: [
          { text: "Natural Speed", role: "narrator", language_code: "en", voice_id: "v" },
          { text: "Scene 1", role: "narrator", language_code: "en", voice_id: "v" },
          { text: "zdravo", role: "female-1", language_code: "sl", voice_id: "v" },
          { text: "hvala", role: "female-1", language_code: "sl", voice_id: "v" },
        ],
      },
      {
        type: "slow_speed",
        phrases: [{ text: "zdra...vo", role: "female-1", language_code: "sl", voice_id: "v" }],
      },
      {
        type: "translated",
        phrases: [
          { text: "zdravo", role: "female-1", language_code: "sl", voice_id: "v" },
          { text: "Hello", role: "narrator", language_code: "en", voice_id: "v" },
        ],
      },
    ],
  };

  function wordToken(surface: string) {
    return {
      surface,
      lemma: surface.toLowerCase(),
      srs_state: "new" as const,
      srs_item_id: null,
      translation: null,
      collocation_span_id: null,
      collocation_start: false,
      collocation_srs_state: null,
      collocation_lemma: null,
      collocation_translation: null,
      card_type: null,
      active_state: "new" as const,
      active_direction: null,
      is_due: false,
      progress: null,
      inflectable: false,
      inflection_feature: null,
      known_marked: false,
    };
  }

  const multiLineTranscript: TranscriptData = {
    lesson_id: "l1",
    key_phrases: [
      { phrase: "dober dan", translation: "good day" },
      { phrase: "hvala", translation: "thank you" },
    ],
    dialogue_lines: [
      { role: "female-1", sentence: "", words: [wordToken("zdravo")] },
      { role: "female-1", sentence: "", words: [wordToken("hvala")] },
    ],
  };

  function makeCue(overrides: Partial<Cue> & { index: number }): Cue {
    return {
      start_ms: 0,
      end_ms: 1000,
      section_index: 0,
      section_type: "natural_speed",
      phrase_index: 0,
      role: "narrator",
      language_code: "en",
      text: "test",
      ref: null,
      ...overrides,
    };
  }

  const testCues: Cue[] = [
    makeCue({
      index: 0,
      start_ms: 0,
      section_index: 0,
      section_type: "natural_speed",
      ref: { kind: "line", target_index: 0 },
      text: "zdravo",
    }),
    makeCue({
      index: 1,
      start_ms: 1000,
      section_index: 1,
      section_type: "slow_speed",
      ref: { kind: "line", target_index: 0 },
      text: "zdra...vo",
    }),
    makeCue({
      index: 2,
      start_ms: 2000,
      section_index: 2,
      section_type: "translated",
      ref: { kind: "line", target_index: 0 },
      text: "Hello",
    }),
    makeCue({
      index: 3,
      start_ms: 3000,
      section_index: 0,
      section_type: "natural_speed",
      ref: { kind: "line", target_index: 1 },
      text: "hvala",
    }),
    makeCue({
      index: 4,
      start_ms: 0,
      section_index: 0,
      section_type: "key_phrases",
      ref: { kind: "key_phrase", target_index: 0 },
      text: "dober dan",
    }),
    makeCue({
      index: 5,
      start_ms: 500,
      section_index: 0,
      section_type: "key_phrases",
      ref: { kind: "key_phrase", target_index: 0 },
      text: "dober dan",
    }),
    makeCue({
      index: 6,
      start_ms: 100,
      section_index: 0,
      section_type: "narration",
      ref: { kind: "narration", target_index: 0 },
      text: "narrator",
    }),
  ];

  function makeFakeController(
    initialCue: Cue | null = null,
    activeCues: Cue[] | null = testCues,
    playableCues: Cue[] = testCues,
  ): PlaybackController {
    return {
      currentCue: initialCue,
      currentSectionIndex: initialCue?.section_index ?? null,
      activeCues,
      seekToCue: vi.fn(),
      playRef: vi.fn(),
      // Real controller searches ALL sections (not activeCues), so a button
      // shows regardless of which phase/variant is currently active.
      findPlayableCue: vi.fn(
        (ref) =>
          playableCues.find(
            (c) => c.ref && c.ref.kind === ref.kind && c.ref.target_index === ref.target_index,
          ) ?? null,
      ),
    } as unknown as PlaybackController;
  }

  function renderWithController(initialCue: Cue | null, controllerCues: Cue[] = testCues) {
    const ctrl = makeFakeController(initialCue, controllerCues);
    return {
      ctrl,
      ...render(Transcript, {
        props: defaultProps({
          transcript: multiLineTranscript,
          lesson: phraseLineLesson,
          controller: ctrl,
        }),
      }),
    };
  }

  describe("synced subtitle — highlight", () => {
    it("highlights a dialogue line when currentCue ref kind=line with matching target_index", () => {
      const { container } = renderWithController(testCues[0]); // line 0, natural_speed
      const lines = container.querySelectorAll(".dialogue-line");
      expect(lines[0].classList.contains("active-line")).toBe(true);
      expect(lines[1].classList.contains("active-line")).toBe(false);
    });

    it("highlights no lines when currentCue is null", () => {
      const { container } = renderWithController(null);
      const lines = container.querySelectorAll(".dialogue-line");
      expect(lines[0].classList.contains("active-line")).toBe(false);
      expect(lines[1].classList.contains("active-line")).toBe(false);
    });

    it("highlights the second line when currentCue targets line index 1", () => {
      const { container } = renderWithController(testCues[3]); // line 1, natural_speed
      const lines = container.querySelectorAll(".dialogue-line");
      expect(lines[0].classList.contains("active-line")).toBe(false);
      expect(lines[1].classList.contains("active-line")).toBe(true);
    });

    it("highlights a key phrase row when currentCue ref kind=key_phrase", () => {
      const { container } = renderWithController(testCues[4]); // key_phrase 0
      const kpItems = container.querySelectorAll(".key-phrases-list li");
      expect(kpItems[0].classList.contains("active-kp")).toBe(true);
      expect(kpItems[1].classList.contains("active-kp")).toBe(false);
    });

    it("does not highlight for a narration cue", () => {
      const { container } = renderWithController(testCues[6]); // narration
      const lines = container.querySelectorAll(".dialogue-line");
      expect(lines[0].classList.contains("active-line")).toBe(false);
      expect(lines[1].classList.contains("active-line")).toBe(false);
    });

    it("highlight persists when currentCue is set (simulates mid-pause hold)", () => {
      const { container } = renderWithController(testCues[1]); // slow_speed, line 0
      const lines = container.querySelectorAll(".dialogue-line");
      expect(lines[0].classList.contains("active-line")).toBe(true);
    });

    it("never renders slow/ellipsis text even during a slow_speed cue", () => {
      // Slow text was retired from the transcript (it exists only to drive TTS).
      // A slow_speed cue must never surface the ellipsis-broken "zdra...vo".
      const { container, queryByText } = renderWithController(testCues[1]); // slow_speed, line 0
      expect(container.querySelector(".line-slow")).toBeNull();
      expect(queryByText("zdra...vo")).toBeNull();
    });

    it("reveals translatedText on active line when section_type is translated with global toggle off", () => {
      const { container } = renderWithController(testCues[2]); // translated, line 0
      const interlinearEl = container.querySelector(".line-interlinear");
      expect(interlinearEl).not.toBeNull();
      expect(interlinearEl!.textContent).toContain("Hello");
    });

    it("reveals translatedText during a slow_translated cue too", () => {
      // The enunciation cycle plays a slow_translated section between translated
      // passes; the active line must keep its translation revealed there, not
      // flicker off because the section_type string no longer matches exactly.
      const slowTranslatedCue = makeCue({
        index: 7,
        start_ms: 2500,
        section_index: 2,
        section_type: "slow_translated",
        ref: { kind: "line", target_index: 0 },
        text: "Hello",
      });
      const { container } = renderWithController(slowTranslatedCue, [
        ...testCues,
        slowTranslatedCue,
      ]);
      const interlinearEl = container.querySelector(".line-interlinear");
      expect(interlinearEl).not.toBeNull();
      expect(interlinearEl!.textContent).toContain("Hello");
    });

    it("does not reveal translated text when controller is null", () => {
      const { container } = render(Transcript, {
        props: defaultProps({
          transcript: multiLineTranscript,
          lesson: phraseLineLesson,
          controller: null,
        }),
      });
      expect(container.querySelector(".line-interlinear")).toBeNull();
    });
  });

  describe("synced subtitle — scroll offset for sticky headers", () => {
    it("scrolls active line into view accounting for nav + player card height", async () => {
      const scrollBySpy = vi.spyOn(window, "scrollBy").mockImplementation(() => {});

      // Set up a .global-nav in the document so the scroll effect can measure it.
      const navEl = document.createElement("div");
      navEl.className = "global-nav";
      document.body.appendChild(navEl);
      navEl.getBoundingClientRect = () => ({
        top: 0,
        left: 0,
        right: 0,
        bottom: 50,
        width: 0,
        height: 50,
        x: 0,
        y: 0,
        toJSON() {},
      });

      // Player card element with .player-card class (queried by scroll effect).
      const playerEl = document.createElement("section");
      playerEl.className = "player-card";
      document.body.appendChild(playerEl);
      playerEl.getBoundingClientRect = () => ({
        top: 50,
        left: 0,
        right: 0,
        bottom: 200,
        width: 0,
        height: 150,
        x: 0,
        y: 0,
        toJSON() {},
      });

      Object.defineProperty(window, "innerHeight", { value: 800, configurable: true });

      const { container } = renderWithController(testCues[0]); // line 0
      const activeLine = container.querySelector(".dialogue-line.active-line")!;
      activeLine.getBoundingClientRect = () => ({
        top: 400,
        left: 0,
        right: 0,
        bottom: 430,
        width: 0,
        height: 30,
        x: 0,
        y: 0,
        toJSON() {},
      });

      // Let the $effect's requestAnimationFrame fire.
      await new Promise((r) => requestAnimationFrame(r));
      await new Promise((r) => requestAnimationFrame(r));

      expect(scrollBySpy).toHaveBeenCalled();
      // stickyH = 50 + 150 = 200; vh = 800; el height = 30; el top = 400
      // target = 400 - 200 - (800 - 200 - 30) / 2 = 200 - 285 = -85
      const call = scrollBySpy.mock.calls.at(-1)![0] as unknown as { top: number };
      expect(call.top).toBe(-85);

      scrollBySpy.mockRestore();
      navEl.remove();
      playerEl.remove();
    });

    it("scrolls active key-phrase into view with sticky-header offset", async () => {
      const scrollBySpy = vi.spyOn(window, "scrollBy").mockImplementation(() => {});

      const navEl = document.createElement("div");
      navEl.className = "global-nav";
      document.body.appendChild(navEl);
      navEl.getBoundingClientRect = () => ({
        top: 0,
        left: 0,
        right: 0,
        bottom: 40,
        width: 0,
        height: 40,
        x: 0,
        y: 0,
        toJSON() {},
      });

      const playerEl = document.createElement("section");
      playerEl.className = "player-card";
      document.body.appendChild(playerEl);
      playerEl.getBoundingClientRect = () => ({
        top: 40,
        left: 0,
        right: 0,
        bottom: 190,
        width: 0,
        height: 150,
        x: 0,
        y: 0,
        toJSON() {},
      });

      Object.defineProperty(window, "innerHeight", { value: 600, configurable: true });

      const { container } = renderWithController(testCues[4]); // key_phrase 0
      const activeKp = container.querySelector(".key-phrases-list li.active-kp")!;
      activeKp.getBoundingClientRect = () => ({
        top: 350,
        left: 0,
        right: 0,
        bottom: 380,
        width: 0,
        height: 30,
        x: 0,
        y: 0,
        toJSON() {},
      });

      await new Promise((r) => requestAnimationFrame(r));
      await new Promise((r) => requestAnimationFrame(r));

      expect(scrollBySpy).toHaveBeenCalled();
      // stickyH = 40 + 150 = 190; vh = 600; el height = 30; el top = 350
      // target = 350 - 190 - (600 - 190 - 30) / 2 = 160 - 190 = -30
      const call = scrollBySpy.mock.calls.at(-1)![0] as unknown as { top: number };
      expect(call.top).toBe(-30);

      scrollBySpy.mockRestore();
      navEl.remove();
      playerEl.remove();
    });

    it("gracefully no-ops when the active element is not in the DOM", async () => {
      const scrollBySpy = vi.spyOn(window, "scrollBy").mockImplementation(() => {});

      // Render with null controller so no active line exists, then the
      // effect's querySelector returns null → early return.
      render(Transcript, {
        props: defaultProps({
          transcript: multiLineTranscript,
          lesson: phraseLineLesson,
          controller: null,
        }),
      });

      await new Promise((r) => requestAnimationFrame(r));
      await new Promise((r) => requestAnimationFrame(r));

      expect(scrollBySpy).not.toHaveBeenCalled();
      scrollBySpy.mockRestore();
    });
  });

  describe("synced subtitle — seek buttons", () => {
    it("renders a seek button per dialogue line", () => {
      const { container } = renderWithController(testCues[0]);
      const seekBtns = container.querySelectorAll(".dialogue-line .seek-btn");
      // Two dialogue lines, both playable (line 0 and line 1 exist in testCues).
      expect(seekBtns.length).toBe(2);
    });

    it("renders a seek button per key phrase row", () => {
      const { container } = renderWithController(testCues[0]);
      const kpBtns = container.querySelectorAll(".key-phrases-list .seek-btn");
      expect(kpBtns.length).toBe(1);
    });

    it("shows dialogue seek buttons even when a key-phrases track is active", () => {
      // Regression: buttons must not depend on the currently-selected track.
      // activeCues is key-phrases-only, but findPlayableCue searches all sections.
      const { container } = renderWithController(testCues[4], [testCues[4], testCues[5]]);
      expect(container.querySelectorAll(".dialogue-line .seek-btn").length).toBe(2);
    });

    it("shows the key-phrase seek button even when a dialogue track is active", () => {
      const { container } = renderWithController(testCues[0], [testCues[0], testCues[3]]);
      expect(container.querySelectorAll(".key-phrases-list .seek-btn").length).toBe(1);
    });

    it("places the dialogue seek button on the right (after the line body)", () => {
      const { container } = renderWithController(testCues[0]);
      const line = container.querySelector(".dialogue-line")!;
      const children = Array.from(line.children);
      const bodyIdx = children.findIndex((c) => c.classList.contains("dialogue-line-body"));
      const btnIdx = children.findIndex((c) => c.classList.contains("seek-btn"));
      expect(bodyIdx).toBeGreaterThanOrEqual(0);
      expect(btnIdx).toBeGreaterThan(bodyIdx);
    });

    it("does not render seek buttons when controller is null", () => {
      const { container } = render(Transcript, {
        props: defaultProps({
          transcript: multiLineTranscript,
          lesson: phraseLineLesson,
          controller: null,
        }),
      });
      expect(container.querySelector(".seek-btn")).toBeNull();
    });

    it("does not render a seek button when the ref has no audio anywhere", () => {
      // findPlayableCue returns null for every ref (no playable cues).
      const { container } = render(Transcript, {
        props: defaultProps({
          transcript: multiLineTranscript,
          lesson: phraseLineLesson,
          controller: makeFakeController(null, testCues, []),
        }),
      });
      expect(container.querySelector(".seek-btn")).toBeNull();
    });

    it("tapping a dialogue line seek button calls playRef with the line ref", () => {
      const ctrl = makeFakeController(testCues[0]);
      const { container } = render(Transcript, {
        props: defaultProps({
          transcript: multiLineTranscript,
          lesson: phraseLineLesson,
          controller: ctrl,
        }),
      });
      const seekBtns = container.querySelectorAll(".dialogue-line .seek-btn");
      fireEvent.click(seekBtns[0]);
      expect(ctrl.playRef).toHaveBeenCalledWith({ kind: "line", target_index: 0 });
    });

    it("suppresses auto-scroll on the next cue change after a seek-button click", async () => {
      const scrollBySpy = vi.spyOn(window, "scrollBy").mockImplementation(() => {});
      // Render with no active cue so the effect's initial key is "".
      const ctrl1 = makeFakeController(null);
      const { container, rerender } = render(Transcript, {
        props: defaultProps({
          transcript: multiLineTranscript,
          lesson: phraseLineLesson,
          controller: ctrl1,
        }),
      });
      // Click the seek button → sets suppressNextScroll = true, calls playRef.
      const seekBtns = container.querySelectorAll(".dialogue-line .seek-btn");
      await fireEvent.click(seekBtns[0]);
      // Rerender with a controller whose currentCue is different → activeRef
      // changes → the $effect re-enters and sees suppressNextScroll === true.
      await rerender(
        defaultProps({
          transcript: multiLineTranscript,
          lesson: phraseLineLesson,
          controller: makeFakeController(testCues[0]),
        }),
      );
      // The effect ran but should NOT have triggered a scroll because
      // suppressNextScroll was true — the branch at L397 short-circuits.
      expect(scrollBySpy).not.toHaveBeenCalled();
      scrollBySpy.mockRestore();
    });

    it("tapping a key phrase seek button calls playRef with the key_phrase ref", () => {
      const ctrl = makeFakeController(testCues[4]);
      const { container } = render(Transcript, {
        props: defaultProps({
          transcript: multiLineTranscript,
          lesson: phraseLineLesson,
          controller: ctrl,
        }),
      });
      const kpBtn = container.querySelector(".key-phrases-list .seek-btn")!;
      fireEvent.click(kpBtn);
      expect(ctrl.playRef).toHaveBeenCalledWith({ kind: "key_phrase", target_index: 0 });
    });
  });

  describe("synced subtitle — regression (word/collocation taps preserved)", () => {
    it("word click still fires onWordClick when controller is present", async () => {
      const onWordClick = vi.fn();
      const unknownTranscript: TranscriptData = JSON.parse(JSON.stringify(multiLineTranscript));
      unknownTranscript.dialogue_lines[0].words[0].active_state = "unknown";
      const { getByRole } = render(Transcript, {
        props: defaultProps({
          transcript: unknownTranscript,
          lesson: phraseLineLesson,
          controller: makeFakeController(null),
          onWordClick,
        }),
      });
      await fireEvent.keyDown(window, { key: "Alt" });
      await fireEvent.click(getByRole("button", { name: "Start learning" }));
      expect(onWordClick).toHaveBeenCalledWith(expect.objectContaining({ lemma: "zdravo" }), 0);
    });
  });

  describe("dialogue word inter-word spacing", () => {
    /** True when every pair of consecutive ELEMENT children of `parent` has a
     *  whitespace TEXT NODE between them. textContent-based assertions are
     *  blind here: template whitespace INSIDE the inline-flex word-wrapper
     *  shows up in textContent but is swallowed by flex layout, so a missing
     *  separator still "contains" spaces textually (the vacuous-test bug this
     *  replaced, caught by sabotage drill 2026-07-18). Layout renders a space
     *  only for text nodes BETWEEN the sibling wrappers — assert exactly that. */
    function elementsSpaceSeparated(parent: Element): boolean {
      const nodes = Array.from(parent.childNodes).filter(
        (n) =>
          n.nodeType !== Node.COMMENT_NODE &&
          !(n.nodeType === Node.TEXT_NODE && n.textContent === ""),
      );
      let sawElement = false;
      let spacePending = false;
      for (const n of nodes) {
        if (n.nodeType === Node.TEXT_NODE) {
          if (/\s/.test(n.textContent ?? "")) spacePending = true;
        } else if (n.nodeType === Node.ELEMENT_NODE) {
          if (sawElement && !spacePending) return false;
          sawElement = true;
          spacePending = false;
        }
      }
      return sawElement;
    }

    it("separate dialogue words have whitespace text nodes between their wrappers", () => {
      const { container } = render(Transcript, {
        props: defaultProps({ transcript: transcriptMultiWord }),
      });
      const words = container.querySelector(".dialogue-words");
      expect(words).not.toBeNull();
      expect(words!.querySelectorAll(".word").length).toBe(3);
      expect(elementsSpaceSeparated(words!)).toBe(true);
    });

    it("collocation inner words have whitespace text nodes between their wrappers", () => {
      const { container } = render(Transcript, {
        props: defaultProps({ transcript: transcriptCollocationInnerWords }),
      });
      const words = container.querySelector(".collocation-words");
      expect(words).not.toBeNull();
      // The wrapper holds the space-separated word run; the span-level rail pair
      // sits beside it as a SIBLING, so the whole span is no longer the space
      // separator's home.
      expect(container.querySelector(".collocation-span")!.querySelectorAll(".word").length).toBe(
        2,
      );
      expect(elementsSpaceSeparated(words!)).toBe(true);
    });
  });

  // --- "Phrase…" from a word's popover (bd tunatale-1409) ---
  //
  // jsdom cannot prove the tap journey (a real pointerdown/pointerup/click is
  // tests/reader-phrases.spec.ts's job); these cover the logic and every branch:
  // when the button is offered, what a pick swallows, and the picking-state bar.
  describe("phrase from the popover (picking)", () => {
    function word(surface: string, overrides: Partial<WordToken> = {}): WordToken {
      return {
        surface,
        lemma: surface.replace(/[^\p{L}]/gu, "").toLowerCase() || surface,
        srs_state: "new",
        srs_item_id: null,
        translation: null,
        collocation_span_id: null,
        collocation_start: false,
        collocation_srs_state: null,
        collocation_lemma: null,
        collocation_translation: null,
        card_type: null,
        active_state: "new",
        active_direction: null,
        is_due: false,
        progress: null,
        inflectable: false,
        inflection_feature: null,
        known_marked: false,
        ...overrides,
      };
    }

    const coll = (surface: string, start: boolean) =>
      word(surface, {
        collocation_span_id: 5,
        collocation_start: start,
        collocation_srs_state: "new",
        collocation_lemma: "mesta dober",
        collocation_translation: "good",
      });

    // No primary action and no tooltipActions, so Phrase… is the only utility
    // and renders directly (never behind More…).
    const freeLine: TranscriptData = {
      lesson_id: "l1",
      key_phrases: [],
      dialogue_lines: [
        { role: "A", sentence: "", words: [word("centru"), word("mesta"), word("hvala")] },
      ],
    };

    // "centru mesta" free, then the phrase "dober dan", then a free last word —
    // so word 0 can start a phrase, word 1 is followed by the phrase, and the
    // line carries a collocation for the greyed hint.
    const lineWithPhrase: TranscriptData = {
      lesson_id: "l1",
      key_phrases: [],
      dialogue_lines: [
        {
          role: "A",
          sentence: "",
          words: [
            word("centru"),
            word("mesta"),
            coll("dober", true),
            coll("dan", false),
            word("hvala"),
          ],
        },
      ],
    };

    const twoLines: TranscriptData = {
      lesson_id: "l1",
      key_phrases: [],
      dialogue_lines: [
        { role: "A", sentence: "", words: [word("centru"), word("mesta")] },
        { role: "B", sentence: "", words: [word("konec")] },
      ],
    };

    const lesson = { id: "l1", title: "t", language_code: "sl", key_phrases: [], sections: [] };

    const el = (container: HTMLElement, index: number, line = 0) =>
      container.querySelector(
        `[data-line-index="${line}"][data-word-index="${index}"]`,
      ) as HTMLElement;

    const tipOf = (container: HTMLElement, index: number, line = 0) =>
      el(container, index, line).closest(".tt-wrap")!.querySelector(".tt") as HTMLElement;

    const phraseButton = (root: ParentNode) =>
      Array.from(root.querySelectorAll("button")).find((b) =>
        (b.textContent ?? "").includes("Phrase…"),
      );

    const bar = (container: HTMLElement) =>
      container.querySelector(".phrase-confirm-bar") as HTMLElement;

    /** Open word *index*'s popover and click its Phrase… button. */
    async function startPicking(container: HTMLElement, index = 0, line = 0) {
      await fireEvent.click(el(container, index, line));
      const btn = phraseButton(el(container, index, line).closest(".tt-wrap") as HTMLElement);
      expect(btn, `word ${index} offered no Phrase…`).toBeTruthy();
      await fireEvent.click(btn!);
    }

    const picking = (container: HTMLElement) =>
      (bar(container)?.textContent ?? "").includes("Tap the last word of the phrase");

    it("offers Phrase… only where the next word is free", () => {
      const { container } = render(Transcript, {
        props: defaultProps({ transcript: freeLine, onCreatePhrase: vi.fn() }),
      });
      expect(phraseButton(tipOf(container, 0))).toBeTruthy(); // next is free
      expect(phraseButton(tipOf(container, 1))).toBeTruthy(); // next is free
      expect(phraseButton(tipOf(container, 2))).toBeFalsy(); // last word
    });

    it("does not offer Phrase… where the next word is inside a phrase, and none for arms of a phrase", () => {
      const { container } = render(Transcript, {
        props: defaultProps({ transcript: lineWithPhrase, onCreatePhrase: vi.fn() }),
      });
      expect(phraseButton(tipOf(container, 0))).toBeTruthy(); // centru → free mesta
      expect(phraseButton(tipOf(container, 1))).toBeFalsy(); // mesta → next is a phrase arm
      // A phrase arm's popover is suppressed (requireModifier), so it exposes no
      // Phrase… button at all — check its whole wrapper.
      expect(phraseButton(el(container, 2).closest(".tt-wrap") as HTMLElement)).toBeFalsy();
      expect(phraseButton(tipOf(container, 4))).toBeFalsy(); // last word
    });

    it("offers no Phrase… without onCreatePhrase", () => {
      const { container } = render(Transcript, {
        props: defaultProps({ transcript: freeLine }),
      });
      expect(phraseButton(tipOf(container, 0))).toBeFalsy();
    });

    it("offers no Phrase… on any word while picking", async () => {
      const { container } = render(Transcript, {
        props: defaultProps({ transcript: freeLine, onCreatePhrase: vi.fn() }),
      });
      await startPicking(container, 0);
      for (const i of [0, 1, 2]) {
        expect(phraseButton(tipOf(container, i))).toBeFalsy();
      }
    });

    it("picking → tap a later word on the line → confirms with the phrase and auto-translates once", async () => {
      vi.mocked(api.translateTerm).mockClear();
      vi.mocked(api.translateTerm).mockResolvedValue({ translation: "city centre" });
      const { container } = render(Transcript, {
        props: defaultProps({ transcript: freeLine, onCreatePhrase: vi.fn(), lesson }),
      });
      await startPicking(container, 0);
      await fireEvent.click(el(container, 2));

      const b = bar(container);
      expect(b).toBeTruthy();
      expect(b.querySelector(".phrase-preview")!.textContent).toBe("centru mesta hvala");
      expect(b.querySelector(".phrase-translation-input")).toBeTruthy();
      await waitFor(() =>
        expect((b.querySelector(".phrase-translation-input") as HTMLInputElement).value).toBe(
          "city centre",
        ),
      );
      expect(vi.mocked(api.translateTerm)).toHaveBeenCalledTimes(1);
      // The tap selected instead of opening the tapped word's popover.
      expect(container.querySelector(".tt-wrap.open")).toBeNull();
    });

    it("picking → tap the start word, a phrase arm, another line's word or no word → still picking", async () => {
      const { container } = render(Transcript, {
        props: defaultProps({ transcript: twoLines, onCreatePhrase: vi.fn() }),
      });
      await startPicking(container, 0);

      const words = container.querySelectorAll(".dialogue-words");
      await fireEvent.click(el(container, 0)); // the start word
      expect(picking(container)).toBe(true);
      await fireEvent.click(words[0]); // no word under the tap
      expect(picking(container)).toBe(true);
      await fireEvent.click(el(container, 0, 1)); // another line
      expect(picking(container)).toBe(true);

      expect(container.querySelector(".tt-wrap.open")).toBeNull();
    });

    it("picking → tap a phrase arm on the same line → still picking (no overlap)", async () => {
      const { container } = render(Transcript, {
        props: defaultProps({ transcript: lineWithPhrase, onCreatePhrase: vi.fn() }),
      });
      await startPicking(container, 0);
      await fireEvent.click(el(container, 2)); // "dober", inside the phrase
      expect(picking(container)).toBe(true);
      expect(container.querySelector(".tt-wrap.open")).toBeNull();
    });

    it("pointerdown while picking is swallowed (no drag, still picking)", async () => {
      const { container } = render(Transcript, {
        props: defaultProps({ transcript: freeLine, onCreatePhrase: vi.fn() }),
      });
      await startPicking(container, 0);
      await fireEvent.pointerDown(el(container, 1));
      await fireEvent.pointerMove(el(container, 2));
      await fireEvent.pointerUp(el(container, 2));
      expect(picking(container)).toBe(true);
      expect(container.querySelector(".tt-wrap.open")).toBeNull();
    });

    it("the picking line's words container carries .picking; other lines do not", async () => {
      const { container } = render(Transcript, {
        props: defaultProps({ transcript: twoLines, onCreatePhrase: vi.fn() }),
      });
      await startPicking(container, 0);
      const containers = container.querySelectorAll(".dialogue-words");
      expect(containers[0].classList.contains("picking")).toBe(true);
      expect(containers[1].classList.contains("picking")).toBe(false);
    });

    it("the start word reads as selected while picking", async () => {
      const { container } = render(Transcript, {
        props: defaultProps({ transcript: freeLine, onCreatePhrase: vi.fn() }),
      });
      await startPicking(container, 0);
      expect(el(container, 0).className).toContain("word-selected");
      expect(el(container, 1).className).not.toContain("word-selected");
    });

    it("picking bar asks for the last word, disables Add card, offers no translate input", async () => {
      const { container } = render(Transcript, {
        props: defaultProps({ transcript: freeLine, onCreatePhrase: vi.fn() }),
      });
      await startPicking(container, 0);
      const b = bar(container);
      expect(b.textContent).toContain("Tap the last word of the phrase");
      const create = b.querySelector("button.confirm-create") as HTMLButtonElement;
      expect(create.textContent).toBe("Add card");
      expect(create.disabled).toBe(true);
      expect(b.querySelector(".phrase-translation-input")).toBeNull();
      expect(b.querySelector(".phrase-translate-btn")).toBeNull();
    });

    it("shows the greyed-words hint only when the line holds a phrase", async () => {
      const { container: withPhrase } = render(Transcript, {
        props: defaultProps({ transcript: lineWithPhrase, onCreatePhrase: vi.fn() }),
      });
      await startPicking(withPhrase, 0);
      expect(bar(withPhrase).textContent).toContain("Greyed words already belong to a phrase");

      const { container: withoutPhrase } = render(Transcript, {
        props: defaultProps({ transcript: freeLine, onCreatePhrase: vi.fn() }),
      });
      await startPicking(withoutPhrase, 0);
      expect(bar(withoutPhrase).textContent).not.toContain(
        "Greyed words already belong to a phrase",
      );
    });

    it("Cancel while picking clears it and offers Phrase… again", async () => {
      const { container } = render(Transcript, {
        props: defaultProps({ transcript: freeLine, onCreatePhrase: vi.fn() }),
      });
      await startPicking(container, 0);
      await fireEvent.click(container.querySelector("button.confirm-cancel") as HTMLElement);
      expect(container.querySelector(".phrase-confirm-bar")).toBeNull();
      expect(phraseButton(tipOf(container, 0))).toBeTruthy();
    });

    it("picking → tap an end word → Add card sends the picked phrase", async () => {
      const onCreatePhrase = vi.fn();
      const { container } = render(Transcript, {
        props: defaultProps({ transcript: freeLine, onCreatePhrase }),
      });
      await startPicking(container, 0);
      await fireEvent.click(el(container, 1)); // "mesta" ends "centru mesta"
      await fireEvent.click(container.querySelector("button.confirm-create") as HTMLElement);
      expect(onCreatePhrase).toHaveBeenCalledWith(
        expect.objectContaining({
          text: "centru mesta",
          word_count: 2,
          lineIndex: 0,
          startIdx: 0,
          endIdx: 1,
        }),
      );
      expect(container.querySelector(".phrase-confirm-bar")).toBeNull();
    });
  });
});
