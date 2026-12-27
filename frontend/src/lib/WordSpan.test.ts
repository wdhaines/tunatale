/**
 * Tests for WordSpan.svelte — per-word SRS state widget.
 */
import { describe, it, expect, vi } from "vitest";
import { fireEvent, waitFor } from "@testing-library/svelte";
import { renderHovered as render } from "../test/hoverWords";
import WordSpan from "./WordSpan.svelte";
import { makeWordToken } from "../test/factories";

describe("WordSpan", () => {
  it("renders the word surface text", () => {
    const { getByRole } = render(WordSpan, {
      props: { word: makeWordToken({ surface: "hvala" }) },
    });
    expect(getByRole("button").textContent).toBe("hvala");
  });

  it("clicking the word does NOT fire onWordClick (grading lives in the popover)", async () => {
    const onWordClick = vi.fn();
    const word = makeWordToken({
      lemma: "zdravo",
      srs_item_id: 42,
      is_due: true,
      active_direction: "recognition",
    });
    const { getByRole } = render(WordSpan, {
      props: { word, onWordClick, lineIndex: 2 },
    });
    await fireEvent.click(getByRole("button", { name: /^zdravo$/ }));
    expect(onWordClick).not.toHaveBeenCalled();
  });

  it("fires onWordClick with word and lineIndex via the popover grade button", async () => {
    const onWordClick = vi.fn();
    const word = makeWordToken({
      lemma: "zdravo",
      srs_item_id: 42,
      is_due: true,
      active_direction: "recognition",
    });
    const { getByRole, getByText } = render(WordSpan, {
      props: { word, onWordClick, lineIndex: 2 },
    });
    await fireEvent.click(getByRole("button", { name: /^zdravo$/ }));
    await fireEvent.click(getByText("Again"));
    expect(onWordClick).toHaveBeenCalledWith(word, 2, "again");
  });

  it("passes 0 as lineIndex when lineIndex prop is not provided", async () => {
    const onWordClick = vi.fn();
    const word = makeWordToken({ active_state: "unknown", srs_item_id: null });
    const { getByRole } = render(WordSpan, {
      props: { word, onWordClick },
    });
    await fireEvent.click(getByRole("button", { name: "Start learning" }));
    expect(onWordClick).toHaveBeenCalledWith(word, 0);
  });

  describe("popover grade button", () => {
    it('shows "Start learning" for an unknown word', () => {
      const { getByRole } = render(WordSpan, {
        props: { word: makeWordToken({ active_state: "unknown" }), onWordClick: vi.fn() },
      });
      expect(getByRole("button", { name: "Start learning" })).toBeTruthy();
    });

    it("offers a use no card holds nothing to start, rate or ignore, and paints it as a plain word", () => {
      // Cebuano ka in "sa ka Doktor Fernandez" (tunatale-iiwm.19): the ka card is 'you'.
      const { queryByRole, container } = render(WordSpan, {
        props: {
          word: makeWordToken({
            surface: "ka",
            lemma: "ka",
            active_state: "card_free",
            srs_item_id: null,
            gloss: "___'s place",
            translation: "___'s place",
          }),
          onWordClick: vi.fn(),
          tooltipActions: { onIgnoreLemma: vi.fn(), onUnignoreLemma: vi.fn() } as never,
        },
      });
      expect(queryByRole("button", { name: /start learning|again|good|ignore/i })).toBeNull();
      expect(container.querySelector(".word-unstarted, .word-ignored")).toBeNull();
      expect(container.textContent).toContain("___'s place");
      expect(container.textContent).not.toContain("Understand");
      expect(container.textContent).not.toContain("Not Due");
    });

    it("shows ratings for a due tracked word", () => {
      const word = makeWordToken({ is_due: true, active_direction: "production", srs_item_id: 7 });
      const { getByText } = render(WordSpan, {
        props: { word, onWordClick: vi.fn() },
      });
      expect(getByText("Again")).toBeTruthy();
      expect(getByText("Hard")).toBeTruthy();
      expect(getByText("Good")).toBeTruthy();
      expect(getByText("Easy")).toBeTruthy();
    });

    it("shows no grade button for a started tracked word that is not due (the old click no-op)", () => {
      const word = makeWordToken({
        active_state: "learning",
        is_due: false,
        active_direction: "production",
        srs_item_id: 7,
      });
      const { queryByRole } = render(WordSpan, {
        props: { word, onWordClick: vi.fn() },
      });
      expect(queryByRole("button", { name: /got it|start learning/i })).toBeNull();
    });

    it("offers Start learning for a tracked word that was never started", () => {
      // An unstarted card (e.g. a sync-minted Tagalog cloze) is never due, so
      // without this it had no button and could not be started from the reader.
      const word = makeWordToken({
        active_state: "new",
        is_due: false,
        active_direction: "production",
        srs_item_id: 7,
      });
      const { getByRole } = render(WordSpan, {
        props: { word, onWordClick: vi.fn() },
      });
      expect(getByRole("button", { name: "Start learning" })).toBeTruthy();
    });

    it("shows no grade button for a due word missing active_direction", () => {
      const word = makeWordToken({ is_due: true, active_direction: null, srs_item_id: 7 });
      const { queryByRole } = render(WordSpan, {
        props: { word, onWordClick: vi.fn() },
      });
      expect(queryByRole("button", { name: /got it|start learning/i })).toBeNull();
    });

    it("shows no grade button when onWordClick is not provided", () => {
      const { queryByRole } = render(WordSpan, {
        props: { word: makeWordToken({ active_state: "unknown" }) },
      });
      expect(queryByRole("button", { name: /start learning/i })).toBeNull();
    });

    it("inner-phrase word (requireModifier) exposes the grade button when altHover reveals it", async () => {
      const onWordClick = vi.fn();
      const word = makeWordToken({ active_state: "unknown", lemma: "dober" });
      const { getByRole } = render(WordSpan, {
        props: { word, onWordClick, requireModifier: true, altHover: true },
      });
      await fireEvent.click(getByRole("button", { name: "Start learning" }));
      expect(onWordClick).toHaveBeenCalledWith(word, 0);
    });
  });

  describe("read-ahead (four ratings)", () => {
    it("shows ratings for a not-due word whose recognition is reviewable", () => {
      const word = makeWordToken({
        is_due: false,
        active_direction: "recognition",
        srs_item_id: 7,
        recognition_reviewable: true,
      });
      const { getByText, queryByRole } = render(WordSpan, {
        props: { word, onWordClick: vi.fn() },
      });
      expect(getByText("Again")).toBeTruthy();
      // The four ratings replace the old single grade button entirely.
      expect(queryByRole("button", { name: /^(Undo ↩|Start learning)$/ })).toBeNull();
    });

    it("shows ratings for a graduated word whose active direction is production", () => {
      // Recognition graduated → active_direction flips to production, but reading
      // still evidences recognition, so the read-ahead affordance stays.
      const word = makeWordToken({
        is_due: false,
        active_direction: "production",
        srs_item_id: 7,
        recognition_reviewable: true,
      });
      const { getByText } = render(WordSpan, {
        props: { word, onWordClick: vi.fn() },
      });
      expect(getByText("Again")).toBeTruthy();
    });

    it("fires onWordClick when the review-ahead rating is clicked", async () => {
      const onWordClick = vi.fn();
      const word = makeWordToken({
        is_due: false,
        active_direction: "recognition",
        srs_item_id: 7,
        recognition_reviewable: true,
      });
      const { getByText } = render(WordSpan, {
        props: { word, onWordClick, lineIndex: 3 },
      });
      await fireEvent.click(getByText("Again"));
      expect(onWordClick).toHaveBeenCalledWith(word, 3, "again");
    });

    it("prefers ratings over review-ahead when the active direction is due", () => {
      const word = makeWordToken({
        is_due: true,
        active_direction: "recognition",
        srs_item_id: 7,
        recognition_reviewable: true,
      });
      const { getByText, queryByRole } = render(WordSpan, {
        props: { word, onWordClick: vi.fn() },
      });
      expect(getByText("Again")).toBeTruthy();
      expect(queryByRole("button", { name: /^(Undo ↩|Start learning)$/ })).toBeNull();
    });

    it("shows no ratings when recognition_reviewable is false", () => {
      const word = makeWordToken({
        is_due: false,
        active_direction: "recognition",
        srs_item_id: 7,
        recognition_reviewable: false,
      });
      const { queryByRole } = render(WordSpan, {
        props: { word, onWordClick: vi.fn() },
      });
      expect(queryByRole("button", { name: "Again" })).toBeNull();
    });

    it("shows no ratings when there is no srs_item_id", () => {
      const word = makeWordToken({
        is_due: false,
        active_direction: "recognition",
        srs_item_id: null,
        recognition_reviewable: true,
      });
      const { queryByRole } = render(WordSpan, {
        props: { word, onWordClick: vi.fn() },
      });
      expect(queryByRole("button", { name: "Again" })).toBeNull();
    });
  });

  describe("undo cycle (grade → Undo ↩)", () => {
    it('shows "Undo ↩" when isGradeUndoable says this word was just graded — even though no longer due', () => {
      const word = makeWordToken({ srs_item_id: 42, is_due: false, active_direction: null });
      const tooltipActions = {
        isGradeUndoable: (w: typeof word) => w.srs_item_id === 42,
        onUndoGrade: vi.fn(),
      };
      const { getByRole } = render(WordSpan, {
        props: { word, onWordClick: vi.fn(), tooltipActions },
      });
      expect(getByRole("button", { name: "Undo ↩" })).toBeTruthy();
    });

    it('clicking "Undo ↩" calls onUndoGrade with the word, not onWordClick', async () => {
      const onWordClick = vi.fn();
      const onUndoGrade = vi.fn();
      const word = makeWordToken({ srs_item_id: 42 });
      const tooltipActions = {
        isGradeUndoable: () => true,
        onUndoGrade,
      };
      const { getByRole } = render(WordSpan, {
        props: { word, onWordClick, tooltipActions },
      });
      await fireEvent.click(getByRole("button", { name: "Undo ↩" }));
      expect(onUndoGrade).toHaveBeenCalledWith(word);
      expect(onWordClick).not.toHaveBeenCalled();
    });

    it("shows the normal grade label when isGradeUndoable returns false", () => {
      const word = makeWordToken({ is_due: true, active_direction: "recognition", srs_item_id: 7 });
      const tooltipActions = { isGradeUndoable: () => false, onUndoGrade: vi.fn() };
      const { getByText, queryByRole } = render(WordSpan, {
        props: { word, onWordClick: vi.fn(), tooltipActions },
      });
      expect(getByText("Again")).toBeTruthy();
      expect(queryByRole("button", { name: "Undo ↩" })).toBeNull();
    });
  });

  it("handles Enter key the same as click", async () => {
    const onWordClick = vi.fn();
    const { getByRole } = render(WordSpan, {
      props: { word: makeWordToken(), onWordClick },
    });
    await fireEvent.keyDown(getByRole("button"), { key: "Enter" });
    expect(onWordClick).toHaveBeenCalled();
  });

  it("handles Space key the same as click", async () => {
    const onWordClick = vi.fn();
    const { getByRole } = render(WordSpan, {
      props: { word: makeWordToken(), onWordClick },
    });
    await fireEvent.keyDown(getByRole("button"), { key: " " });
    expect(onWordClick).toHaveBeenCalled();
  });

  it("ignores other keys", async () => {
    const onWordClick = vi.fn();
    const { getByRole } = render(WordSpan, {
      props: { word: makeWordToken(), onWordClick },
    });
    await fireEvent.keyDown(getByRole("button"), { key: "Tab" });
    expect(onWordClick).not.toHaveBeenCalled();
  });

  it("does not throw when onWordClick is not provided", async () => {
    const { getByRole } = render(WordSpan, {
      props: { word: makeWordToken() },
    });
    await expect(fireEvent.click(getByRole("button"))).resolves.not.toThrow();
  });

  describe("active_state rendering", () => {
    it("shows word-unstarted class for unknown active_state", () => {
      const { getByRole } = render(WordSpan, {
        props: { word: makeWordToken({ active_state: "unknown" }) },
      });
      expect(getByRole("button").className).toContain("word-unstarted");
    });

    // The nit this alignment came from: a card that EXISTS but has never been
    // studied used to read in the default ink while a word with no card at all
    // read blue. To the learner they are one state — "not started" — so both
    // are blue and only the rails differ.
    it("shows word-unstarted for a card that exists but has never been studied", () => {
      const { container } = render(WordSpan, {
        props: {
          word: makeWordToken({
            active_state: "new",
            srs_item_id: 7,
            understand_band: "new",
            produce_band: "none",
          }),
        },
      });
      expect(container.querySelector(".word")!.className).toContain("word-unstarted");
    });

    it.each(["learning", "days", "weeks", "months", "solid"])(
      "does not show word-unstarted once the understand side reaches %s",
      (band) => {
        const { container } = render(WordSpan, {
          props: {
            word: makeWordToken({
              active_state: "review",
              srs_item_id: 7,
              understand_band: band,
              produce_band: "none",
            }),
          },
        });
        expect(container.querySelector(".word")!.className).not.toContain("word-unstarted");
      },
    );

    // A production-only cloze has NO recognition card, so its understand band
    // is "none" — the one shape where reading only the understand side would
    // paint a well-learned word blue.
    it("does not show word-unstarted for a learned production-only cloze", () => {
      const { container } = render(WordSpan, {
        props: {
          word: makeWordToken({
            active_state: "review",
            srs_item_id: 7,
            understand_band: "none",
            produce_band: "weeks",
          }),
        },
      });
      expect(container.querySelector(".word")!.className).not.toContain("word-unstarted");
    });

    it.each(["suspended", "ignored"])("%s still wins over unstarted blue", (active_state) => {
      const { container } = render(WordSpan, {
        props: {
          word: makeWordToken({ active_state, understand_band: "new", produce_band: "new" }),
        },
      });
      const cls = container.querySelector(".word")!.className;
      expect(cls).toContain("word-ignored");
      expect(cls).not.toContain("word-unstarted");
    });

    it("applies no mastery text colour inline (the ramp moved to the rails)", () => {
      const { getByRole } = render(WordSpan, {
        props: { word: makeWordToken({ active_state: "known", progress: 1 }) },
      });
      const el = getByRole("button");
      // The only inline style a word may carry is the rail custom properties.
      // A `color` here would be the old progress ramp coming back.
      expect(el.style.color).toBe("");
      expect(el.getAttribute("style")).not.toContain("color:");
      expect(el.className).not.toContain("word-known");
    });

    it('labels a tracked word with twin-rail sides, not a percentage or "well recognized"', () => {
      const { getByRole } = render(WordSpan, {
        props: {
          word: makeWordToken({
            active_state: "review",
            progress: 0.82,
            well_known: true,
            understand_band: "solid",
            understand_stability: 200,
            produce_band: "new",
          }),
        },
      });
      const tooltip = getByRole("tooltip");
      expect(tooltip.textContent).toContain("Understand: Half a year + · holds ~7 months");
      expect(tooltip.textContent).toContain("Produce: New");
      expect(tooltip.textContent).not.toContain("82%");
      expect(tooltip.textContent).not.toContain("well recognized");
    });

    it("shows word-ignored class for suspended active_state", () => {
      const { getByRole } = render(WordSpan, {
        props: { word: makeWordToken({ active_state: "suspended" }) },
      });
      expect(getByRole("button").className).toContain("word-ignored");
    });

    it("shows word-ignored class for ignored active_state", () => {
      const { getByRole } = render(WordSpan, {
        props: { word: makeWordToken({ active_state: "ignored", srs_item_id: null }) },
      });
      expect(getByRole("button").className).toContain("word-ignored");
    });
  });

  describe("is_due cue", () => {
    it("adds word-due class when word.is_due is true", () => {
      const { getByRole } = render(WordSpan, {
        props: { word: makeWordToken({ is_due: true }) },
      });
      expect(getByRole("button").className).toContain("word-due");
    });

    it("does not add word-due class when word.is_due is false", () => {
      const { getByRole } = render(WordSpan, {
        props: { word: makeWordToken({ is_due: false }) },
      });
      expect(getByRole("button").className).not.toContain("word-due");
    });

    // bd tunatale-yh47.3 (user's rule): overdue extends the due bold — overdue
    // by >= 1x its stability reads heavier, >= 3x heaviest. Boundaries pinned.
    it.each([
      [null, false, false],
      [0, false, false],
      [0.99, false, false],
      [1, true, false],
      [2.99, true, false],
      [3, false, true],
      [12, false, true],
    ] as const)("overdue_ratio %s → overdue %s, far %s", (ratio, overdue, far) => {
      const { getByRole } = render(WordSpan, {
        props: { word: makeWordToken({ is_due: true, overdue_ratio: ratio }) },
      });
      const cls = getByRole("button").classList;
      expect(cls.contains("word-overdue")).toBe(overdue);
      expect(cls.contains("word-overdue-far")).toBe(far);
    });
  });

  it("has no title attribute on the word span", () => {
    const { getByRole } = render(WordSpan, {
      props: { word: makeWordToken({ srs_state: "learning" }) },
    });
    expect(getByRole("button").getAttribute("title")).toBeNull();
  });

  describe("interlinear gloss (showGloss)", () => {
    it("does not render word-gloss by default", () => {
      const { container } = render(WordSpan, {
        props: { word: makeWordToken({ translation: "hello" }) },
      });
      expect(container.querySelector(".word-gloss")).toBeNull();
    });

    it("renders word-gloss when showGloss is true and word has translation", () => {
      const { container } = render(WordSpan, {
        props: { word: makeWordToken({ translation: "hello" }), showGloss: true },
      });
      const gloss = container.querySelector(".word-gloss");
      expect(gloss).not.toBeNull();
      expect(gloss!.textContent).toBe("hello");
    });

    it("does not render word-gloss when showGloss is true but translation is null", () => {
      const { container } = render(WordSpan, {
        props: { word: makeWordToken({ translation: null }), showGloss: true },
      });
      expect(container.querySelector(".word-gloss")).toBeNull();
    });
  });

  describe("lesson gloss before the card's translation (tunatale-ceuc)", () => {
    const gang = () =>
      makeWordToken({
        surface: "gang",
        lemma: "gang",
        gloss: "time",
        translation: "hall",
        srs_item_id: 5,
      });

    it("popover leads with the lesson's gloss and names the card's translation second", () => {
      const { container } = render(WordSpan, { props: { word: gang() } });
      expect(container.querySelector(".tt-translation")!.textContent).toBe("time");
      expect(container.querySelector(".tt-card-translation")!.textContent).toBe("card: hall");
    });

    it("popover has no card line when the card agrees with the lesson", () => {
      const word = makeWordToken({ gloss: "time", translation: "time", srs_item_id: 5 });
      const { container } = render(WordSpan, { props: { word } });
      expect(container.querySelector(".tt-translation")!.textContent).toBe("time");
      expect(container.querySelector(".tt-card-translation")).toBeNull();
    });

    it("the Gloss row shows the lesson's gloss, not the card's translation", () => {
      const { container } = render(WordSpan, { props: { word: gang(), showGloss: true } });
      expect(container.querySelector(".word-gloss")!.textContent).toBe("time");
    });

    it("the Gloss row still shows the card's translation when the lesson has no gloss", () => {
      const word = makeWordToken({ gloss: null, translation: "hall", srs_item_id: 5 });
      const { container } = render(WordSpan, { props: { word, showGloss: true } });
      expect(container.querySelector(".word-gloss")!.textContent).toBe("hall");
    });
  });

  it("shows translation text in tooltip element", () => {
    const { container } = render(WordSpan, {
      props: { word: makeWordToken({ translation: "hello", srs_state: "new" }) },
    });
    const tooltip = container.querySelector('[role="tooltip"]');
    expect(tooltip).not.toBeNull();
    expect(tooltip!.textContent).toContain("hello");
  });

  it("shows readable state label in tooltip element", () => {
    const { container } = render(WordSpan, {
      props: { word: makeWordToken({ translation: null, srs_state: "learning" }) },
    });
    const tooltip = container.querySelector('[role="tooltip"]');
    expect(tooltip).not.toBeNull();
    expect(tooltip!.textContent).toContain("Not Due");
  });

  it("does not render tooltip when requireModifier=true and altHover=false", () => {
    const { container } = render(WordSpan, {
      props: {
        word: makeWordToken({ translation: "hello", srs_state: "new" }),
        requireModifier: true,
        altHover: false,
      },
    });
    expect(container.querySelector('[role="tooltip"]')).toBeNull();
  });

  it("renders tooltip when requireModifier=true and altHover=true", () => {
    const { container } = render(WordSpan, {
      props: {
        word: makeWordToken({ translation: "hello", srs_state: "new" }),
        requireModifier: true,
        altHover: true,
      },
    });
    expect(container.querySelector('[role="tooltip"]')).not.toBeNull();
  });

  describe("twin rails (painted in the word's padding)", () => {
    // tunatale-v7c4.1: one bar in both rails' place, so a cloze does not look half done.
    it.each([
      ["a produce-only cloze", { card_type: "cloze", understand_band: "none" }, true],
      [
        "an inflection cloze with a base card",
        { card_type: "cloze", understand_band: "days" },
        false,
      ],
      ["a word card", { card_type: "vocab", understand_band: "days" }, false],
    ])("%s paints one rail: %s", (_name, fields, single) => {
      const { container } = render(WordSpan, {
        props: { word: makeWordToken({ srs_item_id: 1, produce_band: "weeks", ...fields }) },
      });
      const word = container.querySelector(".word") as HTMLElement;
      expect(word.classList.contains("produce-only")).toBe(single);
      expect(word.style.getPropertyValue("--rail-p-fill")).toBe("var(--band-weeks)");
      const sides = [...container.querySelectorAll(".tt-side")].map((s) => s.textContent);
      expect(sides.length).toBe(single ? 1 : 2);
    });

    // tunatale-yh47.4: one to three letters get a bar of at least 24px. Punctuation is not a letter.
    it.each([
      ["i", ".", true],
      ["mga", "", true],
      ["går", "?", true],
      ["ikke", "", false],
    ])("%s%s is a short word: %s", (surface, suffix_punct, short) => {
      const { container } = render(WordSpan, {
        props: { word: makeWordToken({ srs_item_id: 1, surface, suffix_punct }) },
      });
      expect(container.querySelector(".word")!.classList.contains("short-word")).toBe(short);
    });

    // Absent band fields are not "paint nothing" — they are "no card on either
    // side", which is a fact the reader shows, so they paint two dashed rails.
    it.each([
      ["no band fields at all", {}],
      ["bands explicitly null", { understand_band: null, produce_band: null }],
    ])("paints dashed no-card rails for a word with %s", (_label, bands) => {
      const { container } = render(WordSpan, {
        props: { word: makeWordToken(bands) },
      });
      const word = container.querySelector(".word") as HTMLElement;
      expect(word.className).toContain("paint-rails");
      expect(word.style.getPropertyValue("--rail-u-track")).toContain("repeating-linear-gradient");
      expect(word.style.getPropertyValue("--rail-p-track")).toContain("repeating-linear-gradient");
    });

    // An untracked word has no card on EITHER side, so it paints the reader's
    // existing "no card" symbol — a dashed rail — twice (user's pick, option B,
    // 2026-09-10). Its text colour moved off the old indigo to the app's own
    // link blue; that part is CSS and is measured in transcript-rails.spec.ts.
    it("paints the dashed no-card rails under an untracked word", () => {
      const { container } = render(WordSpan, {
        props: {
          word: makeWordToken({
            active_state: "unknown",
            understand_band: null,
            produce_band: null,
          }),
        },
      });
      const word = container.querySelector(".word") as HTMLElement;
      // One paint path for every word that gets rails — the separate
      // `.paint-untracked` rule is gone, and the dashed tracks now arrive as
      // the same custom properties a tracked word uses.
      expect(word.className).toContain("paint-rails");
      expect(word.style.getPropertyValue("--rail-u-track")).toContain("repeating-linear-gradient");
      expect(word.style.getPropertyValue("--rail-p-track")).toContain("repeating-linear-gradient");
      expect(word.style.getPropertyValue("--rail-u-fill")).toBe("transparent");
      expect(word.style.getPropertyValue("--rail-p-fill")).toBe("transparent");
    });

    it("does not paint rails on an untracked word inside a phrase (the phrase carries them)", () => {
      const { container } = render(WordSpan, {
        props: { word: makeWordToken({ active_state: "unknown" }), hideRails: true },
      });
      const word = container.querySelector(".word") as HTMLElement;
      expect(word.className).not.toContain("paint-rails");
      expect(word.getAttribute("style")).toBeNull();
    });

    it("never paints rails on an ignored word", () => {
      const { container } = render(WordSpan, {
        props: {
          word: makeWordToken({
            active_state: "ignored",
            srs_item_id: null,
            understand_band: null,
            produce_band: null,
          }),
        },
      });
      const word = container.querySelector(".word") as HTMLElement;
      expect(word.className).not.toContain("paint-rails");
      expect(word.getAttribute("style")).toBeNull();
    });

    // A never-studied card and an untracked word are the same blue, so the
    // rails are the ONLY thing that still separates them: solid empty track
    // where a card exists, dashed where none does.
    it("separates a never-studied card from an untracked word by the track alone", () => {
      const { container } = render(WordSpan, {
        props: {
          word: makeWordToken({
            active_state: "new",
            srs_item_id: 7,
            understand_band: "new",
            produce_band: "none",
          }),
        },
      });
      const word = container.querySelector(".word") as HTMLElement;
      expect(word.style.getPropertyValue("--rail-u-track")).not.toContain(
        "repeating-linear-gradient",
      );
      expect(word.style.getPropertyValue("--rail-p-track")).toContain("repeating-linear-gradient");
    });

    // The popover used to say "not tracked" and nothing else for these words.
    it("gives an untracked word both popover sides instead of a 'not tracked' label", () => {
      const { getByRole } = render(WordSpan, {
        props: {
          word: makeWordToken({
            active_state: "unknown",
            srs_item_id: null,
            understand_band: null,
            produce_band: null,
          }),
        },
      });
      const tooltip = getByRole("tooltip");
      expect(tooltip.textContent).toContain("Understand: New");
      expect(tooltip.textContent).toContain("Produce: New");
      expect(tooltip.textContent).not.toContain("not tracked");
    });

    it("paints an understand rail filled to the band width and colour", () => {
      const { container } = render(WordSpan, {
        props: { word: makeWordToken({ understand_band: "weeks" }) },
      });
      const word = container.querySelector(".word") as HTMLElement;
      expect(word.className).toContain("paint-rails");
      expect(word.style.getPropertyValue("--rail-u-fill")).toBe("var(--band-weeks)");
      expect(word.style.getPropertyValue("--rail-u-pct")).toBe("60%");
      expect(word.style.getPropertyValue("--rail-u-track")).toBe(
        "linear-gradient(var(--band-track, #e4e9e6), var(--band-track, #e4e9e6))",
      );
    });

    it("paints each direction from its own band", () => {
      const { container } = render(WordSpan, {
        props: { word: makeWordToken({ understand_band: "days", produce_band: "solid" }) },
      });
      const word = container.querySelector(".word") as HTMLElement;
      expect(word.style.getPropertyValue("--rail-u-fill")).toBe("var(--band-days)");
      expect(word.style.getPropertyValue("--rail-u-pct")).toBe("40%");
      expect(word.style.getPropertyValue("--rail-p-fill")).toBe("var(--band-solid)");
      expect(word.style.getPropertyValue("--rail-p-pct")).toBe("100%");
    });

    it("paints a dashed no-card produce rail when only the understand band is set", () => {
      const { container } = render(WordSpan, {
        props: { word: makeWordToken({ understand_band: "new" }) },
      });
      const word = container.querySelector(".word") as HTMLElement;
      expect(word.style.getPropertyValue("--rail-p-fill")).toBe("transparent");
      expect(word.style.getPropertyValue("--rail-p-pct")).toBe("0%");
      expect(word.style.getPropertyValue("--rail-p-track")).toContain("repeating-linear-gradient");
    });

    it("draws an empty unfilled track for a produce band like suspended", () => {
      const { container } = render(WordSpan, {
        props: {
          word: makeWordToken({ understand_band: "learning", produce_band: "suspended" }),
        },
      });
      const word = container.querySelector(".word") as HTMLElement;
      expect(word.style.getPropertyValue("--rail-u-fill")).toBe("var(--band-learning)");
      expect(word.style.getPropertyValue("--rail-u-pct")).toBe("20%");
      expect(word.style.getPropertyValue("--rail-p-fill")).toBe("transparent");
      expect(word.style.getPropertyValue("--rail-p-pct")).toBe("0%");
      expect(word.style.getPropertyValue("--rail-p-track")).not.toContain(
        "repeating-linear-gradient",
      );
    });

    it('draws a solid empty track for a "new" band', () => {
      const { container } = render(WordSpan, {
        props: { word: makeWordToken({ understand_band: "new", produce_band: "new" }) },
      });
      const word = container.querySelector(".word") as HTMLElement;
      expect(word.style.getPropertyValue("--rail-u-fill")).toBe("transparent");
      expect(word.style.getPropertyValue("--rail-p-fill")).toBe("transparent");
      expect(word.style.getPropertyValue("--rail-u-track")).not.toContain(
        "repeating-linear-gradient",
      );
      expect(word.style.getPropertyValue("--rail-p-track")).not.toContain(
        "repeating-linear-gradient",
      );
    });

    it('draws a dashed track for the "none" (no card) band', () => {
      const { container } = render(WordSpan, {
        props: { word: makeWordToken({ understand_band: "none" }) },
      });
      const word = container.querySelector(".word") as HTMLElement;
      expect(word.style.getPropertyValue("--rail-u-fill")).toBe("transparent");
      expect(word.style.getPropertyValue("--rail-u-pct")).toBe("0%");
      expect(word.style.getPropertyValue("--rail-u-track")).toContain("repeating-linear-gradient");
    });

    it("skips rails when hideRails is true even with bands present", () => {
      const { container } = render(WordSpan, {
        props: {
          word: makeWordToken({ understand_band: "days", produce_band: "days" }),
          hideRails: true,
        },
      });
      const word = container.querySelector(".word") as HTMLElement;
      expect(word.className).not.toContain("paint-rails");
      expect(word.getAttribute("style")).toBeNull();
    });
  });

  it("renders rails reactively when bands change", async () => {
    const { container, rerender } = render(WordSpan, {
      props: { word: makeWordToken({ understand_band: "weeks" }) },
    });

    expect(container.querySelector(".word")!.className).toContain("paint-rails");

    await rerender({ word: makeWordToken({ active_state: "ignored", srs_item_id: null }) });

    await waitFor(() => {
      // bands gone → no paint class, ignored class applied
      expect(container.querySelector(".word")!.className).not.toContain("paint-rails");
      expect(container.querySelector(".word")!.className).toContain("word-ignored");
    });
  });

  describe("requireModifier", () => {
    it("plain click does not fire onWordClick when requireModifier is true", async () => {
      const onWordClick = vi.fn();
      const { getByRole } = render(WordSpan, {
        props: { word: makeWordToken(), onWordClick, requireModifier: true },
      });
      await fireEvent.click(getByRole("button"));
      expect(onWordClick).not.toHaveBeenCalled();
    });

    it("Alt+click no longer fires onWordClick (grading moved to the popover)", async () => {
      const onWordClick = vi.fn();
      const word = makeWordToken({ lemma: "zdravo", srs_item_id: 7 });
      const { getByRole } = render(WordSpan, {
        props: { word, onWordClick, requireModifier: true },
      });
      await fireEvent.click(getByRole("button"), { altKey: true });
      expect(onWordClick).not.toHaveBeenCalled();
    });

    it("Shift+click no longer fires onWordClick (grading moved to the popover)", async () => {
      const onWordClick = vi.fn();
      const { getByRole } = render(WordSpan, {
        props: { word: makeWordToken(), onWordClick, requireModifier: true },
      });
      await fireEvent.click(getByRole("button"), { shiftKey: true });
      expect(onWordClick).not.toHaveBeenCalled();
    });

    it("plain Enter does not fire onWordClick when requireModifier is true", async () => {
      const onWordClick = vi.fn();
      const { getByRole } = render(WordSpan, {
        props: { word: makeWordToken(), onWordClick, requireModifier: true },
      });
      await fireEvent.keyDown(getByRole("button"), { key: "Enter" });
      expect(onWordClick).not.toHaveBeenCalled();
    });

    it("Alt+Enter fires onWordClick when requireModifier is true", async () => {
      const onWordClick = vi.fn();
      const { getByRole } = render(WordSpan, {
        props: { word: makeWordToken(), onWordClick, requireModifier: true },
      });
      await fireEvent.keyDown(getByRole("button"), { key: "Enter", altKey: true });
      expect(onWordClick).toHaveBeenCalled();
    });

    it("applies word-selected class when selected=true and requireModifier=true", () => {
      const { getByRole } = render(WordSpan, {
        props: { word: makeWordToken(), requireModifier: true, selected: true },
      });
      expect(getByRole("button").className).toContain("word-selected");
    });

    it("plain click bubbles to parent when requireModifier is true", async () => {
      const onWordClick = vi.fn();
      const parentHandler = vi.fn();
      const { getByRole, container } = render(WordSpan, {
        props: { word: makeWordToken(), onWordClick, requireModifier: true },
      });
      container.addEventListener("click", parentHandler);
      await fireEvent.click(getByRole("button"));
      expect(onWordClick).not.toHaveBeenCalled();
      expect(parentHandler).toHaveBeenCalled();
    });
  });

  describe("lineIndex / wordIndex props", () => {
    it("renders data-line-index when lineIndex prop is provided", () => {
      const { getByRole } = render(WordSpan, {
        props: { word: makeWordToken(), lineIndex: 2, wordIndex: 3 },
      });
      expect(getByRole("button").getAttribute("data-line-index")).toBe("2");
    });

    it("renders data-word-index when wordIndex prop is provided", () => {
      const { getByRole } = render(WordSpan, {
        props: { word: makeWordToken(), lineIndex: 0, wordIndex: 5 },
      });
      expect(getByRole("button").getAttribute("data-word-index")).toBe("5");
    });

    it("does not render data-line-index when lineIndex is not provided", () => {
      const { getByRole } = render(WordSpan, { props: { word: makeWordToken() } });
      expect(getByRole("button").getAttribute("data-line-index")).toBeNull();
    });
  });

  describe("selected prop", () => {
    it("applies word-selected class when selected={true}", () => {
      const { getByRole } = render(WordSpan, {
        props: { word: makeWordToken(), selected: true },
      });
      expect(getByRole("button").className).toContain("word-selected");
    });

    it("does not apply word-selected class by default", () => {
      const { getByRole } = render(WordSpan, { props: { word: makeWordToken() } });
      expect(getByRole("button").className).not.toContain("word-selected");
    });

    it("does not apply word-selected class when selected={false}", () => {
      const { getByRole } = render(WordSpan, {
        props: { word: makeWordToken(), selected: false },
      });
      expect(getByRole("button").className).not.toContain("word-selected");
    });
  });

  describe("punctuation guarding", () => {
    it("renders prefix and suffix punctuation spans inside the button", () => {
      const { container } = render(WordSpan, {
        props: { word: makeWordToken({ prefix_punct: '"', suffix_punct: "," }) },
      });
      const puncts = container.querySelectorAll(".punct");
      expect(puncts.length).toBe(2);
      expect(puncts[0].textContent).toBe('"');
      expect(puncts[1].textContent).toBe(",");
    });

    it("does not fire onWordClick when clicking on prefix punctuation", async () => {
      const onWordClick = vi.fn();
      const { container } = render(WordSpan, {
        props: { word: makeWordToken({ prefix_punct: '"' }), onWordClick },
      });
      const puncts = container.querySelectorAll(".punct");
      await fireEvent.click(puncts[0]);
      expect(onWordClick).not.toHaveBeenCalled();
    });

    it("does not fire onWordClick when clicking on suffix punctuation", async () => {
      const onWordClick = vi.fn();
      const { container } = render(WordSpan, {
        props: { word: makeWordToken({ suffix_punct: "," }), onWordClick },
      });
      const puncts = container.querySelectorAll(".punct");
      await fireEvent.click(puncts[1]);
      expect(onWordClick).not.toHaveBeenCalled();
    });

    it("passes the given lineIndex to onWordClick via the grade button", async () => {
      const onWordClick = vi.fn();
      const word = makeWordToken({ lemma: "zdravo", active_state: "unknown", suffix_punct: "?" });
      const { getByRole } = render(WordSpan, {
        props: { word, onWordClick, lineIndex: 7 },
      });
      await fireEvent.click(getByRole("button", { name: "Start learning" }));
      expect(onWordClick).toHaveBeenCalledWith(word, 7);
    });
  });

  // "Phrase…" is passed straight through to the popover (bd tunatale-1409);
  // WordSpan decides nothing about it.
  describe("Phrase… pass-through", () => {
    it("forwards onStartPhrase to the popover and fires it on click", async () => {
      const onStartPhrase = vi.fn();
      const { getByRole } = render(WordSpan, {
        props: { word: makeWordToken({ surface: "hvala" }), onStartPhrase },
      });
      await fireEvent.click(getByRole("button", { name: /phrase…/i }));
      expect(onStartPhrase).toHaveBeenCalledTimes(1);
    });

    it("offers no Phrase… without onStartPhrase", () => {
      const { queryByRole } = render(WordSpan, {
        props: { word: makeWordToken({ surface: "hvala" }) },
      });
      expect(queryByRole("button", { name: /phrase…/i })).toBeNull();
    });
  });
});
