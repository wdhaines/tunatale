/**
 * Tests for /c/[curriculumId]/l/[lessonId] — lesson view: the B1
 * mastery indicator (B2) in listen mode and the read-mode mastery line.
 *
 * Split from page.test.ts (item 14, Phase B) — see page-test-helpers.ts for
 * the shared #lib/api / pipeline mock factories and fixtures.
 */
import { describe, it, expect, vi, beforeEach } from "vitest";
import { fireEvent, waitFor } from "@testing-library/svelte";
import { renderHovered as render } from "../../../../../test/hoverWords";

const mockGoto = vi.fn();
vi.mock("$app/navigation", () => ({ goto: (...args: unknown[]) => mockGoto(...args) }));

vi.mock("#lib/api.js", async () => {
  const { createApiMock } = await import("./page-test-helpers");
  return { api: createApiMock() };
});

vi.mock("#lib/stores/pipeline.svelte.js", async () => {
  const { createPipelineMock } = await import("./page-test-helpers");
  return { pipelineStore: createPipelineMock() };
});

import { api } from "#lib/api.js";
import type { TranscriptData } from "#lib/api.js";
import { listenedStore } from "#lib/stores/listened.svelte.js";
import { syncStore } from "#lib/stores/sync.svelte.js";
import { lessonModePref } from "#lib/stores/lessonModePref.svelte.js";
import { pipelineStore } from "#lib/stores/pipeline.svelte.js";
import Page from "./+page.svelte";
import { curriculum, lesson, audio, stubViewport } from "./page-test-helpers";

const mockGetTranscript = vi.mocked(api.getTranscript);

beforeEach(() => {
  vi.clearAllMocks();
  localStorage.clear();
  stubViewport(false); // desktop default → Read, unless a test overrides
  lessonModePref.set("read"); // reset the singleton's in-memory state
  localStorage.clear(); // ...without leaving the persisted override set() just wrote
  syncStore.notify(null);
  // Reset the shared pipeline mock's status between tests: it's a plain object,
  // not cleared by vi.clearAllMocks(), and a leaked (esp. failed) record would
  // bleed into the ungated regenStatus / follow-effect of an unrelated test.
  (pipelineStore as unknown as { status: unknown }).status = null;
  // Real listenedStore: clear entries + hydration latch so each test starts
  // "never listened" and hydrate() is free to re-fetch.
  listenedStore.reset();
  // When load supplies no transcript the component fetches it on mount. Default
  // to a pending promise so null-transcript renders sit in the loading state
  // without injecting content; tests that care override this.
  mockGetTranscript.mockReturnValue(new Promise<TranscriptData>(() => {}));
});

describe("/c/[curriculumId]/l/[lessonId] page", () => {
  describe("B2 — mastery indicator in listen mode", () => {
    it("renders mastery percentage and counts from the transcript", async () => {
      const transcriptWithWords = {
        lesson_id: "l1",
        key_phrases: [],
        dialogue_lines: [
          {
            role: "A",
            sentence: "zdravo kava prosim",
            words: [
              {
                lemma: "zdravo",
                active_state: "known",
                progress: 1.0,
                surface: "zdravo",
                srs_state: "known",
                srs_item_id: 1,
                translation: null,
                collocation_span_id: null,
                collocation_start: false,
                collocation_srs_state: null,
                collocation_lemma: null,
                collocation_translation: null,
                card_type: "vocab",
                active_direction: null,
                is_due: false,
                inflectable: false,
                inflection_feature: null,
                known_marked: false,
                recognition_state: "known",
                recognition_is_due: false,
                understand_progress: 1.0,
                produce_progress: 1.0,
                understand_band: "solid",
                produce_band: "solid",
              },
              {
                lemma: "kava",
                active_state: "learning",
                progress: 0.3,
                surface: "kava",
                srs_state: "learning",
                srs_item_id: 2,
                translation: null,
                collocation_span_id: null,
                collocation_start: false,
                collocation_srs_state: null,
                collocation_lemma: null,
                collocation_translation: null,
                card_type: "vocab",
                active_direction: "recognition",
                is_due: true,
                inflectable: false,
                inflection_feature: null,
                known_marked: false,
                recognition_state: "learning",
                recognition_is_due: true,
                understand_progress: 0.3,
                produce_progress: 0.3,
                understand_band: "learning",
                produce_band: "learning",
              },
              {
                lemma: "prosim",
                active_state: "unknown",
                progress: null,
                surface: "prosim",
                srs_state: "new",
                srs_item_id: null,
                translation: null,
                collocation_span_id: null,
                collocation_start: false,
                collocation_srs_state: null,
                collocation_lemma: null,
                collocation_translation: null,
                card_type: null,
                active_direction: null,
                is_due: false,
                inflectable: false,
                inflection_feature: null,
                known_marked: false,
                recognition_state: null,
                recognition_is_due: false,
              },
            ],
          },
        ],
      };
      mockGetTranscript.mockResolvedValue(transcriptWithWords);

      const { getByText, container } = render(Page, {
        props: { data: { curriculum, lesson, audio: null, transcript: transcriptWithWords } },
      });
      fireEvent.click(getByText("Listen"));

      // 1 known + 1 learning (0.3) + 1 unknown (0) = 1.3/3 ≈ 43%, split per
      // side across the understand/produce bars.
      const sidePcts = container.querySelectorAll(".side-pct");
      expect(sidePcts.length).toBe(2);
      expect(sidePcts[0].textContent).toBe("43%");
      expect(sidePcts[1].textContent).toBe("43%");
      expect(getByText(/1 known/)).toBeTruthy();
    });

    it("renders every counts segment when new, learning, review, and known all appear", async () => {
      const word = (
        lemma: string,
        active_state: string,
        progress: number,
        recognition_state: string,
        recognition_is_due = false,
      ) => ({
        lemma,
        active_state,
        progress,
        surface: lemma,
        srs_state: active_state,
        srs_item_id: 1,
        translation: null,
        collocation_span_id: null,
        collocation_start: false,
        collocation_srs_state: null,
        collocation_lemma: null,
        collocation_translation: null,
        card_type: "vocab",
        active_direction: null,
        is_due: false,
        inflectable: false,
        inflection_feature: null,
        known_marked: false,
        recognition_state,
        recognition_is_due,
        understand_progress: progress,
        produce_progress: progress,
      });
      const transcriptAllStates = {
        lesson_id: "l1",
        key_phrases: [],
        dialogue_lines: [
          {
            role: "A",
            sentence: "ena dva tri štiri",
            words: [
              word("ena", "new", 0, "new"),
              word("dva", "learning", 0.3, "learning"),
              word("tri", "review", 0.8, "review"),
              word("štiri", "known", 1.0, "known"),
            ],
          },
        ],
      };
      mockGetTranscript.mockResolvedValue(transcriptAllStates);

      const { getByText, container } = render(Page, {
        props: { data: { curriculum, lesson, audio: null, transcript: transcriptAllStates } },
      });
      fireEvent.click(getByText("Listen"));

      // (0 + 0.3 + 0.8 + 1.0) / 4 = 0.525 → 53% per side
      const sidePcts = container.querySelectorAll(".side-pct");
      expect(sidePcts.length).toBe(2);
      expect(sidePcts[0].textContent).toBe("53%");
      expect(sidePcts[1].textContent).toBe("53%");
      const masteryLine = container.querySelector(".mastery-line");
      expect(masteryLine?.textContent).toContain("1 new");
      expect(masteryLine?.textContent).toContain("1 learning");
      expect(masteryLine?.textContent).toContain("1 review");
      expect(masteryLine?.textContent).toContain("1 known");
    });

    it("segment widths match each band's share of the side total", async () => {
      const bw = (lemma: string, band: string) => ({
        lemma,
        active_state: "review",
        progress: 0.8,
        surface: lemma,
        srs_state: "review",
        srs_item_id: 1,
        translation: null,
        collocation_span_id: null,
        collocation_start: false,
        collocation_srs_state: null,
        collocation_lemma: null,
        collocation_translation: null,
        card_type: "vocab",
        active_direction: null,
        is_due: false,
        inflectable: false,
        inflection_feature: null,
        known_marked: false,
        recognition_state: "review",
        recognition_is_due: false,
        understand_progress: 0.8,
        produce_progress: 0.8,
        understand_band: band,
        produce_band: band,
      });
      const sideSplitTx = {
        lesson_id: "l1",
        key_phrases: [],
        dialogue_lines: [
          {
            role: "A",
            sentence: "solid new",
            words: [bw("solid", "solid"), bw("new", "new")],
          },
        ],
      };
      mockGetTranscript.mockResolvedValue(sideSplitTx);

      const { container } = render(Page, {
        props: { data: { curriculum, lesson, audio: null, transcript: sideSplitTx } },
      });

      await waitFor(() => {
        const bars = container.querySelectorAll<HTMLElement>(".side-bar");
        expect(bars.length).toBe(2);
        for (const bar of bars) {
          const segs = bar.querySelectorAll<HTMLElement>(".seg");
          expect(segs.length).toBe(2);
          expect(segs[0].classList.contains("seg-solid")).toBe(true);
          expect(segs[0].style.width).toBe("50%");
          expect(segs[1].classList.contains("seg-new")).toBe(true);
          expect(segs[1].style.width).toBe("50%");
        }
      });
    });
  });

  describe("B4 — per-bucket breakdown tooltip", () => {
    const makeWord = (
      lemma: string,
      recognition_state: string | null,
      opts?: { recognition_is_due?: boolean; active_state?: string },
    ) => ({
      lemma,
      active_state: opts?.active_state ?? "known",
      progress: 1.0,
      surface: lemma,
      srs_state: "known",
      srs_item_id: 1,
      translation: null,
      collocation_span_id: null,
      collocation_start: false,
      collocation_srs_state: null,
      collocation_lemma: null,
      collocation_translation: null,
      card_type: "vocab",
      active_direction: null,
      is_due: false,
      inflectable: false,
      inflection_feature: null,
      known_marked: false,
      recognition_state,
      recognition_is_due: opts?.recognition_is_due ?? false,
    });

    it("tooltip lists the bucket's lemmas for a non-zero segment", async () => {
      const tx = {
        lesson_id: "l1",
        key_phrases: [],
        dialogue_lines: [
          {
            role: "A",
            sentence: "zdravo kava",
            words: [
              makeWord("zdravo", "known"),
              makeWord("kava", "learning", { active_state: "learning", recognition_is_due: true }),
            ],
          },
        ],
      };
      mockGetTranscript.mockResolvedValue(tx);

      const { container } = render(Page, {
        props: { data: { curriculum, lesson, audio: null, transcript: tx } },
      });

      await waitFor(() => {
        const masteryLine = container.querySelector(".mastery-line");
        expect(masteryLine).toBeTruthy();
        const translations = masteryLine!.querySelectorAll(".tt-translation");
        const texts = Array.from(translations).map((t) => t.textContent);
        expect(texts).toContain("kava");
      });
    });

    it("16 lemmas in a bucket shows 15 + '+1 more' in tooltip", async () => {
      const words = Array.from({ length: 16 }, (_, i) => makeWord(`word${i}`, "known"));
      const tx = {
        lesson_id: "l1",
        key_phrases: [],
        dialogue_lines: [{ role: "A", sentence: words.map((w) => w.surface).join(" "), words }],
      };
      mockGetTranscript.mockResolvedValue(tx);

      const { container } = render(Page, {
        props: { data: { curriculum, lesson, audio: null, transcript: tx } },
      });

      await waitFor(() => {
        const masteryLine = container.querySelector(".mastery-line");
        expect(masteryLine).toBeTruthy();
        const translations = masteryLine!.querySelectorAll(".tt-translation");
        const texts = Array.from(translations).map((t) => t.textContent);
        expect(texts.some((t) => t?.includes("+1 more"))).toBe(true);
      });
    });

    it("zero-count segments do not render a tooltip trigger", async () => {
      const tx = {
        lesson_id: "l1",
        key_phrases: [],
        dialogue_lines: [
          {
            role: "A",
            sentence: "zdravo",
            words: [makeWord("zdravo", "known")],
          },
        ],
      };
      mockGetTranscript.mockResolvedValue(tx);

      const { container } = render(Page, {
        props: { data: { curriculum, lesson, audio: null, transcript: tx } },
      });

      await waitFor(() => {
        const masteryLine = container.querySelector(".mastery-line");
        expect(masteryLine).toBeTruthy();
        const segments = masteryLine!.querySelectorAll(".mastery-segment");
        const texts = Array.from(segments).map((s) => s.textContent);
        expect(texts.every((t) => !t?.includes("new"))).toBe(true);
        expect(texts.every((t) => !t?.includes("learning"))).toBe(true);
        expect(texts.every((t) => !t?.includes("due"))).toBe(true);
        expect(texts.every((t) => !t?.includes("review"))).toBe(true);
        expect(texts.some((t) => t?.includes("known"))).toBe(true);
      });
    });

    it("non-zero segments are keyboard-reachable (focus reveals via :focus-within); zero-count are not", async () => {
      const tx = {
        lesson_id: "l1",
        key_phrases: [],
        dialogue_lines: [
          {
            role: "A",
            sentence: "kava",
            words: [makeWord("kava", "learning", { active_state: "learning" })],
          },
        ],
      };
      mockGetTranscript.mockResolvedValue(tx);

      const { container } = render(Page, {
        props: { data: { curriculum, lesson, audio: null, transcript: tx } },
      });

      await waitFor(() => {
        const segments = Array.from(
          container.querySelectorAll<HTMLElement>(".mastery-line .mastery-segment"),
        );
        const learning = segments.find((s) => s.textContent?.includes("learning"));
        const known = segments.find((s) => s.textContent?.includes("known"));
        expect(learning).toBeTruthy();
        expect(learning!.getAttribute("tabindex")).toBe("0");
        expect(learning!.getAttribute("role")).toBe("button");
        expect(known).toBeTruthy();
        expect(known!.hasAttribute("tabindex")).toBe(false);
      });

      const segments = Array.from(
        container.querySelectorAll<HTMLElement>(".mastery-line .mastery-segment"),
      );
      const learning = segments.find((s) => s.textContent?.includes("learning"))!;
      const wrap = learning.closest(".tt-wrap")!;
      // Enter activates (forwards a click → Tooltip toggles open); other keys don't.
      await fireEvent.keyDown(learning, { key: "a" });
      expect(wrap.classList.contains("open")).toBe(false);
      await fireEvent.keyDown(learning, { key: "Enter" });
      expect(wrap.classList.contains("open")).toBe(true);
    });
  });

  describe("B3 — mastery line + listen card in read mode", () => {
    const transcriptWithRecFields = {
      lesson_id: "l1",
      key_phrases: [],
      dialogue_lines: [
        {
          role: "A",
          sentence: "zdravo kava",
          words: [
            {
              lemma: "zdravo",
              active_state: "known",
              progress: 1.0,
              surface: "zdravo",
              srs_state: "known",
              srs_item_id: 1,
              translation: null,
              collocation_span_id: null,
              collocation_start: false,
              collocation_srs_state: null,
              collocation_lemma: null,
              collocation_translation: null,
              card_type: "vocab",
              active_direction: null,
              is_due: false,
              inflectable: false,
              inflection_feature: null,
              known_marked: false,
              recognition_state: "known",
              recognition_is_due: false,
              understand_progress: 1.0,
              produce_progress: 1.0,
              understand_band: "solid",
              produce_band: "solid",
            },
            {
              lemma: "kava",
              active_state: "learning",
              progress: 0.3,
              surface: "kava",
              srs_state: "learning",
              srs_item_id: 2,
              translation: null,
              collocation_span_id: null,
              collocation_start: false,
              collocation_srs_state: null,
              collocation_lemma: null,
              collocation_translation: null,
              card_type: "vocab",
              active_direction: "recognition",
              is_due: true,
              inflectable: false,
              inflection_feature: null,
              known_marked: false,
              recognition_state: "learning",
              recognition_is_due: true,
              understand_progress: 0.3,
              produce_progress: 0.3,
              understand_band: "learning",
              produce_band: "learning",
            },
          ],
        },
      ],
    };

    it("mastery line renders in read mode", async () => {
      mockGetTranscript.mockResolvedValue(transcriptWithRecFields);

      const { container } = render(Page, {
        props: {
          data: {
            curriculum,
            lesson: { ...lesson, day: 1 },
            audio: null,
            transcript: transcriptWithRecFields,
          },
        },
      });

      // Desktop defaults to read mode; (1.0 + 0.3) / 2 = 65% per side
      await waitFor(() => {
        const sidePcts = container.querySelectorAll(".side-pct");
        expect(sidePcts.length).toBe(2);
        expect(sidePcts[0].textContent).toBe("65%");
        expect(sidePcts[1].textContent).toBe("65%");
      });
    });

    it("listen mode behavior unchanged — mastery line still renders", async () => {
      mockGetTranscript.mockResolvedValue(transcriptWithRecFields);

      const { getByText, container } = render(Page, {
        props: {
          data: {
            curriculum,
            lesson: { ...lesson, day: 1 },
            audio,
            transcript: transcriptWithRecFields,
          },
        },
      });

      // Switch to listen mode
      fireEvent.click(getByText("Listen"));

      await waitFor(() => {
        const sidePcts = container.querySelectorAll(".side-pct");
        expect(sidePcts.length).toBe(2);
        expect(sidePcts[0].textContent).toBe("65%");
        expect(sidePcts[1].textContent).toBe("65%");
      });
    });

    it("mastery line is inside player-card, no separate listen-card section", async () => {
      mockGetTranscript.mockResolvedValue(transcriptWithRecFields);

      const { container } = render(Page, {
        props: {
          data: {
            curriculum,
            lesson: { ...lesson, day: 1 },
            audio: null,
            transcript: transcriptWithRecFields,
          },
        },
      });

      await waitFor(() => {
        const playerCard = container.querySelector(".player-card");
        expect(playerCard).toBeTruthy();
        const masteryLine = playerCard!.querySelector(".mastery-line");
        expect(masteryLine).toBeTruthy();
        expect(container.querySelector(".listen-card")).toBeFalsy();
      });
    });

    it("mastery stats sit in the header title column, not the listen action row", async () => {
      // Compacting the sticky card (2026-07-27): the stats line is lesson
      // metadata, so it reads under the title instead of costing a third
      // stacked line in the actions block below the player.
      mockGetTranscript.mockResolvedValue(transcriptWithRecFields);

      const { container } = render(Page, {
        props: {
          data: {
            curriculum,
            lesson: { ...lesson, day: 1 },
            audio: null,
            transcript: transcriptWithRecFields,
          },
        },
      });

      await waitFor(() => {
        expect(container.querySelector(".player-header .mastery-line")).toBeTruthy();
      });
      expect(container.querySelector(".listen-actions .mastery-line")).toBeFalsy();
    });
  });
});
